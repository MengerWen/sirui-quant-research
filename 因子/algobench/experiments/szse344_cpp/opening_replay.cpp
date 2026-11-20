#include "opening_replay.hpp"

#include <algorithm>
#include <array>
#include <limits>
#include <stdexcept>
#include <unordered_map>
#include <utility>

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000;
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * second;
constexpr std::int64_t cutoff = open + 5 * 60 * second;
constexpr std::size_t missing = std::numeric_limits<std::size_t>::max();

Side side_of(const Event& event) {
    if (event.side == "B") return Side::buy;
    if (event.side == "S") return Side::sell;
    throw std::runtime_error("unknown SZSE order side");
}

OrderType type_of(const Event& event) {
    if (event.order_type == "L") return OrderType::limit;
    if (event.order_type == "M") return OrderType::market;
    if (event.order_type == "U") return OrderType::own_best;
    throw std::runtime_error("unknown SZSE order type");
}

Side opposite(Side side) {
    return side == Side::buy ? Side::sell : Side::buy;
}

std::int64_t add_quantity(std::int64_t current, std::int64_t delta) {
    if ((delta > 0 && current > INT64_MAX - delta) || (delta < 0 && current < -delta)) {
        throw std::runtime_error("invalid quantity in SZSE replay");
    }
    return current + delta;
}

void publish(LiveOrder& order, Side side, DepthState& depth) {
    if (order.price > 0 && order.remaining > 0) {
        depth.change(side, order.price, order.remaining);
        order.resting = true;
    }
}

void consume(std::vector<LiveOrder>& live, const ReplayPlan& plan, DepthState& depth,
             std::size_t slot, std::int64_t quantity) {
    if (slot == missing || !live[slot].seen || quantity > live[slot].remaining) {
        throw std::runtime_error("SZSE event references an unavailable order quantity");
    }
    auto& order = live[slot];
    order.remaining -= quantity;
    if (order.resting) depth.change(plan.orders[slot].side, order.price, -quantity);
}

void classify(Order& order, const Event& submit, const Event* cancel, const Event& end,
              bool final_event, const DepthState& depth) {
    const auto residual = submit.quantity - order.initial_quantity;
    const bool adjacent = cancel && order.contiguous && cancel->sequence > end.sequence
        && cancel->sequence - end.sequence == 1 && cancel->timestamp == end.timestamp;
    const bool full = cancel && cancel->quantity == residual;
    auto& label = order.visibility;
    auto& automatic = order.automatic;
    auto& uncertain = order.uncertain;
    order.visible_price = submit.price;
    if (order.type == OrderType::own_best) {
        order.visible_price = depth.best(order.side);
        if (!order.visible_price) {
            if (!order.initial_quantity && adjacent && full) {
                label = Visibility::immediate_no_residual;
                automatic = true;
            } else {
                label = Visibility::missing_own_quote;
                uncertain = true;
            }
        } else if (cancel) {
            label = Visibility::active_cancel;
        }
    } else if (order.type == OrderType::market) {
        const auto other = opposite(order.side);
        order.visible_price = depth.best(other);
        if (adjacent && full) {
            label = Visibility::immediate_no_residual;
            automatic = true;
        } else if (!order.initial_quantity) {
            label = Visibility::zero_fill;
            uncertain = true;
        } else if (cancel) {
            if (adjacent) {
                label = Visibility::partial_remainder;
                uncertain = true;
            } else if (order.initial_levels >= 2) {
                label = Visibility::delayed_multilevel_cancel;
                uncertain = true;
            } else {
                label = Visibility::active_cancel;
            }
        } else if (residual && order.initial_levels >= 2 && !final_event) {
            label = Visibility::multilevel_missing_cancel;
            uncertain = true;
        }
        if (residual && !automatic && order.visible_price <= 0) {
            label = Visibility::missing_opposite_quote;
            uncertain = true;
        }
    } else if (cancel) {
        label = Visibility::active_cancel;
    }
    automatic |= uncertain;
    order.terminal = order.initial_quantity && residual && final_event && !cancel;
    order.published_remainder = !automatic && !order.terminal ? residual : 0;
    if (automatic && cancel) order.removed_cancel_sequence = cancel->sequence;
}

