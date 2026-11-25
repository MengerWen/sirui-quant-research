#pragma once

#include "opening_candidates.hpp"
#include "opening_impacts.hpp"

namespace szse344 {

inline constexpr std::array opening_template_columns{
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
    double wall, events, price, marketability;
    std::int64_t horizon_ns, memory_limit;
};

struct TemplateOrder {
    std::int64_t id, timestamp;
    Side side;
};

struct TemplateAction {
    std::size_t position;
    std::int64_t id, old_id, timestamp, sequence, old_submit_sequence, old_terminal_sequence;
    Side side;
    bool replacement, market;
    double quality, old_price, new_price, new_ahead, chase, active_priority, retreat;
};

struct TemplateActions {
    std::vector<TemplateOrder> orders;
    std::vector<TemplateAction> actions;
};

// The seed can only be consumed with the same live prepared stock and scan settings.
struct OpeningTemplateActionSeed {
    enum Review : std::uint8_t {
        close_scores = 1, quantity_boundary = 2, scalar_disagreement = 4
    };
    struct Selection {
        std::int64_t replacement = -1;
        double delta_time = 0.0;
        std::uint8_t review = 0;
    };

    std::int64_t memory_limit = 0;
    const OpeningCandidateStock* stock = nullptr;
    CandidateOptions candidates{};
    std::vector<std::byte> signature{};
    std::vector<Selection> selections{};
};

TemplateActions opening_template_actions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions candidates, std::span<const std::byte> signature, const TemplateOptions& options,
    const OpeningCandidateStock* prepared = nullptr, std::counting_semaphore<16>* idle_slots = nullptr,
    const OpeningTemplateActionSeed* template_seed = nullptr);

struct TemplateEvidence {
    std::int64_t event_sequence = -1, action_sequence = -1, old_id = -1;
    double strength = 0.0, score = 0.0;
    TemplateProfile profile{};
};

using TemplateEvidenceSink = std::function<void(std::int64_t order_id, std::size_t factor, const TemplateEvidence&)>;

struct TemplateTelemetry {
    std::int64_t event_assignments, actions;
    std::array<std::int64_t, opening_template_columns.size()> nonzero;
};

TemplateTelemetry opening_response_templates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions candidates, std::span<const std::byte> signature, const TemplateOptions& options,
    const OpeningOrderScoreSink& scores, const TemplateEvidenceSink& evidence = {},
    const OpeningCandidateStock* prepared = nullptr, const OpeningPrestate* tape = nullptr,
    std::counting_semaphore<16>* idle_slots = nullptr, const OpeningTemplateActionSeed* template_seed = nullptr);

}  // namespace szse344
