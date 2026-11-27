#include "opening_replay.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <limits>
#include <stdexcept>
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
    const auto order_count = std::count_if(events.begin(), events.end(),
        [](const Event& event) { return event.kind == Kind::order; });
    plan.orders.reserve(order_count);
    plan.order_ids = OrderSlotIndex(order_count);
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
        if (!plan.order_ids.insert(event.id, slot)) {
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
        const auto first = plan.order_ids.find(event.kind == Kind::trade ? event.bid : event.id);
        const auto second_leg = event.kind == Kind::trade ? plan.order_ids.find(event.ask) : missing;
        if (first == missing || (event.kind == Kind::trade && second_leg == missing)) {
            throw std::runtime_error("unknown SZSE trade or cancel reference");
        }
        plan.slots[index] = {first, second_leg};
    }
    return plan;
}
}  // namespace

OrderSlotIndex::OrderSlotIndex(std::size_t size) {
    if (size) entries_.resize(std::bit_ceil(2 * size));
}

std::size_t OrderSlotIndex::bucket(std::int64_t id) const {
    auto key = static_cast<std::uint64_t>(id);
    key = (key ^ (key >> 30)) * 0xbf58476d1ce4e5b9ULL;
    key = (key ^ (key >> 27)) * 0x94d049bb133111ebULL;
    return (key ^ (key >> 31)) & (entries_.size() - 1);
}

bool OrderSlotIndex::insert(std::int64_t id, std::size_t slot) {
    auto pos = bucket(id);
    while (entries_[pos].slot != missing) {
        if (entries_[pos].id == id) return false;
        pos = (pos + 1) & (entries_.size() - 1);
    }
    entries_[pos] = {id, slot};
    return true;
}

std::size_t OrderSlotIndex::find(std::int64_t id) const {
    if (entries_.empty()) return missing;
    auto pos = bucket(id);
    while (entries_[pos].slot != missing) {
        if (entries_[pos].id == id) return entries_[pos].slot;
        pos = (pos + 1) & (entries_.size() - 1);
    }
    return missing;
}

std::size_t ReplayPlan::find_order(std::span<const Event> events, std::int64_t id) const {
    if (!order_ids.empty()) return order_ids.find(id);
    for (std::size_t slot = 0; slot < orders.size(); ++slot) {
        if (events[orders[slot].event].id == id) return slot;
    }
    return OrderSlotIndex::missing;
}

void keep_opening_events(std::vector<Event>& events, std::int64_t day) {
    std::erase_if(events, [day](const Event& event) { return event.timestamp >= day + cutoff; });
}

std::int64_t DepthState::best(Side side) const {
    if (side == Side::buy) return bids.empty() ? 0 : bids.begin()->first;
    return asks.empty() ? 0 : asks.begin()->first;
}

void DepthState::change(Side side, std::int64_t price, std::int64_t delta) {
    const auto update = [price, delta](auto& levels, std::int64_t& total, auto earlier) {
        auto position = levels.begin();
        if (!levels.empty() && earlier(position->first, price)) {
            position = earlier(levels.back().first, price) ? levels.end()
                : std::lower_bound(position + 1, levels.end(), price,
                    [earlier](const DepthLevel& level, auto key) { return earlier(level.first, key); });
        }
        const bool found = position != levels.end() && position->first == price;
        const auto quantity = add_quantity(found ? position->second : 0, delta);
        total = add_quantity(total, delta);
        if (!quantity && found) levels.erase(position);
        else if (found) position->second = quantity;
        else if (quantity) levels.emplace(position, price, quantity);
    };
    if (side == Side::buy) update(bids, bid_quantity, std::greater<>{});
    else update(asks, ask_quantity, std::less<>{});
}

ReplayPlan make_replay_plan(std::span<const Event> events, std::int64_t day,
                            std::span<const ChannelMessage> channel) {
    return make_replay_plan_until(events, day, channel, day + cutoff);
}

