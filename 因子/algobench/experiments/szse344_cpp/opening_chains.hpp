#pragma once

#include "opening_candidates.hpp"

namespace szse344 {

struct ChainDirection {
    std::array<double, 13> value, numerator;
    std::array<std::int64_t, 13> observable;
    std::int64_t orders;
};

struct OpeningChainFactors {
    std::int64_t denominator, components, valid_paths, edges;
    std::array<ChainDirection, 2> directions;
};

struct ChainOptions {
    double incident_scale, length_scale, bottleneck_threshold;
    std::int64_t horizon_ns;
    double price_scale, queue_scale, bbo_scale, marketability_gain_scale;
};

OpeningChainFactors opening_chain_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningPairWinners& winners, const ChainOptions& options,
    const OpeningOrderScoreSink& scores = {});

}  // namespace szse344
