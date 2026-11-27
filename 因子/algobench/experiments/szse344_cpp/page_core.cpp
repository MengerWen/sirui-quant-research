#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/io/stdio.h>
#include <arrow/ipc/api.h>

#include "page_core.hpp"
#include "opening_replay.hpp"
#include "opening_depth.hpp"
#include "opening_f40.hpp"
#include "opening_cancel_lifecycle.hpp"
#ifdef SZSE344_NATIVE_RULE_PROBES
#include "native_rule_probes.hpp"
#endif
#ifdef SZSE344_OPENING_PHASE
#include "opening_cancel_phase.hpp"
#include "opening_window_states.hpp"
#endif
#ifdef SZSE344_OPENING_CANDIDATES
#include "opening_aggressive.hpp"
#include "opening_candidates.hpp"
#include "opening_chains.hpp"
#include "opening_impacts.hpp"
#include "opening_response_templates.hpp"
#include "score_probe.hpp"
#endif
#ifdef SZSE344_F40_MATCHING
#include "opening_attribution.hpp"
#include "opening_f40_matching.hpp"
#include "opening_scored_orders.hpp"
#endif

#include <algorithm>
#include <array>
#include <bit>
#include <cfenv>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <syncstream>
#include <tuple>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace {
using szse344::Event;
using szse344::Kind;

class PageStageTrace {
public:
    PageStageTrace(std::string_view code, bool trace)
        : code_(code), trace_(trace), previous_(trace ? Clock::now() : Clock::time_point{}) {}

    void mark(const char* stage) {
        if (!trace_) return;
        const auto now = Clock::now();
        const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(now - previous_).count();
        std::osyncstream(std::clog) << "SZSE344_PAGE_COST " << code_ << ' ' << stage << ' ' << elapsed << std::endl;
        previous_ = now;
    }

private:
    using Clock = std::chrono::steady_clock;
    std::string_view code_;
    bool trace_;
    Clock::time_point previous_;
};

constexpr std::int64_t max_input_bytes = 256 * 1024 * 1024;
constexpr std::int64_t max_rows = 3000000;
constexpr std::int64_t ns_per_day = 86400LL * 1000000000;
constexpr std::int64_t max_envelope_bytes = max_input_bytes + 64;
thread_local std::array<char, 512> page_error{};

template <class T>
T checked(arrow::Result<T> value) {
    if (!value.ok()) throw std::runtime_error(value.status().ToString());
    return std::move(value).ValueUnsafe();
}

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

void read(arrow::io::InputStream& source, void* buffer, std::int64_t size) {
    if (checked(source.Read(size, buffer)) != size) throw std::runtime_error("truncated raw page stream");
}

std::shared_ptr<arrow::Schema> raw_schema(Kind kind, bool compact) {
    using arrow::field;
    std::vector<std::shared_ptr<arrow::Field>> fields{
        field("seq", arrow::int64()), field("channel_no", arrow::int32()),
    };
    if (!compact) fields.push_back(field("code", arrow::utf8()));
    fields.push_back(field("qty", arrow::int64()));
    if (kind != Kind::cancel) fields.push_back(field("price", arrow::float64()));
    fields.push_back(field("data_time", arrow::timestamp(arrow::TimeUnit::NANO)));
    if (!compact || kind == Kind::order) fields.push_back(field("side", arrow::utf8()));
    if (kind == Kind::trade) {
        fields.push_back(field("bid_id", arrow::int64()));
        fields.push_back(field("ask_id", arrow::int64()));
    } else {
        fields.push_back(field("order_id", arrow::int64()));
    }
    if (kind == Kind::order) fields.push_back(field("ord_type", arrow::utf8()));
    return arrow::schema(std::move(fields));
}

template <class Array>
const Array& column(const arrow::RecordBatch& batch, std::string_view name) {
    return static_cast<const Array&>(*batch.GetColumnByName(std::string(name)));
}

template <class Array>
auto identity(const Array& data, std::int64_t i) {
    if (data.IsNull(i)) throw std::runtime_error("unexpected null in event identity or numeric input");
    return data.Value(i);
}

std::optional<std::string_view> label(const arrow::StringArray& data, std::int64_t i) {
    if (data.IsNull(i)) return std::nullopt;
    return data.GetView(i);
}

std::int64_t price_ticks(double price) {
    const auto ticks = std::nearbyint(price * 10000.0);
    constexpr auto bound = 0x1p63;
    if (!std::isfinite(ticks) || ticks >= bound || ticks < -bound) {
        throw std::runtime_error("source price cannot be normalized as int64 ticks");
    }
    return static_cast<std::int64_t>(ticks);
}

void append_events(const arrow::RecordBatch& batch, Kind kind, std::string_view stock,
                   std::int64_t day, std::vector<Event>& events, bool compact) {
    const auto* codes = compact ? nullptr : &column<arrow::StringArray>(batch, "code");
    const auto& sequences = column<arrow::Int64Array>(batch, "seq");
    const auto& channels = column<arrow::Int32Array>(batch, "channel_no");
    const auto& timestamps = column<arrow::TimestampArray>(batch, "data_time");
    const auto& quantities = column<arrow::Int64Array>(batch, "qty");
    const auto* sides = kind == Kind::order ? &column<arrow::StringArray>(batch, "side") : nullptr;
    const auto* prices = kind == Kind::cancel ? nullptr : &column<arrow::DoubleArray>(batch, "price");
    const auto* ids = kind == Kind::trade ? nullptr : &column<arrow::Int64Array>(batch, "order_id");
    const auto* bids = kind == Kind::trade ? &column<arrow::Int64Array>(batch, "bid_id") : nullptr;
    const auto* asks = kind == Kind::trade ? &column<arrow::Int64Array>(batch, "ask_id") : nullptr;
    const auto* types = kind == Kind::order ? &column<arrow::StringArray>(batch, "ord_type") : nullptr;
    const auto blank = std::optional<std::string_view>("");
    for (std::int64_t i = 0; i < batch.num_rows(); ++i) {
        const auto ts = identity(timestamps, i);
        if ((codes && label(*codes, i) != stock) || ts < day || ts >= day + ns_per_day) {
            throw std::runtime_error("event lies outside the requested stock-day");
        }
        events.push_back(Event{kind, identity(sequences, i), identity(channels, i), ts,
            identity(quantities, i), prices ? price_ticks(identity(*prices, i)) : 0,
            ids ? identity(*ids, i) : 0, bids ? identity(*bids, i) : 0, asks ? identity(*asks, i) : 0,
            sides ? label(*sides, i) : blank,
            types ? label(*types, i) : blank});
    }
}

std::shared_ptr<arrow::RecordBatch> encode(std::string_view stock, const std::vector<Event>& events) {
    using arrow::field;
    auto types = arrow::timestamp(arrow::TimeUnit::NANO);
    auto schema = arrow::schema({field("evtype", arrow::utf8()), field("seq", arrow::int64()),
        field("channel_no", arrow::int64()), field("code", arrow::utf8()), field("ts", types),
        field("qty", arrow::int64()), field("price_i", arrow::int64()), field("side", arrow::utf8()),
        field("order_id", arrow::int64()), field("ord_type", arrow::utf8()),
        field("bid_id", arrow::int64()), field("ask_id", arrow::int64())});
    arrow::StringBuilder kind, code, side, order_type;
    arrow::Int64Builder sequence, channel, quantity, price, id, bid, ask;
    arrow::TimestampBuilder timestamp(types, arrow::default_memory_pool());
    constexpr std::array<std::string_view, 3> names{"order", "trade", "cancel"};
    for (const auto& event : events) {
        checked(kind.Append(names[static_cast<std::size_t>(event.kind)]));
        checked(sequence.Append(event.sequence));
        checked(channel.Append(event.channel));
        checked(code.Append(stock));
        checked(timestamp.Append(event.timestamp));
        checked(quantity.Append(event.quantity));
        checked(price.Append(event.price));
        checked(event.side ? side.Append(*event.side) : side.AppendNull());
        checked(id.Append(event.id));
        checked(event.order_type ? order_type.Append(*event.order_type) : order_type.AppendNull());
        checked(bid.Append(event.bid));
        checked(ask.Append(event.ask));
    }
    return arrow::RecordBatch::Make(schema, static_cast<std::int64_t>(events.size()),
        {checked(kind.Finish()), checked(sequence.Finish()), checked(channel.Finish()),
         checked(code.Finish()), checked(timestamp.Finish()), checked(quantity.Finish()),
         checked(price.Finish()), checked(side.Finish()), checked(id.Finish()),
         checked(order_type.Finish()), checked(bid.Finish()), checked(ask.Finish())});
}

class IntegerBatch {
public:
    explicit IntegerBatch(std::initializer_list<const char*> names) : columns_(names.size()) {
        for (auto name : names) fields_.push_back(arrow::field(name, arrow::int64()));
    }

    void append(std::initializer_list<std::optional<std::int64_t>> values) {
        if (values.size() != columns_.size()) throw std::logic_error("replay batch column count differs");
        auto column = columns_.begin();
        for (const auto value : values) {
            checked(value ? column->Append(*value) : column->AppendNull());
            ++column;
        }
        ++rows_;
    }

    std::shared_ptr<arrow::RecordBatch> finish() {
        std::vector<std::shared_ptr<arrow::Array>> arrays;
        for (auto& column : columns_) arrays.push_back(checked(column.Finish()));
        return arrow::RecordBatch::Make(arrow::schema(std::move(fields_)), rows_, std::move(arrays));
    }

private:
    std::int64_t rows_ = 0;
    std::vector<std::shared_ptr<arrow::Field>> fields_;
    std::vector<arrow::Int64Builder> columns_;
};

