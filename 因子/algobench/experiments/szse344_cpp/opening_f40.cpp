#include "opening_f40.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <tuple>

namespace szse344 {

std::vector<F40Episode> opening_f40_episodes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double maximum_seconds, std::int64_t maximum_event_gap) {
    if (!std::isfinite(maximum_seconds) || maximum_seconds < 0 || maximum_event_gap < 0) {
        throw std::invalid_argument("invalid F40 episode gates");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    struct LimitOrder {
        std::size_t previous;
        bool target = false, marketable = false;
    };
    struct Leg {
        std::size_t owner, trade;
    };
    std::vector<LimitOrder> orders(plan.orders.size(), {events.size()});
    std::vector<Leg> passive;
    OpeningReplay replay(events, plan, day);
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        const auto [left, right] = plan.slots[index];
        if (event.kind == Kind::order) {
            const auto& order = plan.orders[left];
            const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
            if (order.type == OrderType::limit && event.timestamp >= start && (!projected || order.initial_quantity > 0)) {
                const auto opponent = replay.depth().best(order.side == Side::buy ? Side::sell : Side::buy);
                const bool crosses = order.side == Side::buy ? event.price >= opponent : event.price <= opponent;
                orders[left] = {index, true, crosses && opponent > 0 && event.price > 0};
            }
        } else if (event.kind == Kind::trade) {
            const auto classify = [&](std::size_t own, std::size_t other, Side expected) {
                const auto& order = plan.orders[own];
                auto& state = orders[own];
                if (!state.target) return;
                const auto& submit = events[order.event];
                const auto& opposite = events[plan.orders[other].event];
                const bool active = order.side == expected && order.event < index && plan.orders[other].event < index
                    && submit.sequence > opposite.sequence && event.sequence > submit.sequence
                    && state.previous + 1 == index && state.marketable;
                if (!active && event.price > 0 && event.quantity > 0) passive.push_back({own, index});
                state.previous = index;
            };
            classify(left, right, Side::buy);
            classify(right, left, Side::sell);
        } else {
            orders[left].previous = index;
        }
        replay.apply_next();
    }
    std::sort(passive.begin(), passive.end(), [&](const Leg& left, const Leg& right) {
        const auto& lhs = events[left.trade];
        const auto& rhs = events[right.trade];
        return std::tie(events[plan.orders[left.owner].event].id, lhs.price, lhs.timestamp, lhs.sequence)
             < std::tie(events[plan.orders[right.owner].event].id, rhs.price, rhs.timestamp, rhs.sequence);
    });
    std::vector<F40Episode> result;
    for (const auto leg : passive) {
        const auto& trade = events[leg.trade];
        const auto& order = plan.orders[leg.owner];
        const auto id = events[order.event].id;
        if (!result.empty()) {
            auto& last = result.back();
            const auto event_gap = trade.sequence - last.end_sequence;
            const auto wall_gap = static_cast<double>(trade.timestamp - last.end_time) / 1e9;
            if (last.order_id == id && last.price == trade.price && event_gap >= 0 && event_gap <= maximum_event_gap
                && wall_gap >= 0 && wall_gap <= maximum_seconds) {
                last.end_time = trade.timestamp;
                last.end_sequence = trade.sequence;
                last.consumed += static_cast<double>(trade.quantity);
                continue;
            }
        }
        result.push_back({id, trade.price, trade.timestamp, trade.sequence, order.side, static_cast<double>(trade.quantity)});
    }
    return result;
}

}  // namespace szse344
