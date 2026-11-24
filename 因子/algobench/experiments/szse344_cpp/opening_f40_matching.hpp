#pragma once

#include "opening_f40.hpp"

#include <semaphore>

namespace szse344 {

struct RankedMatchingEdge {
    std::int32_t left, right;
    double score;
    std::int64_t identity;
};

std::vector<std::int64_t> match_ranked_positive_graph(std::span<const RankedMatchingEdge> edges,
    std::int32_t left_count, std::int32_t right_count, double penalty);

struct F40Matching {
    std::array<F40CandidateScan, 2> scans;
    std::vector<F40Candidate> selected;
    std::int64_t components, maximum_component_edges;
    std::int64_t candidate_nanoseconds = 0, graph_nanoseconds = 0, assignment_nanoseconds = 0;
};

F40Matching match_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40CandidateOptions& options, std::int64_t graph_budget_bytes,
    std::counting_semaphore<16>* idle_slots = nullptr);

struct F40Direction {
    double value, numerator;
    std::int64_t orders, observable;
};

struct OpeningF40Factors {
    std::int64_t denominator, valid_paths;
    std::array<F40Direction, 2> sides;
};

OpeningF40Factors score_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40Matching& matching, double length_scale, std::int64_t horizon_ns,
    const OpeningOrderScoreSink& scores = {});

}  // namespace szse344
