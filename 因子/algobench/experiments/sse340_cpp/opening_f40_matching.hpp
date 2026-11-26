#pragma once

#include "opening_f40.hpp"
#include "page_stock_stream.hpp"
#include "opening_matching_resources.hpp"

namespace sse340 {

inline constexpr std::array opening_f40_ids{"f40_iceberg_c"};

struct F40Match {
    std::size_t episode, replacement;
    double weight;
};

struct F40Matching {
    std::array<F40CandidateScan, 2> scans{};
    std::vector<F40Match> selected;
    std::vector<F40Match> candidates;  // Populated only when requested for audit.
    Integer components{}, maximum_component_edges{};
    bool parallel_sides{};
    int maximum_assignment_workers = 1;
};

struct F40GraphPlan {
    Integer bytes{};
    std::array<Integer, 2> serial_side_bytes{};
    std::size_t heavy_side{};
    bool parallel_sides{};
};

F40GraphPlan opening_f40_graph_plan(const OpeningCandidateStock&, std::span<const F40Episode>,
    const F40CandidateOptions&, Integer maximum);
Integer opening_f40_graph_bytes(const OpeningCandidateStock&, std::span<const F40Episode>,
    const F40CandidateOptions&, Integer maximum);

// graph_budget_bytes covers the combined graph and solver workspace of both sides.
F40Matching match_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer graph_budget_bytes, OpeningWorkerSlots* idle_slots = nullptr,
    bool capture_candidates = false, StreamTimings* timings = nullptr);
F40Matching match_f40_opening_with_cost(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer graph_budget_bytes, OpeningWorkerSlots* idle_slots,
    std::span<double> cost_maxima);
F40Matching match_f40_opening_shared(const OpeningCandidateStock&, std::span<const F40Episode>,
    const F40CandidateOptions&, opening_cpp::OpeningGraphBudget&, OpeningWorkerSlots*, StreamTimings*,
    const std::function<bool(Integer, bool)>& start_concurrent_scan);
F40Matching match_f40_opening_shared(const OpeningCandidateStock&, std::span<const F40Episode>,
    const F40CandidateOptions&, opening_cpp::OpeningGraphBudget&, OpeningWorkerSlots*, StreamTimings*,
    const std::function<bool(Integer, bool)>& start_concurrent_scan, bool reserved_assignment_worker);
F40Matching match_f40_opening_planned(const OpeningCandidateStock&, std::span<const F40Episode>,
    const F40CandidateOptions&, OpeningGraphBudget&, OpeningWorkerSlots*, StreamTimings*,
    const F40GraphPlan&, const OpeningGraphResize&, const std::function<bool(Integer, bool)>&,
    bool reserved_assignment_worker, const OpeningGraphResize& launch_before_fill = {});

struct OpeningF40Factors {
    OpeningFactorReduction<opening_f40_ids.size()> factors;
    Integer valid_paths{};
};

OpeningF40Factors score_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40Matching& matching, double length_scale, Integer horizon_ns, const OpeningOrderScoreSink& scores = {});

}  // namespace sse340
