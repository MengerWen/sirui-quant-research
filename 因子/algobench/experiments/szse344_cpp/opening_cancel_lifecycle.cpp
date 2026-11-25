#include "opening_cancel_lifecycle.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>

namespace szse344 {
namespace {
constexpr double seconds = 1000000000.0;
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::int64_t close = open + 300 * 1000000000LL;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct OrderLedger {
    std::int64_t submitted = 0, remaining = 0, cancelled = 0;
    std::int64_t last_fill_remaining = 0;
    std::size_t last_fill = std::numeric_limits<std::size_t>::max();
    std::int64_t bid = 0, ask = 0;
    bool target = false;
};

struct CancelChild {
    std::size_t order, event;
    std::int64_t before;
};

struct Lifecycle {
    std::vector<OrderLedger> orders;
    std::vector<CancelChild> cancels;
};

bool public_projection(const Order& order) {
    return order.terminal || order.visibility == Visibility::immediate_no_residual;
}

Lifecycle build_lifecycle(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const OpeningPrestate* tape) {
    Lifecycle lifecycle{std::vector<OrderLedger>(plan.orders.size()), {}};
    std::optional<OpeningReplay> replay;
    if (!tape) replay.emplace(events, plan, day);
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        const auto [slot, ask_slot] = plan.slots[index];
        auto& row = lifecycle.orders[slot];
        const auto& metadata = plan.orders[slot];
        if (event.kind == Kind::order) {
            row.submitted = public_projection(metadata) ? metadata.initial_quantity : event.quantity;
            row.remaining = row.submitted;
            row.target = row.submitted > 0 && event.timestamp >= day + open;
            if (row.target) {
                if (tape) {
                    row.bid = tape->best_prices[index][0];
                    row.ask = tape->best_prices[index][1];
                } else {
                    row.bid = replay->depth().best(Side::buy);
                    row.ask = replay->depth().best(Side::sell);
                }
            }
        } else if (event.kind == Kind::cancel && !(public_projection(metadata)
                                                  && metadata.removed_cancel_sequence == event.sequence)) {
            if (row.target) {
                if (row.remaining < event.quantity) throw std::runtime_error("invalid projected cancellation quantity");
                lifecycle.cancels.push_back({slot, index, row.remaining});
                row.remaining -= event.quantity;
                row.cancelled += event.quantity;
            }
        } else if (event.kind == Kind::trade) {
            for (auto leg : {slot, ask_slot}) {
                auto& order = lifecycle.orders[leg];
                if (!order.target) continue;
                if (order.remaining < event.quantity) throw std::runtime_error("invalid projected fill quantity");
                order.remaining -= event.quantity;
                order.last_fill = index;
                order.last_fill_remaining = order.remaining;
            }
        }
        if (replay) replay->apply_next();
    }
    return lifecycle;
}

struct Weights {
    std::vector<double> argument, value;
    std::vector<std::size_t> order;
    std::vector<bool> invalid;
    explicit Weights(std::size_t orders) : invalid(orders) {}
    void append(std::size_t position, double exponent, double multiplier) {
        order.push_back(position);
        argument.push_back(exponent);
        value.push_back(multiplier);
    }
};

std::vector<double> evaluate(Weights& inputs, std::size_t order_count, std::span<const double> scale = {}) {
    opening_math::phase_exp(inputs.argument);
    std::vector<double> result(order_count);
    for (std::size_t i = 0; i < inputs.order.size(); ++i) {
        const auto value = inputs.value[i] * inputs.argument[i];
        result[inputs.order[i]] += scale.empty() ? value : value * scale[i];
    }
    for (std::size_t i = 0; i < result.size(); ++i) {
        result[i] = inputs.invalid[i] || result[i] > 1.0 + 1e-12 ? missing : std::min(1.0, result[i]);
    }
    return result;
}

double wall_difference(const Event& first, const Event& second) {
    return static_cast<double>(first.timestamp - second.timestamp) / seconds;
}

double event_difference(const Event& first, const Event& second) {
    return static_cast<double>(first.sequence) - static_cast<double>(second.sequence);
}

double ticks(std::int64_t difference, std::int64_t units) {
    if (difference % units) throw std::runtime_error("invalid quote lattice for lifecycle factors");
    return static_cast<double>(difference / units);
}

}  // namespace

