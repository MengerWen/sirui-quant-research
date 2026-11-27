#pragma once

#include "opening_impacts.hpp"
#include "opening_matching_resources.hpp"
#include "page_stock_stream.hpp"

namespace sse340 {

inline constexpr Integer opening_pair_window_ns = 3'110'000'000;
inline constexpr double opening_missing = std::numeric_limits<double>::quiet_NaN();

struct OpeningPairOptions {
    double wall_scale, event_scale, quantity_scale, price_scale, marketability_scale;
    double power = 1.0, time_weight = 1.0, quantity_weight = 1.0, price_weight = 1.0;
    double quantity_gate = 0.10, limit_price_gate = std::numeric_limits<double>::infinity();
    Integer candidate_window_ns = opening_pair_window_ns;
    Integer horizon_ns = opening_pair_window_ns;
};

struct OpeningCandidateOrder {
    const Lifecycle* life;
    const PublicOrder* order;
    const ActionState* prestate;
    Side side;
    bool marketable;
};

struct OpeningRetreat {
    std::size_t owner;
    Integer sequence, timestamp, quantity, remaining;
    const ActionState* prestate;
};

// This stock owns its index columns and borrows the immutable replay.
struct OpeningCandidateStock {
    Window window;
    std::vector<OpeningCandidateOrder> orders;
    std::vector<OpeningRetreat> retreats;
    std::array<std::vector<std::size_t>, 2> replacement_axes;
    std::span<const OpeningEventState> event_states;
    std::span<const PublicEvent> events;
    std::span<const Child> children;
    std::shared_ptr<const OpeningPrestate> owned_prestate;
};

struct OpeningCandidate {
    std::size_t retreat, replacement;
    double seconds, events, directed, price_distance, adverse_gap;
    double cancelled_distance, residual_distance, best_distance;
};

struct OpeningCandidateCounts {
    Integer window{}, admitted{}, cancel_first{}, replacement_first{};
    Integer special_positive_gap_edges{};
};

using OpeningCandidateVisitor = std::function<void(const OpeningCandidate&)>;

OpeningCandidateStock prepare_opening_candidate_stock(const OpeningReplay& replay, const Window& window,
    const OpeningPrestate* shared = nullptr);
OpeningCandidateCounts visit_opening_candidates(const OpeningCandidateStock& stock, const OpeningPairOptions& options,
    const OpeningCandidateVisitor& visitor);

enum class OpeningPairSequence { both, cancel_first, replacement_first };
enum class OpeningPairQuantity { either, cancelled, residual };

struct OpeningMatchOptions {
    OpeningPairSequence sequence = OpeningPairSequence::both;
    OpeningPairQuantity quantity = OpeningPairQuantity::either;
    bool price = true, displayed_only = false, quantity_screen = false;
};

struct OpeningPairWinner {
    OpeningCandidate candidate;
    double score, time, quantity, price;
};

using OpeningPairTransform = std::function<double(const OpeningCandidate&, double)>;

std::vector<OpeningPairWinner> match_opening_candidates(const OpeningCandidateStock& stock,
    const OpeningPairOptions& options, const OpeningMatchOptions& match = {},
    const OpeningPairTransform& transform = {}, OpeningCandidateCounts* telemetry = nullptr);

struct OpeningResponseIndex;
struct OpeningResponseOptions {
    double wall_scale, event_scale, marketability_scale, price_scale;
    double quantity_reduction_scale, queue_improvement_scale;
    double power = 1.0, no_shock_score = 0.0;
    Integer horizon_ns = opening_pair_window_ns;
    Integer lookback_ns = opening_pair_window_ns;
    bool active_priority_only = false;
};

struct OpeningResponseEvidence {
    Integer sequence = absent;
    std::int32_t rule = -1;
    double score = 0.0;
};

// The last six values respectively represent F43, F44, F45 narrowing and
// widening, F46, and F47. BBO response moves are exposed by opening_bbo_moves.
struct OpeningChainLink {
    OpeningPairWinner winner;
    std::array<OpeningResponseEvidence, 6> responses;
    double unified_response;
};

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(
    const OpeningReplay& replay, const Window& window, const OpeningPrestate* shared = nullptr);
std::vector<OpeningChainLink> complete_opening_chain_links(const OpeningCandidateStock& stock,
    std::span<const OpeningPairWinner> winners, const OpeningResponseIndex& index, const OpeningResponseOptions& options);

template<std::size_t N>
struct OpeningFactorReduction {
    Integer denominator{};
    std::array<Integer, 2> orders{};
    std::array<std::array<double, N>, 2> values{}, numerators{};
    std::array<std::array<Integer, N>, 2> observed{};
};

inline constexpr std::array opening_repost_ids{
    "f10_repost_cf_c", "f10_repost_rf_c", "f10_repost_both_c", "f11_urgentrep_c",
    "f12_residrep_c", "f13_refresh_c", "f14_pricesave_c", "f15_aggrep_c",
    "f16_queueimp_same_c", "f16_priceprio_c", "f16_frontkeep_c", "f16_priorityworse_c", "f19_c2mkt_c"};

inline constexpr std::array opening_impact_response_ids{
    "f43_qdformal_c", "f44_deplete_c", "f45_spread_nar_c", "f45_spread_wid_c",
    "f46_imbflip_c", "f47_voljump_c"};

struct OpeningRepostOptions {
    OpeningPairOptions pair;
    double same_level_scale, price_scale, queue_scale;
};

using OpeningPairEvidenceSink = std::function<void(std::size_t, const OpeningPairWinner&)>;
using OpeningImpactEvidenceSink = std::function<void(std::size_t, const OpeningPairWinner&, const OpeningResponseEvidence&)>;

struct OpeningRepostPairWinners {
    OpeningCandidateCounts counts;
    std::vector<OpeningPairWinner> chain, templates, retreat;
};

OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& scores = {},
    const OpeningPairEvidenceSink& evidence = {});
OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& scores, const OpeningPairEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers = nullptr);
OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& scores, const OpeningPairEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers, const std::function<void(int)>& initial_workers);
OpeningRepostPairWinners score_opening_reposts_and_pairs(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& scores,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes);
OpeningRepostPairWinners score_opening_reposts_and_impacts(const OpeningCandidateStock&, const OpeningRepostOptions&,
    const OpeningResponseIndex&, const OpeningResponseOptions&, const OpeningOrderScoreSink& repost_scores,
    const OpeningOrderScoreSink& impact_scores, OpeningWorkerSlots* idle_slots = nullptr, Integer workspace_bytes = 0);

OpeningFactorReduction<opening_impact_response_ids.size()> opening_impact_responses(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& scores = {}, const OpeningImpactEvidenceSink& evidence = {});
OpeningFactorReduction<opening_impact_response_ids.size()> opening_impact_responses(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& scores, const OpeningImpactEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers = nullptr);

inline constexpr std::array opening_bbo_ids{"f42_bq_own_c", "f42_bq_opp_c"};

struct OpeningBboOptions {
    OpeningPairOptions pair;
    double chase_price_scale, retreat_quantity_scale, penalty;
    bool active_pure = false;
};

struct OpeningBboMatch {
    std::size_t move, retreat, replacement;
    double score;
};

struct OpeningBboMatches {
    OpeningFactorReduction<opening_bbo_ids.size()> factors;
    std::array<std::vector<OpeningBboMatch>, opening_bbo_ids.size()> selected;
    std::array<std::array<Integer, 2>, opening_bbo_ids.size()> retained_edges{};
    int maximum_scan_workers = 1;
};

struct OpeningBboDiagnostics {
    Integer quote_positions{}, products{}, covered_positions{}, dominated_products{};
    int scan_workers = 1, assignment_workers = 1, budget_retries{};
    unsigned shared_budget_waits{};
    Integer f40_handoff_bytes{};
};

struct OpeningBboReplacementStats {
    Integer total_blocks{}, eligible_blocks{}, replacement_blocks{}, largest_replacement_block_pairs{};
};

using OpeningBboEvidenceSink = std::function<void(std::size_t factor, const OpeningBboMatch&)>;

struct OpeningBboGraphPlan {
    enum class Source : std::uint8_t {
        full_limit, time, fixed_limit, unsupported_window, lane_fixed_limit, lane_edge_limit, time_cheaper, streamed
    };
    Integer bytes;
    bool stream_lanes = false;
    Source source = Source::full_limit;
};

OpeningBboGraphPlan opening_bbo_graph_plan(const OpeningCandidateStock&, std::span<const OpeningBboMove>,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>&, Integer maximum);
Integer opening_bbo_graph_bytes(const OpeningCandidateStock&, std::span<const OpeningBboMove>,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>&, Integer maximum);

// Slot 0 is own BBO, slot 1 is opponent BBO. Match slots refer to the input axes.
OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots = nullptr, const OpeningOrderScoreSink& scores = {},
    const OpeningBboEvidenceSink& retained = {}, StreamTimings* timings = nullptr);
OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& scores,
    const OpeningBboEvidenceSink& retained, StreamTimings* timings, OpeningBboDiagnostics* diagnostics);

OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& scores, const OpeningBboEvidenceSink& retained,
    StreamTimings* timings, OpeningBboDiagnostics* diagnostics, OpeningBboReplacementStats* replacement_stats);
OpeningBboMatches opening_bbo_matches_shared(const OpeningCandidateStock&, std::span<const OpeningBboMove>,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>&, opening_cpp::OpeningGraphBudget&,
    OpeningWorkerSlots*, const OpeningOrderScoreSink&, StreamTimings*, OpeningBboDiagnostics*,
    OpeningBboMemoryGate*, bool stream_lanes = false, const std::atomic_bool* f40_finished = nullptr,
    bool batch_after_f40 = false);

}  // namespace sse340
