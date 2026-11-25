#pragma once

#include "opening_replay.hpp"

#include <array>
#include <semaphore>

namespace szse344 {

struct F40Episode {
    std::int64_t order_id, price, end_time, end_sequence;
    Side side;
    double consumed;
    std::size_t order_slot = static_cast<std::size_t>(-1);
};

std::vector<F40Episode> opening_f40_episodes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double maximum_seconds, std::int64_t maximum_event_gap,
    std::span<const std::uint8_t> marketable_orders = {});

#ifdef SZSE344_OPENING_CANDIDATES
struct F40CandidateOptions {
    std::int64_t wall_ns, maximum_event_gap, raw_units_per_tick;
    double maximum_price_gap, wall_scale, event_scale, price_scale, quantity_scale, penalty;
};

struct F40Candidate {
    std::int64_t episode_id, episode_end_seq, replacement_order_id, replacement_submit_seq;
    double weight;
    std::size_t replacement_slot = static_cast<std::size_t>(-1);
};

struct F40CandidateScan {
    std::int64_t eligible = 0, positive = 0;
};

using F40CandidateVisitor = std::function<void(Side, const F40Candidate&)>;
using F40PositionVisitor = std::function<void(Side, std::size_t, std::size_t, double)>;

struct F40PositiveEdge {
    std::size_t episode, order;
    double weight;
};
using F40ParallelPrepare = std::function<void(std::size_t, std::size_t)>;
using F40ParallelBatchVisitor = std::function<void(std::size_t, std::size_t, Side, std::span<const F40PositiveEdge>)>;

std::array<F40CandidateScan, 2> visit_f40_positions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40PositionVisitor& visitor);

std::array<F40CandidateScan, 2> visit_f40_positions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40PositionVisitor& visitor, std::counting_semaphore<16>* idle_slots);

std::array<F40CandidateScan, 2> visit_f40_positions_parallel(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    std::counting_semaphore<16>* idle_slots, const F40ParallelPrepare& prepare,
    const F40ParallelBatchVisitor& visitor);

std::array<F40CandidateScan, 2> visit_f40_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40CandidateVisitor& visitor);
#endif

}  // namespace szse344
