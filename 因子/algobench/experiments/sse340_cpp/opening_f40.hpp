#pragma once

#include "opening_candidates.hpp"

namespace sse340 {

struct F40Episode {
    std::size_t order_slot;
    Integer price, end_time, end_sequence;
    double consumed;
};

struct F40CandidateOptions {
    Integer wall_ns, maximum_event_gap;
    double maximum_price_gap, wall_scale, event_scale, price_scale, quantity_scale, penalty;
    double raw_units_per_tick = 100.0;
    bool public_price = false;
};

struct F40CandidateScan { Integer eligible{}, positive{}; };

using F40PositionVisitor = std::function<void(std::size_t row, std::size_t column, double weight)>;

std::vector<F40Episode> opening_f40_episodes(const OpeningCandidateStock& stock,
    double maximum_seconds, Integer maximum_event_gap, bool public_price = false);

// Both axes contain stock/episode slots in frozen chronological rank order.
F40CandidateScan visit_f40_positions(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    const F40PositionVisitor& visit);

}  // namespace sse340
