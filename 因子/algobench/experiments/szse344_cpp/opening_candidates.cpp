#include "opening_candidates.hpp"
#include "opening_math.hpp"
#include "score_probe.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <limits>
#include <numeric>
#include <stdexcept>

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsubobject-linkage"
#include "../../native/pair_engine.cpp"
#pragma GCC diagnostic pop
#ifdef SZSE344_DEPTH_SVML
#include "svml_score_math.hpp"
#endif

namespace szse344 {
namespace {
constexpr std::int64_t opening_time = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::int64_t nanoseconds_per_day = 86400 * 1000000000LL;

class StockColumns {
public:
    enum Integer { order_id, submit_seq, submit_time, channel, cancel_owner, cancel_seq, cancel_time,
        child_offsets, child_seq, child_trade_count, axis, window_start, window_end, submit_segment, cancel_segment };
    enum Floating { submit_qty, submit_price, submit_ticks, bid_price, bid_ticks, ask_price, ask_ticks,
        effective_price, effective_ticks, cancel_qty, remaining_before, cancel_spread, spread_ticks, child_qty };

    void append_order(const Event& event, const Order& order, const DepthState& depth,
                      std::int64_t units, std::int64_t quantity) {
        const auto bid = depth.best(Side::buy), ask = depth.best(Side::sell);
        auto effective = event.price;
        if (order.type == OrderType::market) effective = order.side == Side::buy ? ask : bid;
        if (order.type == OrderType::own_best) effective = order.side == Side::buy ? bid : ask;
        integer[order_id].push_back(event.id);
        integer[submit_seq].push_back(event.sequence);
        integer[submit_time].push_back(event.timestamp);
        integer[channel].push_back(event.channel);
        side.push_back(static_cast<std::int8_t>(order.side));
        kind.push_back(static_cast<std::int8_t>(order.type) + 1);
        floating[submit_qty].push_back(static_cast<double>(quantity));
        floating[submit_price].push_back(static_cast<double>(event.price));
        floating[submit_ticks].push_back(ticks(event.price, units, false));
        floating[bid_price].push_back(price_or_missing(bid));
        floating[bid_ticks].push_back(ticks(bid, units, false));
        floating[ask_price].push_back(price_or_missing(ask));
        floating[ask_ticks].push_back(ticks(ask, units, false));
        floating[effective_price].push_back(price_or_missing(effective));
        floating[effective_ticks].push_back(ticks(effective, units, false));
    }

    void append_cancel(std::int64_t owner, const Event& event, double cumulative,
                       std::int64_t spread, std::int64_t units) {
        const double quantity = static_cast<double>(event.quantity);
        const auto before = floating[submit_qty][owner] - cumulative + quantity;
        if (before < quantity) throw std::logic_error("visible cancellation exceeds projected order quantity");
        integer[cancel_owner].push_back(owner);
        integer[cancel_seq].push_back(event.sequence);
        integer[cancel_time].push_back(event.timestamp);
        floating[cancel_qty].push_back(quantity);
        floating[remaining_before].push_back(before);
        floating[cancel_spread].push_back(spread >= 0 ? static_cast<double>(spread) : missing);
        floating[spread_ticks].push_back(ticks(spread, units, true));
    }

    bool add_windows(const CandidateOptions& options) {
        auto& positions = integer[axis];
        const auto& times = integer[submit_time];
        const auto& cancel_times = integer[cancel_time];
        auto& lower = integer[window_start];
        auto& upper = integer[window_end];
        lower.resize(cancel_times.size());
        upper.resize(cancel_times.size());
        const std::int64_t order_count = times.size();
        positions.reserve(order_count);
        const auto make_group = [&](std::int8_t group) {
            const auto begin = positions.size();
            for (std::int64_t order = 0; order < order_count; ++order) {
                if (!group || side[order] == group) positions.push_back(order);
            }
            const auto first = positions.begin() + begin;
            std::stable_sort(first, positions.end(), [&](auto lhs, auto rhs) { return times[lhs] < times[rhs]; });
            for (std::size_t cancel = 0; cancel < cancel_times.size(); ++cancel) {
                if (group && side[integer[cancel_owner][cancel]] != group) continue;
                const auto stamp = cancel_times[cancel], wall = options.wall_limit_ns;
                const auto early = stamp < INT64_MIN + wall ? INT64_MIN : stamp - wall;
                const auto late = stamp > INT64_MAX - wall ? INT64_MAX : stamp + wall;
                lower[cancel] = std::lower_bound(first, positions.end(), early,
                    [&](auto order, auto value) { return times[order] < value; }) - positions.begin();
                upper[cancel] = std::upper_bound(first, positions.end(), late,
                    [&](auto value, auto order) { return value < times[order]; }) - positions.begin();
            }
            return std::is_sorted(first, positions.end());
        };
        if (options.full_enumeration_audit) return make_group(0);
        const bool buy_sorted = make_group(1);
        const bool sell_sorted = make_group(-1);
        return buy_sorted && sell_sorted;
    }

