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

}  // namespace szse344
