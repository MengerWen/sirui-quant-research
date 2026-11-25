#pragma once

#include "opening_math.hpp"

#include <numeric>
#include <vector>

extern "C" int pair_f40_finite_linear_features(std::int64_t episode, std::int64_t order,
    std::int64_t count, const std::int64_t* const* integers, const double* const* values, const double* parameters,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios, std::int64_t* counts) noexcept;

namespace opening_cpp {

inline std::array<std::int64_t, 2> score_f40_tile(std::int64_t episode, std::int64_t order,
    std::int64_t count, const std::int64_t* const* integers, const double* const* values,
    const double* parameters, std::span<std::int64_t> output_episode, std::span<std::int64_t> output_order,
    std::span<double> bases, std::span<double> ratios, double quantity_scale, const char* failure) {
    std::array<std::int64_t, 2> counts;
    if (pair_f40_finite_linear_features(episode, order, count, integers, values, parameters,
            output_episode.data(), output_order.data(), bases.data(), ratios.data(), counts.data()))
        throw std::runtime_error(failure);
    const auto size = static_cast<std::size_t>(counts[0]);
    opening_math::depth_log(ratios.first(size));
    for (std::size_t i = 0; i < size; ++i)
        bases[i] = (bases[i] - std::abs(ratios[i]) / quantity_scale) / 3.0;
    opening_math::phase_exp(bases.first(size));
    return counts;
}

template<class Weight>
std::vector<std::size_t> largest_blocks_first(std::size_t blocks, const Weight& weight) {
    std::vector<std::size_t> dispatch(blocks);
    std::iota(dispatch.begin(), dispatch.end(), 0);
    std::stable_sort(dispatch.begin(), dispatch.end(), [&](auto a, auto b) { return weight(a) > weight(b); });
    return dispatch;
}

}  // namespace opening_cpp
