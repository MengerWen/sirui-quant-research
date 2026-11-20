#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct OpeningImpact {
    std::int64_t sequence, timestamp, event_position, trigger_first, trigger_second;
    Kind kind;
    Side response_side;
    std::array<double, 16> values;
};

using ImpactVisitor = std::function<void(const OpeningImpact&)>;

void visit_opening_impacts(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const ImpactVisitor& visitor);

struct OpeningBboMove {
    std::int64_t timestamp, sequence, bid, ask, delta;
    bool bid_changed;
    double strength;
};

std::vector<OpeningBboMove> opening_bbo_moves(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day);

struct OpeningOrderContext {
    std::int64_t order_id;
    std::array<double, 28> values;
    std::array<bool, 28> observed;
};

struct OpeningContextOptions {
    double tick, best_depth_scale, marketability_scale, book_decay_scale,
        wall_scale, event_scale, power, depth_consumption_scale, sweep_scale;
};

std::vector<OpeningOrderContext> build_opening_order_contexts(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const OpeningContextOptions& options);

}  // namespace szse344
