#pragma once

#include "opening_math.hpp"

#include <deque>
#include <numeric>
#include <tuple>
#include <vector>

namespace opening_cpp::impact {

inline double price_difference(std::int64_t after, std::int64_t before) {
    return after > 0 && before > 0 ? static_cast<double>(after)-static_cast<double>(before) : 0.0;
}

template<class Snapshot>
double impact_spread(const Snapshot& state) {
    return std::isfinite(state.spread) && state.spread > 0.0 ? state.spread : 1.0;
}

struct ImpactVolatility {
    double exponent, short_vol, normal_vol;
};

template<class Snapshot>
ImpactVolatility advance_impact_volatility(const Snapshot& before, const Snapshot& after,
    double spread, std::span<double> prefix, std::size_t i) {
    const auto move = std::isfinite(before.microprice) && std::isfinite(after.microprice)
        ? std::abs(after.microprice-before.microprice)/std::max(spread, 1.0) : 0.0;
    prefix[i+1] = prefix[i]+move*move;
    const auto normal_count = std::min<std::size_t>(i, 32);
    const auto short_count = std::min<std::size_t>(i+1, 4);
    const auto normal_vol = normal_count ? std::sqrt((prefix[i]-prefix[i-normal_count])/normal_count) : 0.0;
    const auto short_vol = std::sqrt((prefix[i+1]-prefix[i+1-short_count])/short_count);
    return {-std::max(short_vol-normal_vol, 0.0)/std::max(normal_vol, 1.0/32.0), short_vol, normal_vol};
}

template<class Snapshot>
std::vector<double> opening_volatility_jumps(std::span<const Snapshot> states) {
    std::vector<double> jumps(states.size());
    if (states.size() < 2) return jumps;
    std::vector<double> prefix(states.size());
    auto interior = std::span(jumps).first(jumps.size() - 1);
    for (std::size_t i = 0; i < interior.size(); ++i) {
        interior[i] = advance_impact_volatility(states[i], states[i+1], impact_spread(states[i]), prefix, i).exponent;
    }
    opening_math::phase_exp(interior);
    for (auto& value : interior) value = std::clamp(1.0-value, 0.0, 1.0);
    return jumps;
}

inline std::array<double, 8> impact_strengths(double bid, double ask, double change, double spread,
    double volatility_exponent, bool valid_trade, std::int64_t quantity, double normal_trade) {
    std::array<double, 8> strength{};
    // A zero exponent gives exactly zero strength. Lane 7 is used only for a valid trade.
    if (bid != 0.0 || ask != 0.0 || change != 0.0 || volatility_exponent != 0.0 || valid_trade) {
        if (bid != 0.0) strength[bid < 0.0 ? 1 : 0] = -std::abs(bid)/spread;
        if (ask != 0.0) strength[ask < 0.0 ? 3 : 2] = -std::abs(ask)/spread;
        if (change != 0.0) strength[change < 0.0 ? 4 : 5] = -std::abs(change)/spread;
        strength[6] = volatility_exponent;
        if (valid_trade) strength[7] = -static_cast<double>(quantity)/std::max(normal_trade, 1.0);
        opening_math::phase_exp(strength);
        for (auto& value : strength) value = std::clamp(1.0-value, 0.0, 1.0);
    }
    return strength;
}

constexpr double epsilon = 1e-12;

struct EventHistory {
    double ofi = 0., signed_trade = 0., absolute_trade = 0., squared_move = 0.;
    std::int64_t observed_moves = 0, bid_change_time = 0, ask_change_time = 0;
};

template<class Snapshot, class Observe>
std::vector<EventHistory> context_history(std::span<const Snapshot> states, double tick, const Observe& observe) {
    std::vector<EventHistory> history(states.size() + 1);
    for (std::size_t i = 0; i < states.size(); ++i) {
        const auto& quote = states[i];
        const auto [timestamp, sign] = observe(quote);
        auto& prefix = history[i + 1];
        prefix = history[i];
        if (sign != 0) {
            prefix.signed_trade += sign;
            prefix.absolute_trade += 1.0;
        }
        const auto& previous = states[i ? i - 1 : 0];
        if (i && quote.bid.price && quote.ask.price && previous.bid.price && previous.ask.price) {
            const auto ofi = ((quote.bid.price >= previous.bid.price ? static_cast<double>(quote.bid.quantity) : 0.0)
                - (quote.bid.price <= previous.bid.price ? static_cast<double>(previous.bid.quantity) : 0.0))
                - (quote.ask.price <= previous.ask.price ? static_cast<double>(quote.ask.quantity) : 0.0)
                + (quote.ask.price >= previous.ask.price ? static_cast<double>(previous.ask.quantity) : 0.0);
            prefix.ofi += ofi;
            const auto move = (quote.microprice - previous.microprice) / std::max(quote.spread, tick);
            if (std::isfinite(move)) {
                prefix.squared_move += move * move;
                ++prefix.observed_moves;
            }
        }
        if (!i || !quote.bid.price || quote.bid.price != previous.bid.price) prefix.bid_change_time = timestamp;
        if (!i || !quote.ask.price || quote.ask.price != previous.ask.price) prefix.ask_change_time = timestamp;
    }
    return history;
}

template<class Context>
void set_context(Context& result, std::size_t position, double value) {
    result.values[position] = value;
    result.observed[position] = true;
}

template<class Context>
void directional_context(Context& result, std::size_t position, double signed_value) {
    set_context(result, position, signed_value > 0.0 ? signed_value : 0.0);
    set_context(result, position + 1, signed_value < 0.0 ? -signed_value : 0.0);
}

struct ExecutionDiagnostic {
    double shares = 0.0, weighted = 0.0;
    std::vector<std::int64_t> prices;
};

struct ContextOrderKey {
    std::int64_t id, timestamp, price;
    bool buy, market, own_best, executed_on_submit;
};

template<bool PublicResting, class Context, class Snapshot, class OrderObservation, class Options>
Context score_context(const ContextOrderKey& key, const OrderObservation& order,
    std::span<const Snapshot> tape, std::span<const EventHistory> history, std::span<const double> jumps,
    ExecutionDiagnostic& execution, std::int64_t latest_submit, const Options& options) {
    Context result{key.id, {}, {}};
    const auto& quote = tape[order.offset];
    const bool buy = key.buy;
    const auto sign = buy ? 1.0 : -1.0;
    const auto& own = buy ? quote.bid : quote.ask;
    const auto& other = buy ? quote.ask : quote.bid;
    const auto spread = quote.spread / options.tick;
    if (spread > 0.0) set_context(result, 0, std::max(spread - 1.0, 0.0) / std::max(spread, 1.0));
    if (order.ahead >= 0) set_context(result, 1, order.ahead / (order.ahead + order.quantity + epsilon));
    set_context(result, 2, order.quantity / (order.quantity + other.top_quantity + epsilon));
    const auto bid_depth = static_cast<double>(quote.bid.top_quantity), ask_depth = static_cast<double>(quote.ask.top_quantity);
    const auto depth = bid_depth + ask_depth;
    if (depth > 0.0) {
        const auto signed_book = (sign * (bid_depth - ask_depth)) / depth;
        set_context(result, 3, signed_book);
        set_context(result, 4, std::abs(signed_book));
    }

    const auto effective = key.own_best ? own.price : key.price;
    const bool market = key.market;
    const bool marketability_known = (PublicResting ? key.executed_on_submit : market)
        || (effective > 0 && other.price > 0);
    const auto gap = market ? 0.0 : std::max(sign * (static_cast<double>(other.price) - static_cast<double>(effective)), 0.0);
    const auto& age = history[order.offset + 1];
    const auto since = std::max(static_cast<double>(key.timestamp - (buy ? age.bid_change_time : age.ask_change_time)) / 1e9, 0.0);
    const bool execution_known = key.timestamp <= latest_submit && execution.shares <= order.quantity;
    const auto speed = execution_known ? execution.weighted / order.quantity : 0.0;
    std::array exp{-gap / (options.tick * options.marketability_scale), -since / 0.25, -since,
        -(order.quantity * speed / (static_cast<double>(other.top_quantity) + epsilon)) / options.depth_consumption_scale};
    opening_math::phase_exp(exp);
    const auto marketability = std::max(exp[0], std::numeric_limits<double>::denorm_min());
    if constexpr (PublicResting) {
        if (marketability_known) {
            set_context(result, 14, key.executed_on_submit ? 1.0 : marketability);
        }
        if (market) set_context(result, 5, 0.0);
        if (!market && own.price > 0 && marketability_known) {
            const auto display_marketability = key.executed_on_submit ? 1.0 : exp[0];
            set_context(result, 5, std::abs(static_cast<double>(effective) - own.price) <= options.tick + epsilon
                ? 1.0 - display_marketability : 0.0);
        }
    } else {
        if (marketability_known) {
            set_context(result, 14, marketability);
            if (market || own.price > 0) {
                const bool near = !market && std::abs(static_cast<double>(effective) - static_cast<double>(own.price)) <= options.tick + epsilon;
                set_context(result, 5, near ? 1.0 - marketability : 0.0);
            }
        }
    }
    set_context(result, 6, 1.0 - exp[1]);
    set_context(result, 7, 1.0 - exp[2]);

    std::array<double, 2> trend{};
    std::array<bool, 2> trend_valid{};
    for (std::size_t i = 0; i < 2; ++i) {
        const std::size_t horizon = i ? 32 : 8;
        if (order.offset < horizon) continue;
        const auto& before = history[order.offset];
        const auto& prior = history[order.offset - horizon];
        const auto raw = before.ofi - prior.ofi;
        directional_context(result, 8 + 2 * i, sign * (raw / (std::abs(raw) + depth + epsilon)));
        const auto& old_quote = tape[order.offset - horizon];
        if (std::isfinite(quote.microprice) && std::isfinite(old_quote.microprice) && std::isfinite(quote.spread)) {
            trend[i] = (quote.microprice - old_quote.microprice) / std::max(quote.spread, options.tick);
            trend_valid[i] = true;
        }
    }
    for (std::size_t i = 0; i < trend.size(); ++i) {
        if (trend_valid[i]) directional_context(result, 18 + 2 * i, sign * opening_math::numpy_tanh(trend[i]));
    }
    if (order.offset >= 8) {
        const auto& before = history[order.offset];
        const auto& prior = history[order.offset - 8];
        directional_context(result, 12, sign * ((before.signed_trade - prior.signed_trade)
            / (before.absolute_trade - prior.absolute_trade + epsilon)));
        const auto& earlier = history[order.offset - 7];
        if (age.observed_moves - earlier.observed_moves == 8) {
            const auto rms = std::sqrt((age.squared_move - earlier.squared_move) / 8.0);
            set_context(result, 22, rms / (1.0 + rms));
        }
        const auto values = jumps.subspan(order.offset - 8, 8);
        set_context(result, 23, *std::max_element(values.begin(), values.end()));
    }
    // Dedicated scorer contributions are masked before the context matrix consumes them.
    const auto diagnostic_marketability = key.executed_on_submit ? 1.0 : std::max(std::exp(-(gap / options.tick) / options.marketability_scale),
        std::numeric_limits<double>::denorm_min());
    set_context(result, 15, execution_known && marketability_known && other.top_quantity > 0
        ? diagnostic_marketability * (1.0 - exp[3]) : 0.0);
    double sweep = 0.0;
    if (execution_known && marketability_known && execution.prices.size() > 1) {
        std::sort(execution.prices.begin(), execution.prices.end());
        const auto levels = std::unique(execution.prices.begin(), execution.prices.end()) - execution.prices.begin();
        const auto evidence = 1.0 - std::exp(-static_cast<double>(levels - 1) / options.sweep_scale);
        sweep = diagnostic_marketability * std::min(1.0, speed) * evidence;
    }
    set_context(result, 16, sweep);
    set_context(result, 17, speed);
    if (std::isfinite(order.own_front) && std::isfinite(order.opposite_front)) {
        set_context(result, 24, (order.own_front + order.opposite_front) / 2.0);
        set_context(result, 25, order.own_front - order.opposite_front);
    }
    const auto top_sum = static_cast<double>(own.quantity) + static_cast<double>(other.quantity);
    if (top_sum > 0.0) {
        set_context(result, 26, (static_cast<double>(own.quantity) - static_cast<double>(other.quantity)) / top_sum);
        double thickness = -top_sum / options.best_depth_scale;
        opening_math::numpy_expm1({&thickness, 1});
        set_context(result, 27, -thickness);
    }
    for (std::size_t i = 0; i < result.values.size(); ++i) {
        const auto lower = i == 3 || i == 25 || i == 26 ? -1.0 : 0.0;
        result.values[i] = std::clamp(result.values[i], lower, 1.0);
    }
    return result;
}
template<class Evidence, class Snapshot, class Observations, class Request, class EventKey,
         class VisitImpacts, class OwnSide, class FirstCancel>
std::vector<Evidence> reduce_purpose_market(std::span<const Snapshot> tape, const Observations& observations,
    std::span<const Request> orders, std::int64_t cutoff, double tick, double wall, double event_scale,
    double depletion_scale, std::span<double> jumps, const EventKey& event_key, const VisitImpacts& impacts,
    const OwnSide& own_side, const FirstCancel& first_cancellation) {
    constexpr std::int64_t second = 1000000000;
    using Strength = std::array<double, 5>;
    constexpr std::size_t liquidity = 0, widening = 1, volatility = 2, imbalance = 3, directional = 4;
    constexpr auto absent = Observations::absent;
    std::vector<Evidence> output(orders.size());
    const auto& [order_offsets, first_cancel, visible_qty, endpoint] = observations;
    if (order_offsets.size() != orders.size() || endpoint.size() != tape.size()) {
        throw std::logic_error("opening purpose scope differs from order or event axis");
    }
    if (tape.empty()) return output;
    std::vector<std::int64_t> timestamps, sequence;
    timestamps.reserve(tape.size());
    sequence.reserve(tape.size());
    for (const auto& state : tape) {
        const auto [timestamp, seq] = event_key(state);
        timestamps.push_back(timestamp);
        sequence.push_back(seq);
    }
    if (!std::is_sorted(timestamps.begin(), timestamps.end())) {
        throw std::invalid_argument("opening purpose recovery requires ordered event times");
    }
    std::array<std::vector<Strength>, 2> strengths;
    for (auto& side : strengths) side.reserve(tape.size());
    impacts([&](const auto& at) {
        const auto& x = at.values;
        const auto side = static_cast<int>(at.response_side) == 1 ? 0 : 1;
        if (side == 0) jumps[strengths[side].size()] = x[11];
        strengths[side].push_back({std::max({x[4], x[5], x[1], x[8]}), x[8], x[11], x[10],
            std::max({x[5], x[9], x[10]})});
    });
    const auto count = strengths[0].size();
    if (count + 1 != tape.size() || count != strengths[1].size()) throw std::logic_error("opening purpose shock axis differs");
    std::vector<std::size_t> queries(orders.size()), action_queries(orders.size());
    std::iota(queries.begin(), queries.end(), 0);
    std::iota(action_queries.begin(), action_queries.end(), 0);
    std::stable_sort(action_queries.begin(), action_queries.end(),
        [&](auto lhs, auto rhs) { return orders[lhs].action_time < orders[rhs].action_time; });
    const auto strongest = [&](std::size_t side, std::size_t column, std::int64_t width, bool use_action, bool both,
                                const auto& apply) {
        const auto& axis = use_action ? action_queries : queries;
        const auto& values = strengths[side];
        std::deque<std::size_t> candidates;
        std::size_t scan = 0;
        for (auto index : axis) {
            const auto stamp = use_action ? orders[index].action_time : timestamps[order_offsets[index]];
            if (!both && own_side(index) != static_cast<int>(side)) continue;
            while (scan < values.size() && timestamps[scan] < stamp) {
                const auto strength = values[scan][column];
                while (!candidates.empty() && values[candidates.back()][column] <= strength) candidates.pop_back();
                if (strength > 0.0) candidates.push_back(scan);
                ++scan;
            }
            while (!candidates.empty() && timestamps[candidates.front()] < stamp - width) candidates.pop_front();
            const auto score = candidates.empty() ? 0.0 : values[candidates.front()][column];
            apply(output[index], score);
        }
    };
    for (std::size_t side = 0; side < strengths.size(); ++side) {
        constexpr std::array<std::int64_t, 3> widths{100000000, 500000000, 1000000000};
        for (std::size_t j = 0; j < widths.size(); ++j) {
            strongest(side, liquidity, widths[j], false, false,
                [j](auto& row, auto score) { row.submission_liquidity[j] = score; });
        }
        for (std::size_t col : {widening, volatility, imbalance}) {
            strongest(side, col, second, true, false, [col](auto& row, auto score) { row.withdrawal_strength[col - 1] = score; });
        }
        strongest(side, liquidity, second, true, false, [](auto& row, auto score) { row.action_liquidity = score; });
        strongest(side, directional, 250000000, false, true, [side](auto& row, auto score) {
            if (score > row.directional_strength) {
                row.directional_strength = score;
                row.directional_sign = side == 0 ? 1 : -1;
            }
        });
    }
    std::vector<std::size_t> previous(tape.size(), absent);
    for (std::size_t i = 0; i < endpoint.size(); ++i) {
        previous[i] = std::isfinite(endpoint[i]) ? i : i > 0 ? previous[i - 1] : absent;
    }
    for (std::size_t i = 0; i < orders.size(); ++i) {
        auto& row = output[i];
        row.order_id = orders[i].order_id;
        row.shock_feed_known = count != 0;
        const auto cancel = first_cancellation(first_cancel, order_offsets[i], i);
        if (cancel == absent) continue;
        const bool truncated = timestamps[cancel] >= cutoff - 250000000;
        if constexpr (requires { row.cancel_impact_truncated; }) row.cancel_impact_truncated = truncated;
        if (truncated) continue;
        const auto end = std::upper_bound(timestamps.begin(), timestamps.end(), timestamps[cancel] + 250000000) - timestamps.begin();
        if (!end) continue;
        const auto stop = previous[end - 1];
        if (stop == absent || stop < cancel || !std::isfinite(tape[cancel].microprice) || !std::isfinite(tape[cancel].spread)) continue;
        row.cancel_impact = std::tanh((endpoint[stop] - tape[cancel].microprice) / std::max(tape[cancel].spread, tick));
        if constexpr (requires { row.cancel_impact_observed; }) row.cancel_impact_observed = true;
    }
    if (!count) return output;
    std::size_t width = 1;
    while (width < tape.size()) width *= 2;
    for (std::size_t side = 0; side < strengths.size(); ++side) {
        const auto depth = [&](std::size_t i) { return static_cast<double>(side ? tape[i].ask.top_quantity : tape[i].bid.top_quantity); };
        std::vector<double> tree(2 * width, std::numeric_limits<double>::infinity());
        std::vector<double> priority(count, -std::numeric_limits<double>::infinity());
        for (std::size_t i = 0; i < tape.size(); ++i) tree[width + i] = depth(i);
        for (std::size_t i = width - 1; i > 0; --i) tree[i] = std::min(tree[2 * i], tree[2 * i + 1]);
        for (std::size_t i = 0; i < count; ++i) {
            const auto score = strengths[side][i][liquidity];
            if (score > 0.0) priority[i] = std::log(score) + .5 *
                (static_cast<double>(timestamps[i] - timestamps[0]) / 1e9 / wall +
                    static_cast<double>(sequence[i] - sequence[0]) / event_scale);
        }
        std::size_t scan = 0;
        std::deque<std::size_t> candidates;
        std::vector<std::tuple<std::size_t, double, double, double>> active;
        std::vector<double> weights, saturation;
        for (std::size_t i = 0; i < orders.size(); ++i) {
            if (own_side(i) != static_cast<int>(side)) continue;
            const auto position = order_offsets[i];
            while (scan < std::min(count, position) && timestamps[scan] < timestamps[position] && sequence[scan] < sequence[position]) {
                if (std::isfinite(priority[scan])) {
                    while (!candidates.empty() && priority[candidates.back()] <= priority[scan]) candidates.pop_back();
                    candidates.push_back(scan);
                }
                ++scan;
            }
            while (!candidates.empty() && timestamps[candidates.front()] < timestamps[position] - 3110000000LL) candidates.pop_front();
            if (!std::isfinite(visible_qty[i]) || position + 1 >= tape.size()) continue;
            output[i].recovery_observed = true;
            if (candidates.empty()) continue;
            const auto shock = candidates.front();
            auto low = shock + 1 + width, high = position + 1 + width;
            double minimum = std::numeric_limits<double>::infinity();
            while (low < high) {
                if (low & 1U) minimum = std::min(minimum, tree[low++]);
                if (high & 1U) minimum = std::min(minimum, tree[--high]);
                low /= 2;
                high /= 2;
            }
            const auto depletion = std::max(depth(shock) - minimum, 0.0);
            if (depletion <= 0.0) continue;
            const auto added = std::min(visible_qty[i], std::max(depth(position + 1) - depth(position), 0.0));
            active.emplace_back(i, strengths[side][shock][liquidity], depletion, added);
            weights.push_back(-.5 * (static_cast<double>(timestamps[position] - timestamps[shock]) / 1e9 / wall
                + static_cast<double>(sequence[position] - sequence[shock]) / event_scale));
            saturation.push_back(-depletion / depletion_scale);
        }
        opening_math::phase_exp(weights);
        opening_math::numpy_expm1(saturation);
        for (std::size_t i = 0; i < active.size(); ++i) {
            const auto [order, strength, depletion, added] = active[i];
            output[order].refill = (strength * weights[i]) * -saturation[i] * std::clamp(added / depletion, 0.0, 1.0);
        }
    }
    return output;
}
}  // namespace opening_cpp::impact