    std::array<std::vector<std::int64_t>, 15> integer;
    std::array<std::vector<double>, 14> floating;
    std::vector<std::int8_t> side, kind;

private:
    static double price_or_missing(std::int64_t value) {
        return value > 0 ? static_cast<double>(value) : missing;
    }

    static double ticks(std::int64_t raw, std::int64_t units, bool allow_zero) {
        if (raw < 0 || (!allow_zero && raw == 0)) return missing;
        if (raw % units || raw > (1LL << 53)) {
            throw std::runtime_error("candidate price differs from the verified quote tick lattice");
        }
        return static_cast<double>(raw / units);
    }
};

struct ChildEvent {
    std::size_t event;
    std::int64_t spread;
};

bool projected(const Order& order) {
    return order.terminal || order.visibility == Visibility::immediate_no_residual;
}

StockColumns prepare(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
                     const CandidateOptions& options) {
    StockColumns stock;
    OpeningReplay replay(events, plan, day);
    std::vector<std::int64_t> positions(plan.orders.size(), -1);
    std::vector<std::int64_t> counts;
    const auto start = day + opening_time;
    const bool reordered_views = std::any_of(plan.orders.begin(), plan.orders.end(), projected);
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.kind != Kind::order || event.timestamp < start) continue;
        const auto slot = plan.slots[index].first;
        const auto& order = plan.orders[slot];
        if (projected(order) && !order.initial_quantity) continue;
        positions[slot] = counts.size();
        counts.push_back(0);
    }

    const auto children = [&](std::size_t index, auto visit) {
        const auto& event = events[index];
        if (event.kind == Kind::order) return;
        const auto [first, second] = plan.slots[index];
        const auto& order = plan.orders[first];
        if (event.kind == Kind::cancel && projected(order) && order.removed_cancel_sequence == event.sequence) {
            return;
        }
        // Observable windows preserve native identity but put all context before evidence.
        const auto child = [&](std::size_t slot) {
            if (positions[slot] >= 0 && (!reordered_views || event.timestamp >= start)
                && index > plan.orders[slot].event) {
                visit(positions[slot]);
            }
        };
        child(first);
        if (event.kind == Kind::trade) child(second);
    };
    for (std::size_t index = 0; index < events.size(); ++index) {
        children(index, [&](auto owner) { ++counts[owner]; });
    }
    auto& offsets = stock.integer[StockColumns::child_offsets];
    offsets.resize(counts.size() + 1);
    std::partial_sum(counts.begin(), counts.end(), offsets.begin() + 1);
    std::vector<ChildEvent> by_order(offsets.back());
    std::copy_n(offsets.begin(), counts.size(), counts.begin());

    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.kind == Kind::order) {
            const auto slot = plan.slots[index].first;
            const auto& order = plan.orders[slot];
            if (positions[slot] >= 0) stock.append_order(event, order, replay.depth(), options.raw_units_per_tick,
                projected(order) ? order.initial_quantity : event.quantity);
        } else {
            const auto bid = replay.depth().best(Side::buy), ask = replay.depth().best(Side::sell);
            const auto spread = event.kind == Kind::cancel && bid > 0 && ask >= bid ? ask - bid : -1;
            children(index, [&](auto owner) { by_order[counts[owner]++] = {index, spread}; });
        }
        replay.apply_next();
    }

    auto& consumed = stock.floating[StockColumns::child_qty];
    auto& count = stock.integer[StockColumns::child_trade_count];
    auto& sequences = stock.integer[StockColumns::child_seq];
    // Keep a valid pointer for cursor searches even if every child slice is empty.
    consumed.resize(by_order.size() + 1);
    count.resize(by_order.size() + 1);
    sequences.resize(by_order.size() + 1);
    for (std::size_t owner = 0; owner + 1 < offsets.size(); ++owner) {
        double quantity = 0;
        std::int64_t trades = 0;
        for (auto child = offsets[owner]; child < offsets[owner + 1]; ++child) {
            const auto& item = by_order[child];
            const auto& event = events[item.event];
            quantity += static_cast<double>(event.quantity);
            trades += event.kind == Kind::trade;
            consumed[child] = quantity;
            count[child] = trades;
            sequences[child] = event.sequence;
            if (event.kind == Kind::cancel) {
                stock.append_cancel(owner, event, quantity, item.spread, options.raw_units_per_tick);
            }
        }
    }
    return stock;
}
}  // namespace

