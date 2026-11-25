#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct CancelLifecycleOptions {
    double wall_seconds;
    double event_scale;
    double book_decay_ticks;
    double marketability_ticks;
    std::int64_t raw_units_per_tick;
};

struct CancelLifecycleSide {
    std::array<double, 7> value, numerator;
    std::array<std::int64_t, 7> observable;
    std::int64_t order_count;
};

struct CancelLifecycleFactors {
    std::int64_t denominator;
    std::array<CancelLifecycleSide, 2> directions;
};

CancelLifecycleFactors opening_cancel_lifecycle_factors(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const CancelLifecycleOptions& options,
    const OpeningOrderScoreSink& scores = {}, const OpeningPrestate* tape = nullptr);

}  // namespace szse344