ReplayPlan load_orders(std::span<const Event> events) {
    ReplayPlan plan;
    plan.slots.resize(events.size(), {missing, missing});
    std::unordered_map<std::int64_t, std::size_t> by_id;
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.quantity <= 0 || event.sequence <= 0 || (index
            && (event.channel != events.front().channel || event.sequence <= events[index - 1].sequence))) {
            throw std::runtime_error("invalid SZSE event quantity or channel sequence");
        }
        if ((event.kind == Kind::trade && (event.bid <= 0 || event.ask <= 0 || event.price <= 0))
            || (event.kind != Kind::trade && event.id <= 0)) {
            throw std::runtime_error("invalid SZSE order reference or trade price");
        }
        if (event.kind != Kind::order) continue;
        const auto slot = plan.orders.size();
        if (!by_id.emplace(event.id, slot).second) {
            throw std::runtime_error("duplicate SZSE order identity");
        }
        plan.slots[index].first = slot;
        const auto type = type_of(event);
        if (type == OrderType::limit && event.price <= 0) {
            throw std::runtime_error("invalid SZSE limit price");
        }
        plan.orders.push_back({index, side_of(event), type, 0, 0, 0, index});
    }
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.kind == Kind::order) continue;
        const auto first = by_id.find(event.kind == Kind::trade ? event.bid : event.id);
        const auto second_leg = event.kind == Kind::trade ? by_id.find(event.ask) : by_id.end();
        if (first == by_id.end() || (event.kind == Kind::trade && second_leg == by_id.end())) {
            throw std::runtime_error("unknown SZSE trade or cancel reference");
        }
        plan.slots[index] = {first->second, second_leg == by_id.end() ? missing : second_leg->second};
    }
    return plan;
}
}  // namespace

void keep_opening_events(std::vector<Event>& events, std::int64_t day) {
    std::erase_if(events, [day](const Event& event) { return event.timestamp >= day + cutoff; });
}

std::int64_t DepthState::best(Side side) const {
    if (side == Side::buy) return bids.empty() ? 0 : bids.begin()->first;
    return asks.empty() ? 0 : asks.begin()->first;
}

void DepthState::change(Side side, std::int64_t price, std::int64_t delta) {
    const auto update = [price, delta](auto& levels, std::int64_t& total) {
        auto position = levels.lower_bound(price);
        const bool found = position != levels.end() && position->first == price;
        const auto quantity = add_quantity(found ? position->second : 0, delta);
        total = add_quantity(total, delta);
        if (!quantity && found) levels.erase(position);
        else if (found) position->second = quantity;
        else if (quantity) levels.emplace_hint(position, price, quantity);
    };
    if (side == Side::buy) update(bids, bid_quantity);
    else update(asks, ask_quantity);
}

ReplayPlan make_replay_plan(std::span<const Event> events, std::int64_t day,
                            std::span<const ChannelMessage> channel) {
    auto plan = load_orders(events);
    std::vector<std::size_t> first_cancel(plan.orders.size(), missing);
    std::vector<std::pair<std::size_t, std::int64_t>> additional_levels;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.timestamp < day || event.timestamp >= day + cutoff) {
            throw std::runtime_error("SZSE plan received an event outside its opening interval");
        }
        const auto [first, second_leg] = plan.slots[i];
        if (event.kind == Kind::cancel && first_cancel[first] == missing) first_cancel[first] = i;
        if (event.kind != Kind::trade || event.timestamp < day + open) continue;
        const auto active = std::max(first, second_leg);
        auto& order = plan.orders[active];
        if (!order.initial_messages) {
            order.market_price = event.price;
            order.initial_levels = 1;
        } else if (order.market_price != event.price) {
            additional_levels.emplace_back(active, event.price);
        }
        order.initial_quantity = add_quantity(order.initial_quantity, event.quantity);
        order.initial_messages++;
        order.initial_end = i;
    }
    std::sort(additional_levels.begin(), additional_levels.end());
    const auto unique_end = std::unique(additional_levels.begin(), additional_levels.end());
    for (auto entry = additional_levels.begin(); entry != unique_end; ++entry) {
        ++plan.orders[entry->first].initial_levels;
    }

    DepthState depth;
    std::vector<LiveOrder> live(plan.orders.size());
    auto pending = missing;
    const auto finish_market = [&] {
        const auto& order = plan.orders[pending];
        if (order.published_remainder > 0) publish(live[pending], order.side, depth);
        pending = missing;
    };
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (pending != missing && i > plan.orders[pending].initial_end) finish_market();
        const auto [first, second_leg] = plan.slots[i];
        if (event.kind == Kind::order) {
            auto& order = plan.orders[first];
            const auto& endpoint = events[order.initial_end];
            if (order.initial_quantity > event.quantity || endpoint.sequence < event.sequence) {
                throw std::runtime_error("invalid SZSE initial matching block");
            }
            order.contiguous = endpoint.sequence - event.sequence == order.initial_messages;
            const auto cancel = first_cancel[first];
            classify(order, event, cancel == missing ? nullptr : &events[cancel], endpoint,
                     order.initial_end == events.size() - 1, depth);
            live[first] = {event.quantity, order.visible_price, true, false};
            if (order.type == OrderType::market) pending = first;
            else publish(live[first], order.side, depth);
        } else {
            consume(live, plan, depth, first, event.quantity);
            if (event.kind == Kind::trade) consume(live, plan, depth, second_leg, event.quantity);
        }
    }
    if (pending != missing) finish_market();

    for (auto& order : plan.orders) {
        if (!order.terminal) continue;
        const auto& submit = events[order.event];
        const auto best = depth.best(opposite(order.side));
        const bool outside = !best || (order.side == Side::buy ? best > submit.price : best < submit.price);
        if (order.type == OrderType::limit && order.contiguous && submit.price > 0 && outside) {
            order.terminal_proof = best ? TerminalProof::opposite_outside_limit : TerminalProof::opposite_empty;
        } else {
            const auto end = events[order.initial_end].sequence;
            auto witness = std::upper_bound(channel.begin(), channel.end(), end,
                [](std::int64_t value, const ChannelMessage& row) { return value < row.sequence; });
            while (witness != channel.end() && (witness->bid == submit.id || witness->ask == submit.id)) ++witness;
            if (witness == channel.end()) continue;
            order.terminal_proof = TerminalProof::channel_successor;
            order.witness_sequence = witness->sequence;
        }
        order.terminal = false;
        if (!order.automatic) order.published_remainder = submit.quantity - order.initial_quantity;
    }
    return plan;
}

