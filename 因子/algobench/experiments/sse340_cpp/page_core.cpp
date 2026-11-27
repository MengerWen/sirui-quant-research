#include "page_core.hpp"
#include "sse_page_envelope.hpp"
#include "sse_opening_depth.hpp"
#include "stage2_native_probes.hpp"
#include "opening_cancel_phase.hpp"
#include "opening_aggressive.hpp"
#include "opening_cancel_lifecycle.hpp"
#include "opening_impacts.hpp"
#include "opening_chains.hpp"
#include "opening_response_templates.hpp"
#include "opening_window_states.hpp"
#ifdef SSE340_STAGE2C
#include "opening_attribution.hpp"
#include "opening_f40_matching.hpp"
#include "opening_scored_orders.hpp"
#endif

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <cfenv>
#include <charconv>
#include <chrono>
#include <cmath>
#include <optional>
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

Buffer pack_sections(const Sections& sections) {
    Columns pack(sections.size());
    pack.add<arrow::StringBuilder>("section", [&](auto i) { return sections[i].first; });
    pack.add<arrow::LargeBinaryBuilder>("ipc", [&](auto i) {
        const auto& bytes = *sections[i].second;
        return std::string_view(reinterpret_cast<const char*>(bytes.data()), bytes.size());
    });
    return to_ipc(pack.finish());
}

