#pragma once

#include "opening_candidates.hpp"

namespace sse340 {

inline constexpr std::array opening_chain_ids{
    "f28_liqswitch_c", "f29_softrun_c", "f30_longrun_c", "f31_hcrun_c",
    "f32_reprice_c", "f33_bbofollow_c", "f34_queueopt_c", "f35_costsave_c",
    "f36_escalate_c", "f37_complete_c", "f38_adaptive_c", "f51_revcycle_c"};

struct OpeningChainOptions {
    double incident_scale, length_scale, bottleneck_threshold;
    double price_scale, queue_scale, bbo_scale, marketability_gain_scale;
    Integer horizon_ns = opening_pair_window_ns;
};

struct OpeningChainFactors {
    OpeningFactorReduction<opening_chain_ids.size()> factors;
    Integer components{}, valid_paths{}, edges{};
};

OpeningChainFactors opening_chain_factors(const OpeningCandidateStock& stock, std::span<const OpeningChainLink> links,
    const OpeningPairOptions& pair, const OpeningChainOptions& options, const OpeningOrderScoreSink& scores = {},
    const OpeningOrderScoreSink& reactive = {});

}  // namespace sse340
