#include "opening_aggressive.hpp"
#include "opening_impacts.hpp"
#include "../../native/opening_cpp/opening_aggressive.hpp"

#include <cmath>
#include <limits>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

namespace sse340 {
namespace {

struct OrderState {
    Integer quantity, depth, recent;
    Integer aggressed = 0, first_trade = absent, last_trade = absent;
};

std::vector<OrderState> prepare(const OpeningReplay& replay, const OpeningPrestate& prestate) {
    const auto submits = opening_submit_states(prestate);
    std::vector<OrderState> result;
    result.reserve(replay.lifecycle.size());
    for (std::size_t i = 0; i < replay.lifecycle.size(); ++i) {
        const auto& life = replay.lifecycle[i];
        const auto& submit = *submits[i];
        result.push_back({life.quantity,
            opening_top_quantity(submit.action->before.sides[submit.order->side == Side::buy ? 1 : 0]),
            submit.recent_quantity});
    }
    struct OrderLink {
        Integer submit, related, target;
        bool marketable;
    };
    std::unordered_map<Integer, OrderLink> links;
    links.reserve(replay.orders.size());
    std::size_t target = 0;
    for (Integer position = 0; position < static_cast<Integer>(replay.events.size()); ++position) {
        const auto& e = replay.events[position].event;
        if (e.kind == Kind::order) {
            const bool selected = target < submits.size() && submits[target]->action->event_pos == position;
            bool marketable = false;
            if (selected) {
                const auto& submit = *submits[target];
                const bool buy = e.side == Side::buy;
                const auto opponent = submit.action->before.sides[buy ? 1 : 0].levels[0].price;
                const auto price = submit.order->has_add() ? e.price : submit.order->deepest_price;
                marketable = opponent > 0 && price > 0 && (buy ? price >= opponent : price <= opponent);
            }
            links.emplace(e.order, OrderLink{position, position, selected ? static_cast<Integer>(target++) : absent,
                marketable});
        } else if (e.kind == Kind::trade) {
            auto& bid = links.at(e.bid);
            auto& ask = links.at(e.ask);
            auto& active = bid.submit > ask.submit ? bid : ask;
            // The native vendor direction describes the print. The public lifecycle
            // qualifies formal aggression from the logical submit price and adjacency.
            if (active.target != absent && active.marketable && active.related + 1 == position) {
                auto& state = result[active.target];
                state.aggressed += e.qty;
                if (state.first_trade == absent) state.first_trade = position;
                state.last_trade = position;
            }
            bid.related = ask.related = position;
        } else {
            links.at(e.order).related = position;
        }
    }
    return result;
}

}  // namespace

OpeningAggressiveFactors opening_aggressive_factors(const OpeningReplay& replay, const Window& window,
    const AggressiveOptions& options, const OpeningOrderScoreSink& scores, const OpeningPrestate* shared) {
    opening_cpp::aggressive::require_scales(options);
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto& prestate = shared ? *shared : *owned;
    const auto orders = prepare(replay, prestate);
    const auto submits = opening_submit_states(prestate);
    const auto& events = replay.events;
    return opening_cpp::aggressive::reduce<OpeningAggressiveFactors>(std::span<const OrderState>(orders),
        window.end, options,
        [&](auto pos) { return events[pos].event.ts; },
        [&](auto pos) { return events[pos].event.seq; },
        [&](auto slot) { return replay.lifecycle[slot].order_id; },
        [&](auto slot) { return submits[slot]->event->event.ts; },
        [&](auto slot) { return submits[slot]->order->side == Side::buy ? 0 : 1; },
        [](const OrderState& order) { return order.first_trade != absent; },
        [&](auto slot) { return replay.lifecycle[slot].count_eligible; }, scores);
}

}  // namespace sse340
