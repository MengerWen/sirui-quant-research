#include "page_core.hpp"
#include "sse_page_envelope.hpp"
#include "sse_opening_depth.hpp"
#include "opening_cancel_phase.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <cfenv>
#include <cmath>
#include <stdexcept>
#include <utility>

namespace {

using namespace sse340;
using Batch = std::shared_ptr<arrow::RecordBatch>;
using Buffer = std::shared_ptr<arrow::Buffer>;
thread_local std::string last_error;

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template <class T>
T checked(arrow::Result<T> result) {
    checked(result.status());
    return std::move(result).ValueUnsafe();
}

Buffer to_ipc(const Batch& batch) {
    auto sink = checked(arrow::io::BufferOutputStream::Create());
    auto writer = checked(arrow::ipc::MakeStreamWriter(sink, batch->schema()));
    checked(writer->WriteRecordBatch(*batch));
    checked(writer->Close());
    return checked(sink->Finish());
}

struct Columns {
    explicit Columns(Integer count) : count(count) {}
    Integer count;
    std::vector<std::shared_ptr<arrow::Field>> fields;
    std::vector<std::shared_ptr<arrow::Array>> arrays;

    template <class Builder, class Value>
    void add(std::string name, Value value) {
        Builder builder;
        checked(builder.Reserve(count));
        for (Integer i = 0; i < count; ++i) checked(builder.Append(value(i)));
        auto array = checked(builder.Finish());
        fields.push_back(arrow::field(std::move(name), array->type(), false));
        arrays.push_back(std::move(array));
    }

    template <class Value>
    void integer(std::string name, Value value) { add<arrow::Int64Builder>(std::move(name), value); }

    void string(std::string name, std::string_view value) {
        add<arrow::StringBuilder>(std::move(name), [&](Integer) { return value; });
    }

    void numeric(std::string name, double value) {
        add<arrow::DoubleBuilder>(std::move(name), [&](Integer) { return value; });
    }

