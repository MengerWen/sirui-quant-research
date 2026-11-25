#include "opening_aggressive.hpp"
#include "opening_impacts.hpp"
#include "../szse344_cpp/opening_math.hpp"

#include <cmath>
#include <limits>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

namespace sse340 {
namespace {
namespace opening_math = szse344::opening_math;
constexpr std::int64_t maximum_gap = 3110000000LL;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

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

double sat(double value, double scale) { return 1.0 - std::exp(-value/scale); }

struct Component {
    std::array<double, 2> scores;
    std::int64_t anchor;
};

Component score(std::span<const std::size_t> members, std::span<const OrderState> orders,
                std::span<const PublicEvent> events, const AggressiveOptions& options) {
    const auto& first = orders[members.front()];
    if (members.size() == 1) {
        return {{first.depth > 0 ? 0.0 : missing, 0.0}, events[first.last_trade].event.ts};
    }
    auto anchor = events[first.last_trade].event.ts;
    std::vector<double> logs, quantities, trade_quantities, response;
    opening_math::CompensatedSum qualities, alignment;
    std::size_t alignment_count = 0, previous = first.first_trade;
    for (std::size_t i = 0; i < members.size(); ++i) {
        const auto& order = orders[members[i]];
        const auto qty = static_cast<double>(order.quantity);
        quantities.push_back(qty);
        logs.push_back(qty);
        trade_quantities.push_back(static_cast<double>(order.aggressed));
        anchor = std::max(anchor, events[order.last_trade].event.ts);
        if (i) {
            const auto& old = events[previous].event;
            const auto& next = events[order.first_trade].event;
            const auto dt = static_cast<double>(next.ts-old.ts)/1e9;
            const auto dn = static_cast<double>(std::max<std::int64_t>(next.seq-old.seq-1, 0));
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

OpeningAggressiveFactors opening_aggressive_factors(const OpeningReplay& replay, const Window& window,
    const AggressiveOptions& options, const OpeningOrderScoreSink& scores, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    for (auto scale : {options.wall_scale, options.event_scale, options.quantity_scale,
            options.depth_scale, options.state_scale, options.length_scale}) {
        if (!(scale > 0) || !std::isfinite(scale)) throw std::invalid_argument("invalid aggressive factor scales");
    }
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto& prestate = shared ? *shared : *owned;
    const auto orders = prepare(replay, prestate);
    const auto submits = opening_submit_states(prestate);
    const auto& events = replay.events;
    OpeningAggressiveFactors result{};
    std::array<std::vector<std::size_t>, 2> relevant;
    std::vector<Component> attribution;
    attribution.reserve(orders.size());
    for (std::size_t slot = 0; slot < orders.size(); ++slot) {
        const auto& submit = *submits[slot];
        attribution.push_back({{}, submit.event->event.ts});
        if (orders[slot].first_trade != absent) {
            relevant[submit.order->side == Side::buy ? 0 : 1].push_back(slot);
            ++result.aggressive_orders;
        }
    }
    for (auto& side : relevant) {
        std::sort(side.begin(), side.end(), [&](auto lhs, auto rhs) {
            return std::tie(events[orders[lhs].first_trade].event.seq, replay.lifecycle[lhs].order_id)
                 < std::tie(events[orders[rhs].first_trade].event.seq, replay.lifecycle[rhs].order_id);
        });
        std::size_t begin = 0;
        for (std::size_t end_index = 1; end_index <= side.size(); ++end_index) {
            if (end_index < side.size()) {
                const auto& left = orders[side[end_index-1]], right = orders[side[end_index]];
                const auto delta = events[right.first_trade].event.ts-events[left.first_trade].event.ts;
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
        if (!replay.lifecycle[i].count_eligible) continue;
        ++result.denominator;
        auto& side = result.directions[submits[i]->order->side == Side::buy ? 0 : 1];
        ++side.orders;
        const bool timely = attribution[i].anchor < window.end - maximum_gap;
        if (!timely && orders[i].first_trade != absent) ++result.censored_nodes;
        const auto raw = attribution[i].scores[0];
        if (std::isfinite(raw) && raw > 0.0) {
            positive.push_back(raw);
            if (!timely) censored_positive.push_back(raw);
        }
        for (std::size_t j = 0; j < side.value.size(); ++j) {
            const auto value = attribution[i].scores[j];
            const bool observed = timely && std::isfinite(value);
            if (scores) scores(replay.lifecycle[i].order_id, j, observed ? value : 0.0, observed);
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
}  // namespace sse340
