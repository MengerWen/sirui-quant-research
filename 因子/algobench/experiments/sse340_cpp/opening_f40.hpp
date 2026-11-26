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

void validate_opening_f40_candidate_options(const F40CandidateOptions&);

struct F40CandidateScan { Integer eligible{}, positive{}; };

using F40PositionVisitor = std::function<void(std::size_t row, std::size_t column, double weight)>;
using F40ScanPrepare = std::function<void(int workers, std::size_t blocks)>;
using F40BatchVisitor = std::function<void(int worker, std::size_t block,
    std::span<const Integer> rows, std::span<const Integer> columns, std::span<const double> weights)>;

struct F40ScoredTile {
    std::span<Integer> rows, columns;
    std::span<double> weights;

    template<class Visit>
    Integer visit_positive(double penalty, const Visit& visit) const {
        Integer positive = 0;
        for (std::size_t i = 0; i < weights.size(); ++i) {
            if (weights[i] > penalty) {
                visit(rows[i], columns[i], weights[i]);
                ++positive;
            }
        }
        return positive;
    }
};

using F40TileVisitor = std::function<Integer(int worker, std::size_t block, const F40ScoredTile&)>;

std::vector<F40Episode> opening_f40_episodes(const OpeningCandidateStock& stock,
    double maximum_seconds, Integer maximum_event_gap, bool public_price = false);

// Both axes contain stock/episode slots in frozen chronological rank order.
F40CandidateScan visit_f40_positions(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    const F40PositionVisitor& visit);

F40CandidateScan visit_f40_positions_parallel(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningWorkerSlots* idle_slots, int worker_limit, const F40ScanPrepare& prepare, const F40BatchVisitor& visit);

// Tile callbacks consume scored lanes in place and report the number above the penalty.
// Within a pass, all tiles for a row belong to one block and run in column order.
F40CandidateScan visit_f40_scored_tiles(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningWorkerSlots* idle_slots, int worker_limit, const F40ScanPrepare& prepare, const F40TileVisitor& visit,
    Integer parallel_threshold = 4'000'000);

}  // namespace sse340