Buffer run_native_probes(Buffer input, bool fixture, const char* previous_close) {
    if (std::fegetround() != FE_TONEAREST) throw std::invalid_argument("rounding mode must be nearest-even");
    Integer close = 0;
    if (previous_close) {
        const std::string_view arg(previous_close);
        const auto [last, status] = std::from_chars(arg.data(), arg.data() + arg.size(), close);
        if (status != std::errc{} || last != arg.data() + arg.size() || close <= 0 || close > 999'999)
            throw std::invalid_argument("previous close must be an integer in 0.01 yuan ticks (1..999999)");
    }
    const auto page = decode_page(std::move(input), fixture);
    NativeProbeResult result(page.window, page.code, page.channel, close);
    result.continuous_phase_proven = page.phase_present && !page.phase_excluded;
    bool excluded = page.phase_excluded;
    if (!excluded) {
        const auto replay = replay_opening(page.source, page.clock, page.window, page.phase_present, false,
            DepthObservabilityMode::Strict, nullptr, &result);
        excluded = replay.excluded;
    }
    result.follow.finish();
    const bool covered = !excluded && !page.source.empty();
    Sections sections;
    Columns meta(1);
    meta.string("version", native_probe_version);
    meta.string("code", page.code);
    meta.string("status", excluded ? "phase_excluded" : covered ? "observed" : "empty_source");
    meta.string("rule", result.rule == CageRule::rules_2023 ? "2023" : "2026-07-06");
    meta.string("board", result.board == CageBoard::star ? "star" : "main");
    meta.string("clock_source_sha256", page.clock_source_sha);
    meta.integer("exchange_day_ns", [&](Integer) { return page.window.day; });
    meta.integer("cutoff_ns", [&](Integer) { return page.window.end; });
    meta.integer("channel", [&](Integer) { return page.channel; });
    meta.integer("continuous_phase_proven", [&](Integer) { return result.continuous_phase_proven; });
    meta.integer("previous_close_ticks", [&](Integer) { return close; });
    section(sections, "stage2_native_meta_v1", meta);

    Columns atoms(result.atoms.size());
    atoms.integer("order_id", [&](Integer i) { return result.atoms[i].order_id; });
    atoms.integer("first_native_seq", [&](Integer i) { return result.atoms[i].first_seq; });
    atoms.integer("first_ts", [&](Integer i) { return result.atoms[i].first_ts; });
    atoms.integer("side", [&](Integer i) { return static_cast<Integer>(result.atoms[i].side); });
    atoms.integer("has_visible_add", [&](Integer i) { return result.atoms[i].has_add; });
    constexpr std::array atom_fields{"sweep_levels", "depth_l1", "depth_l2", "trade_legs",
        "first_price_1e4", "farthest_price_1e4", "visible_quantity", "episode_closed"};
    static_assert(atom_fields.size() == AggressiveAtom::width);
    for (std::size_t j = 0; j < atom_fields.size(); ++j)
        atoms.integer(atom_fields[j], [&](Integer i) { return result.atoms[i].values[j]; });
    section(sections, "stage2_p3a_atoms_v1", atoms);

    Columns p3(covered ? 4 : 0);
    const auto p3_at = [&](Integer i) -> const AggressiveStats& { return result.aggressiveness[i / 2][i % 2]; };
    p3.add<arrow::StringBuilder>("pool", [](Integer i) { return i < 2 ? "pure_t" : "all_active"; });
    p3.add<arrow::StringBuilder>("side", [](Integer i) { return i % 2 == 0 ? "buy" : "sell"; });
    p3.integer("orders", [&](Integer i) { return p3_at(i).orders; });
    p3.integer("unclosed", [&](Integer i) { return p3_at(i).unclosed; });
    p3.integer("depth_l1_count", [&](Integer i) { return p3_at(i).l1_count; });
    p3.integer("depth_l1_l2_count", [&](Integer i) { return p3_at(i).l1_l2_count; });
    p3.add<arrow::DoubleBuilder>("sweep_levels_max", [&](Integer i) {
        return probe_ratio(p3_at(i).level_max, p3_at(i).orders > 0);
    });
    p3.add<arrow::DoubleBuilder>("order_share_of_all_active", [&](Integer i) {
        return probe_ratio(p3_at(i).orders, result.aggressiveness[1][i % 2].orders);
    });
    const auto p3_ratio = [&](const char* field, auto numerator, auto denominator) {
        p3.add<arrow::DoubleBuilder>(field, [&](Integer i) {
            return probe_ratio(p3_at(i).*numerator, p3_at(i).*denominator);
        });
    };
    p3_ratio("sweep_levels_mean", &AggressiveStats::level_sum, &AggressiveStats::orders);
    p3_ratio("sweep_levels_ge2_share", &AggressiveStats::level_ge2, &AggressiveStats::orders);
    p3_ratio("depth_consumption_l1_mean", &AggressiveStats::l1_sum, &AggressiveStats::l1_count);
    p3_ratio("depth_consumption_l1_l2_mean", &AggressiveStats::l1_l2_sum, &AggressiveStats::l1_l2_count);
    p3_ratio("trade_legs_mean", &AggressiveStats::leg_sum, &AggressiveStats::orders);
    p3_ratio("trade_legs_high_share", &AggressiveStats::leg_ge3, &AggressiveStats::orders);
    p3_ratio("leg_price_dispersion_ticks_mean", &AggressiveStats::ticks_sum, &AggressiveStats::orders);
    p3_ratio("leg_price_dispersion_bps_mean", &AggressiveStats::bps_sum, &AggressiveStats::orders);
    section(sections, "stage2_p3a_stock_v1", p3);

    constexpr auto horizons = std::ssize(cancel_horizons);
    Columns d(covered ? 2 * horizons : 0);
    const auto cancel_at = [&](Integer i) -> const CancelStats& {
        return result.follow.statistics()[i / horizons][i % horizons];
    };
    d.add<arrow::StringBuilder>("cancel_side", [](Integer i) { return i < horizons ? "buy" : "sell"; });
    d.integer("horizon_ns", [](Integer i) { return cancel_horizons[i % horizons]; });
    d.integer("mature_count", [&](Integer i) { return cancel_at(i).mature; });
    d.integer("matched_count", [&](Integer i) { return cancel_at(i).matched; });
    d.integer("crossed_count", [&](Integer i) { return cancel_at(i).crossed; });
    d.integer("right_censored_count", [&](Integer i) { return cancel_at(i).censored; });
    d.integer("clock_ambiguous_count", [&](Integer i) { return cancel_at(i).ambiguous; });
    d.integer("risk_count", [&](Integer i) { return cancel_at(i).mature + cancel_at(i).censored; });
    d.add<arrow::DoubleBuilder>("mature_weight", [&](Integer i) { return cancel_at(i).weight; });
    d.add<arrow::DoubleBuilder>("right_censored_weight", [&](Integer i) { return cancel_at(i).censored_weight; });
    d.add<arrow::DoubleBuilder>("crossed_weight", [&](Integer i) { return cancel_at(i).crossed_weight; });
    d.add<arrow::DoubleBuilder>("independent_phase_weight", [&](Integer i) { return cancel_at(i).independent_weight; });
    d.add<arrow::DoubleBuilder>("cross_share", [&](Integer i) {
        return probe_ratio(cancel_at(i).crossed_weight, cancel_at(i).weight);
    });
    d.add<arrow::DoubleBuilder>("independent_phase_cross_share", [&](Integer i) {
        return probe_ratio(cancel_at(i).independent_weight, cancel_at(i).weight);
    });
    d.add<arrow::DoubleBuilder>("cross_share_minus_independent", [&](Integer i) {
        return probe_ratio(cancel_at(i).crossed_weight - cancel_at(i).independent_weight, cancel_at(i).weight);
    });
    section(sections, "stage2_cancel_follow_v1", d);

    constexpr std::array terms{"all", "percent", "ten_ticks", "tie", "minimum_tick"};
    constexpr auto strata = std::ssize(terms);
    Columns coverage(covered && result.continuous_phase_proven ? 2 : 0);
    coverage.add<arrow::StringBuilder>("side", [](Integer i) { return i == 0 ? "buy" : "sell"; });
    coverage.integer("observed_adds", [&](Integer i) { return result.cage[i].observed_adds; });
    coverage.integer("unknown_limits", [&](Integer i) { return result.cage[i].unknown_limits; });
    coverage.integer("unknown_limits_with_base", [&](Integer i) { return result.cage[i].unknown_limits_with_base; });
    coverage.integer("missing_base", [&](Integer i) { return result.cage[i].missing_base; });
    coverage.integer("known_outside_cage", [&](Integer i) { return result.cage[i].outside; });
    coverage.add<arrow::DoubleBuilder>("unknown_limit_share", [&](Integer i) {
        const auto& side = result.cage[i];
        return probe_ratio(side.unknown_limits_with_base, side.observed_adds - side.missing_base);
    });
    constexpr std::array sources{"base_missing", "base_opposite", "base_own", "base_trade", "base_previous_close"};
    for (std::size_t j = 0; j < sources.size(); ++j)
        coverage.integer(sources[j], [&](Integer i) { return result.cage[i].base_sources[j]; });
    section(sections, "stage2_cage_coverage_v1", coverage);

    Columns cage(3 * strata * coverage.count);
    const auto band = [&](Integer i) -> const CageBand& {
        const auto& side = result.cage[i / (3 * strata)];
        const auto stratum = i / 3 % strata;
        return stratum == 0 ? side.total : side.by_term[stratum - 1];
    };
    cage.add<arrow::StringBuilder>("side", [](Integer i) { return i < 3 * strata ? "buy" : "sell"; });
    cage.add<arrow::StringBuilder>("binding_term", [&](Integer i) { return terms[i / 3 % strata]; });
    cage.integer("k_ticks", [](Integer i) { return i % 3; });
    cage.integer("eligible", [&](Integer i) { return band(i).eligible; });
    cage.integer("near", [&](Integer i) { return band(i).near[i % 3]; });
    cage.integer("neighbor", [&](Integer i) { return band(i).neighbor[i % 3]; });
    cage.add<arrow::DoubleBuilder>("near_share", [&](Integer i) {
        return probe_ratio(band(i).near[i % 3], band(i).eligible);
    });
    cage.add<arrow::DoubleBuilder>("neighbor_share", [&](Integer i) {
        return probe_ratio(band(i).neighbor[i % 3], band(i).eligible);
    });
    cage.add<arrow::DoubleBuilder>("near_share_minus_neighbor", [&](Integer i) {
        return probe_ratio(band(i).near[i % 3] - band(i).neighbor[i % 3], band(i).eligible);
    });
    section(sections, "stage2_cage_stock_v1", cage);
    return pack_sections(sections);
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

void encode_stage2a(Sections& sections, const OpeningReplay& replay, const Window& window, bool detailed,
    const std::shared_ptr<const OpeningPrestate>& prepared = {}) {
    // Contract parameters are intentionally fixed so the same reference can be run on both platforms.
    constexpr CancelLifecycleOptions cancel_parameters{1.0, 16.0, 2.0, 1.0, 100};
    constexpr AggressiveOptions aggressive_parameters{1.0, 16.0, 1.0, 1.0, 1.0, 1.0};
    constexpr OpeningContextOptions context_parameters{100.0, 200.0, 1.0, 2.0, 1.0, 16.0, 1.0, 1.0, 1.0};
    constexpr std::array factor_ids{"f02", "f03", "f04_1s", "f04_3s", "f05", "f06", "f07", "f26", "f27"};
    struct Score { Integer id; std::size_t factor; double value; bool observed; };
    std::vector<Score> scores;
    const auto sink = [&](std::size_t offset) -> OpeningOrderScoreSink {
        if (!detailed) return {};
        return [&, offset](Integer id, std::size_t slot, double score, bool observed) {
            scores.push_back({id, slot + offset, score, observed});
        };
    };
    const auto shared = prepared ? prepared : prepare_opening_prestate(replay, window);
    const auto cancel = opening_cancel_lifecycle_factors(replay, window, cancel_parameters, sink(0), shared.get());
    const auto aggressive = opening_aggressive_factors(replay, window, aggressive_parameters, sink(7), shared.get());
    OpeningPricePath path;
    const auto states = opening_window_states(replay, window, 100.0, 1e-6, detailed ? &path : nullptr);

    Columns factors(2 * factor_ids.size());
    const auto side = [](auto i) { return static_cast<std::size_t>(i % 2); };
    const auto slot = [](auto i) { return static_cast<std::size_t>(i / 2); };
    factors.add<arrow::StringBuilder>("factor", [&](auto i) { return factor_ids[slot(i)]; });
    factors.integer("side", [&](auto i) { return side(i) == 0 ? 1 : -1; });
    factors.add<arrow::DoubleBuilder>("value", [&](auto i) {
        return slot(i) < 7 ? cancel.directions[side(i)].value[slot(i)] : aggressive.directions[side(i)].value[slot(i) - 7];
    });
    factors.add<arrow::DoubleBuilder>("numerator", [&](auto i) {
        return slot(i) < 7 ? cancel.directions[side(i)].numerator[slot(i)] : aggressive.directions[side(i)].numerator[slot(i) - 7];
    });
    factors.integer("observed", [&](auto i) {
        return slot(i) < 7 ? cancel.directions[side(i)].observable[slot(i)] : aggressive.directions[side(i)].observable[slot(i) - 7];
    });
    factors.integer("denominator", [&](auto i) { return slot(i) < 7 ? cancel.denominator : aggressive.denominator; });
    section(sections, "stage2a_factors", factors);
    Columns state_values(opening_window_state_ids.size());
    state_values.add<arrow::StringBuilder>("state", [&](auto i) { return opening_window_state_ids[i]; });
    state_values.add<arrow::DoubleBuilder>("value", [&](auto i) { return states.values[i]; });
    state_values.add<arrow::BooleanBuilder>("observed", [&](auto i) { return states.observed[i]; });
    section(sections, "window_states", state_values);
    Columns counts(1);
    counts.integer("valid_changes", [&](auto) { return states.changes; });
    counts.integer("trade_count", [&](auto) { return states.trades; });
    counts.integer("valid_trade_pairs", [&](auto) { return states.trade_pairs; });
    counts.integer("observable_impact_trades", [&](auto) { return states.impact_trades; });
    counts.integer("aggressive_orders", [&](auto) { return aggressive.aggressive_orders; });
    counts.integer("aggressive_clusters", [&](auto) { return aggressive.clusters; });
    counts.integer("censored_aggressive_orders", [&](auto) { return aggressive.censored_nodes; });
    section(sections, "stage2a_counts", counts);
    if (!detailed) return;

    Columns quotes(path.microprice.size());
    quotes.integer("ts", [&](auto i) { return window.start + i * second; });
    quotes.add<arrow::DoubleBuilder>("microprice", [&](auto i) { return path.microprice[i]; });
    quotes.add<arrow::DoubleBuilder>("spread", [&](auto i) { return path.spread[i]; });
    quotes.add<arrow::BooleanBuilder>("observed", [&](auto i) { return path.observed[i]; });
    section(sections, "window_quotes", quotes);
    Columns returns(path.returns.size());
    returns.integer("ts", [&](auto i) { return window.start + (i + 1) * second; });
    returns.add<arrow::DoubleBuilder>("value", [&](auto i) { return path.returns[i]; });
    returns.add<arrow::BooleanBuilder>("observed", [&](auto i) { return path.return_observed[i]; });
    section(sections, "window_returns", returns);
    Columns order_scores(scores.size());
    order_scores.integer("order_id", [&](auto i) { return scores[i].id; });
    order_scores.add<arrow::StringBuilder>("factor", [&](auto i) { return factor_ids[scores[i].factor]; });
    order_scores.add<arrow::DoubleBuilder>("value", [&](auto i) { return scores[i].value; });
    order_scores.add<arrow::BooleanBuilder>("observed", [&](auto i) { return scores[i].observed; });
    section(sections, "stage2a_order_scores", order_scores);

    std::vector<OpeningImpact> impacts;
    visit_opening_impacts(replay, window, [&](const auto& row) { impacts.push_back(row); }, shared.get());
    Columns shocks(impacts.size());
    shocks.integer("shock_seq", [&](auto i) { return impacts[i].sequence; });
    shocks.integer("shock_ts", [&](auto i) { return impacts[i].timestamp; });
    shocks.integer("shock_event_pos", [&](auto i) { return impacts[i].event_position; });
    shocks.integer("shock_kind", [&](auto i) { return static_cast<Integer>(impacts[i].kind); });
    shocks.integer("response_side", [&](auto i) { return static_cast<Integer>(impacts[i].response_side); });
    shocks.integer("trigger_first", [&](auto i) { return impacts[i].trigger_first; });
    shocks.integer("trigger_second", [&](auto i) { return impacts[i].trigger_second; });
    constexpr std::array impact_names{"own_bbo_aggressive_strength", "own_bbo_retreat_strength",
        "opponent_bbo_toward_strength", "opponent_bbo_away_strength", "queue_dilution_strength",
        "aggressive_trade_pressure_strength", "retreat_trade_pressure_strength",
        "spread_narrowing_strength", "spread_widening_strength", "aggressive_imbalance_flip_strength",
        "retreat_imbalance_flip_strength", "volatility_jump_strength", "normal_trade_qty",
        "visible_trade_depth", "short_volatility", "normal_volatility"};
    for (std::size_t j = 0; j < impact_names.size(); ++j)
        shocks.add<arrow::DoubleBuilder>(impact_names[j], [&](auto i) { return impacts[i].values[j]; });
    section(sections, "market_impacts", shocks);

    const auto moves = opening_bbo_moves(replay, window, shared.get());
    Columns bbo(moves.size());
    bbo.integer("shock_seq", [&](auto i) { return moves[i].sequence; });
    bbo.integer("shock_ts", [&](auto i) { return moves[i].timestamp; });
    bbo.integer("before_bid", [&](auto i) { return moves[i].bid; });
    bbo.integer("before_ask", [&](auto i) { return moves[i].ask; });
    bbo.integer("delta", [&](auto i) { return moves[i].delta; });
    bbo.add<arrow::BooleanBuilder>("bid_changed", [&](auto i) { return moves[i].bid_changed; });
    bbo.add<arrow::DoubleBuilder>("strength", [&](auto i) { return moves[i].strength; });
    section(sections, "bbo_moves", bbo);

    struct Trigger { std::size_t factor; Side side; TemplateProfile profile; TemplateEvent event; };
    std::vector<Trigger> triggers;
    visit_opening_template_events(replay, window, [&](auto factor, auto side, auto profile, const auto& event) {
        triggers.push_back({factor, side, profile, event});
    }, shared.get());
    Columns templates(triggers.size());
    templates.integer("template_slot", [&](auto i) { return triggers[i].factor; });
    templates.integer("response_side", [&](auto i) { return static_cast<Integer>(triggers[i].side); });
    templates.integer("profile", [&](auto i) { return static_cast<Integer>(triggers[i].profile); });
    templates.integer("trigger_side", [&](auto i) { return static_cast<Integer>(triggers[i].event.trigger_side); });
    const auto trigger_integer = [&](const char* name, auto field) {
        templates.integer(name, [&](auto i) { return triggers[i].event.*field; });
    };
    trigger_integer("shock_seq", &TemplateEvent::sequence);
    trigger_integer("shock_ts", &TemplateEvent::timestamp);
    trigger_integer("trigger_first", &TemplateEvent::first_trigger);
    trigger_integer("trigger_second", &TemplateEvent::second_trigger);
    const auto trigger_number = [&](const char* name, auto field) {
        templates.add<arrow::DoubleBuilder>(name, [&](auto i) { return triggers[i].event.*field; });
    };
    trigger_number("before_bid", &TemplateEvent::before_bid);
    trigger_number("before_ask", &TemplateEvent::before_ask);
    trigger_number("after_bid", &TemplateEvent::after_bid);
    trigger_number("after_ask", &TemplateEvent::after_ask);
    trigger_number("trigger_price", &TemplateEvent::trigger_price);
    trigger_number("trigger_quantity", &TemplateEvent::trigger_quantity);
    section(sections, "template_events", templates);

    std::vector<PurposeMarketInput> purpose_inputs;
    for (const auto& life : replay.lifecycle) {
        const auto action_time = life.first_cancel == absent ? life.submit_ts : replay.events[life.first_cancel].event.ts;
        purpose_inputs.push_back({life.order_id, action_time});
    }
    const auto market = build_opening_order_market(replay, window, context_parameters, purpose_inputs, 200.0, shared.get());
    Columns contexts(market.contexts.size() * 28);
    contexts.integer("order_id", [&](auto i) { return market.contexts[i / 28].order_id; });
    contexts.integer("context_slot", [&](auto i) { return i % 28; });
    contexts.add<arrow::DoubleBuilder>("value", [&](auto i) { return market.contexts[i / 28].values[i % 28]; });
    contexts.add<arrow::BooleanBuilder>("observed", [&](auto i) { return market.contexts[i / 28].observed[i % 28]; });
    section(sections, "order_contexts", contexts);
    Columns purposes(market.purposes.size());
    purposes.integer("order_id", [&](auto i) { return market.purposes[i].order_id; });
    for (std::size_t j = 0; j < 3; ++j) {
        purposes.add<arrow::DoubleBuilder>("submission_liquidity_" + std::to_string(j),
            [&](auto i) { return market.purposes[i].submission_liquidity[j]; });
        purposes.add<arrow::DoubleBuilder>("withdrawal_strength_" + std::to_string(j),
            [&](auto i) { return market.purposes[i].withdrawal_strength[j]; });
    }
    const auto purpose_number = [&](const char* name, auto member) {
        purposes.add<arrow::DoubleBuilder>(name, [&](auto i) { return market.purposes[i].*member; });
    };
    purpose_number("action_liquidity", &PurposeMarketEvidence::action_liquidity);
    purpose_number("directional_strength", &PurposeMarketEvidence::directional_strength);
    purpose_number("cancel_impact", &PurposeMarketEvidence::cancel_impact);
    purpose_number("refill", &PurposeMarketEvidence::refill);
    purposes.integer("directional_sign", [&](auto i) { return market.purposes[i].directional_sign; });
    purposes.add<arrow::BooleanBuilder>("recovery_observed", [&](auto i) { return market.purposes[i].recovery_observed; });
    purposes.add<arrow::BooleanBuilder>("shock_feed_known", [&](auto i) { return market.purposes[i].shock_feed_known; });
    purposes.add<arrow::BooleanBuilder>("cancel_impact_observed", [&](auto i) { return market.purposes[i].cancel_impact_observed; });
    purposes.add<arrow::BooleanBuilder>("cancel_impact_truncated", [&](auto i) { return market.purposes[i].cancel_impact_truncated; });
    section(sections, "purpose_market", purposes);
}

void encode_stage2b(Sections& sections, const OpeningReplay& replay, const Window& window, bool detailed,
    const OpeningPrestate& prestate) {
    constexpr OpeningPairOptions pair{1.0, 16.0, 1.0, 2.0, 2.0};
    constexpr OpeningRepostOptions repost_params{pair, 1.0, 2.0, 1.0};
    constexpr OpeningResponseOptions impact_params{1.0, 16.0, 2.0, 2.0, 1.0, 1.0};
    constexpr OpeningChainOptions chain_params{1.0, 2.0, 0.25, 2.0, 1.0, 2.0, 1.0};
    constexpr TemplateOptions template_params{1.0, 16.0, 1.0, 2.0, 2.0};
    struct ScoreRow { Integer order; std::string_view factor; double score; bool observed; };
    struct FactorRow { std::string_view factor; Integer side, orders, observed, denominator; double score, numerator; };
    struct PairRow { std::string_view factor; OpeningPairWinner winner; OpeningResponseEvidence response; };
    struct TemplateRow { Integer order; std::size_t factor; TemplateEvidence evidence; };
    std::vector<ScoreRow> scores;
    std::vector<FactorRow> factors;
    std::vector<PairRow> pairs;
    std::vector<TemplateRow> templates;
    const auto score_sink = [&](std::span<const char* const> names) -> OpeningOrderScoreSink {
        if (!detailed) return {};
        return [&, names](Integer order, std::size_t factor, double score, bool observed) {
            scores.push_back({order, names[factor], score, observed});
        };
    };
    const auto collect = [&](const auto& names, const auto& result) {
        for (std::size_t i = 0; i < names.size(); ++i)
            for (std::size_t side = 0; side < 2; ++side)
                factors.push_back({names[i], side == 0 ? 1 : -1, result.orders[side], result.observed[side][i],
                    result.denominator, result.values[side][i], result.numerators[side][i]});
    };
    const auto stock = prepare_opening_candidate_stock(replay, window, &prestate);
    std::vector<OpeningCandidate> candidates;
    const auto counts = visit_opening_candidates(stock, pair, detailed ? OpeningCandidateVisitor(
        [&](const auto& candidate) { candidates.push_back(candidate); }) : OpeningCandidateVisitor{});
    const auto index = prepare_opening_response_index(replay, window, &prestate);
    const auto repost = opening_repost_factors(stock, repost_params, score_sink(opening_repost_ids),
        detailed ? OpeningPairEvidenceSink([&](auto slot, const auto& edge) {
            pairs.push_back({opening_repost_ids[slot], edge, {}});
        }) : OpeningPairEvidenceSink{});
    collect(opening_repost_ids, repost);
    const auto matched = match_opening_candidates(stock, pair);
    const auto links = complete_opening_chain_links(stock, matched, *index, impact_params);
    const auto chain = opening_chain_factors(stock, links, pair, chain_params, score_sink(opening_chain_ids));
    collect(opening_chain_ids, chain.factors);
    if (detailed)
        for (const auto& link : links)
            pairs.push_back({"chain", link.winner, {absent, -1, link.unified_response}});
    const auto impacts = opening_impact_responses(stock, pair, *index, impact_params, score_sink(opening_impact_response_ids),
        detailed ? OpeningImpactEvidenceSink([&](auto slot, const auto& edge, const auto& response) {
            pairs.push_back({opening_impact_response_ids[slot], edge, response});
        }) : OpeningImpactEvidenceSink{});
    collect(opening_impact_response_ids, impacts);
    const auto bank = opening_response_templates(replay, stock, pair, template_params, score_sink(opening_template_ids),
        detailed ? TemplateEvidenceSink([&](auto id, auto slot, const auto& row) {
            templates.push_back({id, slot, row});
        }) : TemplateEvidenceSink{}, &prestate);
    collect(opening_template_ids, bank.factors);

    Columns values(factors.size());
    values.add<arrow::StringBuilder>("factor", [&](auto i) { return factors[i].factor; });
    values.integer("side", [&](auto i) { return factors[i].side; });
    values.integer("orders", [&](auto i) { return factors[i].orders; });
    values.integer("observed", [&](auto i) { return factors[i].observed; });
    values.integer("denominator", [&](auto i) { return factors[i].denominator; });
    values.add<arrow::DoubleBuilder>("numerator", [&](auto i) { return factors[i].numerator; });
    values.add<arrow::DoubleBuilder>("value", [&](auto i) { return factors[i].score; });
    section(sections, "stage2b_factors", values);
    Columns summary(1);
    summary.integer("window_candidates", [&](auto) { return counts.window; });
    summary.integer("admitted_candidates", [&](auto) { return counts.admitted; });
    summary.integer("cancel_first", [&](auto) { return counts.cancel_first; });
    summary.integer("replacement_first", [&](auto) { return counts.replacement_first; });
    summary.integer("retreats", [&](auto) { return stock.retreats.size(); });
    summary.integer("chain_edges", [&](auto) { return chain.edges; });
    summary.integer("chain_components", [&](auto) { return chain.components; });
    summary.integer("chain_valid_paths", [&](auto) { return chain.valid_paths; });
    summary.integer("template_actions", [&](auto) { return bank.actions; });
    summary.integer("template_event_assignments", [&](auto) { return bank.event_assignments; });
    for (std::size_t i = 0; i < opening_template_ids.size(); ++i)
        summary.integer(std::string(opening_template_ids[i]) + "_nonzero", [&](auto) { return bank.nonzero[i]; });
    section(sections, "stage2b_counts", summary);
    if (!detailed) return;

    Columns per_order(scores.size());
    per_order.integer("order_id", [&](auto i) { return scores[i].order; });
    per_order.add<arrow::StringBuilder>("factor", [&](auto i) { return scores[i].factor; });
    per_order.add<arrow::DoubleBuilder>("value", [&](auto i) { return scores[i].score; });
    per_order.add<arrow::BooleanBuilder>("observed", [&](auto i) { return scores[i].observed; });
    section(sections, "stage2b_order_scores", per_order);

    const auto encode_candidates = [&](Columns& columns, const auto& edge) {
        columns.integer("cancel_order_id", [&](auto i) { return stock.orders[stock.retreats[edge(i).retreat].owner].life->order_id; });
        columns.integer("cancel_seq", [&](auto i) { return stock.retreats[edge(i).retreat].sequence; });
        columns.integer("replacement_order_id", [&](auto i) { return stock.orders[edge(i).replacement].life->order_id; });
        columns.integer("replacement_submit_seq", [&](auto i) { return stock.orders[edge(i).replacement].life->submit_seq; });
        for (const auto& [name, field] : {std::pair{"wall_seconds", &OpeningCandidate::seconds},
                 {"events", &OpeningCandidate::events}, {"directed_price", &OpeningCandidate::directed},
                 {"price_distance", &OpeningCandidate::price_distance}, {"adverse_gap", &OpeningCandidate::adverse_gap},
                 {"cancelled_distance", &OpeningCandidate::cancelled_distance}, {"residual_distance", &OpeningCandidate::residual_distance},
                 {"best_distance", &OpeningCandidate::best_distance}})
            columns.add<arrow::DoubleBuilder>(name, [&](auto i) { return edge(i).*field; });
    };
    Columns candidate_rows(candidates.size());
    encode_candidates(candidate_rows, [&](auto i) -> const auto& { return candidates[i]; });
    section(sections, "opening_candidates", candidate_rows);
    Columns pair_rows(pairs.size());
    pair_rows.add<arrow::StringBuilder>("factor", [&](auto i) { return pairs[i].factor; });
    encode_candidates(pair_rows, [&](auto i) -> const auto& { return pairs[i].winner.candidate; });
    pair_rows.add<arrow::DoubleBuilder>("score", [&](auto i) { return pairs[i].winner.score; });
    pair_rows.add<arrow::DoubleBuilder>("time_similarity", [&](auto i) { return pairs[i].winner.time; });
    pair_rows.add<arrow::DoubleBuilder>("quantity_similarity", [&](auto i) { return pairs[i].winner.quantity; });
    pair_rows.add<arrow::DoubleBuilder>("price_similarity", [&](auto i) { return pairs[i].winner.price; });
    pair_rows.integer("shock_seq", [&](auto i) { return pairs[i].response.sequence; });
    pair_rows.integer("shock_rule", [&](auto i) { return pairs[i].response.rule; });
    pair_rows.add<arrow::DoubleBuilder>("shock_score", [&](auto i) { return pairs[i].response.score; });
    section(sections, "opening_pair_winners", pair_rows);

    Columns template_rows(templates.size());
    template_rows.integer("order_id", [&](auto i) { return templates[i].order; });
    template_rows.add<arrow::StringBuilder>("factor", [&](auto i) { return opening_template_ids[templates[i].factor]; });
    template_rows.integer("old_order_id", [&](auto i) { return templates[i].evidence.action.old_id; });
    template_rows.integer("event_seq", [&](auto i) { return templates[i].evidence.event.sequence; });
    template_rows.integer("event_ts", [&](auto i) { return templates[i].evidence.event.timestamp; });
    template_rows.integer("trigger_first", [&](auto i) { return templates[i].evidence.event.first_trigger; });
    template_rows.integer("trigger_second", [&](auto i) { return templates[i].evidence.event.second_trigger; });
    template_rows.integer("action_seq", [&](auto i) { return templates[i].evidence.action.sequence; });
    template_rows.integer("action_ts", [&](auto i) { return templates[i].evidence.action.timestamp; });
    template_rows.integer("old_submit_seq", [&](auto i) { return templates[i].evidence.action.old_submit_sequence; });
    template_rows.integer("old_terminal_seq", [&](auto i) { return templates[i].evidence.action.old_terminal_sequence; });
    template_rows.integer("profile", [&](auto i) { return static_cast<Integer>(templates[i].evidence.profile); });
    template_rows.add<arrow::BooleanBuilder>("replacement", [&](auto i) { return templates[i].evidence.action.replacement; });
    template_rows.add<arrow::DoubleBuilder>("strength", [&](auto i) { return templates[i].evidence.strength; });
    template_rows.add<arrow::DoubleBuilder>("score", [&](auto i) { return templates[i].evidence.score; });
    for (const auto& [name, field] : {std::pair{"quality", &TemplateAction::quality},
             {"chase", &TemplateAction::chase}, {"active", &TemplateAction::active},
             {"active_priority", &TemplateAction::active_priority}, {"retreat", &TemplateAction::retreat},
             {"pair_seconds", &TemplateAction::pair_seconds}, {"pair_events", &TemplateAction::pair_events},
             {"quantity", &TemplateAction::quantity}, {"remaining", &TemplateAction::remaining},
             {"residual_distance", &TemplateAction::residual_log_distance}})
        template_rows.add<arrow::DoubleBuilder>(name, [&](auto i) { return templates[i].evidence.action.*field; });
    section(sections, "opening_template_winners", template_rows);
}

#ifdef SSE340_STAGE2C
void encode_stage2c(Sections& sections, const OpeningReplay& replay, const Window& window,
    const OpeningPrestate& prestate, bool detailed, OpeningWorkerSlots* workers) {
    constexpr OpeningPairOptions pair{1.0, 256.0, 1.0, 2.0, 2.0};
    constexpr F40CandidateOptions f40{opening_pair_window_ns, 128, 4.0, 1.0, 16.0, 2.0, 1.0, 0.05};
    constexpr std::array bbo{OpeningBboOptions{pair, 2.0, 1.0, 0.01}, OpeningBboOptions{pair, 2.0, 1.0, 0.01}};
    constexpr Integer graph_budget = 512 * 1024 * 1024;
    const auto stock = prepare_opening_candidate_stock(replay, window, &prestate);
    const auto episodes = opening_f40_episodes(stock, 0.25, 8);
    const auto f40_match = match_f40_opening(stock, episodes, f40, graph_budget, workers, detailed);
    const auto moves = opening_bbo_moves(replay, window, &prestate);

    struct Score { Integer order; const char* factor; double value; bool observed; };
    struct Factor { const char* name; Integer side, orders, observed, denominator; double value, numerator; };
    struct QuoteEdge { std::size_t factor; OpeningBboMatch edge; };
    std::vector<Score> scores;
    std::vector<Factor> factors;
    std::vector<QuoteEdge> retained;
    const auto score_sink = [&](std::span<const char* const> names) -> OpeningOrderScoreSink {
        if (!detailed) return {};
        return [&, names](Integer id, std::size_t factor, double value, bool observed) {
            scores.push_back({id, names[factor], value, observed});
        };
    };
    const auto collect = [&](const auto& names, const auto& result) {
        for (std::size_t factor = 0; factor < names.size(); ++factor)
            for (std::size_t side = 0; side < 2; ++side)
                factors.push_back({names[factor], side == 0 ? 1 : -1, result.orders[side], result.observed[side][factor],
                    result.denominator, result.values[side][factor], result.numerators[side][factor]});
    };
    const auto f40_factors = score_f40_opening(stock, episodes, f40_match, 2.0, opening_pair_window_ns,
        score_sink(opening_f40_ids));
    const auto bbo_matches = opening_bbo_matches(stock, moves, bbo, graph_budget, workers, score_sink(opening_bbo_ids),
        detailed ? OpeningBboEvidenceSink([&](auto factor, const auto& edge) { retained.push_back({factor, edge}); })
            : OpeningBboEvidenceSink{});
    collect(opening_f40_ids, f40_factors.factors);
    collect(opening_bbo_ids, bbo_matches.factors);

    Columns values(factors.size());
    values.add<arrow::StringBuilder>("factor", [&](auto i) { return factors[i].name; });
    values.integer("side", [&](auto i) { return factors[i].side; });
    values.integer("orders", [&](auto i) { return factors[i].orders; });
    values.integer("observed", [&](auto i) { return factors[i].observed; });
    values.integer("denominator", [&](auto i) { return factors[i].denominator; });
    values.add<arrow::DoubleBuilder>("numerator", [&](auto i) { return factors[i].numerator; });
    values.add<arrow::DoubleBuilder>("value", [&](auto i) { return factors[i].value; });
    section(sections, "stage2c_factors", values);
    Columns counts(2);
    counts.integer("side", [&](auto i) { return i == 0 ? 1 : -1; });
    counts.integer("f40_eligible", [&](auto i) { return f40_match.scans[i].eligible; });
    counts.integer("f40_positive", [&](auto i) { return f40_match.scans[i].positive; });
    counts.integer("f40_valid_paths", [&](auto) { return f40_factors.valid_paths; });
    counts.integer("f42_own_retained", [&](auto i) { return bbo_matches.retained_edges[0][i]; });
    counts.integer("f42_opp_retained", [&](auto i) { return bbo_matches.retained_edges[1][i]; });
    section(sections, "stage2c_counts", counts);
    if (!detailed) return;

    Columns per_order(scores.size());
    per_order.integer("order_id", [&](auto i) { return scores[i].order; });
    per_order.add<arrow::StringBuilder>("factor", [&](auto i) { return scores[i].factor; });
    per_order.add<arrow::DoubleBuilder>("value", [&](auto i) { return scores[i].value; });
    per_order.add<arrow::BooleanBuilder>("observed", [&](auto i) { return scores[i].observed; });
    section(sections, "stage2c_order_scores", per_order);

    Columns episodes_ipc(episodes.size());
    episodes_ipc.integer("episode_id", [](auto i) { return i; });
    episodes_ipc.integer("order_id", [&](auto i) { return stock.orders[episodes[i].order_slot].life->order_id; });
    episodes_ipc.integer("side", [&](auto i) { return static_cast<Integer>(stock.orders[episodes[i].order_slot].side); });
    episodes_ipc.integer("price", [&](auto i) { return episodes[i].price; });
    episodes_ipc.integer("end_ts", [&](auto i) { return episodes[i].end_time; });
    episodes_ipc.integer("end_seq", [&](auto i) { return episodes[i].end_sequence; });
    episodes_ipc.add<arrow::DoubleBuilder>("consumed_qty", [&](auto i) { return episodes[i].consumed; });
    section(sections, "opening_f40_episodes", episodes_ipc);
    const auto encode_f40 = [&](std::string_view name, std::span<const F40Match> edges) {
        Columns rows(edges.size());
        rows.integer("episode_id", [&](auto i) { return edges[i].episode; });
        rows.integer("source_order_id", [&](auto i) { return stock.orders[episodes[edges[i].episode].order_slot].life->order_id; });
        rows.integer("episode_end_seq", [&](auto i) { return episodes[edges[i].episode].end_sequence; });
        rows.integer("replacement_order_id", [&](auto i) { return stock.orders[edges[i].replacement].life->order_id; });
        rows.integer("replacement_submit_seq", [&](auto i) { return stock.orders[edges[i].replacement].life->submit_seq; });
        rows.add<arrow::DoubleBuilder>("W", [&](auto i) { return edges[i].weight; });
        section(sections, std::string(name), rows);
    };
    encode_f40("opening_f40_candidates", f40_match.candidates);
    encode_f40("opening_f40_matching", f40_match.selected);

    const auto encode_bbo = [&](std::string_view name, std::span<const QuoteEdge> edges) {
        const auto& edge = [&](auto i) -> const OpeningBboMatch& { return edges[i].edge; };
        const auto& cancel = [&](auto i) -> const OpeningRetreat& { return stock.retreats[edge(i).retreat]; };
        const auto& next = [&](auto i) -> const Lifecycle& { return *stock.orders[edge(i).replacement].life; };
        Columns rows(edges.size());
        rows.add<arrow::StringBuilder>("factor", [&](auto i) { return opening_bbo_ids[edges[i].factor]; });
        rows.integer("side", [&](auto i) { return static_cast<Integer>(stock.orders[edge(i).replacement].side); });
        rows.integer("event_id", [&](auto i) { return edge(i).move; });
        rows.integer("event_ts", [&](auto i) { return moves[edge(i).move].timestamp; });
        rows.integer("event_seq", [&](auto i) { return moves[edge(i).move].sequence; });
        rows.integer("cancel_order_id", [&](auto i) { return stock.orders[cancel(i).owner].life->order_id; });
        rows.integer("replacement_order_id", [&](auto i) { return next(i).order_id; });
        rows.integer("action_ts", [&](auto i) { return std::min(cancel(i).timestamp, next(i).submit_ts); });
        rows.integer("action_seq", [&](auto i) { return std::min(cancel(i).sequence, next(i).submit_seq); });
        rows.integer("replacement_submit_ts", [&](auto i) { return next(i).submit_ts; });
        rows.integer("replacement_submit_seq", [&](auto i) { return next(i).submit_seq; });
        rows.add<arrow::DoubleBuilder>("edge_score", [&](auto i) { return edge(i).score; });
        section(sections, std::string(name), rows);
    };
    encode_bbo("opening_bbo_retained", retained);
    std::vector<QuoteEdge> selected;
    for (std::size_t factor = 0; factor < opening_bbo_ids.size(); ++factor)
        for (const auto& edge : bbo_matches.selected[factor]) selected.push_back({factor, edge});
    encode_bbo("opening_bbo_matching", selected);
}
#endif

bool full_mode(std::string_view mode) {
    return mode == "opening-full" || mode == "opening-full-audit" || mode == "opening-full-audit-parallel";
}

std::string_view depth_base_mode(std::string_view mode) {
    if (mode == "opening-full-public-qv") return "opening-full";
    if (mode == "opening-auxiliary-public-qv") return "opening-auxiliary";
    if (mode == "contract-public-qv") return "contract";
    return mode;
}

Buffer run(Buffer input, std::string_view mode, const char* runtime_path
#ifdef SSE340_STAGE2C
    , const OpeningRuntime* bound_runtime = nullptr, const OpeningScoreResources* bound_resources = nullptr,
    OpeningFactorRow* fast_row = nullptr, const OpeningGraphAdmission* admission = nullptr,
    OpeningMatchingProfile* profile = nullptr
#endif
) {
    if (mode == native_probe_mode || mode == native_probe_fixture_mode)
        return run_native_probes(std::move(input), mode == native_probe_fixture_mode, runtime_path);
    const auto base_mode = depth_base_mode(mode);
    const bool public_qv = base_mode != mode;
    mode = base_mode;
    const bool full = full_mode(mode);
    const bool stage2c_audit = mode == "contract-stage2c-audit" || mode == "contract-stage2c-audit-parallel";
    const bool stage2c = mode == "contract-stage2c" || stage2c_audit;
#ifndef SSE340_STAGE2C
    if (stage2c) throw std::invalid_argument("Stage 2c matching requires the frozen GNU/Linux pair engine");
#endif
    const bool stage2b = mode == "contract-stage2b" || mode == "contract-stage2b-audit" || stage2c;
    const bool stage2a = mode == "contract-stage2a" || mode == "contract-stage2a-audit" || stage2b;
    const bool contract = mode == "contract" || mode == "contract-audit" || stage2a;
    const bool detailed = mode == "contract-audit" || mode == "opening-audit"
        || mode == "contract-stage2a-audit" || mode == "contract-stage2b-audit" || stage2c_audit;
    if (!contract && !full && mode != "opening-auxiliary" && mode != "opening-audit")
        throw std::invalid_argument("unknown sse340 mode");
#ifdef SSE340_CONTRACT_MATH
    if (!contract) throw std::invalid_argument("Windows contract build cannot publish production factors");
#endif
    if (std::fegetround() != FE_TONEAREST) throw std::invalid_argument("rounding mode must be nearest-even");
#ifdef SSE340_STAGE2C
    const auto owned_runtime = full && !bound_runtime
        ? std::optional<OpeningRuntime>(std::in_place, runtime_path) : std::nullopt;
    const auto* runtime = owned_runtime ? &*owned_runtime : bound_runtime;
    const auto runtime_sha = runtime ? std::string(runtime->sha256())
        : contract ? std::string{} : read_frozen_runtime(runtime_path);
#else
    const auto runtime_sha = contract ? std::string{} : read_frozen_runtime(runtime_path);
#endif
    if (contract && runtime_path && *runtime_path) throw std::invalid_argument("contract mode does not accept a runtime");
#ifdef SSE340_STAGE2C
    auto* timings = bound_resources ? bound_resources->timings : nullptr;
    using Clock = std::chrono::steady_clock;
    auto mark = timings ? Clock::now() : Clock::time_point{};
    const auto measure = [&](StreamMetric index) {
        if (!timings) return;
        const auto now = Clock::now();
        (*timings)[index] = std::chrono::duration_cast<std::chrono::nanoseconds>(now - mark).count();
        mark = now;
    };
    const auto page = decode_page(std::move(input), contract, bound_resources ? bound_resources->expected_raw_rows : -1);
    measure(decode_ns);
#else
    const auto page = decode_page(std::move(input), contract);
#endif
    OpeningReplay replay;
    PublicDepthDiagnostics depth_diagnostics;
    if (!page.phase_excluded)
        replay = replay_opening(page.source, page.clock, page.window, page.phase_present, detailed || stage2a || full,
            public_qv ? DepthObservabilityMode::PublicQv : DepthObservabilityMode::Strict,
            public_qv ? &depth_diagnostics : nullptr);
#ifdef SSE340_STAGE2C
    measure(replay_ns);
#endif
    const auto depth = opening_depth(replay.depth, page.window);
    const auto cancel = opening_cancel_phase(replay, page.window);
    const bool excluded = page.phase_excluded || replay.excluded;
    const bool blank_full = full && (excluded || page.source.empty());
    Sections sections;
    auto make_combined = [&](auto append) {
        for (std::size_t side = 0; side < 2; ++side) {
            const bool buy = side == 0;
            const auto names = cancel_phase_columns(buy ? "buy" : "sell");
            for (std::size_t i = 0; i < names.size(); ++i)
                append(side == 0 ? "cancel_buy" : "cancel_sell", names[i],
                    blank_full ? opening_missing : cancel[side].values[i]);
        }
        for (std::size_t i = 0; i < depth_columns.size(); ++i) {
            for (std::size_t side = 0; side < 2; ++side)
                append("depth", std::string(depth_columns[i]) + (side == 0 ? "_buy" : "_sell"),
                    blank_full ? opening_missing : depth.values[side][i]);
        }
    };
#ifdef SSE340_STAGE2C
    measure(auxiliary_ns);
    OpeningScoredStock scored;
    std::optional<OpeningScoreParameters> params;
    if (full) {
        scored.values.fill(opening_missing);
        if (!page.phase_excluded && !replay.excluded && !replay.lifecycle.empty()) {
            params = runtime->resolve(page.code, opening_date(page.window.day));
            OpeningWorkerSlots slots(15);
            OpeningScoreResources local_resources;
            if (mode == "opening-full-audit-parallel") local_resources.idle_slots = &slots;
            const auto& resources = bound_resources ? *bound_resources : local_resources;
            if (fast_row) {
                scored.values = profile
                    ? opening_factor_values(replay, page.window, *params, resources, admission, profile)
                    : opening_factor_values(replay, page.window, *params, resources, admission);
            } else {
                scored = admission ? opening_scored_orders_admitted(replay, page.window, *params, resources, *admission)
                                   : opening_scored_orders(replay, page.window, *params, resources);
            }
        }
        measure(old_score_ns);
        if (fast_row) {
            std::size_t index = 0;
            const auto append = [&](double value) { fast_row->at(index++) = value; };
            for (std::size_t i = 0; i < old_before_auxiliary; ++i) append(scored.values[i]);
            make_combined([&](std::string_view, const std::string&, double value) { append(value); });
            for (auto i = old_before_auxiliary; i < scored.values.size(); ++i) append(scored.values[i]);
            if (index != fast_row->size()) throw std::logic_error("compiled fast factor axis differs");
            return {};
        }
    }
#endif
    Columns combined(1);
#ifdef SSE340_STAGE2C
    const auto append_old = [&](std::size_t first, std::size_t last) {
        for (auto i = first; i < last; ++i) combined.numeric(std::string(opening_old_columns[i]), scored.values[i]);
    };
    if (full) {
        Columns old(1), proxies(1);
        for (std::size_t i = 0; i < opening_old_columns.size(); ++i) {
            const std::string name(opening_old_columns[i]);
            old.numeric(name, scored.values[i]);
            if (i >= 2 * opening_base_ids.size()) proxies.numeric(name, scored.values[i]);
        }
        section(sections, "old", old);
        section(sections, "proxies", proxies);
        append_old(0, old_before_auxiliary);
        const auto& count = scored.matching;
        Columns matching(1);
        const auto counter = [&](std::string name, Integer value) {
            matching.integer(std::move(name), [value](Integer) { return value; });
        };
        counter("retreats", count.retreats);
        counter("pair_winners", count.pair_winners);
        counter("pair_candidates", count.pair_candidates.admitted);
        counter("special_positive_gap_edges", count.pair_candidates.special_positive_gap_edges);
        counter("chain_edges", count.chain_edges);
        counter("chain_components", count.chain_components);
        counter("chain_paths", count.chain_paths);
        counter("f40_episodes", count.f40_episodes);
        counter("f40_eligible", count.f40_eligible);
        counter("f40_positive", count.f40_positive);
        counter("f40_matches", count.f40_matches);
        counter("f40_paths", count.f40_paths);
        counter("f40_max_component_edges", count.f40_max_component_edges);
        counter("bbo_moves", count.bbo_moves);
        counter("bbo_own_edges", count.bbo_edges[0]);
        counter("bbo_opp_edges", count.bbo_edges[1]);
        counter("bbo_own_matches", count.bbo_matches[0]);
        counter("bbo_opp_matches", count.bbo_matches[1]);
        counter("template_assignments", count.template_assignments);
        counter("template_actions", count.template_actions);
        counter("aggressive_orders", count.aggressive_orders);
        counter("aggressive_clusters", count.aggressive_clusters);
        counter("censored_nodes", count.censored_nodes);
        matching.numeric("positive_count_numerator", count.positive_count_numerator);
        matching.numeric("censored_positive_count_numerator", count.censored_positive_count_numerator);
        section(sections, "matching", matching);
        if (params && !scored.orders.empty()) {
            const auto attribution = opening_attribution(scored, opening_date(page.window.day), page.code, *params);
            const auto& tables = attribution.tables;
            Columns summary(tables.size());
            summary.add<arrow::StringBuilder>("kind", [&](auto i) { return tables[i].name; });
            summary.integer("row_count", [&](auto i) { return tables[i].rows->num_rows(); });
            summary.add<arrow::StringBuilder>("logical_fingerprint", [&](auto i) { return tables[i].logical_fingerprint; });
            section(sections, "order_audit_fingerprints", summary);
            Columns receipt(1);
            receipt.string("content_sha256", attribution.content_sha256);
            receipt.string("verification_json", attribution.verification_json);
            section(sections, "order_audit_summary", receipt);
            for (const auto& table : tables) {
                if (table.name != "raw_consensus_orders" && mode == "opening-full") continue;
                const auto ipc = to_ipc(table.rows);
                if (table.name == "raw_consensus_orders") sections.emplace_back("order_maxima", ipc);
                if (mode != "opening-full") sections.emplace_back(std::string(table.name), ipc);
            }
        }
        measure(audit_ns);
    }
#endif
    Columns buy_bank(1), sell_bank(1), depth_bank(1);
    make_combined([&](std::string_view source, const std::string& name, double value) {
        (source == "cancel_buy" ? buy_bank : source == "cancel_sell" ? sell_bank : depth_bank).numeric(name, value);
        combined.numeric(name, value);
    });
    section(sections, "cancel_buy", buy_bank);
    section(sections, "cancel_sell", sell_bank);
    section(sections, "depth", depth_bank);
#ifdef SSE340_STAGE2C
    if (full) append_old(old_before_auxiliary, opening_old_columns.size());
#endif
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
    audit.string("status", excluded ? "excluded" : page.source.empty() ? "no_evidence" : "ok");
    audit.integer("day_ns", [&](Integer) { return page.window.day; });
    audit.integer("channel_no", [&](Integer) { return page.channel; });
    audit.integer("source_rows", [&](Integer) { return page.source.size(); });
    audit.integer("cutoff_proof_order", [&](Integer) { return replay.cutoff_proof_order; });
    audit.integer("depth_orders", [&](Integer) { return depth.orders; });
    audit.integer("depth_population_observable", [&](Integer) { return depth.population_observable; });
    if (public_qv) {
        audit.string("depth_mode", "public_qv");
        audit.integer("pure_t_exhausted_orders", [&](Integer) { return depth_diagnostics.pure_t_exhausted_orders; });
        audit.numeric("pure_t_exhausted_rate", depth_diagnostics.pure_t_exhausted_rate());
    }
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
    const auto prestate = stage2b ? prepare_opening_prestate(replay, page.window) : nullptr;
    if (stage2a) encode_stage2a(sections, replay, page.window, detailed, prestate);
    if (stage2b) encode_stage2b(sections, replay, page.window, detailed, *prestate);
#ifdef SSE340_STAGE2C
    if (stage2c) {
        OpeningWorkerSlots slots(15);
        encode_stage2c(sections, replay, page.window, *prestate, detailed,
            mode == "contract-stage2c-audit-parallel" ? &slots : nullptr);
    }
#endif
    auto packet = pack_sections(sections);
#ifdef SSE340_STAGE2C
    measure(encode_ns);
#endif
    return packet;
}

}  // namespace

#ifdef SSE340_STAGE2C
static OpeningFactorRow factor_row(std::shared_ptr<arrow::Buffer> input, const OpeningRuntime& runtime,
    const OpeningScoreResources& resources, const OpeningGraphAdmission* admission, OpeningMatchingProfile* profile = nullptr) {
    if (!input || input->size() <= 0 || input->size() > max_envelope_bytes)
        throw std::invalid_argument("invalid page input or byte limit");
    OpeningFactorRow result;
    (void)run(std::move(input), "opening-full", nullptr, &runtime, &resources, &result, admission, profile);
    return result;
}

OpeningFactorRow sse340::opening_factor_row(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources) {
    return factor_row(std::move(input), runtime, resources, nullptr);
}

OpeningFactorRow sse340::opening_factor_row_admitted(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources, const OpeningGraphAdmission& admission) {
    return factor_row(std::move(input), runtime, resources, &admission);
}

OpeningFactorRow sse340::opening_factor_row_admitted(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources, const OpeningGraphAdmission& admission,
    OpeningMatchingProfile& profile) {
    return factor_row(std::move(input), runtime, resources, &admission, &profile);
}

std::shared_ptr<arrow::Buffer> sse340::opening_full_page(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources, bool detailed, StreamTimings* timings) {
    if (!input || input->size() <= 0 || input->size() > max_envelope_bytes)
        throw std::invalid_argument("invalid page input or byte limit");
    auto request = resources;
    request.timings = timings;
    return run(std::move(input), detailed ? "opening-full-audit" : "opening-full", nullptr, &runtime, &request);
}

std::shared_ptr<arrow::Buffer> sse340::opening_authorized_page(const void* input, std::int64_t size,
    const char* mode, const char* runtime, std::string_view expected_sha256) {
    const auto base_mode = depth_base_mode(mode);
    if (expected_sha256.empty() || (!full_mode(base_mode) && base_mode != "opening-auxiliary"
        && base_mode != "opening-audit"))
        throw std::invalid_argument("invalid authorization for calibrated SSE runtime");
    const OpeningRuntime checked_runtime(runtime, expected_sha256);
    return run(arrow::Buffer::Wrap(static_cast<const char*>(input), size), mode, nullptr, &checked_runtime);
}
#endif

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
