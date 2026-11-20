#include "opening_impacts.hpp"
#include "opening_math.hpp"

#include <deque>
#include <limits>
#include <stdexcept>

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct Level {
    std::int64_t price = 0, quantity = 0, top_quantity = 0;
};

template <class Book>
Level top_levels(const Book& book) {
    if (book.empty()) return {};
    Level result{book.begin()->first, book.begin()->second, 0};
    auto level = book.begin();
    for (std::size_t i = 0; i < 5 && level != book.end(); ++i, ++level) {
        if (level->second > INT64_MAX-result.top_quantity) throw std::overflow_error("impact top-of-book overflow");
        result.top_quantity += level->second;
    }
    return result;
}

struct Snapshot {
    Level bid, ask;
    double spread, imbalance, microprice;
    std::int64_t recent_quantity, recent_count;
    int trade_direction;
    std::size_t event;
};

struct Submission {
    std::size_t last_related = 0;
    bool marketable = false;
};

std::vector<Snapshot> prestate(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day) {
    const auto start = day + (9 * 3600 + 30 * 60) * second;
    OpeningReplay replay(events, plan, day);
    std::vector<Snapshot> result;
    std::vector<Submission> submissions(plan.orders.size());
    std::deque<std::size_t> recent;
    std::int64_t recent_quantity = 0;
    int direction = 0;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, second_slot] = plan.slots[i];
        const auto& order = plan.orders[first];
        const auto& b = replay.depth();
        if (event.timestamp >= start) {
            while (!recent.empty() && events[recent.front()].timestamp < event.timestamp-second) {
                recent_quantity -= events[recent.front()].quantity;
                recent.pop_front();
            }
            const auto bid = top_levels(b.bids), ask = top_levels(b.asks);
            const auto bid_size = static_cast<double>(bid.top_quantity), ask_size = static_cast<double>(ask.top_quantity);
            const auto depth = bid_size+ask_size;
            double microprice = missing;
            if (bid.price > 0 && ask.price > 0) {
                if (bid.quantity > INT64_MAX/ask.price || ask.quantity > INT64_MAX/bid.price
                        || ask.price*bid.quantity > INT64_MAX-bid.price*ask.quantity
                        || bid.quantity > INT64_MAX-ask.quantity) {
                    throw std::overflow_error("impact microprice numerator overflow");
                }
                microprice = static_cast<double>(ask.price*bid.quantity+bid.price*ask.quantity)
                    / static_cast<double>(bid.quantity+ask.quantity);
            }
            if (is_observable_opening_event(event, order)) {
                result.push_back({bid, ask, bid.price && ask.price ? static_cast<double>(ask.price-bid.price) : missing,
                    depth > 0 ? (bid_size-ask_size)/depth : missing, microprice, recent_quantity,
                    static_cast<std::int64_t>(recent.size()), direction, i});
            }
        }
        if (event.kind == Kind::order) {
            const bool buy = order.side == Side::buy;
            const auto opposite = b.best(buy ? Side::sell : Side::buy);
            const auto crosses = buy ? event.price >= opposite : event.price <= opposite;
            submissions[first] = {i, opposite > 0 && (order.type == OrderType::market
                || (order.type == OrderType::limit && event.price > 0 && crosses))};
        } else if (event.kind == Kind::trade) {
            if (event.timestamp >= start) {
                const auto selected = plan.orders[first].event > plan.orders[second_slot].event ? first : second_slot;
                const auto expected = selected == first ? Side::buy : Side::sell;
                const auto& submit = submissions[selected];
                direction = submit.marketable && submit.last_related+1 == i && plan.orders[selected].side == expected
                    ? static_cast<int>(expected) : 0;
                if (event.quantity > INT64_MAX-recent_quantity) throw std::overflow_error("impact recent quantity overflow");
                recent.push_back(i);
                recent_quantity += event.quantity;
            }
            submissions[first].last_related = submissions[second_slot].last_related = i;
        } else {
            submissions[first].last_related = i;
        }
        replay.apply_next();
    }
    return result;
}

double price_difference(std::int64_t after, std::int64_t before) {
    return after > 0 && before > 0 ? static_cast<double>(after)-static_cast<double>(before) : 0.0;
}
}  // namespace