std::string_view visibility_name(Visibility value) {
    constexpr std::array<std::string_view, 9> names{
        "published", "active_cancel", "immediate_no_residual", "U_missing_own_quote",
        "M_zero_fill_unclassified", "partial_remainder_exception", "R_d",
        "M_multilevel_missing_cancel", "M_missing_opposite_quote"};
    return names.at(static_cast<std::size_t>(value));
}

OpeningReplay::OpeningReplay(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day)
    : events_(events), plan_(plan), orders_(plan.orders.size()), releases_(events.size(), missing),
      deferred_(plan.orders.size()) {
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.kind != Kind::trade) continue;
        const auto [bid, ask] = plan.slots[index];
        if ((plan.orders[bid].type == OrderType::limit && event.price > events[plan.orders[bid].event].price)
            || (plan.orders[ask].type == OrderType::limit && event.price < events[plan.orders[ask].event].price)) {
            throw std::runtime_error("SZSE trade violates order limit price");
        }
    }
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& order = plan.orders[slot];
        if ((order.initial_quantity && !order.contiguous) || order.uncertain
            || (order.type == OrderType::market && order.published_remainder > 0
                && order.visible_price != order.market_price)) {
            throw std::runtime_error("uncertified SZSE matching block, classification or market price");
        }
        if (events[order.event].timestamp < day + open) continue;
        const bool defer = order.terminal || (order.type == OrderType::limit && order.initial_quantity > 0);
        deferred_[slot] = defer;
        if (order.automatic || order.terminal || (!defer && order.type != OrderType::market)) continue;
        if (releases_[order.initial_end] != missing) {
            throw std::runtime_error("SZSE orders share a release endpoint");
        }
        releases_[order.initial_end] = slot;
    }
}

void OpeningReplay::apply_next() {
    if (position_ >= events_.size()) throw std::out_of_range("SZSE replay is complete");
    const auto& event = events_[position_];
    const auto [first, second_leg] = plan_.slots[position_];
    if (event.kind == Kind::order) {
        const auto& order = plan_.orders[first];
        const auto price = order.type == OrderType::own_best ? depth_.best(order.side) : event.price;
        orders_[first] = {event.quantity, price, true, false};
        if (!deferred_[first] && order.type != OrderType::market) publish(orders_[first], order.side, depth_);
    } else {
        consume(orders_, plan_, depth_, first, event.quantity);
        if (event.kind == Kind::trade) consume(orders_, plan_, depth_, second_leg, event.quantity);
    }
    const auto release = releases_[position_++];
    if (release != missing) {
        auto& live = orders_[release];
        const auto& order = plan_.orders[release];
        if (live.remaining > 0) {
            if (live.resting) throw std::runtime_error("SZSE episode residual is already resting");
            live.price = order.type == OrderType::limit ? events_[order.event].price : order.market_price;
            publish(live, order.side, depth_);
        }
    }
}

}  // namespace szse344
