#pragma once

#include "../kernels/bbo_sweep/bbo_sweep.hpp"

#include <array>
#include <cstdint>

namespace opening_cpp {

class OpeningBboWindow {
public:
    using QuoteWindow = algobench::bbo_sweep::QuoteWindow;
    using AmplitudeBounds = algobench::bbo_sweep::AmplitudeBounds;

    static QuoteWindow clip_times(std::span<const std::int64_t> times, QuoteWindow window,
        std::int64_t submitted, std::int64_t terminal) {
        auto [first, last] = window;
        const auto begin = times.begin();
        if (first < last && times[first] <= submitted)
            first = std::upper_bound(begin + first, begin + last, submitted) - begin;
        if (first < last && times[last - 1] > terminal)
            last = std::upper_bound(begin + first, begin + last, terminal) - begin;
        return {first, last};
    }

    template<class Power>
    static double decay_argument(std::int64_t elapsed_ns, std::int64_t sequence_gap,
        double wall_scale, double event_scale, double exponent, const Power& power) {
        const auto wall = static_cast<double>(elapsed_ns) / 1e9;
        const auto gap = static_cast<double>(sequence_gap);
        return -0.5 * power(wall / wall_scale, exponent) - 0.5 * power(gap / event_scale, exponent);
    }

    template<class LowerBound>
    static bool covered(QuoteWindow window, const std::array<double, 2>& amplitude, const LowerBound& lower) {
        return algobench::bbo_sweep::defeats_window_v1(window, std::max(amplitude[0], amplitude[1]), lower);
    }

    static double upper_bound(const AmplitudeBounds& bounds, const std::array<double, 2>& amplitude,
        std::size_t kind) {
        return bounds.maximum[kind] * amplitude[kind];
    }
};

}  // namespace opening_cpp