CandidateScan visit_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const CandidateOptions& options, const CandidateVisitor& visitor) {
    if (options.wall_limit_ns < 0 || options.wall_limit_ns > nanoseconds_per_day
        || options.event_limit < -1 || options.raw_units_per_tick <= 0 || options.workspace_limit <= 0
        || !std::isfinite(options.quantity_fraction) || !std::isfinite(options.price_limit)) {
        throw std::invalid_argument("invalid opening candidate configuration");
    }
    auto stock = prepare(events, plan, day, options);
    const auto canonical = stock.add_windows(options);
    const auto orders = static_cast<std::int64_t>(stock.side.size());
    const auto cancels = static_cast<std::int64_t>(stock.integer[StockColumns::cancel_owner].size());
    stock.integer[StockColumns::submit_segment].resize(orders, 0);
    stock.integer[StockColumns::cancel_segment].resize(cancels, 0);
    std::array<const std::int64_t*, 15> integer{};
    std::array<const double*, 14> floating{};
    for (std::size_t column = 0; column < integer.size(); ++column) integer[column] = stock.integer[column].data();
    for (std::size_t column = 0; column < floating.size(); ++column) floating[column] = stock.floating[column].data();
    const CandidateStock input{orders, cancels, stock.integer[StockColumns::child_offsets].back(), orders,
        options.event_limit, options.wall_limit_ns, canonical, options.workspace_limit,
        options.quantity_fraction, options.price_limit, integer.data(), floating.data(),
        stock.side.data(), stock.kind.data()};
    CandidateCursor cursor(input);
    CandidateScan result{};
    bool halt = false;
    cursor.pause_after_row = [&] { return halt; };
    while (cursor.cancel < cursor.stop && !halt) {
        CandidateCounts counts{};
        cursor.advance(65536, counts.data(), [&](const CandidateRow& row, std::int64_t) {
            const auto old = integer[StockColumns::cancel_owner][row.cancel];
            CandidateEdge edge{integer[StockColumns::order_id][old], integer[StockColumns::cancel_seq][row.cancel],
                integer[StockColumns::order_id][row.replacement], integer[StockColumns::submit_seq][row.replacement],
                integer[StockColumns::cancel_time][row.cancel], {}, {}, row.flags, row.mode};
            std::copy_n(row.values, edge.values.size(), edge.values.begin());
            if (options.prepare_score_log_inputs) {
                const auto quantity = floating[StockColumns::submit_qty][row.replacement];
                const auto cancelled = floating[StockColumns::cancel_qty][row.cancel];
                const auto residual = floating[StockColumns::remaining_before][row.cancel];
                edge.quantity_log_inputs = {(quantity + 1e-12) / (cancelled + 1e-12),
                    (quantity + 1e-12) / (residual + 1e-12), quantity / (row.flags & 1U ? cancelled : residual)};
            }
            halt = !visitor(edge);
        });
        for (std::size_t i = 0; i < result.counts.size(); ++i) result.counts[i] += counts[i];
    }
    result.exhausted = cursor.cancel == cursor.stop;
    return result;
}