CancelLifecycleFactors opening_cancel_lifecycle_factors(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const CancelLifecycleOptions& options,
    const OpeningOrderScoreSink& scores, const OpeningPrestate* tape) {
    opening_math::require_frozen_svml();
    if (options.raw_units_per_tick <= 0) throw std::invalid_argument("lifecycle factors require a quote lattice");
    for (auto scale : {options.wall_seconds, options.event_scale, options.book_decay_ticks, options.marketability_ticks}) {
        if (!(scale > 0) || !std::isfinite(scale)) throw std::invalid_argument("invalid lifecycle score scale");
    }
    auto lifecycle = build_lifecycle(events, plan, day, tape);
    const auto total = lifecycle.orders.size();
    std::array weights{Weights(total), Weights(total), Weights(total), Weights(total), Weights(total)};
    std::vector<double> fleeting_volume;
    for (const auto& child : lifecycle.cancels) {
        const auto& cancel = events[child.event];
        const auto& order = lifecycle.orders[child.order];
        const auto& submit = events[plan.orders[child.order].event];
        const auto wall = wall_difference(cancel, submit);
        const auto gap = event_difference(cancel, submit);
        if (wall < 0 || gap <= 0) {
            for (std::size_t offset = 0; offset < 4; ++offset) weights[offset].invalid[child.order] = true;
        } else {
            const auto mass = static_cast<double>(cancel.quantity) / static_cast<double>(order.submitted);
            const auto score = -0.5 * (wall / options.wall_seconds + std::max(gap - 1.0, 0.0) / options.event_scale);
            weights[0].append(child.order, score, mass);
            weights[1].append(child.order, -wall, mass);
            weights[2].append(child.order, -wall / 3.0, mass);
            weights[3].append(child.order, score, mass);
            fleeting_volume.push_back(static_cast<double>(cancel.quantity) / static_cast<double>(child.before));
        }
        if (order.last_fill == std::numeric_limits<std::size_t>::max()) continue;
        const auto& fill = events[order.last_fill];
        const auto post_gap = event_difference(cancel, fill);
        if (post_gap <= 0) continue;
        const auto post_wall = wall_difference(cancel, fill);
        if (wall < 0 || gap <= 0 || post_wall < 0 || order.last_fill_remaining < cancel.quantity) {
            weights[4].invalid[child.order] = true;
            continue;
        }
        const auto score = -0.5 * (post_wall / options.wall_seconds +
                                   std::max(post_gap - 1.0, 0.0) / options.event_scale);
        weights[4].append(child.order, score, static_cast<double>(cancel.quantity) /
                                static_cast<double>(order.last_fill_remaining));
    }
    const auto fleet_scores = evaluate(weights[3], total, fleeting_volume);
    auto urgency = evaluate(weights[0], total);
    auto one_second = evaluate(weights[1], total);
    auto three_seconds = evaluate(weights[2], total);
    auto post_fill = evaluate(weights[4], total);

    std::vector<double> near_touch(total, missing), same_distance, adverse_gap;
    std::vector<std::size_t> near_orders, selected;
    for (std::size_t i = 0; i < total; ++i) {
        const auto& row = lifecycle.orders[i];
        if (!row.target) continue;
        selected.push_back(i);
        const auto& order = plan.orders[i];
        const auto& submit = events[order.event];
        if (!std::isfinite(fleet_scores[i])) continue;
        if (order.type == OrderType::market) {
            near_touch[i] = 0.0;
            continue;
        }
        const auto same = order.side == Side::buy ? row.bid : row.ask;
        const auto opponent = order.side == Side::buy ? row.ask : row.bid;
        if (!same || !opponent) continue;
        const auto effective = order.type == OrderType::own_best ? same : submit.price;
        const auto distance = ticks(std::abs(effective - same), options.raw_units_per_tick);
        const auto adverse = ticks(std::max<std::int64_t>(0,
            order.side == Side::buy ? opponent - effective : effective - opponent), options.raw_units_per_tick);
        near_orders.push_back(i);
        same_distance.push_back(-distance / options.book_decay_ticks);
        adverse_gap.push_back(-adverse / options.marketability_ticks);
    }
    opening_math::phase_exp(same_distance);
    for (auto& value : adverse_gap) value = std::max(std::exp(value), std::numeric_limits<double>::denorm_min());
    for (std::size_t index = 0; index < near_orders.size(); ++index) {
        const auto order = near_orders[index];
        near_touch[order] = fleet_scores[order] * (1.0 - adverse_gap[index]) * same_distance[index];
    }

    // Directional sums follow the lifecycle's native submit sequence.
    CancelLifecycleFactors result{};
    result.denominator = static_cast<std::int64_t>(selected.size());
    const auto horizon = [](double theta) {
        return static_cast<std::int64_t>(theta * -std::log(0.01) * seconds);
    };
    const auto ordinary = horizon(options.wall_seconds);
    const std::array horizons{ordinary, ordinary, horizon(1.0), horizon(3.0), ordinary, ordinary, ordinary};
    for (auto i : selected) {
        const auto& order = lifecycle.orders[i];
        const auto& event = events[plan.orders[i].event];
        auto& side = result.directions[plan.orders[i].side == Side::buy ? 0 : 1];
        ++side.order_count;
        const std::array values{static_cast<double>(order.cancelled) / static_cast<double>(order.submitted),
            urgency[i], one_second[i], three_seconds[i], fleet_scores[i], near_touch[i], post_fill[i]};
        for (std::size_t col = 0; col < values.size(); ++col) {
            const bool observed = event.timestamp <= day + close - horizons[col] && std::isfinite(values[col]);
            if (scores) scores(event.id, col, observed ? values[col] : 0.0, observed);
            if (observed) {
                side.numerator[col] += values[col];
                ++side.observable[col];
            }
        }
    }
    for (auto& side : result.directions) {
        for (std::size_t col = 0; col < side.value.size(); ++col) {
            side.value[col] = result.denominator > 0 ? side.numerator[col] / static_cast<double>(result.denominator) : missing;
        }
    }
    return result;
}

}  // namespace szse344
