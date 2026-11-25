#pragma once

#include "sse_opening_replay.hpp"

#include <array>
#include <memory>

namespace sse340 {

struct OpeningImpact {
    std::int64_t sequence, timestamp, event_position, trigger_first, trigger_second;
    Kind kind;
    Side response_side;
    std::array<double, 16> values;
};

using ImpactVisitor = std::function<void(const OpeningImpact&)>;

struct OpeningPrestate;
struct OpeningEventState {
    const PublicEvent* event;
    const ActionState* action;
    const PublicOrder* order;
    Integer recent_quantity, recent_count;
    Side trade_direction;
};

// Views borrow the replay. Keep it alive and immutable while consuming the view.
std::span<const OpeningEventState> opening_event_states(const OpeningPrestate& state);
std::span<const OpeningEventState* const> opening_submit_states(const OpeningPrestate& state);
Integer opening_top_quantity(const BookSide& side);
std::shared_ptr<const OpeningPrestate> prepare_opening_prestate(const OpeningReplay& replay, const Window& window);
std::span<const std::uint8_t> opening_marketable_orders(const OpeningPrestate& state);

void visit_opening_impacts(const OpeningReplay& replay, const Window& window, const ImpactVisitor& visitor, const OpeningPrestate* shared = nullptr);

struct OpeningBboMove {
    std::int64_t timestamp, sequence, bid, ask, delta;
    bool bid_changed;
    double strength;
};

std::vector<OpeningBboMove> opening_bbo_moves(const OpeningReplay& replay, const Window& window, const OpeningPrestate* shared = nullptr);

enum class TemplateProfile : std::uint8_t {
    chase = 1, priority, active_priority, retreat, repair_own, repair_opposite,
};

struct TemplateEvent {
    std::int64_t timestamp, sequence, first_trigger, second_trigger;
    double before_bid, before_ask, after_bid, after_ask, trigger_price, trigger_quantity;
    Side trigger_side;
    Kind kind;
};

using TemplateEventVisitor = std::function<void(std::size_t factor, Side side, TemplateProfile profile, const TemplateEvent&)>;

void visit_opening_template_events(const OpeningReplay& replay, const Window& window, const TemplateEventVisitor& visitor, const OpeningPrestate* shared = nullptr);

struct PurposeMarketInput {
    std::int64_t order_id, action_time;
};

struct PurposeMarketEvidence {
    std::int64_t order_id;
    std::array<double, 3> submission_liquidity, withdrawal_strength;
    double action_liquidity, directional_strength, cancel_impact, refill;
    int directional_sign;
    bool recovery_observed, shock_feed_known, cancel_impact_observed, cancel_impact_truncated;
};

struct OpeningOrderContext {
    std::int64_t order_id;
    std::array<double, 28> values;
    std::array<bool, 28> observed;
};

struct OpeningContextOptions {
    double tick, best_depth_scale, marketability_scale, book_decay_scale,
        wall_scale, event_scale, power, depth_consumption_scale, sweep_scale;
};

struct OpeningOrderMarket {
    std::vector<OpeningOrderContext> contexts;
    std::vector<PurposeMarketEvidence> purposes;
};

OpeningOrderMarket build_opening_order_market(const OpeningReplay& replay, const Window& window, const OpeningContextOptions& options,
    std::span<const PurposeMarketInput> purposes, double depletion_scale, const OpeningPrestate* shared = nullptr);

std::vector<OpeningOrderContext> build_opening_order_contexts(const OpeningReplay& replay, const Window& window,
    const OpeningContextOptions& options, const OpeningPrestate* shared = nullptr);

}  // namespace sse340
