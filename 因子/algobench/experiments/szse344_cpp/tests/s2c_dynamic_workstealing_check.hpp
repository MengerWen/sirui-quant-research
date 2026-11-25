#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

struct S2cRunResult {
    struct Timing {
        double wall_seconds = 0.0, cpu_seconds = 0.0;
    };
    Timing bbo{}, f40_candidate{}, full{}, elastic_repost{};
    std::int64_t events = 0, windows = 0, orders = 0;
    std::int64_t bbo_enumerated = 0, bbo_scored = 0, bbo_edges = 0, bbo_matches = 0;
    std::int64_t bbo_ordering_ns = 0, bbo_assignment_ns = 0;
    std::int64_t f40_candidates = 0, f40_positive_edges = 0, f40_matches = 0;
    std::int64_t f40_candidate_ns = 0, f40_graph_ns = 0, f40_assignment_ns = 0;
    std::int64_t impact_winners = 0, chain_winners = 0, template_assignments = 0;
    std::int64_t elastic_peak_borrowed = 0;
    std::int64_t max_rss_kib = 0;
    std::size_t floats = 0;
    std::vector<std::uint64_t> fields;
    std::vector<std::pair<std::string, std::size_t>> sections;
};

using RunS2cSkewedBbo = void (*)(int permits, std::int64_t memory_limit, bool verify, S2cRunResult&);
using RunS2cHeavyFull = void (*)(int permits, bool verify, S2cRunResult&);
using RunS2cElasticRepost = void (*)(int initial_permits, int added_permits, bool verify, S2cRunResult&);
using RunS2cHeavyF40 = void (*)(int permits, bool verify, S2cRunResult&);