    Batch finish() const { return arrow::RecordBatch::Make(arrow::schema(fields), count, arrays); }
};

using Sections = std::vector<std::pair<std::string, Buffer>>;

void section(Sections& sections, std::string name, const Columns& columns) {
    sections.emplace_back(std::move(name), to_ipc(columns.finish()));
}

void encode_replay(Sections& sections, const OpeningReplay& replay, const StockPage& page) {
    Columns clock(page.clock.size());
    const auto coord = [&](const char* name, auto member) {
        clock.integer(name, [&](auto i) { return page.clock[i].*member; });
    };
    coord("native_seq", &ClockPosition::native);
    coord("seq", &ClockPosition::mapped);
    coord("birth", &ClockPosition::birth);
    coord("residual", &ClockPosition::residual);
    section(sections, "clock", clock);

    Columns facts(replay.orders.size());
    const auto fact = [&](const char* name, auto member) {
        facts.integer(name, [&](auto i) { return static_cast<Integer>(replay.orders[i].*member); });
    };
    fact("order_id", &PublicOrder::id);
    fact("side", &PublicOrder::side);
    fact("quantity", &PublicOrder::quantity);
    fact("initial_quantity", &PublicOrder::initial_quantity);
    fact("display_price", &PublicOrder::display_price);
    fact("execution_price", &PublicOrder::execution_price);
    fact("first_time", &PublicOrder::first_time);
    fact("last_initial_time", &PublicOrder::last_initial_time);
    fact("initial_end_seq", &PublicOrder::initial_end_seq);
    fact("native_close_seq", &PublicOrder::native_close_seq);
    fact("initial_deepest_price", &PublicOrder::deepest_price);
    facts.integer("first_native_seq", [&](auto i) { return page.source[replay.orders[i].first_source].seq; });
    facts.integer("native_add_seq", [&](auto i) {
        const auto p = replay.orders[i].add_source;
        return p == absent ? absent : page.source[p].seq;
    });
    facts.integer("last_initial_seq", [&](auto i) {
        const auto p = replay.orders[i].last_initial_source;
        return p == absent ? absent : page.source[p].seq;
    });
    section(sections, "orders", facts);

    Columns events(replay.events.size());
    const auto event = [&](const char* name, auto member) {
        events.integer(name, [&](auto i) { return static_cast<Integer>(replay.events[i].event.*member); });
    };
    event("seq", &Event::seq);
    event("ts", &Event::ts);
    event("kind", &Event::kind);
    event("side", &Event::side);
    event("qty", &Event::qty);
    event("price_tick", &Event::price);
    event("order_id", &Event::order);
    event("bid_id", &Event::bid);
    event("ask_id", &Event::ask);
    events.integer("source_pos", [&](auto i) { return replay.events[i].source_pos; });
    events.integer("vendor_side", [&](auto i) { return static_cast<Integer>(replay.events[i].vendor_side); });
    events.integer("logical_birth", [&](auto i) { return replay.events[i].logical_birth; });
    section(sections, "events", events);

    const auto encode_states = [&](bool after) {
        Columns states(replay.states.size());
        const auto state = [&](const char* name, auto member) {
            states.integer(name, [&](auto i) { return static_cast<Integer>(replay.states[i].*member); });
        };
        state("event_pos", &ActionState::event_pos);
        state("leg", &ActionState::leg);
        state("action_order_id", &ActionState::action_order);
        state("action_side", &ActionState::side);
        state("ts", &ActionState::ts);
        state("qty", &ActionState::size);
        state("price_tick", &ActionState::action_price);
        state("qty_ahead_pre", &ActionState::qty_ahead);
        state("price_level_qty_pre", &ActionState::public_level_before);
        state("visible_display_best_bid_tick_pre", &ActionState::display_best_bid);
        state("visible_display_best_ask_tick_pre", &ActionState::display_best_ask);
        state("amount_reference_price_tick_pre", &ActionState::reference_price);
        state("ref_complete_pre", &ActionState::reference_complete);
        state("prior_trade_price", &ActionState::prior_trade_price);
        state("prior_trade_time", &ActionState::prior_trade_time);
        state("prior_trade_direction", &ActionState::prior_trade_direction);
        states.integer("seq", [&](auto i) { return replay.events[replay.states[i].event_pos].event.seq; });
        const auto snapshot = [&](auto i) -> const BookState& {
            return after ? replay.states[i].after : replay.states[i].before;
        };
        states.integer("pre_state_complete_pre", [&](auto i) { return snapshot(i).complete; });
        for (std::size_t side = 0; side < 2; ++side) {
            const std::string prefix = side == 0 ? "bid" : "ask";
            states.integer(prefix + "_depth_total", [&](auto i) { return snapshot(i).sides[side].depth; });
            for (std::size_t level = 0; level < top_levels; ++level) {
                const auto suffix = "_" + std::to_string(level + 1);
                states.integer(prefix + "_price" + suffix, [&](auto i) { return snapshot(i).sides[side].levels[level].price; });
                states.integer(prefix + "_qty" + suffix, [&](auto i) { return snapshot(i).sides[side].levels[level].quantity; });
            }
        }
        section(sections, after ? "poststate" : "prestate", states);
    };
    encode_states(false);
    encode_states(true);

    Columns life(replay.lifecycle.size());
    const auto order = [&](const char* name, auto member) {
        life.integer(name, [&](auto i) { return replay.lifecycle[i].*member; });
    };
    order("order_id", &Lifecycle::order_id);
    order("submit_pos", &Lifecycle::submit_pos);
    order("submit_seq", &Lifecycle::submit_seq);
    order("submit_ts", &Lifecycle::submit_ts);
    order("submit_price_tick", &Lifecycle::price);
    order("submit_qty", &Lifecycle::quantity);
    order("traded_qty", &Lifecycle::traded);
    order("cancelled_qty", &Lifecycle::cancelled);
    order("live_qty", &Lifecycle::remaining);
    order("first_trade_pos", &Lifecycle::first_trade);
    order("last_trade_pos", &Lifecycle::last_trade);
    order("first_cancel_pos", &Lifecycle::first_cancel);
    order("last_cancel_pos", &Lifecycle::last_cancel);
    order("terminal_pos", &Lifecycle::terminal_pos);
    order("terminal_ts", &Lifecycle::terminal_ts);
    order("child_begin", &Lifecycle::child_begin);
    order("child_end", &Lifecycle::child_end);
    order("count_eligible_pre", &Lifecycle::count_eligible);
    order("visible_has_add", &Lifecycle::visible_has_add);
    order("visible_initial_quantity", &Lifecycle::visible_initial_quantity);
    section(sections, "lifecycle", life);

    Columns children(replay.children.size());
    children.integer("event_pos", [&](auto i) { return replay.children[i].event_pos; });
    children.integer("leg", [&](auto i) { return static_cast<Integer>(replay.children[i].leg); });
    children.integer("qty_before", [&](auto i) { return replay.children[i].before; });
    children.integer("qty_after", [&](auto i) { return replay.children[i].after; });
    section(sections, "children", children);
}

Buffer run(Buffer input, std::string_view mode, const char* runtime_path) {
    const bool contract = mode == "contract" || mode == "contract-audit";
    const bool detailed = mode == "contract-audit" || mode == "opening-audit";
    if (!contract && mode != "opening-auxiliary" && mode != "opening-audit")
        throw std::invalid_argument("unknown sse340 mode");
#ifdef SSE340_CONTRACT_MATH
    if (!contract) throw std::invalid_argument("Windows contract build cannot publish production factors");
#endif
    if (std::fegetround() != FE_TONEAREST) throw std::invalid_argument("rounding mode must be nearest-even");
    const auto runtime_sha = contract ? std::string{} : read_frozen_runtime(runtime_path);
    if (contract && runtime_path && *runtime_path) throw std::invalid_argument("contract mode does not accept a runtime");
    const auto page = decode_page(std::move(input), contract);
    OpeningReplay replay;
    if (!page.phase_excluded)
        replay = replay_opening(page.source, page.clock, page.window, page.phase_present, detailed);
    const auto depth = opening_depth(replay.depth, page.window);
    const auto cancel = opening_cancel_phase(replay, page.window);
    Sections sections;
    Columns combined(1);
    for (std::size_t side = 0; side < 2; ++side) {
        const std::string direction = side == 0 ? "buy" : "sell";
        const auto names = cancel_phase_columns(direction);
        Columns bank(1);
        for (std::size_t i = 0; i < names.size(); ++i) {
            bank.numeric(names[i], cancel[side].values[i]);
            combined.numeric(names[i], cancel[side].values[i]);
        }
        section(sections, "cancel_" + direction, bank);
    }
    Columns depth_bank(1);
    for (std::size_t i = 0; i < depth_columns.size(); ++i) {
        for (std::size_t side = 0; side < 2; ++side) {
            const auto column = std::string(depth_columns[i]) + (side == 0 ? "_buy" : "_sell");
            depth_bank.numeric(column, depth.values[side][i]);
            combined.numeric(column, depth.values[side][i]);
        }
    }
    section(sections, "depth", depth_bank);
    section(sections, "factors", combined);
    Columns audit(1);
    audit.string("code", page.code);
    audit.string("runtime_sha256", runtime_sha);
    audit.string("clock", equity_clock);
    audit.string("clock_source_sha256", page.clock_source_sha);
    audit.string("replay_contract", replay_contract);
#ifdef SSE340_CONTRACT_MATH
    audit.string("math", "windows-contract");
#else
    audit.string("math", "frozen-numpy-2.4.6");
#endif
    audit.string("status", page.phase_excluded || replay.excluded ? "excluded" : page.source.empty() ? "no_evidence" : "ok");
    audit.integer("day_ns", [&](Integer) { return page.window.day; });
    audit.integer("channel_no", [&](Integer) { return page.channel; });
    audit.integer("source_rows", [&](Integer) { return page.source.size(); });
    audit.integer("cutoff_proof_order", [&](Integer) { return replay.cutoff_proof_order; });
    audit.integer("depth_orders", [&](Integer) { return depth.orders; });
    audit.integer("depth_population_observable", [&](Integer) { return depth.population_observable; });
    constexpr std::array count_names{"cancel_events", "eligible_orders", "cancel_orders", "event_pairs", "cross_order_pairs",
        "phases_500ms", "cycles_500ms", "cross_cycle_pairs_500ms", "phases_1000ms", "cycles_1000ms", "cross_cycle_pairs_1000ms"};
    for (std::size_t side = 0; side < 2; ++side) {
        const std::string prefix = side == 0 ? "buy_" : "sell_";
        for (std::size_t i = 0; i < count_names.size(); ++i)
            audit.integer(prefix + count_names[i], [&](Integer) { return cancel[side].counts[i]; });
        audit.numeric(prefix + "effective_orders", cancel[side].values.back());
    }
    section(sections, "audits", audit);
    if (detailed) encode_replay(sections, replay, page);
    Columns pack(sections.size());
    pack.add<arrow::StringBuilder>("section", [&](auto i) { return sections[i].first; });
    pack.add<arrow::LargeBinaryBuilder>("ipc", [&](auto i) {
        const auto& bytes = *sections[i].second;
        return std::string_view(reinterpret_cast<const char*>(bytes.data()), bytes.size());
    });
    return to_ipc(pack.finish());
}

}  // namespace

int sse340_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    const char* runtime_path, const void** output, std::int64_t* output_bytes, void** lease) noexcept {
    try {
        last_error.clear();
        if (!output || !output_bytes || !lease) throw std::invalid_argument("missing page output pointers");
        *output = nullptr;
        *output_bytes = 0;
        *lease = nullptr;
        if (!input || input_bytes <= 0 || input_bytes > sse340::max_envelope_bytes || !mode)
            throw std::invalid_argument("invalid page input or byte limit");
        auto borrowed = std::make_shared<arrow::Buffer>(static_cast<const std::uint8_t*>(input), input_bytes);
        auto owner = std::make_unique<Buffer>(run(std::move(borrowed), mode, runtime_path));
        *output = (*owner)->data();
        *output_bytes = (*owner)->size();
        *lease = owner.release();
        return 0;
    } catch (const std::exception& error) {
        last_error = error.what();
        return 1;
    } catch (...) {
        last_error = "unexpected SSE page error";
        return 1;
    }
}

void sse340_page_release(void* lease) noexcept { delete static_cast<Buffer*>(lease); }
const char* sse340_page_last_error() noexcept { return last_error.c_str(); }
