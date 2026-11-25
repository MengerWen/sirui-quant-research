#pragma once

#include "opening_math.hpp"

namespace opening_cpp {

template<class Options>
auto cancel_lifecycle_horizons(const Options& options) {
    const auto horizon = [](double scale) { return static_cast<std::int64_t>(scale * -std::log(0.01) * 1e9); };
    const auto ordinary = horizon(options.wall_seconds);
    return std::array{ordinary, ordinary, horizon(1.0), horizon(3.0), ordinary, ordinary, ordinary};
}

template<class Options>
double cancel_lifecycle_exponent(double wall, double gap, const Options& options) {
    return -0.5 * (wall / options.wall_seconds + std::max(gap - 1.0, 0.0) / options.event_scale);
}

}  // namespace opening_cpp
