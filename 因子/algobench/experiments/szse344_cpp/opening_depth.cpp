#include "opening_depth.hpp"
#include "opening_math.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace szse344 {
namespace {
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr std::int64_t second = 1000000000;
constexpr std::int64_t minute = 60 * second;
constexpr std::int64_t open = (9 * 60 + 30) * minute;
constexpr std::int64_t close = open + 5 * minute;
constexpr std::int64_t cancel_delay = second / 10;

enum class Truth : std::int8_t { unknown = -1, no = 0, yes = 1 };

struct Quote {
    std::int64_t price = 0, quantity = 0;
};

struct Checkpoint {
    Quote bid, ask;
    bool crossed() const { return bid.price > 0 && ask.price > 0 && bid.price >= ask.price; }
    Quote opposite(Side side) const { return side == Side::buy ? ask : bid; }
};

struct OrderState {
    Quote best, second_best;
    std::size_t last_active = 0;
    std::int64_t remaining = 0, active = 0, best_active = 0, last_trade = -1, cancel_end = -1;
    bool ended = false, passive = false, uncertain = false;
    bool crossed = false;
};

template <class Levels>
Quote quote(const Levels& levels, bool second_best = false) {
    auto next = levels.begin();
    if (second_best && next != levels.end()) ++next;
    return next == levels.end() ? Quote{} : Quote{next->first, next->second};
}

Checkpoint checkpoint(const DepthState& state) {
    return {quote(state.bids), quote(state.asks)};
}

bool can_reach(Side side, std::int64_t limit, std::int64_t price) {
    return price > 0 && (side == Side::buy ? limit >= price : limit <= price);
}

Truth observed(bool value) {
    return value ? Truth::yes : Truth::no;
}

double numeric(Truth value) {
    return value == Truth::unknown ? missing : static_cast<double>(value);
}

double all_of(std::initializer_list<double> values) {
    const bool zero = std::find(values.begin(), values.end(), 0.0) != values.end();
    if (zero) return 0.0;
    return std::all_of(values.begin(), values.end(), [](double value) { return value == 1.0; }) ? 1.0 : missing;
}

// The side mask selects a contiguous NumPy sum, with NaNs replaced by positive zero.
double pairwise_sum(std::span<const double> data) {
    if (data.size() < 8) {
        double result = -0.0;
        for (auto value : data) result += value;
        return result;
    }
    if (data.size() <= 128) {
        std::array<double, 8> sums;
        std::copy_n(data.begin(), sums.size(), sums.begin());
        const auto multiple = data.size() - data.size() % 8;
        for (std::size_t index = 8; index < multiple; index += 8) {
            for (std::size_t lane = 0; lane < 8; ++lane) sums[lane] += data[index + lane];
        }
        double result = ((sums[0] + sums[1]) + (sums[2] + sums[3])) +
                        ((sums[4] + sums[5]) + (sums[6] + sums[7]));
        for (auto index = multiple; index < data.size(); ++index) result += data[index];
        return result;
    }
    auto middle = data.size() / 2;
    middle -= middle % 8;
    return pairwise_sum(data.first(middle)) + pairwise_sum(data.subspan(middle));
}

double entropy(const std::array<std::int64_t, 5>& bins, double total) {
    std::array<double, 5> probabilities{};
    std::size_t count = 0;
    for (auto quantity : bins) {
        if (quantity > 0) {
            probabilities[count++] = static_cast<double>(quantity) / total;
        }
    }
    auto terms = probabilities;
    auto active = std::span(terms).first(count);
    opening_math::depth_log(active);
    for (std::size_t i = 0; i < active.size(); ++i) active[i] *= probabilities[i];
    double normalizer = 5.0;
    opening_math::depth_log({&normalizer, 1});
    return -(0.0 + pairwise_sum(active)) / normalizer;
}

void apply_trade(const Event& event, const EventSlots& slots, std::size_t index,
        const ReplayPlan& plan, std::span<const Event> events, std::span<OrderState> orders,
        const Checkpoint& post, std::int64_t start) {
    const auto [bid, ask] = slots;
    if (plan.orders[bid].side != Side::buy || plan.orders[ask].side != Side::sell) {
        throw std::runtime_error("SZSE depth trade side conservation failure");
    }
    const auto active = std::max(bid, ask);
    auto& state = orders[active];
    const auto& info = plan.orders[active];
    const auto& submit = events[info.event];
    const bool target = submit.timestamp >= start;
    bool known = state.last_active == index - 1 && !state.ended;
    if (known && target) {
        known = state.best.price > 0 && (info.type == OrderType::market ||
            (info.type == OrderType::limit && can_reach(info.side, submit.price, state.best.price)));
    }
    for (auto slot : {bid, ask}) {
        auto& leg = orders[slot];
        leg.remaining -= event.quantity;
        if (known && slot == active) {
            leg.active += event.quantity;
            if (target && event.price == leg.best.price) leg.best_active += event.quantity;
            leg.last_trade = event.timestamp;
            leg.last_active = index;
        } else if (known) {
            leg.passive = true;
            leg.ended = true;
        } else {
            leg.uncertain = true;
        }
        if (!leg.remaining) leg.ended = true;
    }
    if (known && state.remaining > 0 && info.type == OrderType::limit
        && !can_reach(info.side, submit.price, post.opposite(info.side).price)) state.ended = true;
}

struct Score {
    std::array<double, 12> values;
    std::array<DepthUnknown, 12> reasons;
};

Score score_order(const Event& event, const Order& info, const OrderState& state,
        const Quote& lag, bool lag_known, std::int64_t end, double adjacent) {
    constexpr auto yes = Truth::yes;
    constexpr auto no = Truth::no;
    constexpr auto unknown = Truth::unknown;
    const auto best = state.best.quantity;
    const auto second_best = state.second_best.quantity;
    const auto amount = event.quantity;
    const auto a = state.crossed ? unknown
        : observed(best > 0 && (info.type == OrderType::market ||
            (info.type == OrderType::limit && can_reach(info.side, event.price, state.best.price))));
    const auto reach = !state.crossed && info.type == OrderType::limit && best > 0 && second_best > 0
        ? observed(can_reach(info.side, event.price, state.second_best.price)) : unknown;
    const auto first_only = a != unknown && reach != unknown ? observed(a == yes && reach == no) : unknown;
    const auto confirmed = !state.uncertain && state.ended
        ? observed(state.active == best && state.best_active == best && best > 0) : unknown;
    auto excess = state.passive || confirmed == no ? no : unknown;
    if (excess == unknown && confirmed == yes && state.last_trade >= 0) {
        if (state.cancel_end >= 0) excess = observed(state.cancel_end - state.last_trade <= cancel_delay);
        else if (state.last_trade + cancel_delay < end) excess = no;
    }
    const double aggressive = numeric(a);
    const double exact = a == unknown ? missing : all_of({aggressive, numeric(observed(amount == best))});
    const auto fresh = lag_known ? observed(best != lag.quantity && state.best.price == lag.price) : unknown;
    const double soft = amount <= best && best > 0
        ? std::max(0.0, 1.0 - static_cast<double>(best - amount) / (0.01 * static_cast<double>(best))) : 0.0;
    if (best > INT64_MAX - second_best) throw std::runtime_error("SZSE two-level depth quantity overflow");
    Score result{{
        exact, all_of({exact, numeric(confirmed)}), all_of({exact, numeric(reach)}),
        all_of({exact, numeric(first_only)}),
        all_of({aggressive, numeric(observed(best >= 100 && amount == best / 100 * 100))}),
        aggressive * soft, all_of({exact, numeric(fresh)}), exact == 0 || adjacent == 0 ? 0.0 : exact * adjacent,
        all_of({aggressive, numeric(reach), second_best > 0 ? 1.0 : missing,
            numeric(observed(amount == best + second_best))}),
        all_of({aggressive, numeric(observed(amount > best)), numeric(first_only), numeric(confirmed), numeric(excess)}),
        exact, exact}, {}};
    result.reasons.fill(state.crossed ? DepthUnknown::book : DepthUnknown::dependency);
    result.reasons[1] = DepthUnknown::initial_execution;
    result.reasons[6] = DepthUnknown::lag;
    result.reasons[7] = DepthUnknown::adjacency;
    result.reasons[9] = DepthUnknown::remainder_cancel;
    if (state.crossed) result.values.fill(missing);
    return result;
}
}  // namespace

