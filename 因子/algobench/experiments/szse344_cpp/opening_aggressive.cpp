#include "opening_aggressive.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"

#include <cmath>
#include <deque>
#include <limits>
#include <stdexcept>
#include <tuple>

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000;
constexpr std::int64_t maximum_gap = 3110000000LL;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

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

double sat(double value, double scale) { return 1.0 - std::exp(-value/scale); }

struct Component {
    std::array<double, 2> scores;
    std::int64_t anchor;
};

Component score(std::span<const std::size_t> members, std::span<const OrderState> orders,
                std::span<const Event> events, const AggressiveOptions& options) {
    const auto& first = orders[members.front()];
    if (members.size() == 1) {
        return {{first.depth > 0 ? 0.0 : missing, 0.0}, events[first.last_trade].timestamp};
    }
    auto anchor = events[first.last_trade].timestamp;
    std::vector<double> logs, quantities, trade_quantities, response;
    opening_math::CompensatedSum qualities, alignment;
    std::size_t alignment_count = 0, previous = first.first_trade;
    for (std::size_t i = 0; i < members.size(); ++i) {
        const auto& order = orders[members[i]];
        const auto qty = static_cast<double>(order.quantity);
        quantities.push_back(qty);
        logs.push_back(qty);
        trade_quantities.push_back(static_cast<double>(order.aggressed));
        anchor = std::max(anchor, events[order.last_trade].timestamp);
        if (i) {
            const auto& old = events[previous];
            const auto& next = events[order.first_trade];
            const auto dt = static_cast<double>(next.timestamp-old.timestamp)/1e9;
            const auto dn = static_cast<double>(std::max<std::int64_t>(next.sequence-old.sequence-1, 0));
            qualities.add(std::sqrt(std::exp(-dt/options.wall_scale)*std::exp(-dn/options.event_scale)));
            response.push_back(sat(static_cast<double>(order.recent)/qty, options.state_scale));
            if (order.recent > 0) {
                alignment.add(std::exp(-std::abs(std::log(qty/static_cast<double>(order.recent)))/options.quantity_scale));
                ++alignment_count;
            }
        }
        previous = order.first_trade;
    }
    opening_math::depth_log(logs);
    const auto mean = (0.0+opening_math::numpy_pairwise_sum(logs))/static_cast<double>(logs.size());
    for (auto& x : logs) {
        x -= mean;
        x *= x;
    }
    const auto stability = std::exp(-std::sqrt((0.0+opening_math::numpy_pairwise_sum(logs))/logs.size())/options.quantity_scale);
    const auto total = 0.0+opening_math::numpy_pairwise_sum(trade_quantities);
    const auto depth = first.depth > 0 ? sat(total/static_cast<double>(first.depth), options.depth_scale) : missing;
    const auto completion = std::min(total/(0.0+opening_math::numpy_pairwise_sum(quantities)), 1.0);
    const auto links = static_cast<double>(members.size()-1);
    const auto link_quality = qualities.value()/links;
    const auto state = (0.0+opening_math::numpy_pairwise_sum(response))/links;
    const auto volume = alignment_count ? alignment.value()/static_cast<double>(alignment_count) : 0.0;
    const auto length = sat(links, options.length_scale);
    const auto child = length*opening_math::geometric_mean({link_quality, stability, completion})*(0.5+0.5*std::max(state, volume));
    return {{length*opening_math::geometric_mean({link_quality, stability, depth}), child}, anchor};
}
}  // namespace

OpeningAggressiveFactors opening_aggressive_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const AggressiveOptions& options, const OpeningOrderScoreSink& scores, const OpeningPrestate* tape) {
    opening_math::require_frozen_svml();
    for (auto scale : {options.wall_scale, options.event_scale, options.quantity_scale,
            options.depth_scale, options.state_scale, options.length_scale}) {
        if (!(scale > 0) || !std::isfinite(scale)) throw std::invalid_argument("invalid aggressive factor scales");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * second, end = start + 300 * second;
    const auto orders = prepare(events, plan, day, start, tape);
    OpeningAggressiveFactors result{};
    std::array<std::vector<std::size_t>, 2> relevant;
    std::vector<Component> attribution;
    attribution.reserve(orders.size());
    for (std::size_t slot = 0; slot < orders.size(); ++slot) {
        const auto& info = plan.orders[slot];
        attribution.push_back({{}, events[info.event].timestamp});
        if (orders[slot].first_trade != events.size()) {
            relevant[info.side == Side::buy ? 0 : 1].push_back(slot);
            ++result.aggressive_orders;
        }
    }
    for (auto& side : relevant) {
        std::sort(side.begin(), side.end(), [&](auto lhs, auto rhs) {
            return std::tie(events[orders[lhs].first_trade].sequence, events[plan.orders[lhs].event].id)
                 < std::tie(events[orders[rhs].first_trade].sequence, events[plan.orders[rhs].event].id);
        });
        std::size_t begin = 0;
        for (std::size_t end_index = 1; end_index <= side.size(); ++end_index) {
            if (end_index < side.size()) {
                const auto& left = orders[side[end_index-1]], right = orders[side[end_index]];
                const auto delta = events[right.first_trade].timestamp-events[left.first_trade].timestamp;
                if (delta >= 0 && delta <= maximum_gap
                        && std::abs(left.quantity-right.quantity) <= std::min(left.quantity,right.quantity)/10) continue;
            }
            const auto members = std::span(side).subspan(begin, end_index-begin);
            const auto stats = score(members, orders, events, options);
            for (auto slot : members) attribution[slot] = stats;
            ++result.clusters;
            begin = end_index;
        }
    }
    std::vector<double> positive, censored_positive;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (!orders[i].eligible) continue;
        ++result.denominator;
        auto& side = result.directions[plan.orders[i].side == Side::buy ? 0 : 1];
        ++side.orders;
        const bool timely = attribution[i].anchor < end - maximum_gap;
        if (!timely && orders[i].first_trade != events.size()) ++result.censored_nodes;
        const auto raw = attribution[i].scores[0];
        if (std::isfinite(raw) && raw > 0.0) {
            positive.push_back(raw);
            if (!timely) censored_positive.push_back(raw);
        }
        for (std::size_t j = 0; j < side.value.size(); ++j) {
            const auto value = attribution[i].scores[j];
            const bool observed = timely && std::isfinite(value);
            if (scores) scores(events[plan.orders[i].event].id, j, observed ? value : 0.0, observed);
            if (observed) {
                side.numerator[j] += value;
                ++side.observable[j];
            }
        }
    }
    result.positive_count_numerator = 0.0 + opening_math::numpy_pairwise_sum(positive);
    result.censored_positive_count_numerator = 0.0 + opening_math::numpy_pairwise_sum(censored_positive);
    for (auto& side : result.directions) {
        for (std::size_t j = 0; j < side.value.size(); ++j) {
            side.value[j] = result.denominator ? side.numerator[j]/static_cast<double>(result.denominator) : missing;
        }
    }
    return result;
}
}  // namespace szse344
