#pragma once

#include <cstdint>
#include <vector>

struct S4dRun {
    double wall = 0.0, cpu = 0.0, reduction = 0.0;
    std::int64_t rss = 0, orders = 0, bbo_edges = 0, ordering = 0, templates = 0, evidence = 0;
    std::int64_t template_ns = 0, repost_ns = 0, f40_ns = 0, chain_ns = 0, bbo_ns = 0;
    std::int64_t fused = 0, ambiguous = 0, close_scores = 0, quantity_boundary = 0;
    std::vector<std::uint64_t> fields;
};

using S4dRunFunction = void (*)(int shape, int workers, bool verify, S4dRun&);