DepthFactors opening_depth_factors(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day) {
    opening_math::require_frozen_depth_math();
    OpeningReplay replay(events, plan, day);
    std::vector<OrderState> orders(plan.orders.size());
    std::vector<Checkpoint> checkpoints;
    checkpoints.reserve(events.size());
    const auto start = day + open, end = day + close;
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (index && event.timestamp < events[index - 1].timestamp) {
            throw std::runtime_error("SZSE depth event time reverses native sequence");
        }
        const auto& slots = plan.slots[index];
        if (event.kind == Kind::order) {
            const auto& depth = replay.depth();
            const auto side = plan.orders[slots.first].side;
            auto& order = orders[slots.first];
            const auto pre = checkpoint(depth);
            order.best = pre.opposite(side);
            order.second_best = side == Side::buy ? quote(depth.asks, true) : quote(depth.bids, true);
            order.last_active = index;
            order.remaining = event.quantity;
            order.crossed = pre.crossed();
        }
        replay.apply_next();
        checkpoints.push_back(checkpoint(replay.depth()));
        if (event.kind == Kind::trade) {
            apply_trade(event, slots, index, plan, events, orders, checkpoints.back(), start);
        } else if (event.kind == Kind::cancel) {
            auto& order = orders[slots.first];
            order.remaining -= event.quantity;
            order.ended = true;
            if (!order.remaining) order.cancel_end = event.timestamp;
        }
    }

    DepthFactors result{};
    std::array<std::array<std::vector<double>, 12>, 2> sums;
    std::array<std::array<std::int64_t, 5>, 2> bins{};
    std::array<std::vector<std::size_t>, 2> recency_positions;
    std::array<std::vector<double>, 2> recency_exponents;
    std::array<std::size_t, 2> previous{plan.orders.size(), plan.orders.size()};
    std::array<double, 2> previous_exact{missing, missing};
    std::size_t lag_position = 0;
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& info = plan.orders[slot];
        const auto& event = events[info.event];
        if (event.timestamp < start || (!info.initial_quantity && !info.published_remainder)) continue;
        const auto& order = orders[slot];
        const auto side = info.side == Side::buy ? 0 : 1;
        ++result.orders;
        ++result.side_orders[side];
        const auto lag_time = event.timestamp - second;
        while (lag_position < events.size() && events[lag_position].timestamp < lag_time) ++lag_position;
        const auto& lag = checkpoints[lag_position ? lag_position - 1 : 0];
        const bool lag_known = lag_position && !lag.crossed() && !order.crossed;
        const auto prior = previous[side];
        double adjacent = 0;
        if (prior != plan.orders.size()) {
            const auto& submit = events[plan.orders[prior].event];
            if (orders[prior].crossed) adjacent = missing;
            else if (event.timestamp - submit.timestamp <= second && submit.quantity != event.quantity) {
                adjacent = previous_exact[side];
            }
        }
        const auto score = score_order(event, info, order, lag.opposite(info.side), lag_known, end, adjacent);
        const bool candidate = order.crossed || (order.best.price > 0 && (info.type == OrderType::market ||
            (info.type == OrderType::limit && can_reach(info.side, event.price, order.best.price))));
        if (candidate) {
            previous[side] = slot;
            previous_exact[side] = score.values[0];
        }
        if (score.values[11] == 1.0) ++bins[side][(event.timestamp - start) / minute];
        if (score.values[10] == 1.0) {
            recency_positions[side].push_back(sums[side][10].size());
            recency_exponents[side].push_back(-static_cast<double>(end - event.timestamp) / static_cast<double>(minute));
        }
        for (std::size_t index = 0; index < score.values.size(); ++index) {
            const auto value = score.values[index];
            const bool known = std::isfinite(value);
            auto& dest = result.sides[side][index];
            sums[side][index].push_back(known ? value : 0.0);
            dest.observable += known;
            if (!known) ++dest.unknown[static_cast<std::size_t>(score.reasons[index])];
        }
    }
    for (std::size_t side = 0; side < result.sides.size(); ++side) {
        opening_math::depth_exp2(recency_exponents[side]);
        for (std::size_t i = 0; i < recency_positions[side].size(); ++i) {
            sums[side][10][recency_positions[side][i]] = recency_exponents[side][i];
        }
        for (std::size_t i = 0; i < result.sides[side].size(); ++i) {
            auto& factor = result.sides[side][i];
            factor.numerator = 0.0 + pairwise_sum(sums[side][i]);
            factor.entropy = missing;
            if (i == 11 && factor.numerator != 0) {
                factor.entropy = entropy(bins[side], factor.numerator);
                factor.numerator *= factor.entropy;
            }
            factor.value = !result.orders || (result.side_orders[side] && !factor.observable)
                ? missing : factor.numerator / static_cast<double>(result.orders);
        }
    }
    return result;
}

}  // namespace szse344