std::shared_ptr<arrow::RecordBatch> encode_opening_plan(const std::vector<Event>& events,
                                                      const szse344::ReplayPlan& plan) {
    IntegerBatch batch{"order_id", "initial_quantity", "initial_levels", "initial_messages",
        "initial_end_seq", "initial_end_time_ns", "initial_block_contiguous", "automatic", "uncertain",
        "terminal_incomplete", "resting_price_tick", "published_remainder", "removed_cancel_seq",
        "terminal_price_proof", "channel_witness_seq", "market_price"};
    arrow::StringBuilder classification;
    for (const auto& order : plan.orders) {
        const auto& submit = events[order.event];
        const auto& endpoint = events[order.initial_end];
        const bool price_proof = order.terminal_proof == szse344::TerminalProof::opposite_empty
            || order.terminal_proof == szse344::TerminalProof::opposite_outside_limit;
        batch.append({submit.id, order.initial_quantity, order.initial_levels, order.initial_messages,
            endpoint.sequence, endpoint.timestamp, order.contiguous, order.automatic, order.uncertain,
            order.terminal, order.visible_price, order.published_remainder, order.removed_cancel_sequence,
            price_proof ? static_cast<std::int64_t>(order.terminal_proof) : 0, order.witness_sequence,
            order.type == szse344::OrderType::market ? order.market_price : 0});
        checked(classification.Append(szse344::visibility_name(order.visibility)));
    }
    auto result = batch.finish();
    return checked(result->AddColumn(result->num_columns(), arrow::field("label", arrow::utf8()),
        checked(classification.Finish())));
}

struct DepthSummary {
    std::int64_t best = -1, best_quantity = 0, second = -1, top_quantity = 0, count = 0;
};

template <class Levels>
DepthSummary summarize_depth(const Levels& levels) {
    DepthSummary result;
    for (const auto& [price, quantity] : levels) {
        if (result.count == 0) {
            result.best = price;
            result.best_quantity = quantity;
        } else if (result.count == 1) {
            result.second = price;
        }
        result.top_quantity += quantity;
        if (++result.count == 5) break;
    }
    return result;
}

std::shared_ptr<arrow::RecordBatch> encode_opening_book(const std::vector<Event>& events,
                                                      const szse344::ReplayPlan& plan, std::int64_t day) {
    IntegerBatch batch{"ts_ns", "seq", "best_bid", "best_bid_qty", "second_bid", "best_ask",
        "best_ask_qty", "second_ask", "bid_top5_qty", "ask_top5_qty", "bid_top5_count", "ask_top5_count"};
    szse344::OpeningReplay replay(events, plan, day);
    for (const auto& event : events) {
        replay.apply_next();
        const auto bid = summarize_depth(replay.depth().bids);
        const auto ask = summarize_depth(replay.depth().asks);
        batch.append({event.timestamp, event.sequence, bid.best, bid.best_quantity, bid.second,
            ask.best, ask.best_quantity, ask.second, bid.top_quantity, ask.top_quantity, bid.count, ask.count});
    }
    return batch.finish();
}

std::shared_ptr<arrow::RecordBatch> encode_opening_fifo(const std::vector<Event>& events,
                                                      const szse344::ReplayPlan& plan, std::int64_t day) {
    IntegerBatch batch{"seq", "action_order_id", "event_leg", "qty_ahead_pre"};
    szse344::OpeningReplay replay(events, plan, day, true);
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.timestamp >= start) {
            if (event.kind == Kind::trade) {
                batch.append({event.sequence, event.bid, 1, replay.quantity_ahead_of_next()});
                batch.append({event.sequence, event.ask, 2, replay.quantity_ahead_of_next(1)});
            } else {
                const auto& order = plan.orders[plan.slots[i].first];
                const bool projected = order.terminal || order.visibility == szse344::Visibility::immediate_no_residual;
                if (event.kind == Kind::order && (!projected || order.initial_quantity > 0)) {
                    batch.append({event.sequence, event.id, 0, replay.quantity_ahead_of_next()});
                }
                if (event.kind == Kind::cancel && !(projected && order.removed_cancel_sequence == event.sequence)) {
                    batch.append({event.sequence, event.id, 3, replay.quantity_ahead_of_next()});
                }
            }
        }
        replay.apply_next();
    }
    return batch.finish();
}

std::shared_ptr<arrow::RecordBatch> encode_opening_depth(const std::vector<Event>& events,
    const szse344::ReplayPlan& plan, std::int64_t day, const szse344::OpeningPrestate* tape = nullptr) {
    IntegerBatch audit{"factor_index", "orders", "side_orders", "observable", "dependency_unknown",
        "book_unknown", "lag_state_unknown", "adjacent_order_unknown", "initial_execution_unknown",
        "remainder_cancel_unknown"};
    std::array<arrow::DoubleBuilder, 3> numeric;
    const auto result = szse344::opening_depth_factors(events, plan, day, tape);
    for (std::size_t factor = 0; factor < result.sides[0].size(); ++factor) {
        for (std::size_t side = 0; side < result.sides.size(); ++side) {
            const auto& item = result.sides[side][factor];
            audit.append({static_cast<std::int64_t>(factor * 2 + side), result.orders,
                result.side_orders[side], item.observable, item.unknown[0], item.unknown[1],
                item.unknown[2], item.unknown[3], item.unknown[4], item.unknown[5]});
            const std::array values{item.value, item.numerator, item.entropy};
            for (std::size_t i = 0; i < numeric.size(); ++i) checked(numeric[i].Append(values[i]));
        }
    }
    auto batch = audit.finish();
    constexpr std::array names{"value", "numerator", "entropy"};
    for (std::size_t i = 0; i < numeric.size(); ++i) {
        batch = checked(batch->AddColumn(batch->num_columns(), arrow::field(names[i], arrow::float64()),
            checked(numeric[i].Finish())));
    }
    return batch;
}

#if defined(SZSE344_OPENING_PHASE) || defined(SZSE344_OPENING_CANDIDATES)
std::shared_ptr<arrow::Array> source_rows(const arrow::RecordBatch& batch) {
    arrow::Int32Builder offsets;
    checked(offsets.Append(0));
    checked(offsets.Append(static_cast<std::int32_t>(batch.num_rows())));
    const auto values = checked(arrow::StructArray::Make(batch.columns(), batch.schema()->fields()));
    return checked(arrow::ListArray::FromArrays(*checked(offsets.Finish()), *values));
}
#endif

#ifdef SZSE344_OPENING_PHASE
template<class T>
T parse_number(std::string_view value);

std::shared_ptr<arrow::RecordBatch> encode_opening_window_states(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const auto result = szse344::opening_window_states(events, plan, day,
        parse_number<double>(config[0]), parse_number<double>(config[1]));
    arrow::DoubleBuilder values;
    arrow::BooleanBuilder observed;
    for (std::size_t i = 0; i < result.values.size(); ++i) {
        checked(values.Append(result.values[i]));
        checked(observed.Append(result.observed[i]));
    }
    const auto metadata = arrow::key_value_metadata({"valid_changes", "trade_count", "valid_trade_pairs", "observable_impact_trades"},
        {std::to_string(result.changes), std::to_string(result.trades), std::to_string(result.trade_pairs),
         std::to_string(result.impact_trades)});
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("value", arrow::float64()),
        arrow::field("observed", arrow::boolean())}, metadata), result.values.size(),
        {checked(values.Finish()), checked(observed.Finish())});
}

std::shared_ptr<arrow::RecordBatch> encode_opening_phase(const std::vector<Event>& events,
                                                       const szse344::ReplayPlan& plan, std::int64_t day) {
    IntegerBatch audit{"factor_index", "direction", "eligible_orders", "cancel_orders", "cancel_events",
        "event_pair_weight", "cross_order_pair_weight", "nonempty_phase_bins_500ms", "nonempty_cycles_500ms",
        "cross_cycle_pair_weight_500ms", "nonempty_phase_bins_1000ms", "nonempty_cycles_1000ms",
        "cross_cycle_pair_weight_1000ms"};
    arrow::DoubleBuilder values, effective;
    const auto result = szse344::opening_cancel_phase(events, plan, day);
    for (std::size_t side = 0; side < result.size(); ++side) {
        const auto& data = result[side];
        const auto short_period = data.periods[0], long_period = data.periods[1];
        for (std::size_t i = 0; i < data.values.size(); ++i) {
            audit.append({static_cast<std::int64_t>(i), static_cast<std::int64_t>(side),
                data.eligible_orders, data.cancel_orders, data.cancel_events, data.event_pairs,
                data.cross_order_pairs, short_period.nonempty_phases, short_period.nonempty_cycles,
                short_period.cross_cycle_pairs, long_period.nonempty_phases, long_period.nonempty_cycles,
                long_period.cross_cycle_pairs});
            checked(values.Append(data.values[i]));
            checked(effective.Append(data.effective_orders));
        }
    }
    auto batch = audit.finish();
    batch = checked(batch->AddColumn(batch->num_columns(), arrow::field("value", arrow::float64()),
        checked(values.Finish())));
    return checked(batch->AddColumn(batch->num_columns(), arrow::field("n_eff", arrow::float64()),
        checked(effective.Finish())));
}