ReplayPlan make_replay_plan_until(std::span<const Event> events, std::int64_t day,
                                 std::span<const ChannelMessage> channel, std::int64_t end) {
    auto plan = load_orders(events);
    std::vector<std::size_t> first_cancel(plan.orders.size(), missing);
    std::vector<std::pair<std::size_t, std::int64_t>> additional_levels;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.timestamp < day || event.timestamp >= end) {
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

namespace {
class Fenwick {
public:
    Fenwick() = default;
    explicit Fenwick(std::size_t size) : nodes_(size + 1) {}

    std::int64_t prefix(std::size_t count) const {
        std::int64_t total = 0;
        for (auto i = count; i; i -= block_width(i)) total += nodes_[i];
        return total;
    }

    void add(std::size_t index, std::int64_t quantity) {
        for (auto i = index + 1; i < nodes_.size(); i += block_width(i)) {
            nodes_[i] = add_quantity(nodes_[i], quantity);
        }
    }

    std::size_t append(std::int64_t value) {
        if (nodes_.empty()) nodes_.push_back(0);
        const auto i = nodes_.size();
        const auto window = prefix(i - 1) - prefix(i - block_width(i));
        nodes_.push_back(add_quantity(window, value));
        return i - 1;
    }

private:
    static std::size_t block_width(std::size_t i) { return i & (~i + 1); }
    std::vector<std::int64_t> nodes_;
};
}  // namespace

struct OpeningReplay::QueueIndex {
    struct Position {
        std::size_t price = missing;
        std::size_t ordinal = missing;
    };
    struct Direction {
        Fenwick volume;
        std::vector<Fenwick> levels;
        std::int64_t total = 0;
    };

    QueueIndex(std::span<const Event> events, const ReplayPlan& plan) : positions(plan.orders.size()) {
        for (const auto& order : plan.orders) {
            const auto limit = events[order.event].price;
            if (limit > 0) prices.push_back(limit);
            if (order.market_price > 0) prices.push_back(order.market_price);
        }
        std::sort(prices.begin(), prices.end());
        prices.erase(std::unique(prices.begin(), prices.end()), prices.end());
        for (auto& side : sides) {
            side.volume = Fenwick(prices.size());
            side.levels.resize(prices.size());
        }
    }

    std::size_t price_at(std::int64_t price) const {
        const auto index = std::lower_bound(prices.begin(), prices.end(), price);
        return index != prices.end() && *index == price ? static_cast<std::size_t>(index - prices.begin()) : missing;
    }

    static std::size_t side_at(Side side) { return side == Side::buy ? 0 : 1; }

    std::int64_t better(Side side, std::size_t price) const {
        const auto& tree = sides[side_at(side)];
        return side == Side::buy ? tree.total - tree.volume.prefix(price + 1) : tree.volume.prefix(price);
    }

    std::optional<std::int64_t> new_order(Side side, std::int64_t price) const {
        const auto position = price_at(price);
        if (position == missing) return std::nullopt;
        const auto& tree = sides[side_at(side)];
        // A new order is behind both better prices and every order at its price.
        return side == Side::buy ? tree.total - tree.volume.prefix(position) : tree.volume.prefix(position + 1);
    }

    std::optional<std::int64_t> existing_order(std::size_t slot, Side side) const {
        const auto& position = positions[slot];
        if (position.price == missing) return std::nullopt;
        return better(side, position.price) + sides[side_at(side)].levels[position.price].prefix(position.ordinal);
    }

    void publish(std::size_t slot, Side side, const LiveOrder& order) {
        const auto price = price_at(order.price);
        if (price == missing || positions[slot].price != missing) {
            throw std::logic_error("invalid SZSE FIFO registration");
        }
        auto& tree = sides[side_at(side)];
        tree.volume.add(price, order.remaining);
        tree.total = add_quantity(tree.total, order.remaining);
        positions[slot] = {price, tree.levels[price].append(order.remaining)};
    }

    void consume(std::size_t slot, Side side, std::int64_t quantity) {
        const auto& pos = positions[slot];
        if (pos.price == missing) return;
        auto& tree = sides[side_at(side)];
        tree.volume.add(pos.price, -quantity);
        tree.total = add_quantity(tree.total, -quantity);
        tree.levels[pos.price].add(pos.ordinal, -quantity);
    }

    std::vector<std::int64_t> prices;
    std::vector<Position> positions;
    std::array<Direction, 2> sides;
};

OpeningReplay::~OpeningReplay() = default;

OpeningReplay::OpeningReplay(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day, bool capture_fifo)
    : events_(events), plan_(plan), orders_(plan.orders.size()), releases_(events.size(), missing),
      deferred_(plan.orders.size()) {
    if (capture_fifo) queues_ = std::make_unique<QueueIndex>(events, plan);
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

std::optional<std::int64_t> OpeningReplay::quantity_ahead_of_next(std::size_t trade_leg) const {
    if (!queues_ || position_ >= events_.size() || trade_leg > 1) {
        throw std::logic_error("FIFO prestate requires an active queued replay");
    }
    const auto& event = events_[position_];
    const auto& slots = plan_.slots[position_];
    if (event.kind != Kind::trade && trade_leg != 0) throw std::out_of_range("invalid SZSE action leg");
    const auto slot = trade_leg == 0 ? slots.first : slots.second;
    const auto& info = plan_.orders[slot];
    if (event.kind != Kind::order) return queues_->existing_order(slot, info.side);
    if (info.type == OrderType::market) return std::nullopt;
    const auto price = info.type == OrderType::own_best ? depth_.best(info.side) : event.price;
    return queues_->new_order(info.side, price);
}

void OpeningReplay::apply_next() {
    if (position_ >= events_.size()) throw std::out_of_range("SZSE replay is complete");
    const auto& event = events_[position_];
    const auto [first, second_leg] = plan_.slots[position_];
    if (event.kind == Kind::order) {
        const auto& order = plan_.orders[first];
        const auto price = order.type == OrderType::own_best ? depth_.best(order.side) : event.price;
        orders_[first] = {event.quantity, price, true, false};
        if (!deferred_[first] && order.type != OrderType::market) {
            publish(orders_[first], order.side, depth_);
            if (queues_ && orders_[first].resting) queues_->publish(first, order.side, orders_[first]);
        }
    } else {
        const auto reduce = [&](auto slot) {
            consume(orders_, plan_, depth_, slot, event.quantity);
            if (queues_) queues_->consume(slot, plan_.orders[slot].side, event.quantity);
        };
        reduce(first);
        if (event.kind == Kind::trade) reduce(second_leg);
    }
    const auto release = releases_[position_++];
    if (release != missing) {
        auto& live = orders_[release];
        const auto& order = plan_.orders[release];
        if (live.remaining > 0) {
            if (live.resting) throw std::runtime_error("SZSE episode residual is already resting");
            live.price = order.type == OrderType::limit ? events_[order.event].price : order.market_price;
            publish(live, order.side, depth_);
            if (queues_ && live.resting) queues_->publish(release, order.side, live);
        }
    }
}

}  // namespace szse344
