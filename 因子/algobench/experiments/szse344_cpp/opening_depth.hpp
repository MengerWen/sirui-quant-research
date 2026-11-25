#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

enum class DepthUnknown : std::size_t {
    dependency, book, lag, adjacency, initial_execution, remainder_cancel, count
};

struct DepthFactor {
    double value;
    double numerator;
    double entropy;
    std::int64_t observable;
    std::array<std::int64_t, static_cast<std::size_t>(DepthUnknown::count)> unknown;
};

struct DepthFactors {
    std::int64_t orders;
    std::array<std::int64_t, 2> side_orders;
    std::array<std::array<DepthFactor, 12>, 2> sides;
};

DepthFactors opening_depth_factors(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    const OpeningPrestate* tape = nullptr);

}  // namespace szse344