std::shared_ptr<arrow::RecordBatch> encode_opening_auxiliary(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, PageStageTrace* trace = nullptr,
        const szse344::OpeningPrestate* tape = nullptr) {
    const auto cancel = source_rows(*encode_opening_phase(events, plan, day));
    if (trace) trace->mark("cancel_phase");
    const auto depth = source_rows(*encode_opening_depth(events, plan, day, tape));
    if (trace) trace->mark("depth");
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("cancel", cancel->type(), false),
        arrow::field("depth", depth->type(), false)}), 1, {cancel, depth});
}
#endif

template <class T>
T parse_number(std::string_view value) {
    T result;
    const auto* end = value.data() + value.size();
    const auto parsed = std::from_chars(value.data(), end, result);
    if (parsed.ec != std::errc{} || parsed.ptr != end) {
        throw std::invalid_argument("invalid candidate option");
    }
    return result;
}

std::shared_ptr<arrow::RecordBatch> encode_f40_episodes(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const auto episodes = szse344::opening_f40_episodes(events, plan, day,
        parse_number<double>(config[0]), parse_number<std::int64_t>(config[1]));
    IntegerBatch keys{"episode_id", "order_id", "side", "price_tick", "end_ts", "end_seq"};
    arrow::DoubleBuilder consumed;
    std::int64_t number = 0;
    for (const auto& row : episodes) {
        keys.append({number++, row.order_id, static_cast<std::int64_t>(row.side),
            row.price, row.end_time, row.end_sequence});
        checked(consumed.Append(row.consumed));
    }
    const auto batch = keys.finish();
    return checked(batch->AddColumn(batch->num_columns(), arrow::field("consumed_qty", arrow::float64()),
        checked(consumed.Finish())));
}

std::shared_ptr<arrow::RecordBatch> encode_cancel_lifecycle(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const szse344::CancelLifecycleOptions options{parse_number<double>(config[0]),
        parse_number<double>(config[1]), parse_number<double>(config[2]), parse_number<double>(config[3]),
        parse_number<std::int64_t>(config[4])};
    const auto factors = szse344::opening_cancel_lifecycle_factors(events, plan, day, options);
    IntegerBatch audit{"factor_index", "direction", "denominator", "side_orders", "observable"};
    arrow::DoubleBuilder values, numerator;
    for (std::size_t direction = 0; direction < factors.directions.size(); ++direction) {
        const auto& side = factors.directions[direction];
        for (std::size_t i = 0; i < side.value.size(); ++i) {
            audit.append({static_cast<std::int64_t>(i), static_cast<std::int64_t>(direction),
                factors.denominator, side.order_count, side.observable[i]});
            checked(values.Append(side.value[i]));
            checked(numerator.Append(side.numerator[i]));
        }
    }
    auto batch = audit.finish();
    batch = checked(batch->AddColumn(batch->num_columns(), arrow::field("value", arrow::float64()),
        checked(values.Finish())));
    return checked(batch->AddColumn(batch->num_columns(), arrow::field("numerator", arrow::float64()),
        checked(numerator.Finish())));
}

#ifdef SZSE344_OPENING_CANDIDATES
std::shared_ptr<arrow::RecordBatch> encode_opening_contexts(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const szse344::OpeningContextOptions options{
        parse_number<double>(config[0]), parse_number<double>(config[1]), parse_number<double>(config[2]),
        parse_number<double>(config[3]), parse_number<double>(config[4]), parse_number<double>(config[5]),
        parse_number<double>(config[6]), parse_number<double>(config[7]), parse_number<double>(config[8])};
    const auto result = szse344::build_opening_order_contexts(events, plan, day, options);
    constexpr auto contexts = std::tuple_size_v<decltype(szse344::OpeningOrderContext::values)>;
    arrow::FieldVector fields{arrow::field("order_id", arrow::int64())};
    arrow::ArrayVector arrays;
    arrow::Int64Builder order;
    checked(order.Reserve(result.size()));
    for (const auto& row : result) order.UnsafeAppend(row.order_id);
    arrays.push_back(checked(order.Finish()));
    for (std::size_t i = 0; i < contexts; ++i) {
        arrow::DoubleBuilder values;
        arrow::BooleanBuilder observed;
        checked(values.Reserve(result.size()));
        checked(observed.Reserve(result.size()));
        for (const auto& row : result) {
            values.UnsafeAppend(row.values[i]);
            observed.UnsafeAppend(row.observed[i]);
        }
        fields.push_back(arrow::field("value_" + std::to_string(i), arrow::float64()));
        fields.push_back(arrow::field("observed_" + std::to_string(i), arrow::boolean()));
        arrays.push_back(checked(values.Finish()));
        arrays.push_back(checked(observed.Finish()));
    }
    return arrow::RecordBatch::Make(arrow::schema(fields), result.size(), arrays);
}

std::shared_ptr<arrow::RecordBatch> encode_opening_impacts(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day) {
    IntegerBatch keys{"shock_seq", "shock_ts", "shock_event_pos", "shock_etype", "response_side",
                       "trigger_first", "trigger_second"};
    std::array<arrow::DoubleBuilder, 16> values;
    szse344::visit_opening_impacts(events, plan, day, [&](const auto& row) {
        keys.append({row.sequence, row.timestamp, row.event_position, static_cast<std::int64_t>(row.kind),
            static_cast<std::int64_t>(row.response_side), row.trigger_first, row.trigger_second});
        for (std::size_t i = 0; i < values.size(); ++i) checked(values[i].Append(row.values[i]));
    });
    auto result = keys.finish();
    constexpr std::array names{"own_bbo_aggressive_strength", "own_bbo_retreat_strength",
        "opponent_bbo_toward_strength", "opponent_bbo_away_strength", "queue_dilution_strength",
        "aggressive_trade_pressure_strength", "retreat_trade_pressure_strength", "spread_narrowing_strength",
        "spread_widening_strength", "aggressive_imbalance_flip_strength", "retreat_imbalance_flip_strength",
        "volatility_jump_strength", "normal_trade_qty", "visible_trade_depth", "short_volatility", "normal_volatility"};
    for (std::size_t i = 0; i < values.size(); ++i) {
        result = checked(result->AddColumn(result->num_columns(), arrow::field(names[i], arrow::float64()),
            checked(values[i].Finish())));
    }
    return result;
}

szse344::F40CandidateOptions f40_candidate_options(const char* const* config) {
    return {parse_number<std::int64_t>(config[2]), parse_number<std::int64_t>(config[3]),
        parse_number<std::int64_t>(config[4]), parse_number<double>(config[5]), parse_number<double>(config[6]),
        parse_number<double>(config[7]), parse_number<double>(config[8]), parse_number<double>(config[9]),
        parse_number<double>(config[10])};
}

std::shared_ptr<arrow::RecordBatch> encode_f40_candidates(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const auto episodes = szse344::opening_f40_episodes(events, plan, day,
        parse_number<double>(config[0]), parse_number<std::int64_t>(config[1]));
    const auto options = f40_candidate_options(config);
    const auto limit = parse_number<std::int64_t>(config[11]);
    if (limit < 0 || limit > 65536) throw std::invalid_argument("invalid F40 diagnostic sample size");
    IntegerBatch keys{"side", "episode_id", "episode_end_seq", "replacement_order_id", "replacement_submit_seq"};
    arrow::DoubleBuilder weights;
    std::array<std::int64_t, 2> emitted{};
    const auto result = szse344::visit_f40_candidates(events, plan, day, episodes, options,
        [&](szse344::Side side, const szse344::F40Candidate& row) {
            auto& count = emitted[side == szse344::Side::buy ? 0 : 1];
            if (count >= limit) return;
            ++count;
            keys.append({static_cast<std::int64_t>(side), row.episode_id, row.episode_end_seq,
                row.replacement_order_id, row.replacement_submit_seq});
            checked(weights.Append(row.weight));
        });
    const auto batch = keys.finish();
    const auto values = checked(batch->AddColumn(batch->num_columns(), arrow::field("W", arrow::float64()),
        checked(weights.Finish())));
    return values->ReplaceSchemaMetadata(arrow::key_value_metadata(
        {"buy_eligible", "buy_positive", "sell_eligible", "sell_positive"},
        {std::to_string(result[0].eligible), std::to_string(result[0].positive),
         std::to_string(result[1].eligible), std::to_string(result[1].positive)}));
}