OpeningScores score_opening_edges(std::span<const CandidateEdge> edges, std::span<const std::byte> signature) {
    if (signature.size() != signature_bytes || edges.size() > max_probe_rows) {
        throw std::invalid_argument("opening scoring requires a bounded batch and a typed signature");
    }
#ifdef SZSE344_DEPTH_SVML
    const auto* loops = matching_math_loops();
    if (!loops) throw std::runtime_error("opening scoring requires the frozen NumPy SVML backend");
    Signature spec;
    std::memcpy(&spec, signature.data(), sizeof(spec));
    for (const auto scale : {spec.wall, spec.events, spec.quantity, spec.price, spec.power, spec.marketability}) {
        if (!std::isfinite(scale) || scale <= 0) throw std::invalid_argument("invalid opening score scale");
    }
    for (const auto weight : {spec.wt, spec.wq, spec.wp}) {
        if (!std::isfinite(weight) || weight < 0) throw std::invalid_argument("invalid opening score weight");
    }
    if (spec.sequence < 0 || spec.sequence > 2 || spec.quantity_source < 0 || spec.quantity_source > 2
        || spec.include_price < 0 || spec.include_price > 1) {
        throw std::invalid_argument("opening scoring signature selectors are invalid");
    }
    const auto count = static_cast<std::int64_t>(edges.size());
    OpeningScores output{std::vector<std::array<double, 4>>(count), std::vector<bool>(count)};
    if (!count) return output;
    std::array<std::vector<double>, score_input_columns> input;
    constexpr std::array<std::size_t, score_input_columns> indices{5, 6, 7, 8, 1, 2, 3, 4};
    std::vector<std::int8_t> sequence_lanes(count), price_lanes(count);
    std::vector<std::int64_t> anchors(count), sequence(count), ids(count);
    for (auto& column : input) column.resize(count);
    std::int64_t groups = 0;
    for (std::int64_t row = 0; row < count; ++row) {
        const auto& edge = edges[row];
        if (row == 0 || edges[row - 1].cancel_sequence != edge.cancel_sequence) ++groups;
        anchors[row] = groups - 1;
        sequence[row] = edge.new_order_sequence;
        ids[row] = edge.new_order_id;
        sequence_lanes[row] = edge.mode & 1 ? 1 : 2;
        price_lanes[row] = edge.flags & (1U << 6) ? 1 : 2;
        for (std::size_t column = 0; column < indices.size(); ++column) {
            input[column][row] = edge.values[indices[column]];
        }
        for (std::size_t lane = 0; lane < edge.quantity_log_inputs.size(); ++lane) {
            input[lane + 2][row] = edge.quantity_log_inputs[lane];
        }
    }
    for (std::size_t column = 2; column < 5; ++column) {
        opening_math::depth_log(input[column]);
        for (auto& value : input[column]) value = std::abs(value);
    }
    std::array<const double*, score_input_columns> columns;
    for (std::size_t column = 0; column < columns.size(); ++column) columns[column] = input[column].data();
    std::vector<double> result(count * score_output_columns);
    std::vector<std::int64_t> winner(groups);
    if (pair_score_many_production(count, 1, &spec, columns.data(), price_lanes.data(),
        sequence_lanes.data(), result.data(), loops)
        || pair_local_best(count, groups, anchors.data(), result.data() + 3 * count,
            columns[0], sequence.data(), ids.data(), winner.data(), 0)) {
        throw std::runtime_error(pair_engine_error());
    }
    for (std::int64_t row = 0; row < count; ++row) {
        for (std::int64_t column = 0; column < score_output_columns; ++column) {
            output.components[row][column] = result[column * count + row];
        }
    }
    for (auto row : winner) {
        if (row >= 0) output.winner[row] = true;
    }
    return output;
#else
    throw std::runtime_error("opening scoring requires the frozen NumPy SVML backend");
#endif
}

OpeningPairWinners match_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature) {
    constexpr std::size_t tile_size = 65536;
    OpeningPairWinners result{};
    std::vector<CandidateEdge> buffer;
    buffer.reserve(tile_size);
    const auto flush = [&] {
        if (buffer.empty()) return;
        const auto scored = score_opening_edges(buffer, signature);
        for (std::size_t row = 0; row < buffer.size(); ++row) {
            if (!scored.winner[row]) continue;
            const auto& edge = buffer[row];
            const OpeningPairWinner winner{edge.old_order_id, edge.cancel_sequence, edge.new_order_id,
                edge.new_order_sequence, edge.cancel_timestamp, edge.values[5], scored.components[row]};
            if (result.rows.empty() || result.rows.back().cancel_sequence != edge.cancel_sequence) {
                result.rows.push_back(winner);
            } else {
                auto& previous = result.rows.back();
                if (winner.scores[3] > previous.scores[3]
                    || (winner.scores[3] == previous.scores[3]
                        && std::tie(winner.delta_seconds, winner.new_order_sequence, winner.new_order_id)
                         < std::tie(previous.delta_seconds, previous.new_order_sequence, previous.new_order_id))) {
                    previous = winner;
                }
            }
        }
        buffer.clear();
    };
    options.prepare_score_log_inputs = true;
    const auto scan = visit_opening_candidates(events, plan, day, options, [&](const CandidateEdge& edge) {
        buffer.push_back(edge);
        if (buffer.size() == tile_size) flush();
        return true;
    });
    if (!scan.exhausted) throw std::logic_error("native candidate cursor did not finish");
    flush();
    result.counts = scan.counts;
    return result;
}

}  // namespace szse344
