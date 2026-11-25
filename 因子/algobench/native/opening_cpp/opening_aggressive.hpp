#pragma once

#include "opening_math.hpp"

#include <tuple>
#include <vector>

namespace opening_cpp::aggressive {

constexpr std::int64_t maximum_gap = 3110000000LL;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

template<class Options>
void require_scales(const Options& options) {
    opening_math::require_frozen_svml();
    for (auto scale : {options.wall_scale, options.event_scale, options.quantity_scale,
            options.depth_scale, options.state_scale, options.length_scale}) {
        if (!(scale > 0) || !std::isfinite(scale)) throw std::invalid_argument("invalid aggressive factor scales");
    }
}

inline double saturation(double value, double scale) { return 1.0 - std::exp(-value/scale); }

struct Component {
    std::array<double, 2> scores;
    std::int64_t anchor;
};

template<class OrderState, class Options, class Time, class Sequence>
Component score(std::span<const std::size_t> members, std::span<const OrderState> orders,
                const Options& options, const Time& time, const Sequence& sequence) {
    const auto& first = orders[members.front()];
    if (members.size() == 1) {
        return {{first.depth > 0 ? 0.0 : missing, 0.0}, time(first.last_trade)};
    }
    auto anchor = time(first.last_trade);
    std::vector<double> logs, quantities, trade_quantities, response;
    opening_math::CompensatedSum qualities, alignment;
    std::size_t alignment_count = 0, previous = first.first_trade;
    for (std::size_t i = 0; i < members.size(); ++i) {
        const auto& order = orders[members[i]];
        const auto qty = static_cast<double>(order.quantity);
        quantities.push_back(qty);
        logs.push_back(qty);
        trade_quantities.push_back(static_cast<double>(order.aggressed));
        anchor = std::max(anchor, time(order.last_trade));
        if (i) {
            const auto dt = static_cast<double>(time(order.first_trade) - time(previous)) / 1e9;
            const auto dn = static_cast<double>(std::max<std::int64_t>(sequence(order.first_trade) - sequence(previous) - 1, 0));
            qualities.add(std::sqrt(std::exp(-dt/options.wall_scale)*std::exp(-dn/options.event_scale)));
            response.push_back(saturation(static_cast<double>(order.recent)/qty, options.state_scale));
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
    const auto depth = first.depth > 0 ? saturation(total/static_cast<double>(first.depth), options.depth_scale) : missing;
    const auto completion = std::min(total/(0.0+opening_math::numpy_pairwise_sum(quantities)), 1.0);
    const auto links = static_cast<double>(members.size()-1);
    const auto link_quality = qualities.value()/links;
    const auto state = (0.0+opening_math::numpy_pairwise_sum(response))/links;
    const auto volume = alignment_count ? alignment.value()/static_cast<double>(alignment_count) : 0.0;
    const auto length = saturation(links, options.length_scale);
    const auto child = length*opening_math::geometric_mean({link_quality, stability, completion})*(0.5+0.5*std::max(state, volume));
    return {{length*opening_math::geometric_mean({link_quality, stability, depth}), child}, anchor};
}
template<class Result, class OrderState, class Options, class Time, class Sequence, class OrderId,
         class SubmitTime, class SideIndex, class IsAggressive, class Eligible, class ScoreSink>
Result reduce(std::span<const OrderState> orders, std::int64_t end, const Options& options,
    const Time& time, const Sequence& sequence, const OrderId& order_id, const SubmitTime& submit_time,
    const SideIndex& side_index, const IsAggressive& is_aggressive, const Eligible& eligible,
    const ScoreSink& scores) {
    Result result{};
    std::array<std::vector<std::size_t>, 2> relevant;
    std::vector<Component> attribution;
    attribution.reserve(orders.size());
    for (std::size_t slot = 0; slot < orders.size(); ++slot) {
        attribution.push_back({{}, submit_time(slot)});
        if (is_aggressive(orders[slot])) {
            relevant[side_index(slot)].push_back(slot);
            ++result.aggressive_orders;
        }
    }
    for (auto& side : relevant) {
        std::sort(side.begin(), side.end(), [&](auto lhs, auto rhs) {
            return std::tuple(sequence(orders[lhs].first_trade), order_id(lhs))
                 < std::tuple(sequence(orders[rhs].first_trade), order_id(rhs));
        });
        std::size_t begin = 0;
        for (std::size_t end_index = 1; end_index <= side.size(); ++end_index) {
            if (end_index < side.size()) {
                const auto& left = orders[side[end_index - 1]];
                const auto& right = orders[side[end_index]];
                const auto delta = time(right.first_trade) - time(left.first_trade);
                if (delta >= 0 && delta <= maximum_gap
                        && std::abs(left.quantity - right.quantity) <= std::min(left.quantity, right.quantity) / 10) continue;
            }
            const auto members = std::span(side).subspan(begin, end_index - begin);
            const auto stats = score(members, orders, options, time, sequence);
            for (auto slot : members) attribution[slot] = stats;
            ++result.clusters;
            begin = end_index;
        }
    }
    std::vector<double> positive, censored_positive;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (!eligible(i)) continue;
        ++result.denominator;
        auto& side = result.directions[side_index(i)];
        ++side.orders;
        const bool timely = attribution[i].anchor < end - maximum_gap;
        if (!timely && is_aggressive(orders[i])) ++result.censored_nodes;
        const auto raw = attribution[i].scores[0];
        if (std::isfinite(raw) && raw > 0.0) {
            positive.push_back(raw);
            if (!timely) censored_positive.push_back(raw);
        }
        for (std::size_t j = 0; j < side.value.size(); ++j) {
            const auto value = attribution[i].scores[j];
            const bool observed = timely && std::isfinite(value);
            if (scores) scores(order_id(i), j, observed ? value : 0.0, observed);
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
}  // namespace opening_cpp::aggressive