#ifdef SZSE344_F40_MATCHING
std::shared_ptr<arrow::RecordBatch> encode_f40_matching(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const auto episodes = szse344::opening_f40_episodes(events, plan, day,
        parse_number<double>(config[0]), parse_number<std::int64_t>(config[1]));
    const auto result = szse344::match_f40_opening(events, plan, day, episodes, f40_candidate_options(config),
        parse_number<std::int64_t>(config[11]));
    const auto factors = szse344::score_f40_opening(events, plan, day, episodes, result,
        parse_number<double>(config[12]), parse_number<std::int64_t>(config[13]));
    IntegerBatch keys{"episode_id", "episode_end_seq", "replacement_order_id", "replacement_submit_seq"};
    arrow::DoubleBuilder weights;
    for (const auto& row : result.selected) {
        keys.append({row.episode_id, row.episode_end_seq, row.replacement_order_id, row.replacement_submit_seq});
        checked(weights.Append(row.weight));
    }
    const auto batch = keys.finish();
    const auto edges = source_rows(*checked(batch->AddColumn(batch->num_columns(), arrow::field("W", arrow::float64()),
        checked(weights.Finish()))));
    IntegerBatch audit{"direction", "denominator", "side_orders", "observable"};
    arrow::DoubleBuilder column, numerator;
    for (std::int64_t side = 0; side < 2; ++side) {
        const auto& factor = factors.sides[side];
        audit.append({side, factors.denominator, factor.orders, factor.observable});
        checked(column.Append(factor.value));
        checked(numerator.Append(factor.numerator));
    }
    auto rows = audit.finish();
    rows = checked(rows->AddColumn(rows->num_columns(), arrow::field("value", arrow::float64()), checked(column.Finish())));
    rows = checked(rows->AddColumn(rows->num_columns(), arrow::field("numerator", arrow::float64()), checked(numerator.Finish())));
    const auto directions = source_rows(*rows);
    const auto metadata = arrow::key_value_metadata(
        {"eligible", "positive", "components", "maximum_component_edges", "valid_paths"},
        {std::to_string(result.scans[0].eligible + result.scans[1].eligible),
         std::to_string(result.scans[0].positive + result.scans[1].positive),
         std::to_string(result.components), std::to_string(result.maximum_component_edges),
         std::to_string(factors.valid_paths)});
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("matched", edges->type(), false),
        arrow::field("f40", directions->type(), false)}, metadata), 1, {edges, directions});
}
#endif

std::array<std::byte, szse344::signature_bytes> opening_signature(std::string_view encoded) {
    std::array<std::byte, szse344::signature_bytes> signature{};
    if (encoded.size() != signature.size() * 2) throw std::invalid_argument("invalid opening signature size");
    for (std::size_t i = 0; i < signature.size(); ++i) {
        unsigned number;
        const auto* first = encoded.data() + i * 2;
        const auto parsed = std::from_chars(first, first + 2, number, 16);
        if (parsed.ec != std::errc{} || parsed.ptr != first + 2) {
            throw std::invalid_argument("opening signature is not hexadecimal");
        }
        signature[i] = static_cast<std::byte>(number);
    }
    return signature;
}

std::shared_ptr<arrow::RecordBatch> encode_response_templates(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const szse344::CandidateOptions candidates{parse_number<std::int64_t>(config[0]),
        parse_number<std::int64_t>(config[1]), parse_number<std::int64_t>(config[2]), 64 * 1024 * 1024,
        parse_number<double>(config[3]), parse_number<double>(config[4]), false, true};
    const auto signature = opening_signature(config[5]);
    const szse344::TemplateOptions scales{parse_number<double>(config[6]), parse_number<double>(config[7]),
        parse_number<double>(config[8]), parse_number<double>(config[9]),
        parse_number<std::int64_t>(config[10]), parse_number<std::int64_t>(config[11])};
    IntegerBatch keys{"order_id", "factor_index"};
    arrow::DoubleBuilder value;
    arrow::BooleanBuilder observed;
    IntegerBatch trace{"order_id", "factor_index", "event_sequence", "action_sequence", "old_id", "profile"};
    arrow::DoubleBuilder strength, raw_score;
    const auto result = szse344::opening_response_templates(events, plan, day, candidates, signature, scales,
        [&](auto order, auto factor, auto score, auto visible) {
            keys.append({order, static_cast<std::int64_t>(factor)});
            checked(value.Append(score));
            checked(observed.Append(visible));
        },
        [&](auto order, auto factor, const auto& winner) {
            trace.append({order, static_cast<std::int64_t>(factor), winner.event_sequence, winner.action_sequence,
                winner.old_id, static_cast<std::int64_t>(winner.profile)});
            checked(strength.Append(winner.strength));
            checked(raw_score.Append(winner.score));
        });
    auto scores = keys.finish();
    scores = checked(scores->AddColumn(scores->num_columns(), arrow::field("value", arrow::float64()), checked(value.Finish())));
    scores = checked(scores->AddColumn(scores->num_columns(), arrow::field("observed", arrow::boolean()), checked(observed.Finish())));
    auto winners = trace.finish();
    winners = checked(winners->AddColumn(winners->num_columns(), arrow::field("strength", arrow::float64()), checked(strength.Finish())));
    winners = checked(winners->AddColumn(winners->num_columns(), arrow::field("raw_score", arrow::float64()), checked(raw_score.Finish())));
    const auto rows = source_rows(*scores), audit = source_rows(*winners);
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("scores", rows->type(), false),
        arrow::field("winners", audit->type(), false)}, arrow::key_value_metadata(
            {"event_assignments", "actions"}, {std::to_string(result.event_assignments), std::to_string(result.actions)})),
        1, {rows, audit});
}

#ifdef SZSE344_F40_MATCHING
std::shared_ptr<arrow::RecordBatch> encode_bbo_matches(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config, bool production_math,
        std::int64_t workers) {
    if (workers < 1 || workers > 16) throw std::invalid_argument("invalid BBO comparison worker budget");
    std::counting_semaphore<16> slots(workers - 1);
    const auto tick = parse_number<std::int64_t>(config[2]);
    const szse344::CandidateOptions candidates{parse_number<std::int64_t>(config[0]),
        parse_number<std::int64_t>(config[1]), tick, 64 * 1024 * 1024,
        parse_number<double>(config[3]), parse_number<double>(config[4]), false, true};
    const auto signature = opening_signature(config[5]);
    const szse344::ImpactResponseOptions response{parse_number<double>(config[6]), parse_number<double>(config[7]),
        1.0, 0, parse_number<std::int64_t>(config[8]), 0.0, production_math};
    const auto penalty = parse_number<double>(config[9]);
    const auto horizon = parse_number<std::int64_t>(config[10]);
    struct Score {
        std::size_t factor;
        std::int64_t order_id;
        double value;
        bool observed;
    };
    std::vector<Score> contributions;
    const auto result = szse344::opening_bbo_matches(events, plan, day, candidates, signature, response,
        penalty, horizon, [&](auto order, auto factor, auto value, auto observed) {
            contributions.push_back({factor, order, value, observed});
        }, nullptr, workers > 1 ? &slots : nullptr);
    IntegerBatch matches{"factor_index", "event_sequence", "side", "old_id", "new_id",
        "action_time", "action_sequence", "new_time", "new_sequence"};
    arrow::DoubleBuilder match_scores;
    for (const auto& row : result.rows) {
        matches.append({row.factor, row.event_sequence, row.side, row.old_id, row.new_id, row.action_time,
            row.action_sequence, row.new_time, row.new_sequence});
        checked(match_scores.Append(row.score));
    }
    auto matching = matches.finish();
    matching = checked(matching->AddColumn(matching->num_columns(), arrow::field("score", arrow::float64()),
        checked(match_scores.Finish())));
    IntegerBatch keys{"factor_index", "order_id"};
    arrow::DoubleBuilder order_values;
    arrow::BooleanBuilder order_mask;
    for (const auto& row : contributions) {
        keys.append({static_cast<std::int64_t>(row.factor), row.order_id});
        checked(order_values.Append(row.value));
        checked(order_mask.Append(row.observed));
    }
    auto scores = keys.finish();
    scores = checked(scores->AddColumn(scores->num_columns(), arrow::field("value", arrow::float64()), checked(order_values.Finish())));
    scores = checked(scores->AddColumn(scores->num_columns(), arrow::field("observed", arrow::boolean()), checked(order_mask.Finish())));
    const auto m = source_rows(*matching), s = source_rows(*scores);
    auto metadata = arrow::key_value_metadata({"transitions", "own_edges", "opposite_edges"},
        {std::to_string(result.transitions), std::to_string(result.retained_edges[0]), std::to_string(result.retained_edges[1])});
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("matches", m->type(), false),
        arrow::field("scores", s->type(), false)}, metadata), 1, {m, s});
}

