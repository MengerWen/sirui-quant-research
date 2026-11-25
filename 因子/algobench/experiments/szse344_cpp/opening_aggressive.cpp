#include "opening_aggressive.hpp"
#include "../../native/opening_cpp/opening_aggressive.hpp"
#include "opening_prestate.hpp"

#include <cmath>
#include <deque>
#include <limits>
#include <stdexcept>
#include <tuple>

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000;

struct OrderState {
    std::int64_t quantity = 0, depth = 0, recent = 0, aggressed = 0;
    std::size_t related, first_trade, last_trade;
    bool marketable = false, eligible = false;
};

template <class Levels>
std::int64_t top_quantity(const Levels& levels) {
    std::int64_t quantity = 0;
    auto level = levels.begin();
    for (int i = 0; level != levels.end() && i < 5; ++i, ++level) {
        if (level->second > INT64_MAX-quantity) throw std::overflow_error("aggressive depth quantity overflow");
        quantity += level->second;
    }
    return quantity;
}

std::vector<OrderState> prepare(std::span<const Event> events, const ReplayPlan& plan,
                               std::int64_t day, std::int64_t start, const OpeningPrestate* tape) {
    const auto missing_event = events.size();
    std::vector<OrderState> result(plan.orders.size(), {0, 0, 0, 0, missing_event, missing_event, missing_event});
    std::optional<OpeningReplay> replay;
    if (!tape) replay.emplace(events, plan, day);
    std::deque<std::size_t> recent;
    std::int64_t quantity = 0;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, second_slot] = plan.slots[i];
        const auto& order = plan.orders[first];
        if (event.kind == Kind::order) {
            while (!recent.empty() && events[recent.front()].timestamp < event.timestamp-second) {
                quantity -= events[recent.front()].quantity;
                recent.pop_front();
            }
            const bool buy = order.side == Side::buy;
            const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
            auto& state = result[first];
            state.quantity = projected ? order.initial_quantity : event.quantity;
            state.eligible = event.timestamp >= start && state.quantity > 0;
            if (tape) {
                state.marketable = tape->marketable_orders[first];
            } else {
                const auto opposite = replay->depth().best(buy ? Side::sell : Side::buy);
                const bool limit_marketable = order.type == OrderType::limit && event.price > 0
                    && (buy ? event.price >= opposite : event.price <= opposite);
                state.marketable = opposite > 0 && (limit_marketable || order.type == OrderType::market);
            }
            state.related = i;
            if (state.eligible) {
                state.depth = tape ? tape->opposite_top_quantity[first]
                    : buy ? top_quantity(replay->depth().asks) : top_quantity(replay->depth().bids);
                state.recent = quantity;
            }
        } else if (event.kind == Kind::trade) {
            const auto active = plan.orders[first].event > plan.orders[second_slot].event ? first : second_slot;
            auto& state = result[active];
            const auto& submit = plan.orders[active];
            if (state.eligible && state.marketable && state.related+1 == i
                    && submit.side == (active == first ? Side::buy : Side::sell)) {
                state.aggressed += event.quantity;
                if (state.first_trade == missing_event) state.first_trade = i;
                state.last_trade = i;
            }
            result[first].related = result[second_slot].related = i;
            if (event.timestamp >= start) {
                if (event.quantity > INT64_MAX-quantity) throw std::overflow_error("aggressive trade quantity overflow");
                recent.push_back(i);
                quantity += event.quantity;
            }
        } else if (order.removed_cancel_sequence != event.sequence
                || !(order.terminal || order.visibility == Visibility::immediate_no_residual)) {
            result[first].related = i;
        }
        if (replay) replay->apply_next();
    }
    return result;
}

}  // namespace

OpeningAggressiveFactors opening_aggressive_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const AggressiveOptions& options, const OpeningOrderScoreSink& scores, const OpeningPrestate* tape) {
    opening_cpp::aggressive::require_scales(options);
    const auto start = day + (9 * 3600 + 30 * 60) * second, end = start + 300 * second;
    const auto orders = prepare(events, plan, day, start, tape);
    return opening_cpp::aggressive::reduce<OpeningAggressiveFactors>(std::span<const OrderState>(orders),
        end, options,
        [&](auto pos) { return events[pos].timestamp; },
        [&](auto pos) { return events[pos].sequence; },
        [&](auto slot) { return events[plan.orders[slot].event].id; },
        [&](auto slot) { return events[plan.orders[slot].event].timestamp; },
        [&](auto slot) { return plan.orders[slot].side == Side::buy ? 0 : 1; },
        [&](const OrderState& order) { return order.first_trade != events.size(); },
        [&](auto slot) { return orders[slot].eligible; }, scores);
}

}  // namespace szse344
