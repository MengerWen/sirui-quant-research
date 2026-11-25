#include "opening_cancel_lifecycle.hpp"
#include "opening_impacts.hpp"
#include "../szse344_cpp/opening_math.hpp"

namespace sse340 {
namespace {
namespace math = szse344::opening_math;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr double seconds = static_cast<double>(second);

double exp_numpy(double exponent) {
    math::phase_exp({&exponent, 1});
    return exponent;
}

std::array<double, 7> score_order(const OpeningReplay& replay, const Lifecycle& life,
    const OpeningEventState& submit, const CancelLifecycleOptions& options) {
    const auto total = static_cast<double>(life.quantity);
    std::array<double, 7> values{life.cancelled / total};
    const Event* last_fill = life.last_trade == absent ? nullptr : &replay.events[life.last_trade].event;
    Integer fill_remaining = 0;
    if (last_fill) {
        for (Integer i = life.child_end; i > life.child_begin; --i) {
            const auto& child = replay.children[i - 1];
            if (child.event_pos != life.last_trade) continue;
            fill_remaining = child.after;
            break;
        }
    }
    for (Integer i = life.child_begin; i < life.child_end; ++i) {
        const auto& child = replay.children[i];
        if (child.leg != Leg::cancel) continue;
        const auto& cancel = replay.events[child.event_pos].event;
        const auto dt = static_cast<double>(cancel.ts - life.submit_ts) / seconds;
        const auto gap = static_cast<double>(cancel.seq) - static_cast<double>(life.submit_seq);
        const auto mass = cancel.qty / total;
        const auto elapsed = -0.5 * (dt / options.wall_seconds + std::max(gap - 1.0, 0.0) / options.event_scale);
        std::array weights{elapsed, -dt, -dt / 3.0, 0.0};
        const auto post_gap = last_fill ? static_cast<double>(cancel.seq) - static_cast<double>(last_fill->seq) : 0.0;
        if (post_gap > 0.0) {
            const auto post_dt = static_cast<double>(cancel.ts - last_fill->ts) / seconds;
            weights[3] = -0.5 * (post_dt / options.wall_seconds + std::max(post_gap - 1.0, 0.0) / options.event_scale);
        }
        math::phase_exp(weights);
        values[1] += mass * weights[0];
        values[2] += mass * weights[1];
        values[3] += mass * weights[2];
        values[4] += (mass * weights[0]) * (static_cast<double>(cancel.qty) / child.before);
        if (post_gap > 0.0 && fill_remaining > 0 && cancel.qty <= fill_remaining) {
            values[6] += (static_cast<double>(cancel.qty) / fill_remaining) * weights[3];
        }
    }
    for (auto& value : values) value = value > 1.0 + 1e-12 ? missing : std::min(value, 1.0);
    const auto& action = *submit.action;
    const auto& fact = *submit.order;
    const bool buy = fact.side == Side::buy;
    const auto own = action.before.sides[buy ? 0 : 1].levels[0].price;
    const auto other = action.before.sides[buy ? 1 : 0].levels[0].price;
    values[5] = missing;
    if (own > 0 && (!fact.has_add() || fact.initial_quantity > 0)) {
        values[5] = 0.0;
    } else if (own > 0 && other > 0) {
        const auto tick = static_cast<double>(options.raw_units_per_tick);
        const auto distance = std::abs(static_cast<double>(fact.price()) - own) / tick;
        const auto gap = static_cast<double>(buy ? other - fact.display_price : fact.display_price - other);
        const auto marketability = exp_numpy(-std::max(gap, 0.0) / (options.marketability_ticks * tick));
        values[5] = values[4] * (1.0 - marketability) * exp_numpy(-distance / options.book_decay_ticks);
    }
    return values;
}
}  // namespace

CancelLifecycleFactors opening_cancel_lifecycle_factors(const OpeningReplay& replay, const Window& window,
    const CancelLifecycleOptions& options, const OpeningOrderScoreSink& scores, const OpeningPrestate* shared) {
    if (options.raw_units_per_tick <= 0) throw std::invalid_argument("lifecycle factors require a quote lattice");
    for (const auto scale : {options.wall_seconds, options.event_scale, options.book_decay_ticks, options.marketability_ticks}) {
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid lifecycle score scale");
    }
    math::require_frozen_svml();
    const auto owning = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto submits = opening_submit_states(shared ? *shared : *owning);
    const auto horizon = [](double scale) { return static_cast<Integer>(scale * -std::log(0.01) * seconds); };
    const auto ordinary = horizon(options.wall_seconds);
    const std::array horizons{ordinary, ordinary, horizon(1.0), horizon(3.0), ordinary, ordinary, ordinary};
    CancelLifecycleFactors result{};
    for (std::size_t i = 0; i < replay.lifecycle.size(); ++i) {
        const auto& life = replay.lifecycle[i];
        if (!life.count_eligible) continue;
        const auto& submit = *submits[i];
        ++result.denominator;
        auto& side = result.directions[submit.order->side == Side::buy ? 0 : 1];
        ++side.order_count;
        const auto values = score_order(replay, life, submit, options);
        for (std::size_t slot = 0; slot < values.size(); ++slot) {
            const bool observed = life.submit_ts <= window.end - horizons[slot] && std::isfinite(values[slot]);
            if (scores) scores(life.order_id, slot, observed ? values[slot] : 0.0, observed);
            if (observed) {
                side.numerator[slot] += values[slot];
                ++side.observable[slot];
            }
        }
    }
    for (auto& side : result.directions) {
        for (std::size_t slot = 0; slot < side.value.size(); ++slot) {
            side.value[slot] = result.denominator ? side.numerator[slot] / result.denominator : missing;
        }
    }
    return result;
}
}  // namespace sse340