void visit_opening_impacts(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const ImpactVisitor& visitor) {
    opening_math::require_frozen_svml();
    const auto states = prestate(events, plan, day);
    std::vector<double> prefix(states.size());
    for (std::size_t i = 0; i+1 < states.size(); ++i) {
        const auto& before = states[i];
        const auto& after = states[i+1];
        const auto& event = events[before.event];
        const auto& info = plan.orders[plan.slots[before.event].first];
        const auto spread = std::isfinite(before.spread) && before.spread > 0 ? before.spread : 1.0;
        const auto bid = price_difference(after.bid.price, before.bid.price);
        const auto ask = price_difference(after.ask.price, before.ask.price);
        const auto change = std::isfinite(before.spread) && std::isfinite(after.spread) ? after.spread-before.spread : 0.0;
        const auto move = std::isfinite(before.microprice) && std::isfinite(after.microprice)
            ? std::abs(after.microprice-before.microprice)/std::max(spread, 1.0) : 0.0;
        prefix[i+1] = prefix[i]+move*move;
        const auto normal_count = std::min<std::size_t>(i, 32);
        const auto short_count = std::min<std::size_t>(i+1, 4);
        const auto normal_vol = normal_count ? std::sqrt((prefix[i]-prefix[i-normal_count])/normal_count) : 0.0;
        const auto short_vol = std::sqrt((prefix[i+1]-prefix[i+1-short_count])/short_count);
        const bool valid_trade = event.kind == Kind::trade && after.trade_direction != 0;
        const auto& other = after.trade_direction > 0 ? before.ask : before.bid;
        const auto& later_other = after.trade_direction > 0 ? after.ask : after.bid;
        const auto visible = static_cast<double>(other.top_quantity);
        const auto normal_trade = !valid_trade ? 0.0 : before.recent_count > 0 && before.recent_quantity > 0
            ? static_cast<double>(before.recent_quantity)/static_cast<double>(before.recent_count)
            : std::max(static_cast<double>(other.quantity), 1.0);
        std::array<double, 8> exponent{-std::max(bid, 0.0)/spread, -std::max(-bid, 0.0)/spread,
            -std::max(ask, 0.0)/spread, -std::max(-ask, 0.0)/spread, -std::max(-change, 0.0)/spread,
            -std::max(change, 0.0)/spread, -std::max(short_vol-normal_vol, 0.0)/std::max(normal_vol, 1.0/32.0),
            -static_cast<double>(event.quantity)/std::max(normal_trade, 1.0)};
        opening_math::phase_exp(exponent);
        for (auto& value : exponent) value = std::clamp(1.0-value, 0.0, 1.0);
        const auto pressure = valid_trade ? std::max(exponent[7], visible > 0.0
            ? std::clamp((visible-later_other.top_quantity)/visible, 0.0, 1.0) : 0.0) : 0.0;
        const bool flip = before.imbalance*after.imbalance < 0.0;
        const auto flip_strength = flip ? std::clamp(std::abs(after.imbalance-before.imbalance)/2.0, 0.0, 1.0) : 0.0;
        const auto own = info.side == Side::buy ? before.bid : before.ask;
        const auto quantity = projects_opening_quantity(info) ? info.initial_quantity : event.quantity;
        const auto remaining = std::max<std::int64_t>(quantity-info.initial_quantity, 0);
        const bool dilution = event.kind == Kind::order && info.type == OrderType::limit && info.published_remainder > 0
            && own.price > 0 && remaining > 0 && (info.side == Side::buy ? event.price > own.price : event.price < own.price);
        const auto queue = dilution ? static_cast<double>(remaining)
            / (static_cast<double>(own.top_quantity)+static_cast<double>(remaining)) : 0.0;
        for (const auto side : {Side::buy, Side::sell}) {
            const bool buy = side == Side::buy;
            const bool trade_aggresses = after.trade_direction == static_cast<int>(side);
            const bool flip_same = buy ? after.imbalance > 0.0 : after.imbalance < 0.0;
            const auto trigger_first = event.kind == Kind::trade ? event.bid : event.id;
            const auto trigger_second = event.kind == Kind::trade ? event.ask : 0;
            visitor({event.sequence, event.timestamp, static_cast<std::int64_t>(before.event), trigger_first, trigger_second,
                event.kind, side, {exponent[buy ? 0 : 3], exponent[buy ? 1 : 2], exponent[buy ? 3 : 0],
                exponent[buy ? 2 : 1], info.side == side ? queue : 0.0, trade_aggresses ? pressure : 0.0,
                trade_aggresses ? 0.0 : pressure, exponent[4], exponent[5], flip_same ? flip_strength : 0.0,
                flip_same ? 0.0 : flip_strength, exponent[6], normal_trade, valid_trade ? visible : 0.0, short_vol, normal_vol}});
        }
    }
}
}  // namespace szse344
