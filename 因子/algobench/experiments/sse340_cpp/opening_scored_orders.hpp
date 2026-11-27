#pragma once

#include "opening_aggressive.hpp"
#include "opening_cancel_lifecycle.hpp"
#include "opening_chains.hpp"
#include "opening_f40_matching.hpp"
#include "opening_response_templates.hpp"
#include "opening_scope.hpp"
#include "opening_window_states.hpp"
#include "page_stock_stream.hpp"

#include <bitset>

namespace sse340 {

struct OpeningScoreParameters {
    OpeningRepostOptions repost;
    OpeningResponseOptions response;
    OpeningChainOptions chain;
    CancelLifecycleOptions cancellation;
    AggressiveOptions aggressive;
    F40CandidateOptions f40;
    double f40_episode_seconds, f40_length;
    Integer f40_episode_events, f40_horizon_ns;
    std::array<OpeningBboOptions, 2> bbo;
    TemplateOptions templates;
    OpeningContextOptions context;
    double lambda_rv, depletion_scale;
};

// Load once per stream and share the immutable parameter index across workers.
class OpeningRuntime {
public:
    explicit OpeningRuntime(const char* path, std::string_view authorized_sha256 = {});
    OpeningScoreParameters resolve(std::string_view code, std::string_view date) const;
    std::string_view sha256() const;

private:
    struct Data;
    std::shared_ptr<const Data> data_;
};

std::string opening_date(Integer midnight);

struct OpeningGraphAdmission {
    Integer maximum_bytes;
    using Work = std::function<void(Integer, const OpeningGraphResize&)>;
    std::function<void(Integer, const Work&)> run;
    bool compact_overlap = false;
};

struct OpeningMatchingProfile {
    Integer f40_initial_bytes{}, f42_initial_bytes{};
    std::uint64_t overlap_ns{}, f42_exposed_ns{}, repost_ns{};
    OpeningBboDiagnostics bbo;
    OpeningBboGraphPlan::Source f42_plan_source{};
    unsigned f42_resize_denials{};
};

struct OpeningScoreResources {
    Integer graph_budget_bytes = default_graph_bytes;
    OpeningWorkerSlots* idle_slots = nullptr;
    StreamTimings* timings = nullptr;
    Integer expected_raw_rows = -1;
    // 调度器已占用此工位，不再从 idle_slots 扣除。
    bool reserved_f40_worker = false;
};

struct OpeningScoredOrder {
    Integer id{};
    Side side{};
    std::array<double, opening_base_ids.size()> values{};
    std::bitset<opening_base_ids.size()> observed;
};

struct MechanismRow {
    std::array<double, 4> family{};
    std::bitset<4> observed;
    double strength() const;
};

std::vector<MechanismRow> opening_mechanisms(std::span<const OpeningScoredOrder> orders);

struct OpeningMatchingCounts {
    Integer retreats{}, pair_winners{}, chain_edges{}, chain_components{}, chain_paths{};
    OpeningCandidateCounts pair_candidates;
    Integer f40_episodes{}, f40_eligible{}, f40_positive{}, f40_matches{}, f40_paths{}, f40_max_component_edges{};
    std::array<Integer, 2> bbo_edges{}, bbo_matches{};
    Integer bbo_moves{}, template_assignments{}, template_actions{}, aggressive_orders{}, aggressive_clusters{};
    Integer censored_nodes{};
    double positive_count_numerator{}, censored_positive_count_numerator{};
};

struct OpeningTemplateWinner {
    Integer owner;
    std::size_t factor, lifecycle_slot;
    TemplateEvidence evidence;
};

struct OpeningF40Edge {
    Integer episode_id, replacement_order_id;
    double weight;
    Integer episode_end_seq, replacement_submit_seq, source_order_id;
};

struct OpeningF63Evidence {
    Integer order_id;
    Side side;
    double old_context, new_context, old_marketability, new_marketability;
    bool coverage, near_touch;
    double signed_gap_ticks;
};

struct OpeningScoredStock {
    std::array<double, opening_old_columns.size()> values;
    std::vector<OpeningScoredOrder> orders;
    std::vector<MechanismRow> mechanisms;
    std::vector<OpeningTemplateWinner> template_winners;
    std::vector<OpeningF40Edge> f40_edges;
    std::vector<OpeningF63Evidence> f63_evidence;
    OpeningMatchingCounts matching;
};

// 生产面板只消费列值，逐单审计仍通过 opening_scored_orders 入口生成。
std::array<double, opening_old_columns.size()> opening_factor_values(const OpeningReplay&, const Window&,
    const OpeningScoreParameters&, const OpeningScoreResources&, const OpeningGraphAdmission*);
std::array<double, opening_old_columns.size()> opening_factor_values(const OpeningReplay&, const Window&,
    const OpeningScoreParameters&, const OpeningScoreResources&, const OpeningGraphAdmission*, OpeningMatchingProfile*);

OpeningScoredStock opening_scored_orders(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& parameters, const OpeningScoreResources& resources = {});
OpeningScoredStock opening_scored_orders_admitted(const OpeningReplay&, const Window&,
    const OpeningScoreParameters&, const OpeningScoreResources&, const OpeningGraphAdmission&);
OpeningScoredStock opening_scored_orders_admitted(const OpeningReplay&, const Window&,
    const OpeningScoreParameters&, const OpeningScoreResources&, const OpeningGraphAdmission&,
    std::uint64_t& matching_overlap_ns, OpeningBboDiagnostics* = nullptr);

}  // namespace sse340
