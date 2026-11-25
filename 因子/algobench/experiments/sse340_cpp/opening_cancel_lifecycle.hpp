#pragma once

#include "sse_opening_replay.hpp"

#include <array>

namespace sse340 {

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

CancelLifecycleFactors opening_cancel_lifecycle_factors(const OpeningReplay& replay, const Window& window, const CancelLifecycleOptions& options,
    const OpeningOrderScoreSink& scores = {}, const struct OpeningPrestate* shared = nullptr);

}  // namespace sse340
