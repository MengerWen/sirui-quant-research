#pragma once

#include "opening_candidates.hpp"

namespace sse340 {

inline constexpr std::array opening_template_ids{
    "f42_bq_own_eventmatch_c", "f42_bq_opp_eventmatch_c", "f43_qdformal_eventmatch_c",
    "f44_deplete_eventmatch_c", "f45_spread_nar_eventmatch_c", "f45_spread_wid_eventmatch_c",
    "f46_imbflip_eventmatch_c", "f47_voljump_eventmatch_c",
    "f66_algo_ofi8_align_eventmatch_c", "f67_algo_ofi8_oppose_eventmatch_c",
    "f68_algo_ofi32_align_eventmatch_c", "f69_algo_ofi32_oppose_eventmatch_c",
    "f70_algo_tradeflow8_align_eventmatch_c", "f71_algo_tradeflow8_oppose_eventmatch_c",
    "f76_algo_trend8_align_eventmatch_c", "f77_algo_trend8_oppose_eventmatch_c",
    "f78_algo_trend32_align_eventmatch_c", "f79_algo_trend32_oppose_eventmatch_c",
    "f81_algo_recent_jump_eventmatch_c", "f42_bq_own_targetrepair_c", "f42_bq_opp_targetrepair_c"};

struct TemplateOptions {
    double wall_scale, event_scale, quantity_scale, price_scale, marketability_scale;
    Integer horizon_ns = opening_pair_window_ns;
    bool active_priority_only = false;
};

struct TemplateAction {
    std::size_t owner;
    Integer order_id, old_id, timestamp, sequence, old_submit_sequence, old_terminal_sequence;
    Side side;
    bool replacement;
    double quality, old_price, new_price, new_ahead, chase, active, active_priority, retreat;
    double pair_seconds, pair_events, quantity, remaining, residual_log_distance;
};

struct TemplateEvidence {
    TemplateEvent event;
    TemplateAction action;
    TemplateProfile profile;
    double strength, score;
};

using TemplateEvidenceSink = std::function<void(Integer, std::size_t, const TemplateEvidence&)>;

struct TemplateTelemetry {
    Integer event_assignments{}, actions{};
    std::array<Integer, opening_template_ids.size()> nonzero{};
    OpeningFactorReduction<opening_template_ids.size()> factors;
};

std::vector<TemplateAction> opening_template_actions(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const TemplateOptions& options);

TemplateTelemetry opening_response_templates(const OpeningReplay& replay, const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const TemplateOptions& options, const OpeningOrderScoreSink& scores = {},
    const TemplateEvidenceSink& evidence = {}, const OpeningPrestate* shared = nullptr);
TemplateTelemetry opening_response_templates_from_pairs(const OpeningReplay& replay, const OpeningCandidateStock& stock,
    std::span<const OpeningPairWinner> residual_winners, const TemplateOptions& options,
    const OpeningOrderScoreSink& scores, const TemplateEvidenceSink& evidence, const OpeningPrestate* shared);

}  // namespace sse340
