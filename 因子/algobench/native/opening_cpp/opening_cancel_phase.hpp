#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace opening_cpp {

constexpr std::int64_t lag_tick_ns = 10000000;
constexpr std::int64_t age_min_tick = 100, age_max_tick = 1000;

struct PhasePeriodAudit {
    std::int64_t nonempty_phases, nonempty_cycles, cross_cycle_pairs;
};

struct CancelPhaseSide {
    std::array<double, 24> values;
    std::int64_t eligible_orders, cancel_orders, cancel_events, event_pairs, cross_order_pairs;
    double effective_orders;
    std::array<PhasePeriodAudit, 2> periods;
};

struct PhaseEvents {
    std::vector<std::int64_t> lag_ticks, owner;
    std::vector<std::int64_t> order_counts;
};

CancelPhaseSide reduce_phase_events(const PhaseEvents& input, std::int64_t eligible_orders);

extern "C" int opening_cancel_phase_reduce_v1(std::size_t count, const std::int64_t* lag_ns,
    const std::int64_t* owner, std::int64_t eligible_orders, double* values, std::int64_t* audit) noexcept;

}  // namespace opening_cpp
