#pragma once

#include "opening_replay.hpp"

#include <array>
#include <functional>
#include <memory>
#include <semaphore>

namespace szse344 {

struct CandidateOptions {
    std::int64_t wall_limit_ns;
    std::int64_t event_limit;
    std::int64_t raw_units_per_tick;
    std::int64_t workspace_limit;
    double quantity_fraction;
    double price_limit;
    bool full_enumeration_audit;
    bool prepare_score_log_inputs;
    bool capture_fifo = false;

    bool operator==(const CandidateOptions&) const = default;
};

struct OpeningCandidateStock;
struct OpeningPrestate;
class OpeningResponseIndex;
std::shared_ptr<const OpeningCandidateStock> prepare_opening_candidate_stock(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, CandidateOptions options, std::span<const std::byte> execution_signature,
    const OpeningPrestate* tape = nullptr);
bool shares_opening_bbo_scan(const OpeningCandidateStock& prepared);

struct CandidateEdge {
    std::int64_t old_order_id, cancel_sequence, new_order_id, new_order_sequence;
    std::int64_t cancel_timestamp;
    std::int64_t old_order_sequence, old_order_timestamp;
    std::int64_t old_queue_ahead, new_queue_ahead;
    std::int64_t replacement_position;
    std::array<double, 13> values;
    std::array<double, 3> quantity_log_inputs;
    std::uint32_t flags;
    std::uint8_t mode;
    double remaining_before, replacement_qty;
};

// Return false to stop after this row without visiting the remaining windows.
using CandidateVisitor = std::function<bool(const CandidateEdge&)>;
using CandidateCounts = std::array<std::int64_t, 15>;

struct CandidateScan {
    CandidateCounts counts;
    bool exhausted;
};

CandidateScan visit_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const CandidateOptions& options, const CandidateVisitor& visitor);

struct OpeningScores {
    std::vector<std::array<double, 4>> components;
    std::vector<bool> winner;
};

OpeningScores score_opening_edges(std::span<const CandidateEdge> edges, std::span<const std::byte> signature);

struct OpeningPairWinner {
    std::int64_t old_order_id, cancel_sequence, new_order_id, new_order_sequence, cancel_timestamp;
    double delta_seconds;
    std::array<double, 4> scores;
    double directed_price_ticks;
    std::int64_t old_queue_ahead, new_queue_ahead;
    double unified_response = 0.0;
    double revision_cycle = 0.0;
};

struct ChainOrderPrestate {
    std::int64_t id;
    double price, best_own, marketability;
};

struct OpeningPairWinners {
    CandidateCounts counts;
    std::vector<OpeningPairWinner> rows;
    std::vector<ChainOrderPrestate> order_prestate;
    std::int64_t special_positive_gap_edges;
};

struct OpeningChainLinkScan {
    std::span<const std::byte> signature;
    OpeningPairWinners& winners;
};

struct RepostDirection {
    std::array<double, 13> value, numerator;
    std::array<std::int64_t, 13> observable;
    std::int64_t orders;
};

struct OpeningRepostFactors {
    CandidateCounts counts;
    std::int64_t denominator;
    std::array<RepostDirection, 2> directions;
};

struct OpeningRetreat {
    std::int64_t order_id, action_time;
    double score;
};

struct OpeningImpactLinkScan;
struct OpeningTemplateActionSeed;
struct OpeningBboLinkScan {
    double price;
    std::span<const std::int64_t> first_quote;
    std::function<void(std::int64_t, std::int64_t, double, double, double)> consume;
    std::int64_t enumerated = 0;
    bool consumed = false;
};

using OpeningBboLinkSource = std::function<void(OpeningBboLinkScan&)>;

OpeningRepostFactors opening_repost_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signatures,
    double refresh_ticks, double price_ticks, double priority_price_ticks, double priority_queue_scale,
    const OpeningOrderScoreSink& scores = {}, std::vector<OpeningRetreat>* retreat = nullptr,
    double retreat_quantity_scale = 1.0, const OpeningCandidateStock* prepared = nullptr,
    OpeningChainLinkScan* chain_links = nullptr, std::counting_semaphore<16>* idle_slots = nullptr,
    OpeningImpactLinkScan* impact_links = nullptr, OpeningBboLinkScan* bbo_links = nullptr,
    OpeningTemplateActionSeed* template_seed = nullptr);

constexpr std::size_t impact_response_factors = 6;

struct ImpactResponseOptions {
    double price, quantity_reduction, queue_improvement;
    std::int64_t lookback_ns, memory_limit;
    double revision_bbo_scale = 0.0;
    bool production_math = false;
};

struct ImpactResponseWinner {
    std::int64_t factor, old_id, cancel_sequence, new_id, new_sequence, action_time, shock_sequence;
    std::string_view source;
    double score;
};

struct OpeningImpactLinkScan {
    std::span<const std::byte> signature;
    const ImpactResponseOptions& options;
    const OpeningResponseIndex& index;
    OpeningOrderScoreSink scores;
    bool consumed = false;
    std::function<void(ImpactResponseWinner)> audit = {};
};

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const OpeningPrestate* tape);

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const OpeningPrestate* tape, std::counting_semaphore<16>* idle_slots);

OpeningPairWinners match_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions* chain_response = nullptr);

void complete_opening_chain_links(const OpeningChainLinkScan& links, const OpeningCandidateStock& prepared,
    std::span<const Event> events, const ReplayPlan& plan, std::int64_t day, const CandidateOptions& options,
    const ImpactResponseOptions& response, const OpeningPrestate* tape = nullptr,
    const OpeningResponseIndex* shared = nullptr);

struct ImpactResponseDirection {
    std::array<double, impact_response_factors> value, numerator;
    std::array<std::int64_t, impact_response_factors> observable;
    std::int64_t orders;
};

struct OpeningImpactResponses {
    CandidateCounts counts;
    std::int64_t denominator;
    std::array<ImpactResponseDirection, 2> directions;
};

OpeningImpactResponses opening_impact_responses(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const std::function<void(ImpactResponseWinner)>& audit,
    const OpeningOrderScoreSink& scores = {}, std::counting_semaphore<16>* idle_slots = nullptr,
    const OpeningCandidateStock* prepared = nullptr, const OpeningPrestate* tape = nullptr,
    const OpeningResponseIndex* shared = nullptr);

struct OpeningBboMatch {
    std::int64_t factor, event_sequence, side, old_id, new_id, action_time, action_sequence,
        new_time, new_sequence;
    double score;
};

struct OpeningBboMatches {
    std::vector<OpeningBboMatch> rows;
    std::array<std::int64_t, 2> retained_edges{};
    std::int64_t transitions = 0;
    std::int64_t ordering_nanoseconds = 0;
    std::int64_t assignment_nanoseconds = 0;
    std::int64_t enumerated_candidates = 0;
    std::int64_t scored_candidates = 0;
};

OpeningBboMatches opening_bbo_matches(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, double penalty, std::int64_t horizon_ns,
    const OpeningOrderScoreSink& scores = {}, const OpeningCandidateStock* prepared = nullptr,
    std::counting_semaphore<16>* idle_slots = nullptr, const OpeningPrestate* tape = nullptr,
    const OpeningBboLinkSource& links = {});

}  // namespace szse344
