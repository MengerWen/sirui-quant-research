#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct PhasePeriodAudit {
    std::int64_t nonempty_phases, nonempty_cycles, cross_cycle_pairs;
};

struct CancelPhaseSide {
    std::array<double, 24> values;
    std::int64_t eligible_orders, cancel_orders, cancel_events, event_pairs, cross_order_pairs;
    double effective_orders;
    std::array<PhasePeriodAudit, 2> periods;
};

std::array<CancelPhaseSide, 2> opening_cancel_phase(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day);

}  // namespace szse344
