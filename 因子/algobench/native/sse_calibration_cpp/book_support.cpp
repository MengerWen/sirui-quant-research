#include "calibration.hpp"
#include "opening_window_states.hpp"
#include "../kernels/response_pruning/causal_window.hpp"
#include "../opening_cpp/opening_math.hpp"

#include <deque>

namespace sse_calibration {
namespace {

Values rolling_energy(const StockDay& day) {
    sse340::OpeningPricePath path{};
    sse340::opening_window_states(day.replay, day.window, day.tick, 1.0, &path);
    Values result;
    std::array<double, 32> squares;
    for (std::size_t i = 0; i + squares.size() <= path.returns.size(); ++i) {
        const auto observed = std::span(path.return_observed).subspan(i, squares.size());
        if (!std::ranges::all_of(observed, std::identity{})) continue;
        std::ranges::transform(std::span(path.returns).subspan(i, squares.size()), squares.begin(),
            [](double value) { return value * value; });
        result.push_back(opening_cpp::opening_math::numpy_pairwise_sum(squares) / squares.size());
    }
    return result;
}

Values depletion(const StockDay& day, const Evaluation& eval, const Scales& scales,
                 sse340::OpeningWorkerSlots* idle_slots) {
    using namespace sse340;
    struct Row {
        const OpeningEventState* state;
        Integer time, seq, position;
        std::array<double, 2> strength{};
    };
    std::vector<Row> rows;
    for (const auto& state : opening_event_states(*eval.prestate)) {
        const auto& event = state.event->event;
        if (!day.window.evidence(event.ts)) continue;
        if (!rows.empty() && (event.ts < rows.back().time || event.seq < rows.back().seq))
            throw std::invalid_argument("P03 requires causal timestamp and sequence order");
        rows.push_back({&state, event.ts, event.seq, state.action->event_pos});
    }
    if (rows.size() < 2) return {};
    std::size_t index = 0;
    visit_opening_impacts(day.replay, day.window, [&](const OpeningImpact& impact) {
        while (index < rows.size() && rows[index].position < impact.event_position) ++index;
        if (index == rows.size() || rows[index].position != impact.event_position) return;
        const auto& x = impact.values;
        auto& strength = rows[index].strength[impact.response_side == Side::buy ? 0 : 1];
        strength = std::max({strength, x[4], x[5], x[1], x[8]});
    }, eval.prestate.get());
    std::array<Values, 2> results;
    OpeningWorkerLease slots(rows.size() >= 32'768 ? idle_slots : nullptr, 1);
    opening_cpp::score_opening_blocks(2, slots, 1, [&](int, std::size_t side) {
        auto& result = results[side];
        const auto target_side = side == 0 ? Side::buy : Side::sell;
        const auto depth = [&](std::size_t i) {
            return static_cast<double>(opening_top_quantity(rows[i].state->action->before.sides[side]));
        };
        std::deque<std::pair<std::size_t, double>> best;
        std::deque<std::pair<std::size_t, double>> minimum;
        std::size_t scan = 0, depth_scan = 0;
        for (std::size_t i = 0; i + 1 < rows.size(); ++i) {
            const auto& target = rows[i];
            const auto& state = *target.state;
            if (state.event->event.kind != Kind::order || state.order->side != target_side) continue;
            const auto cutoff = target.time - opening_pair_window_ns;
            const auto [first, last] = algobench::response_pruning::causal_window_v1(
                rows.begin() + scan, rows.begin() + i, cutoff, target.time - 1,
                INT64_MIN, target.seq, [](const Row& row) { return row.time; },
                [](const Row& row) { return row.seq; });
            scan = first - rows.begin();
            const auto stop = static_cast<std::size_t>(last - rows.begin());
            for (; scan < stop; ++scan) {
                const auto& source = rows[scan];
                if (!(source.strength[side] > 0)) continue;
                const auto priority = std::log(source.strength[side]) + .5 *
                    (static_cast<double>(source.time - rows.front().time) / 1e9 / scales.wall
                    + static_cast<double>(source.seq - rows.front().seq) / scales.events);
                while (!best.empty() && best.back().second < priority) best.pop_back();
                while (!best.empty() && best.back().second == priority
                    && std::tie(rows[best.back().first].time, rows[best.back().first].seq)
                        < std::tie(source.time, source.seq)) best.pop_back();
                best.emplace_back(scan, priority);
            }
            while (!best.empty() && rows[best.front().first].time < cutoff) best.pop_front();
            if (best.empty() || !state.action->reference_complete) continue;
            const auto shock = best.front().first;
            // Both ends of [shock + 1, i + 1) move forward. The winning
            // impact deque stores sources in increasing input position.
            while (!minimum.empty() && minimum.front().first <= shock) minimum.pop_front();
            depth_scan = std::max(depth_scan, shock + 1);
            for (; depth_scan <= i; ++depth_scan) {
                const auto observed = depth(depth_scan);
                while (!minimum.empty() && minimum.back().second > observed) minimum.pop_back();
                minimum.emplace_back(depth_scan, observed);
            }
            const auto value = depth(shock) - minimum.front().second;
            if (value > 0) result.push_back(value);
        }
    });
    results[0].insert(results[0].end(), results[1].begin(), results[1].end());
    return std::move(results[0]);
}

}  // namespace

void collect_book_support(Observations& out, const StockDay& day, const Evaluation& eval, const Scales& scales,
                          sse340::OpeningWorkerSlots* idle_slots) {
    auto& best_depth = out.at("f85.two_sided_best_depth");
    for (const auto* state : sse340::opening_submit_states(*eval.prestate)) {
        const auto& action = *state->action;
        if (!day.window.evidence(action.ts) || !action.reference_complete) continue;
        best_depth.push_back(static_cast<double>(action.before.sides[0].levels[0].quantity)
            + static_cast<double>(action.before.sides[1].levels[0].quantity));
    }
    out["lambda_RV.v32"] = rolling_energy(day);
    out["p03.depletion"] = depletion(day, eval, scales, idle_slots);
}

}  // namespace sse_calibration