std::shared_ptr<arrow::RecordBatch> encode_scored_orders(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config, std::string_view mode,
        std::counting_semaphore<16>* idle_slots, bool early_bbo, PageStageTrace& trace,
        bool production_fast, bool bounded_bbo_overlap) {
    const bool include_proxies = mode != "opening-scored-orders";
    const bool parallel_iceberg = mode == "opening-four-sources-parallel-iceberg";
    const bool day_sources = mode == "opening-four-sources" || parallel_iceberg;
    const bool include_purposes = mode == "opening-full-orders" || day_sources;
    const bool collect_matching = day_sources && !production_fast;
    const auto bounded_bbo_limit = bounded_bbo_overlap ? parse_number<std::int64_t>(config[47]) : 0;
    const auto integer = [&] { return parse_number<std::int64_t>(*config++); };
    const auto real = [&] { return parse_number<double>(*config++); };
    const auto candidate_wall = integer(), candidate_event = integer(), tick = integer();
    const auto quantity_gate = real(), price_gate = real();
    const auto standard = opening_signature(*config++);
    std::array<std::byte, 3 * szse344::signature_bytes> repost;
    for (std::size_t i = 0; i < 3; ++i) {
        const auto signature = opening_signature(*config++);
        std::copy(signature.begin(), signature.end(), repost.begin() + i * signature.size());
    }
    const auto impact = opening_signature(*config++);
    const auto wall = real(), event = real(), bbo = real(), marketability = real();
    const auto quantity = real(), depth = real(), state = real(), length = real();
    const auto incident = real(), threshold = real();
    const auto horizon = integer();
    const auto price = real(), queue = real(), gain = real(), quantity_reduction = real();
    const auto response_lookback = integer(), response_budget = integer();
    const auto episode_wall = real();
    const auto episode_gap = integer(), search_wall = integer(), search_gap = integer();
    const auto search_price = real(), iceberg_length = real(), iceberg_penalty = real();
    const auto iceberg_graph_budget = integer();
    const auto refresh = real(), repost_price = real(), priority_price = real(), priority_queue = real();
    const auto bbo_penalty = real(), template_price = real(), template_marketability = real();
    if (bounded_bbo_overlap && (bounded_bbo_limit <= (2LL << 30) || bounded_bbo_limit > response_budget)) {
        throw std::invalid_argument("invalid opening BBO overlap byte budget");
    }
    const szse344::OpeningScoredOrderOptions options{
        {wall, event, bbo, marketability, tick}, {wall, event, quantity, depth, state, length},
        {candidate_wall, candidate_event, tick, 64 * 1024 * 1024, quantity_gate, price_gate, false, true},
        {incident, length, threshold, horizon, price, queue, bbo, gain},
        {price, quantity_reduction, queue, response_lookback, response_budget, bbo, true},
        {search_wall, search_gap, tick, search_price, wall, event, repost_price, quantity, iceberg_penalty},
        iceberg_graph_budget, episode_gap, episode_wall, iceberg_length, refresh, repost_price,
        priority_price, priority_queue, bbo_penalty, {wall, event, template_price, template_marketability, horizon, response_budget},
        standard, repost, impact, parallel_iceberg, idle_slots, early_bbo, bounded_bbo_limit};
    std::vector<szse344::OpeningRetreat> retreat;
    szse344::OpeningStockMatchingEvidence matching{};
    trace.mark("score_options");
    const auto tape = szse344::prepare_opening_prestate(events, plan, day, true, include_proxies);
    trace.mark("opening_prestate");
    const auto rows = szse344::opening_scored_orders(events, plan, day, options, include_purposes ? &retreat : nullptr,
        collect_matching ? &matching : nullptr, tape.get());
    trace.mark("order_scoring");
    static_assert(szse344::opening_scored_order_columns.size() == 65);
    IntegerBatch identity{"order_id", "side"};
    arrow::UInt64Builder observed_low, observed_high;
    if (!day_sources) {
        checked(observed_low.Reserve(rows.size()));
        checked(observed_high.Reserve(rows.size()));
    }
    std::array<std::array<double, szse344::opening_scored_order_columns.size()>, 2> sums{};
    std::array<std::array<std::int64_t, szse344::opening_scored_order_columns.size()>, 2> known{};
    for (const auto& row : rows) {
        if (!day_sources) {
            identity.append({row.id, static_cast<std::int64_t>(row.side)});
            observed_low.UnsafeAppend((row.observed << 1 >> 1).to_ullong());
            observed_high.UnsafeAppend((row.observed >> 64).to_ullong());
        }
        const auto side = row.side == szse344::Side::buy ? 0 : 1;
        for (std::size_t i = 0; i < row.contributions.size(); ++i) {
            sums[side][i] += row.contributions[i];
            known[side][i] += row.observed.test(i);
        }
    }
    const auto keys = identity.finish();
    auto fields = keys->schema()->fields();
    auto columns = keys->columns();
    fields.push_back(arrow::field("observed_low", arrow::uint64()));
    columns.push_back(checked(observed_low.Finish()));
    fields.push_back(arrow::field("observed_high", arrow::uint64()));
    columns.push_back(checked(observed_high.Finish()));
    IntegerBatch directions{"factor_index", "side", "denominator", "observable"};
    arrow::DoubleBuilder numerator, factor_value;
    arrow::StringBuilder base_alias;
    const auto size = static_cast<std::int64_t>(rows.size());
    for (std::size_t factor = 0; factor < szse344::opening_scored_order_columns.size(); ++factor) {
        for (std::int64_t side = 0; side < 2; ++side) {
            directions.append({static_cast<std::int64_t>(factor), side == 0 ? 1 : -1, size, known[side][factor]});
            checked(numerator.Append(sums[side][factor]));
            checked(factor_value.Append(size ? sums[side][factor] / size : std::numeric_limits<double>::quiet_NaN()));
            if (day_sources) checked(base_alias.Append(szse344::opening_scored_order_columns[factor]));
        }
        if (day_sources) continue;
        arrow::DoubleBuilder values;
        checked(values.Reserve(rows.size()));
        for (const auto& row : rows) values.UnsafeAppend(row.contributions[factor]);
        fields.push_back(arrow::field(szse344::opening_scored_order_columns[factor], arrow::float64()));
        columns.push_back(checked(values.Finish()));
    }
    auto values = directions.finish();
    values = checked(values->AddColumn(values->num_columns(), arrow::field("numerator", arrow::float64()), checked(numerator.Finish())));
    values = checked(values->AddColumn(values->num_columns(), arrow::field("value", arrow::float64()), checked(factor_value.Finish())));
    if (day_sources) {
        values = checked(values->AddColumn(values->num_columns(), arrow::field("alias", arrow::utf8()), checked(base_alias.Finish())));
    }
    arrow::FieldVector output_schema;
    arrow::ArrayVector output;
    const auto append = [&](std::string name, std::shared_ptr<arrow::Array> data) {
        output_schema.push_back(arrow::field(std::move(name), data->type(), false));
        output.push_back(std::move(data));
    };
    if (!day_sources) append("orders", source_rows(*arrow::RecordBatch::Make(arrow::schema(fields), size, columns)));
    append("factors", source_rows(*values));
    trace.mark("directional_factors");
    if (include_proxies) {
#ifdef SZSE344_OPENING_PHASE
        const auto scale = real(), sweep = real(), lambda_rv = real(), power = real();
        const auto depletion = include_purposes ? real() : 0.0;
        const szse344::OpeningContextOptions context{static_cast<double>(tick), scale, marketability,
            bbo, wall, event, power, depth, sweep};
        const auto reduced = szse344::reduce_opening_proxies(events, plan, day, rows, context, lambda_rv, retreat,
            depletion, tape.get());
        arrow::StringBuilder aliases;
        arrow::Int64Builder side;
        arrow::DoubleBuilder value;
        const auto add = [&](const auto& names, const auto& values, bool purposes = false) {
            for (std::size_t i = 0; i < names.size(); ++i) {
                for (std::size_t j = 0; j < 2; ++j) {
                    if (purposes && i >= 11 && i <= 16 && j != (i - 11) % 2) continue;
                    checked(aliases.Append(names[i]));
                    checked(side.Append(j ? -1 : 1));
                    checked(value.Append(values[j][i]));
                }
            }
        };
        add(szse344::opening_consensus_columns, reduced.consensus);
        add(szse344::opening_context_columns, reduced.contexts);
        add(szse344::opening_window_columns, reduced.windows);
        if (include_purposes) add(szse344::opening_purpose_columns, reduced.purposes, true);
        const auto length = value.length();
        const auto factors = arrow::RecordBatch::Make(arrow::schema({arrow::field("alias", arrow::utf8()),
            arrow::field("side", arrow::int64()), arrow::field("value", arrow::float64())}), length,
            {checked(aliases.Finish()), checked(side.Finish()), checked(value.Finish())});
        append("proxies", source_rows(*factors));
        trace.mark("proxies");
        if (include_purposes && !production_fast) {
            IntegerBatch counts{"group", "side", "order_count", "observable_count", "positive_count"};
            arrow::StringBuilder digest;
            for (const auto& row : szse344::opening_attribution(rows)) {
                counts.append({row.group, row.side, row.orders, row.observable, row.positive});
                checked(digest.Append(row.digest));
            }
            auto attribution = counts.finish();
            attribution = checked(attribution->AddColumn(attribution->num_columns(),
                arrow::field("order_winner_sha256", arrow::utf8()), checked(digest.Finish())));
            append("order_maxima", source_rows(*attribution));
            trace.mark("order_maxima");
        }
        if (collect_matching) {
            IntegerBatch matching_audit{"chain_candidates_examined", "chain_candidates_retained", "chain_matches",
                "repost_nanoseconds", "chain_nanoseconds", "impact_response_nanoseconds",
                "f40_episodes", "f40_candidates", "f40_positive_edges", "f40_matches", "f40_valid_paths",
                "f40_max_component_edges", "f40_candidate_nanoseconds", "f40_graph_nanoseconds", "f40_assignment_nanoseconds",
                "bbo_transitions", "bbo_edges", "bbo_matches", "bbo_nanoseconds",
                "bbo_ordering_nanoseconds", "bbo_assignment_nanoseconds",
                "bbo_enumerated_candidates", "bbo_scored_candidates",
                "response_template_assignments", "response_template_nanoseconds",
                "nodes", "censored_nodes", "special_positive_gap_edges"};
            matching_audit.append({matching.chain_candidates_examined, matching.chain_candidates_retained, matching.chain_matches,
                matching.repost_nanoseconds, matching.chain_nanoseconds, matching.impact_response_nanoseconds,
                matching.f40_episodes, matching.f40_candidates, matching.f40_positive_edges, matching.f40_matches,
                matching.f40_valid_paths, matching.f40_max_component_edges, matching.f40_candidate_nanoseconds,
                matching.f40_graph_nanoseconds, matching.f40_assignment_nanoseconds, matching.bbo_transitions, matching.bbo_edges,
                matching.bbo_matches, matching.bbo_nanoseconds, matching.bbo_ordering_nanoseconds,
                matching.bbo_assignment_nanoseconds, matching.bbo_enumerated_candidates, matching.bbo_scored_candidates,
                matching.response_template_assignments,
                matching.response_template_nanoseconds, matching.aggressive_nodes, matching.censored_nodes,
                matching.special_positive_gap_edges});
            auto batch = matching_audit.finish();
            const std::array audit_names{"positive_count_numerator", "censored_positive_count_numerator"};
            const std::array audit_values{matching.positive_count_numerator, matching.censored_positive_count_numerator};
            for (std::size_t i = 0; i < audit_names.size(); ++i) {
                arrow::DoubleBuilder numerator_builder;
                checked(numerator_builder.Append(audit_values[i]));
                batch = checked(batch->AddColumn(batch->num_columns(), arrow::field(audit_names[i], arrow::float64()),
                    checked(numerator_builder.Finish())));
            }
            append("matching", source_rows(*batch));
            IntegerBatch edge_keys{"episode_id", "replacement_order_id", "episode_end_seq",
                "replacement_submit_seq", "source_order_id"};
            arrow::DoubleBuilder weights;
            checked(weights.Reserve(matching.f40_edges.size()));
            for (const auto& row : matching.f40_edges) {
                const auto& edge = row.match;
                edge_keys.append({edge.episode_id, edge.replacement_order_id, edge.episode_end_seq,
                    edge.replacement_submit_seq, row.source_order_id});
                weights.UnsafeAppend(edge.weight);
            }
            auto edges = edge_keys.finish();
            edges = checked(edges->AddColumn(2, arrow::field("W", arrow::float64()), checked(weights.Finish())));
            append("f40_matching_edges", source_rows(*edges));
            trace.mark("matching_evidence");
        }
        if (day_sources) {
            const auto auxiliary = encode_opening_auxiliary(events, plan, day, &trace, tape.get());
            append("cancel", auxiliary->GetColumnByName("cancel"));
            append("depth", auxiliary->GetColumnByName("depth"));
        }
#else
        throw std::runtime_error("opening proxy bank requires the frozen window-state backend");
#endif
    }
    return arrow::RecordBatch::Make(arrow::schema(std::move(output_schema)), 1, std::move(output));
}
#endif

