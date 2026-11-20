#pragma once

#include "opening_f40.hpp"

namespace szse344 {

struct F40Matching {
    std::array<F40CandidateScan, 2> scans;
    std::vector<F40Candidate> selected;
    std::int64_t components, maximum_component_edges;
};

F40Matching match_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40CandidateOptions& options, std::int64_t graph_budget_bytes);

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
