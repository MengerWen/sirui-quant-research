#include "opening_cancel_phase.hpp"
#include "sse_native.hpp"

#include <stdexcept>
#include <unordered_map>

namespace sse340 {

std::array<CancelPhaseInput, 2> cancel_phase_inputs(const OpeningReplay& replay, const Window& window) {
    std::array<CancelPhaseInput, 2> input;
    struct Eligible {
        Integer time, side, owner = absent;
    };
    std::unordered_map<Integer, Eligible> orders;
    orders.reserve(replay.lifecycle.size());
    for (const auto& life : replay.lifecycle) {
        if (!life.count_eligible || !window.evidence(life.submit_ts)) continue;
        const auto side = replay.events[life.submit_pos].event.side;
        if (side == Side::unknown) throw std::logic_error("cancel phase order direction unknown");
        const auto lane = side == Side::buy ? 0 : 1;
        ++input[lane].eligible_orders;
        orders.emplace(life.order_id, Eligible{life.submit_ts, lane});
    }
    std::array<Integer, 2> next_owner{};
    for (const auto& row : replay.events) {
        const auto& event = row.event;
        if (event.kind != Kind::cancel || !window.evidence(event.ts)) continue;
        const auto found = orders.find(event.order);
        if (found == orders.end()) continue;
        auto& order = found->second;
        const auto age = event.ts - order.time;
        if (age < 0 || age % (second / 100) != 0)
            throw std::invalid_argument("cancel phase lag must be nonnegative and on the 10 ms grid");
        if (age < second || age >= 10 * second) continue;
        if (order.owner == absent) order.owner = next_owner[order.side]++;
        auto& part = input[order.side];
        part.lag_ns.push_back(age);
        part.owner.push_back(order.owner);
    }
    return input;
}

std::array<CancelPhaseSide, 2> opening_cancel_phase(const OpeningReplay& replay, const Window& window) {
    const auto input = cancel_phase_inputs(replay, window);
    std::array<CancelPhaseSide, 2> result;
    for (std::size_t i = 0; i < input.size(); ++i) {
        const auto& part = input[i];
        auto& value = result[i];
        if (opening_cancel_phase_reduce_v1(part.lag_ns.size(), part.lag_ns.data(), part.owner.data(),
            part.eligible_orders, value.values.data(), value.counts.data()))
            throw std::runtime_error("frozen PocketFFT cancel phase reducer failed");
    }
    return result;
}

std::array<std::string, 24> cancel_phase_columns(std::string_view side) {
    constexpr std::array<std::string_view, 7> family{
        "cph01_cancel_phase_kernel_energy",
        "cph02_cancel_phase_cross_cycle_coherence",
        "cph03_cancel_phase_cross_fitted_total_variation",
        "cph04_cancel_phase_kernel_attention_energy",
        "cph05_cancel_phase_cross_order_kernel_energy",
        "cph06_cancel_phase_sharp_kernel_energy",
        "cph07_cancel_phase_cross_order_sharp_kernel_energy"
    };
    constexpr std::array<std::string_view, 7> denominator{"event_pairs", "cross_cycle_pairs",
        "cross_fit_cycles", "all_orders_squared", "cross_order_pairs", "event_pairs", "cross_order_pairs"};
    std::array<std::string, 24> result;
    auto at = result.begin();
    for (std::size_t i = 0; i < family.size(); ++i) {
        for (const auto period : {"500", "1000"}) {
            const auto name = [&](std::string_view kernel) {
                return std::string(family[i]) + "__age_1000_10000ms__period_" + period + "ms__kernel_"
                    + std::string(kernel) + "__den_" + std::string(denominator[i]) + "__win_0930_0935__side_"
                    + std::string(side);
            };
            if (i < 5) {
                *at++ = name("heat_20ms");
                *at++ = name("heat_50ms");
            } else {
                *at++ = name("sharp_20_50ms");
            }
        }
    }
    return result;
}

}  // namespace sse340