std::shared_ptr<arrow::RecordBatch> with_candidate_counts(const std::shared_ptr<arrow::RecordBatch>& result,
                                            const szse344::CandidateCounts& totals, bool exhausted) {
    std::string counts;
    for (auto count : totals) {
        if (!counts.empty()) counts += ',';
        counts += std::to_string(count);
    }
    return result->ReplaceSchemaMetadata(arrow::key_value_metadata(
        {"counts", "exhausted"}, {counts, exhausted ? "1" : "0"}));
}

std::shared_ptr<arrow::RecordBatch> encode_opening_winners(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const szse344::CandidateOptions& options,
        std::span<const std::byte> signature) {
    const auto winners = szse344::match_opening_candidates(events, plan, day, options, signature);
    IntegerBatch discrete{"old_order_id", "cancel_seq", "new_order_id", "new_order_seq", "cancel_ts_ns"};
    std::array<arrow::DoubleBuilder, 5> floats;
    for (const auto& row : winners.rows) {
        discrete.append({row.old_order_id, row.cancel_sequence, row.new_order_id, row.new_order_sequence,
            row.cancel_timestamp});
        checked(floats[0].Append(row.delta_seconds));
        for (std::size_t i = 0; i < row.scores.size(); ++i) checked(floats[i+1].Append(row.scores[i]));
    }
    auto batch = discrete.finish();
    constexpr std::array labels{"abs_delta_t_seconds", "time_similarity", "quantity_similarity",
        "price_similarity", "edge_score"};
    for (std::size_t i = 0; i < floats.size(); ++i) {
        batch = checked(batch->AddColumn(batch->num_columns(), arrow::field(labels[i], arrow::float64()),
            checked(floats[i].Finish())));
    }
    return with_candidate_counts(batch, winners.counts, true);
}

template <class Result>
std::shared_ptr<arrow::RecordBatch> encode_directional_factors(const Result& result) {
    IntegerBatch audit{"factor_index", "direction", "denominator", "side_orders", "observable"};
    arrow::DoubleBuilder values, numerator;
    for (std::size_t direction = 0; direction < result.directions.size(); ++direction) {
        const auto& side = result.directions[direction];
        for (std::size_t i = 0; i < side.value.size(); ++i) {
            audit.append({static_cast<std::int64_t>(i), static_cast<std::int64_t>(direction),
                result.denominator, side.orders, side.observable[i]});
            checked(values.Append(side.value[i]));
            checked(numerator.Append(side.numerator[i]));
        }
    }
    auto batch = audit.finish();
    batch = checked(batch->AddColumn(batch->num_columns(), arrow::field("value", arrow::float64()),
        checked(values.Finish())));
    return checked(batch->AddColumn(batch->num_columns(), arrow::field("numerator", arrow::float64()),
        checked(numerator.Finish())));
}

std::shared_ptr<arrow::RecordBatch> encode_aggressive_factors(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config) {
    const szse344::AggressiveOptions options{
        parse_number<double>(config[0]), parse_number<double>(config[1]), parse_number<double>(config[2]),
        parse_number<double>(config[3]), parse_number<double>(config[4]), parse_number<double>(config[5])};
    const auto result = szse344::opening_aggressive_factors(events, plan, day, options);
    return encode_directional_factors(result)->ReplaceSchemaMetadata(arrow::key_value_metadata(
        {"aggressive_orders", "clusters"}, {std::to_string(result.aggressive_orders), std::to_string(result.clusters)}));
}

std::shared_ptr<arrow::RecordBatch> encode_repost_factors(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const szse344::CandidateOptions& options,
        const char* const* config) {
    std::array<std::byte, 3 * szse344::signature_bytes> signatures;
    for (std::size_t i = 0; i < 3; ++i) {
        const auto block = opening_signature(config[7 + i]);
        std::copy(block.begin(), block.end(), signatures.begin() + i * block.size());
    }
    const auto result = szse344::opening_repost_factors(events, plan, day, options, signatures,
        parse_number<double>(config[10]), parse_number<double>(config[11]),
        parse_number<double>(config[12]), parse_number<double>(config[13]));
    return with_candidate_counts(encode_directional_factors(result), result.counts, true);
}

std::shared_ptr<arrow::RecordBatch> encode_impact_responses(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const szse344::CandidateOptions& options,
        const char* const* config) {
    const auto signature = opening_signature(config[7]);
    const szse344::ImpactResponseOptions response{
        parse_number<double>(config[8]), parse_number<double>(config[9]), parse_number<double>(config[10]),
        parse_number<std::int64_t>(config[11]), parse_number<std::int64_t>(config[12])};
    IntegerBatch keys{"factor_index", "old_id", "cancel_seq", "new_id", "new_seq", "action_ts_ns", "shock_seq"};
    arrow::DoubleBuilder score;
    arrow::StringBuilder source;
    const auto result = szse344::opening_impact_responses(events, plan, day, options, signature, response,
        [&](const auto& row) {
            keys.append({row.factor, row.old_id, row.cancel_sequence, row.new_id, row.new_sequence,
                         row.action_time, row.shock_sequence});
            checked(source.Append(row.source));
            checked(score.Append(row.score));
        });
    auto rows = keys.finish();
    rows = checked(rows->AddColumn(rows->num_columns(), arrow::field("source", arrow::utf8()), checked(source.Finish())));
    rows = checked(rows->AddColumn(rows->num_columns(), arrow::field("score", arrow::float64()), checked(score.Finish())));
    const auto winners = source_rows(*rows);
    const auto factors = with_candidate_counts(encode_directional_factors(result), result.counts, true);
    const auto values = source_rows(*factors);
    return arrow::RecordBatch::Make(arrow::schema({arrow::field("winners", winners->type(), false),
        arrow::field("factors", values->type(), false)}, factors->schema()->metadata()), 1, {winners, values});
}

