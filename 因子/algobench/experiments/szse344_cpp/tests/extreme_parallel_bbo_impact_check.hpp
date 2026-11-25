#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

struct ExtremeOpeningRun {
    struct Timing {
        double wall_seconds, cpu_seconds;
    };
    Timing bbo{}, full{};
    std::int64_t events = 0, windows = 0, orders = 0, enumerated = 0, scored = 0, bbo_ordering_ns = 0;
    std::int64_t bbo_edges = 0, bbo_matches = 0, f40_matches = 0, impact_winners = 0, chain_winners = 0;
    std::int64_t template_assignments = 0, max_rss_kib = 0;
    std::size_t floats = 0;
    std::vector<std::uint64_t> fields;
    std::vector<std::pair<std::string, std::size_t>> sections;
};

using RunExtremeOpening = void (*)(int, int, bool, ExtremeOpeningRun&);
