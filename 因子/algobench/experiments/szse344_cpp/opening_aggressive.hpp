#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct AggressiveDirection {
    std::array<double, 2> value, numerator;
    std::array<std::int64_t, 2> observable;
    std::int64_t orders;
};

struct OpeningAggressiveFactors {
    std::int64_t denominator, aggressive_orders, clusters;
    std::array<AggressiveDirection, 2> directions;
    std::int64_t censored_nodes;
    double positive_count_numerator, censored_positive_count_numerator;
};

struct AggressiveOptions {
    double wall_scale, event_scale, quantity_scale, depth_scale, state_scale, length_scale;
};

OpeningAggressiveFactors opening_aggressive_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const AggressiveOptions& options, const OpeningOrderScoreSink& scores = {},
    const OpeningPrestate* tape = nullptr);

}  // namespace szse344