std::shared_ptr<arrow::RecordBatch> encode_opening_candidates(const std::vector<Event>& events,
        const szse344::ReplayPlan& plan, std::int64_t day, const char* const* config, std::string_view mode) {
    const bool score = mode != "opening-candidates";
    const auto audit = parse_number<int>(config[5]);
    const auto row_limit = parse_number<std::size_t>(config[6]);
    if ((audit != 0 && audit != 1) || !row_limit || row_limit > 262144) {
        throw std::invalid_argument("invalid probe candidate bounds");
    }
    szse344::CandidateOptions options{
        parse_number<std::int64_t>(config[0]), parse_number<std::int64_t>(config[1]),
        parse_number<std::int64_t>(config[2]), 64 * 1024 * 1024,
        parse_number<double>(config[3]), parse_number<double>(config[4]), audit == 1, score};
    if (mode == "opening-repost") return encode_repost_factors(events, plan, day, options, config);
    if (mode == "opening-impact-responses") return encode_impact_responses(events, plan, day, options, config);
    const auto signature = score ? opening_signature(config[7])
                                 : std::array<std::byte, szse344::signature_bytes>{};
    if (mode == "opening-matched") return encode_opening_winners(events, plan, day, options, signature);
    if (mode == "opening-chains") {
        const szse344::ChainOptions scales{parse_number<double>(config[8]), parse_number<double>(config[9]),
            parse_number<double>(config[10]), parse_number<std::int64_t>(config[11]),
            parse_number<double>(config[12]), parse_number<double>(config[13]),
            parse_number<double>(config[14]), parse_number<double>(config[15])};
        const szse344::ImpactResponseOptions response{scales.price_scale, parse_number<double>(config[16]),
            scales.queue_scale, parse_number<std::int64_t>(config[17]), parse_number<std::int64_t>(config[18]),
            scales.bbo_scale};
        const auto winners = szse344::match_opening_candidates(events, plan, day, options, signature, &response);
        const auto factors = szse344::opening_chain_factors(events, plan, day, winners, scales);
        return encode_directional_factors(factors)->ReplaceSchemaMetadata(arrow::key_value_metadata(
            {"components", "valid_paths", "edges"},
            {std::to_string(factors.components), std::to_string(factors.valid_paths), std::to_string(factors.edges)}));
    }
    IntegerBatch discrete{"old_order_id", "cancel_seq", "new_order_id", "new_order_seq", "flags", "mode"};
    std::array<arrow::DoubleBuilder, 13> floating;
    constexpr std::array<const char*, 13> names{
        "qty_gate_distance_fraction", "qty_log_distance_best", "price_gate_distance_ticks",
        "replacement_marketability", "special_marketability_tick_gap", "abs_delta_t_seconds",
        "abs_delta_event_count", "abs_log_qty_ratio_cancelled", "abs_log_qty_ratio_residual",
        "directed_price_change_ticks", "old_price_tick", "cancel_spread_ticks_pre", "bbo_distance_ticks"};
    std::vector<szse344::CandidateEdge> scored_edges;
    if (score) scored_edges.reserve(row_limit);
    std::size_t emitted = 0;
    const auto scan = szse344::visit_opening_candidates(events, plan, day, options, [&](const auto& edge) {
        if (score) scored_edges.push_back(edge);
        discrete.append({edge.old_order_id, edge.cancel_sequence, edge.new_order_id, edge.new_order_sequence,
            edge.flags, edge.mode});
        for (std::size_t column = 0; column < names.size(); ++column) {
            checked(floating[column].Append(edge.values[column]));
        }
        return ++emitted < row_limit;
    });
    auto result = discrete.finish();
    for (std::size_t column = 0; column < names.size(); ++column) {
        result = checked(result->AddColumn(result->num_columns(), arrow::field(names[column], arrow::float64()),
            checked(floating[column].Finish())));
    }
    if (score) {
        const auto scores = szse344::score_opening_edges(scored_edges, signature);
        constexpr std::array score_names{"time_similarity", "quantity_similarity", "price_similarity", "edge_score"};
        for (std::size_t i = 0; i < score_names.size(); ++i) {
            arrow::DoubleBuilder column;
            for (const auto& row : scores.components) checked(column.Append(row[i]));
            result = checked(result->AddColumn(result->num_columns(), arrow::field(score_names[i], arrow::float64()),
                checked(column.Finish())));
        }
        arrow::BooleanBuilder winner;
        for (bool picked : scores.winner) checked(winner.Append(picked));
        result = checked(result->AddColumn(result->num_columns(), arrow::field("winner", arrow::boolean()),
            checked(winner.Finish())));
    }
    return with_candidate_counts(result, scan.counts, scan.exhausted);
}
#endif

constexpr std::string_view bounded_bbo_mode = "opening-four-sources-fast-parallel-iceberg-bounded-bbo";

int option_count(std::string_view mode) {
#ifdef SZSE344_NATIVE_RULE_PROBES
    if (mode == "native-rule-probes") return 3;
#endif
    if (mode == "cancel-lifecycle") return 5;
    if (mode == "opening-f40-episodes") return 2;
#ifdef SZSE344_OPENING_CANDIDATES
    if (mode == "opening-candidates") return 7;
    if (mode == "opening-scored" || mode == "opening-matched") return 8;
    if (mode == "opening-repost") return 14;
    if (mode == "opening-impact-responses") return 13;
    if (mode == "opening-response-templates") return 12;
#ifdef SZSE344_F40_MATCHING
    if (mode == "opening-bbo-matches" || mode == "opening-production-bbo-matches") return 11;
    if (mode == "opening-production-bbo-matches-parallel") return 12;
#endif
    if (mode == "opening-chains") return 19;
    if (mode == "opening-f40-candidates") return 12;
    if (mode == "opening-aggressive") return 6;
    if (mode == "opening-impacts") return 0;
    if (mode == "opening-order-contexts") return 9;
#ifdef SZSE344_F40_MATCHING
    if (mode == "opening-f40-matching") return 14;
    if (mode == "opening-scored-orders") return 42;
#ifdef SZSE344_OPENING_PHASE
    if (mode == "opening-proxy-orders") return 46;
    if (mode == "opening-full-orders") return 47;
    if (mode == "opening-four-sources" || mode == "opening-four-sources-parallel-iceberg") return 47;
    if (mode == "opening-four-sources-fast" || mode == "opening-four-sources-fast-parallel-iceberg") return 47;
    if (mode == bounded_bbo_mode) return 48;
#endif
#endif
#endif
#ifdef SZSE344_OPENING_PHASE
    if (mode == "opening-window-states") return 2;
    if (mode == "opening-phase" || mode == "opening-auxiliary") return 0;
#endif
    if (mode == "events" || mode == "opening-plan" || mode == "opening-book"
            || mode == "opening-depth" || mode == "opening-fifo") return 0;
    throw std::invalid_argument("invalid SZSE page mode");
}

