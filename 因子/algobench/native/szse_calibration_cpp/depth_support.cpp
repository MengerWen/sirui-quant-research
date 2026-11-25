#include "calibration.hpp"
#include "../opening_cpp/opening_math.hpp"
#include "../kernels/response_pruning/causal_window.hpp"

// The existing top-five and impact tape owns the observable event axis.
#include "../../experiments/szse344_cpp/opening_impacts.cpp"

namespace szse_calibration {
namespace {
struct Quote {
    std::int64_t timestamp;
    double micro, spread;
};

Quote post_quote(const szse344::DepthState& book, std::int64_t timestamp) {
    const auto nan = std::numeric_limits<double>::quiet_NaN();
    if (book.bids.empty() || book.asks.empty()) return {timestamp, nan, nan};
    const auto [bid, bid_qty] = *book.bids.begin();
    const auto [ask, ask_qty] = *book.asks.begin();
    if (bid <= 0 || ask <= bid) return {timestamp, nan, nan};
    const auto spread = static_cast<double>(ask) - static_cast<double>(bid);
    const auto total = static_cast<double>(bid_qty) + static_cast<double>(ask_qty);
    return {timestamp, static_cast<double>(bid) + spread * static_cast<double>(bid_qty) / total, spread};
}

Values rolling_energy(const StockDay& day, const szse344::OpeningPrestate& tape) {
    std::vector<Quote> rows;
    rows.reserve(tape.snapshots.size());
    szse344::OpeningReplay replay(day.events, day.replay, day.midnight);
    std::size_t observed = 0;
    for (std::size_t position = 0; position < day.events.size(); ++position) {
        replay.apply_next();
        if (observed < tape.snapshots.size() && tape.snapshots[observed].event == position) {
            rows.push_back(post_quote(replay.depth(), day.events[position].timestamp));
            ++observed;
        }
    }
    std::stable_sort(rows.begin(), rows.end(), [](const Quote& a, const Quote& b) { return a.timestamp < b.timestamp; });
    const auto nan = std::numeric_limits<double>::quiet_NaN();
    std::array<double, 299> squares;
    squares.fill(nan);
    std::size_t current = 0;
    double previous = nan;
    for (std::size_t i = 0; i < 300; ++i) {
        const auto timestamp = day.midnight + opening + static_cast<std::int64_t>(i) * second;
        while (current < rows.size() && rows[current].timestamp <= timestamp) ++current;
        if (!current || timestamp - rows[current - 1].timestamp > second) {
            previous = nan;
            continue;
        }
        const auto& row = rows[current - 1];
        if (i && std::isfinite(previous) && std::isfinite(row.micro)) {
            const auto change = (row.micro - previous) / std::max(row.spread, static_cast<double>(day.tick));
            squares[i - 1] = change * change;
        }
        previous = row.micro;
    }
    Values result;
    for (std::size_t i = 0; i + 32 <= squares.size(); ++i) {
        const auto values = std::span(squares).subspan(i, 32);
        if (std::all_of(values.begin(), values.end(), [](double value) { return std::isfinite(value); }))
            result.push_back(opening_cpp::opening_math::numpy_pairwise_sum(values) / 32);
    }
    return result;
}

Values depth_depletion(const StockDay& day, const Scales& scales, const szse344::OpeningPrestate& tape) {
    const auto& rows = tape.snapshots;
    if (rows.size() < 2) return {};
    const auto event = [&](std::size_t pos) -> const szse344::Event& { return day.events[rows[pos].event]; };
    for (std::size_t pos = 1; pos < rows.size(); ++pos)
        if (event(pos).timestamp < event(pos - 1).timestamp || event(pos).sequence < event(pos - 1).sequence)
            throw std::invalid_argument("P03 requires nondecreasing event time and sequence");
    std::array<Values, 2> strengths{Values(rows.size()), Values(rows.size())};
    std::size_t row = 0;
    szse344::visit_opening_impacts(day.events, day.replay, day.midnight, [&](const auto& impact) {
        const auto side = impact.response_side == szse344::Side::buy ? 0 : 1;
        if (row >= rows.size() || impact.event_position != static_cast<std::int64_t>(rows[row].event))
            throw std::logic_error("P03 impact differs from the observable event axis");
        const auto& x = impact.values;
        strengths[side][row] = std::max({x[4], x[5], x[1], x[8]});
        if (side == 1) ++row;
    }, &tape);
    Values result;
    for (std::size_t side = 0; side < strengths.size(); ++side) {
        const auto depth = [&](std::size_t position) {
            return static_cast<double>(side == 0 ? rows[position].bid.top_quantity : rows[position].ask.top_quantity);
        };
        const auto width = std::bit_ceil(rows.size());
        Values tree(width * 2, std::numeric_limits<double>::infinity());
        for (std::size_t i = 0; i < rows.size(); ++i) tree[width + i] = depth(i);
        for (auto i = width - 1; i > 0; --i) tree[i] = std::min(tree[i * 2], tree[i * 2 + 1]);
        const auto range_minimum = [&](std::size_t first, std::size_t last) {
            auto minimum = std::numeric_limits<double>::infinity();
            for (first += width, last += width; first < last; first /= 2, last /= 2) {
                if (first & 1) minimum = std::min(minimum, tree[first++]);
                if (last & 1) minimum = std::min(minimum, tree[--last]);
            }
            return minimum;
        };
        std::size_t scan = 0;
        std::deque<std::pair<std::size_t, double>> queue;
        for (std::size_t pos = 0; pos + 1 < rows.size(); ++pos) {
            const auto& target = event(pos);
            const auto& order = day.replay.orders[day.replay.slots[rows[pos].event].first];
            if (target.kind != szse344::Kind::order || (order.side == szse344::Side::buy) != (side == 0)) continue;
            const auto [first, last] = algobench::response_pruning::causal_window_v1(
                rows.begin() + scan, rows.begin() + pos, target.timestamp - horizon, target.timestamp - 1,
                INT64_MIN, target.sequence,
                [&](const auto& row) { return day.events[row.event].timestamp; },
                [&](const auto& row) { return day.events[row.event].sequence; });
            scan = first - rows.begin();
            const auto stop = static_cast<std::size_t>(last - rows.begin());
            while (scan < stop) {
                const auto strength = strengths[side][scan];
                if (strength > 0) {
                    const auto priority = std::log(strength) + .5 *
                        (static_cast<double>(event(scan).timestamp - event(0).timestamp) / 1e9 / scales.wall
                         + static_cast<double>(event(scan).sequence - event(0).sequence) / scales.events);
                    while (!queue.empty() && (queue.back().second < priority
                        || (queue.back().second == priority &&
                            std::tie(event(queue.back().first).timestamp, event(queue.back().first).sequence)
                            < std::tie(event(scan).timestamp, event(scan).sequence)))) queue.pop_back();
                    queue.emplace_back(scan, priority);
                }
                ++scan;
            }
            while (!queue.empty() && event(queue.front().first).timestamp < target.timestamp - horizon)
                queue.pop_front();
            if (queue.empty() || (order.type != szse344::OrderType::market && depth(pos) <= 0)) continue;
            const auto shock = queue.front().first;
            const auto depletion = depth(shock) - range_minimum(shock + 1, pos + 1);
            if (depletion > 0) result.push_back(depletion);
        }
    }
    return result;
}
}  // namespace

void collect_book_support(Observations& result, const StockDay& day, const Scales& scales,
                          const szse344::OpeningPrestate& tape) {
    auto& depth = result.at("f85.two_sided_best_depth");
    for (const auto& row : tape.snapshots) {
        if (day.events[row.event].kind != szse344::Kind::order) continue;
        depth.push_back(static_cast<double>(row.bid.quantity) + static_cast<double>(row.ask.quantity));
    }
    result["lambda_RV.v32"] = rolling_energy(day, tape);
    result["p03.depletion"] = depth_depletion(day, scales, tape);
}
}  // namespace szse_calibration