std::shared_ptr<arrow::Buffer> run(arrow::io::InputStream& source, std::string_view mode,
                                  int count, const char* const* config,
                                  [[maybe_unused]] std::counting_semaphore<16>* idle_slots = nullptr,
                                  [[maybe_unused]] bool early_bbo = false) {
    static_assert(std::endian::native == std::endian::little);
    if (std::fegetround() != FE_TONEAREST) throw std::runtime_error("unsupported rounding mode");
    if (count != option_count(mode) || (count && (!config
            || std::any_of(config, config + count, [](const char* option) { return !option; })))) {
        throw std::invalid_argument("invalid SZSE page options");
    }
    // Share input, tracing and scientific dispatch with the corresponding signature mode.
    [[maybe_unused]] const bool bounded_bbo_overlap = mode == bounded_bbo_mode;
    const bool production_fast = mode == "opening-four-sources-fast" || mode == "opening-four-sources-fast-parallel-iceberg"
        || bounded_bbo_overlap;
    if (production_fast) {
        mode = mode == "opening-four-sources-fast" ? "opening-four-sources" : "opening-four-sources-parallel-iceberg";
    }
    std::array<char, 8> magic;
    std::array<char, 6> stock;
    std::int64_t day;
    read(source, magic.data(), magic.size());
    read(source, stock.data(), stock.size());
    read(source, &day, sizeof(day));
    const std::string_view code(stock.data(), stock.size());
    const std::string_view version(magic.data(), magic.size());
    const bool compact = version == "SZPAGES3";
    if ((version != "SZPAGES1" && version != "SZPAGES2" && !compact)
        || !std::all_of(stock.begin(), stock.end(), [](char c) { return c >= '0' && c <= '9'; })
        || code.starts_with("6") || day < 0 || day > INT64_MAX - ns_per_day || day % ns_per_day != 0) {
        throw std::runtime_error("invalid raw page stream identity");
    }

#ifdef SZSE344_NATIVE_RULE_PROBES
    std::optional<szse344::NativeProbeOptions> native_probes;
    std::int64_t probe_end = 0;
    if (mode == "native-rule-probes") {
        native_probes = {parse_number<std::int64_t>(config[0]), parse_number<std::int64_t>(config[1]),
                         parse_number<std::int64_t>(config[2])};
        szse344::validate_native_probe_options(code, day, *native_probes);
        probe_end = day + native_probes->cut_seconds * szse344::probe_second;
    }
#endif

    PageStageTrace trace(code, (mode == "opening-four-sources" || mode == "opening-four-sources-parallel-iceberg")
        && std::getenv("SIRUI_SZSE344_TRACE_PAGE_COST"));
    std::vector<Event> events;
    std::vector<std::shared_ptr<arrow::RecordBatch>> retained_pages;
    auto ipc_options = arrow::ipc::IpcReadOptions::Defaults();
    ipc_options.ensure_alignment = arrow::ipc::Alignment::kDataTypeSpecificAlignment;
    std::int64_t total_bytes = 0;
    std::array<std::size_t, 4> event_offsets{};
    for (const auto kind : {Kind::order, Kind::trade, Kind::cancel}) {
        std::int64_t size;
        read(source, &size, sizeof(size));
        if (size <= 0 || size > max_input_bytes - total_bytes) {
            throw std::runtime_error("raw input exceeds its byte budget");
        }
        total_bytes += size;
        auto bytes = checked(source.Read(size));
        if (bytes->size() != size) throw std::runtime_error("truncated raw page stream");
        auto stream = std::make_shared<arrow::io::BufferReader>(std::move(bytes));
        auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(stream, ipc_options));
        if (!reader->schema()->Equals(*raw_schema(kind, compact))) throw std::runtime_error("raw table schema differs");
        while (auto batch = checked(reader->Next())) {
            checked(batch->ValidateFull());
            if (batch->num_rows() > max_rows - static_cast<std::int64_t>(events.size())) {
                throw std::runtime_error("raw input exceeds its row budget");
            }
            append_events(*batch, kind, code, day, events, compact);
            retained_pages.push_back(std::move(batch));
        }
        if (checked(stream->Tell()) != size) throw std::runtime_error("unexpected bytes after table IPC");
        event_offsets[static_cast<std::size_t>(kind) + 1] = events.size();
    }
    std::vector<szse344::ChannelMessage> evidence;
    if (version == "SZPAGES2") {
        const auto opening_cutoff = day + (9 * 3600LL + 35 * 60LL) * 1000000000LL;
        std::int64_t size;
        read(source, &size, sizeof(size));
        if (size < 0 || size > max_rows || size > (max_input_bytes - total_bytes) / 40) {
            throw std::runtime_error("channel evidence exceeds its budget");
        }
        evidence.reserve(size);
        for (std::int64_t i = 0; i < size; ++i) {
            std::array<std::int64_t, 5> row;
            read(source, row.data(), sizeof(row));
            const auto [channel, sequence, timestamp, bid, ask] = row;
            if (events.empty() || channel != events.front().channel || timestamp < day
                || timestamp >= opening_cutoff || sequence <= 0
                || (!evidence.empty() && sequence <= evidence.back().sequence)
                || bid < 0 || ask < 0 || ((bid == 0) != (ask == 0))) {
                throw std::runtime_error("invalid SZSE channel evidence identity");
            }
#ifdef SZSE344_NATIVE_RULE_PROBES
            if (native_probes && timestamp >= probe_end) continue;
#endif
            evidence.push_back({sequence, bid, ask});
        }
    }
    char trailing;
    if (checked(source.Read(1, &trailing))) throw std::runtime_error("unexpected trailing input");
    trace.mark("raw_pages");

    const auto event_order = [](const Event& left, const Event& right) {
        return std::tie(left.channel, left.sequence) < std::tie(right.channel, right.sequence);
    };
    for (std::size_t axis = 1; axis < event_offsets.size(); ++axis) {
        const auto first = events.begin() + event_offsets[axis - 1];
        const auto last = events.begin() + event_offsets[axis];
        if (!std::is_sorted(first, last, event_order)) std::stable_sort(first, last, event_order);
    }
    // Stable merging preserves both the input order within a table and table order at equal keys.
    std::inplace_merge(events.begin(), events.begin() + event_offsets[1], events.begin() + event_offsets[2], event_order);
    std::inplace_merge(events.begin(), events.begin() + event_offsets[2], events.end(), event_order);
    trace.mark("event_order");
    std::shared_ptr<arrow::RecordBatch> batch;
    if (mode == "events") {
        batch = encode(code, events);
#ifdef SZSE344_NATIVE_RULE_PROBES
    } else if (native_probes) {
        const auto right = std::find_if(events.begin(), events.end(), [probe_end](const Event& event) {
            return event.timestamp >= probe_end;
        });
        if (std::any_of(right, events.end(), [probe_end](const Event& event) { return event.timestamp < probe_end; })) {
            throw std::runtime_error("native probe cutoff does not form a channel prefix");
        }
        events.erase(right, events.end());
        const auto plan = szse344::make_replay_plan_until(events, day, evidence, probe_end);
        const auto result = szse344::collect_native_probes(events, plan, day, *native_probes);
        batch = szse344::encode_native_probe_result(result, code, day, *native_probes);
#endif
    } else {
        szse344::keep_opening_events(events, day);
        const auto plan = szse344::make_replay_plan(events, day, evidence);
        trace.mark("replay_plan");
        if (mode == "opening-depth") {
            batch = encode_opening_depth(events, plan, day);
        } else if (mode == "opening-fifo") {
            batch = encode_opening_fifo(events, plan, day);
        } else if (mode == "cancel-lifecycle") {
            batch = encode_cancel_lifecycle(events, plan, day, config);
        } else if (mode == "opening-f40-episodes") {
            batch = encode_f40_episodes(events, plan, day, config);
#ifdef SZSE344_OPENING_PHASE
        } else if (mode == "opening-window-states") {
            batch = encode_opening_window_states(events, plan, day, config);
        } else if (mode == "opening-phase") {
            batch = encode_opening_phase(events, plan, day);
        } else if (mode == "opening-auxiliary") {
            batch = encode_opening_auxiliary(events, plan, day);
#endif
#ifdef SZSE344_OPENING_CANDIDATES
#ifdef SZSE344_F40_MATCHING
        } else if (mode == "opening-f40-matching") {
            batch = encode_f40_matching(events, plan, day, config);
        } else if (mode == "opening-scored-orders" || mode == "opening-proxy-orders" || mode == "opening-full-orders"
                || mode == "opening-four-sources" || mode == "opening-four-sources-parallel-iceberg") {
            batch = encode_scored_orders(events, plan, day, config, mode, idle_slots, early_bbo, trace,
                production_fast, bounded_bbo_overlap);
        } else if (mode == "opening-bbo-matches" || mode == "opening-production-bbo-matches"
                || mode == "opening-production-bbo-matches-parallel") {
            const auto workers = mode == "opening-production-bbo-matches-parallel" ? parse_number<std::int64_t>(config[11]) : 1;
            batch = encode_bbo_matches(events, plan, day, config, mode != "opening-bbo-matches", workers);
#endif
        } else if (mode == "opening-f40-candidates") {
            batch = encode_f40_candidates(events, plan, day, config);
        } else if (mode == "opening-aggressive") {
            batch = encode_aggressive_factors(events, plan, day, config);
        } else if (mode == "opening-impacts") {
            batch = encode_opening_impacts(events, plan, day);
        } else if (mode == "opening-order-contexts") {
            batch = encode_opening_contexts(events, plan, day, config);
        } else if (mode == "opening-response-templates") {
            batch = encode_response_templates(events, plan, day, config);
        } else if (mode == "opening-candidates" || mode == "opening-scored" || mode == "opening-matched"
                || mode == "opening-repost" || mode == "opening-chains" || mode == "opening-impact-responses") {
            batch = encode_opening_candidates(events, plan, day, config, mode);
#endif
        } else {
            batch = mode == "opening-plan" ? encode_opening_plan(events, plan)
                                           : encode_opening_book(events, plan, day);
        }
    }
    trace.mark("assemble_response");
    auto sink = checked(arrow::io::BufferOutputStream::Create());
    auto writer = checked(arrow::ipc::MakeStreamWriter(sink, batch->schema()));
    checked(writer->WriteRecordBatch(*batch));
    checked(writer->Close());
    auto result = checked(sink->Finish());
    trace.mark("output_ipc");
    return result;
}
}

int szse344_page_run_with_slots(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output, std::int64_t* output_bytes, void** lease,
    std::counting_semaphore<16>* idle_slots, bool early_bbo) noexcept {
    try {
        if (!output || !output_bytes || !lease) throw std::invalid_argument("missing page output pointers");
        *output = nullptr;
        *output_bytes = 0;
        *lease = nullptr;
        if (!input || input_bytes <= 0 || input_bytes > max_envelope_bytes || !mode) {
            throw std::invalid_argument("invalid page input buffer");
        }
        arrow::io::BufferReader source(std::make_shared<arrow::Buffer>(
            static_cast<const std::uint8_t*>(input), input_bytes));
        auto result = std::make_unique<std::shared_ptr<arrow::Buffer>>(run(source, mode, count, config, idle_slots, early_bbo));
        *output = (*result)->data();
        *output_bytes = (*result)->size();
        *lease = result.release();
        page_error[0] = '\0';
        return 0;
    } catch (const std::exception& error) {
        std::snprintf(page_error.data(), page_error.size(), "%s", error.what());
    } catch (...) {
        std::snprintf(page_error.data(), page_error.size(), "%s", "unknown native page failure");
    }
    return 1;
}

int szse344_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output,
    std::int64_t* output_bytes, void** lease) noexcept {
    return szse344_page_run_with_slots(input, input_bytes, mode, count, config, output, output_bytes, lease, nullptr, false);
}

void szse344_page_release(void* lease) noexcept {
    delete static_cast<std::shared_ptr<arrow::Buffer>*>(lease);
}

const char* szse344_page_last_error() noexcept {
    return page_error.data();
}

namespace {
template<class Bits>
void hash_numeric(const void* source, std::int64_t count, std::uint64_t* hashes) noexcept {
    static_assert(std::endian::native == std::endian::little);
    const auto* bytes = static_cast<const std::byte*>(source);
    for (std::int64_t i = 0; i < count; ++i) {
        Bits bits;
        std::memcpy(&bits, bytes + i * sizeof(bits), sizeof(bits));
        std::uint64_t value = bits;
        value = (value ^ (value >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
        value = (value ^ (value >> 27)) * UINT64_C(0x94d049bb133111eb);
        hashes[i] = value ^ (value >> 31);
    }
}
}

int szse344_page_numeric_hash(const void* values, std::int64_t count, int width, std::uint64_t* hashes) noexcept {
    if (count < 0 || (count && (!values || !hashes))) return 1;
    // The v1 Arrow evidence schema uses int32, int64, float64 and nanosecond timestamps.
    if (width == 4) hash_numeric<std::uint32_t>(values, count, hashes);
    else if (width == 8) hash_numeric<std::uint64_t>(values, count, hashes);
    else return 1;
    return 0;
}

int szse344_page_run_cli(int argc, char** argv) {
    try {
#ifdef _WIN32
        if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1) {
            throw std::runtime_error("the Arrow stream requires binary standard I/O");
        }
#endif
        const std::string_view mode = argc > 1 ? argv[1] : "events";
        arrow::io::StdinStream source;
        const int count = std::max(argc - 2, 0);
        const auto output = run(source, mode, count, count ? argv + 2 : nullptr);
        if (!std::cout.write(reinterpret_cast<const char*>(output->data()), output->size()).flush()) {
            throw std::runtime_error("event stream write failed");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
