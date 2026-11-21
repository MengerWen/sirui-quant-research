#include "opening_f40.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <tuple>

#ifdef SZSE344_OPENING_CANDIDATES
#include "opening_math.hpp"

extern "C" int pair_f40_finite_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
    const std::int64_t* const* integers, const double* const* values, const double* parameters,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios, std::int64_t* counts) noexcept;
extern "C" int pair_f40_finite_cached_features(std::int64_t episode, std::int64_t order, std::int64_t count,
    const std::int64_t* const* integers, const double* const* values, const double* parameters,
    const std::int32_t* order_rank, const std::int64_t* episode_base, const double* terms,
    std::int64_t* episodes, std::int64_t* orders, double* bases, std::int64_t* counts) noexcept;
#endif

namespace szse344 {

std::vector<F40Episode> opening_f40_episodes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double maximum_seconds, std::int64_t maximum_event_gap) {
    if (!std::isfinite(maximum_seconds) || maximum_seconds < 0 || maximum_event_gap < 0) {
        throw std::invalid_argument("invalid F40 episode gates");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    struct LimitOrder {
        std::size_t previous;
        bool target = false, marketable = false;
    };
    struct Leg {
        std::size_t owner, trade;
    };
    std::vector<LimitOrder> orders(plan.orders.size(), {events.size()});
    std::vector<Leg> passive;
    OpeningReplay replay(events, plan, day);
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        const auto [left, right] = plan.slots[index];
        if (event.kind == Kind::order) {
            const auto& order = plan.orders[left];
            const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
            if (order.type == OrderType::limit && event.timestamp >= start && (!projected || order.initial_quantity > 0)) {
                const auto opponent = replay.depth().best(order.side == Side::buy ? Side::sell : Side::buy);
                const bool crosses = order.side == Side::buy ? event.price >= opponent : event.price <= opponent;
                orders[left] = {index, true, crosses && opponent > 0 && event.price > 0};
            }
        } else if (event.kind == Kind::trade) {
            const auto classify = [&](std::size_t own, std::size_t other, Side expected) {
                const auto& order = plan.orders[own];
                auto& state = orders[own];
                if (!state.target) return;
                const auto& submit = events[order.event];
                const auto& opposite = events[plan.orders[other].event];
                const bool active = order.side == expected && order.event < index && plan.orders[other].event < index
                    && submit.sequence > opposite.sequence && event.sequence > submit.sequence
                    && state.previous + 1 == index && state.marketable;
                if (!active && event.price > 0 && event.quantity > 0) passive.push_back({own, index});
                state.previous = index;
            };
            classify(left, right, Side::buy);
            classify(right, left, Side::sell);
        } else {
            orders[left].previous = index;
        }
        replay.apply_next();
    }
    std::sort(passive.begin(), passive.end(), [&](const Leg& left, const Leg& right) {
        const auto& lhs = events[left.trade];
        const auto& rhs = events[right.trade];
        return std::tie(events[plan.orders[left.owner].event].id, lhs.price, lhs.timestamp, lhs.sequence)
             < std::tie(events[plan.orders[right.owner].event].id, rhs.price, rhs.timestamp, rhs.sequence);
    });
    std::vector<F40Episode> result;
    for (const auto leg : passive) {
        const auto& trade = events[leg.trade];
        const auto& order = plan.orders[leg.owner];
        const auto id = events[order.event].id;
        if (!result.empty()) {
            auto& last = result.back();
            const auto event_gap = trade.sequence - last.end_sequence;
            const auto wall_gap = static_cast<double>(trade.timestamp - last.end_time) / 1e9;
            if (last.order_id == id && last.price == trade.price && event_gap >= 0 && event_gap <= maximum_event_gap
                && wall_gap >= 0 && wall_gap <= maximum_seconds) {
                last.end_time = trade.timestamp;
                last.end_sequence = trade.sequence;
                last.consumed += static_cast<double>(trade.quantity);
                continue;
            }
        }
        result.push_back({id, trade.price, trade.timestamp, trade.sequence, order.side, static_cast<double>(trade.quantity)});
    }
    return result;
}

#ifdef SZSE344_OPENING_CANDIDATES
namespace {
struct F40QuantityTable {
    std::vector<std::int32_t> order_rank;
    std::vector<std::int64_t> episode_base;
    std::vector<double> terms;
};

F40QuantityTable f40_quantity_table(std::span<const double> submitted, std::span<const double> consumed,
    std::int64_t pairs, double upper, double lower, double scale) {
    constexpr std::size_t max_terms = 4 * 1024 * 1024 / sizeof(double);
    if (pairs < 65'536 || !std::isfinite(upper) || !(lower > 0.0)) return {};
    const auto positive = [](double value) { return value > 0.0 && std::isfinite(value); };
    if (!std::all_of(submitted.begin(), submitted.end(), positive)
            || !std::all_of(consumed.begin(), consumed.end(), positive)) return {};
    const auto distinct = [](std::span<const double> values) {
        std::vector<double> result(values.begin(), values.end());
        std::sort(result.begin(), result.end());
        result.erase(std::unique(result.begin(), result.end()), result.end());
        return result;
    };
    const auto order_values = distinct(submitted);
    const auto episode_values = distinct(consumed);
    const auto width = order_values.size();
    if (!width || episode_values.size() > max_terms / width) return {};
    const auto cells = width * episode_values.size();
    if (cells > static_cast<std::uint64_t>(pairs / 4)) return {};

    F40QuantityTable table;
    table.order_rank.reserve(submitted.size());
    for (double value : submitted) {
        table.order_rank.push_back(static_cast<std::int32_t>(
            std::lower_bound(order_values.begin(), order_values.end(), value) - order_values.begin()));
    }
    table.episode_base.reserve(consumed.size());
    for (double value : consumed) {
        const auto rank = std::lower_bound(episode_values.begin(), episode_values.end(), value) - episode_values.begin();
        table.episode_base.push_back(static_cast<std::int64_t>(rank * width));
    }
    table.terms.reserve(cells);
    for (double old_quantity : episode_values) {
        for (double new_quantity : order_values) {
            const auto ratio = new_quantity / old_quantity;
            table.terms.push_back(ratio >= lower && ratio <= upper ? ratio : std::numeric_limits<double>::quiet_NaN());
        }
    }
    opening_math::depth_log(table.terms);
    for (auto& value : table.terms) value = std::abs(value) / scale;
    return table;
}
}  // namespace

std::array<F40CandidateScan, 2> visit_f40_positions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40PositionVisitor& visitor) {
    opening_math::require_frozen_svml();
    if (options.wall_ns < 0 || options.wall_ns > 86400000000000LL || options.maximum_event_gap < 0
            || options.raw_units_per_tick <= 0 || !(options.penalty > 0 && options.penalty < 1)) {
        throw std::invalid_argument("invalid recorded F40 candidate parameters");
    }
    for (double scale : {options.maximum_price_gap, options.wall_scale, options.event_scale, options.price_scale,
            options.quantity_scale}) {
        if (!std::isfinite(scale) || scale <= 0) throw std::invalid_argument("invalid recorded F40 scales");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    std::array<std::vector<std::size_t>, 2> order_axis, episode_axis;
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& order = plan.orders[slot];
        const auto& submit = events[order.event];
        if (order.type == OrderType::limit && submit.timestamp >= start && submit.price > 0
                && (!(order.terminal || order.visibility == Visibility::immediate_no_residual)
                    || order.initial_quantity > 0)) {
            order_axis[order.side == Side::buy ? 0 : 1].push_back(slot);
        }
    }
    for (std::size_t i = 0; i < episodes.size(); ++i) {
        episode_axis[episodes[i].side == Side::buy ? 0 : 1].push_back(i);
    }
    const auto log_penalty = -3.0 * std::log(options.penalty);
    // Each retained score adds only nonpositive terms. Allow for rounding in the
    // independent terms and frozen vector log/exp before rejecting a pair here.
    const auto limit = log_penalty + 1e-8 * std::max(1.0, log_penalty);
    const auto log_ratio_limit = limit * options.quantity_scale;
    const auto bounded_price = limit * options.price_scale;
    const std::array<double, 11> params{static_cast<double>(options.raw_units_per_tick),
        static_cast<double>(options.maximum_event_gap), options.maximum_price_gap, bounded_price,
        log_ratio_limit < 709.0 ? std::exp(log_ratio_limit) : INFINITY,
        log_ratio_limit < 709.0 ? std::exp(-log_ratio_limit) : 0.0,
        options.wall_scale, options.event_scale, options.price_scale, options.quantity_scale,
        -bounded_price / options.price_scale};
    std::array<F40CandidateScan, 2> result{};
    constexpr std::int64_t tile = 250000;
    std::vector<std::int64_t> output_episode(tile), output_order(tile);
    std::vector<double> base(tile), ratio(tile);
    for (std::size_t side = 0; side < result.size(); ++side) {
        auto& selected = order_axis[side];
        const auto& ids = episode_axis[side];
        if (selected.empty() || ids.empty()) continue;
        std::stable_sort(selected.begin(), selected.end(), [&](auto lhs, auto rhs) {
            const auto& left = events[plan.orders[lhs].event];
            const auto& right = events[plan.orders[rhs].event];
            return std::tie(left.timestamp, left.sequence, left.id) < std::tie(right.timestamp, right.sequence, right.id);
        });
        std::vector<std::int64_t> order_time, starts, stops, end_sequence, end_time, cumulative;
        std::array<std::vector<double>, 6> floats;
        for (auto slot : selected) {
            const auto& order = plan.orders[slot];
            const auto& submit = events[order.event];
            order_time.push_back(submit.timestamp);
            floats[0].push_back(static_cast<double>(submit.sequence));
            floats[1].push_back(static_cast<double>(submit.price));
            const auto quantity = order.terminal || order.visibility == Visibility::immediate_no_residual
                ? order.initial_quantity : submit.quantity;
            floats[2].push_back(static_cast<double>(quantity));
        }
        std::int64_t total = 0;
        for (auto i : ids) {
            const auto& episode = episodes[i];
            const auto end = episode.end_time;
            const auto latest = end > INT64_MAX - options.wall_ns ? INT64_MAX : end + options.wall_ns;
            const auto first = std::upper_bound(order_time.begin(), order_time.end(), end);
            const auto last = std::upper_bound(first, order_time.end(), latest);
            starts.push_back(first-order_time.begin());
            stops.push_back(last-order_time.begin());
            end_sequence.push_back(episode.end_sequence);
            end_time.push_back(end);
            floats[4].push_back(static_cast<double>(episode.price));
            floats[5].push_back(episode.consumed);
            total += last-first;
            cumulative.push_back(total);
        }
        const std::array<const std::int64_t*, 5> integers{
            starts.data(), stops.data(), end_sequence.data(), order_time.data(), end_time.data()};
        std::array<const double*, 6> values;
        for (std::size_t col = 0; col < values.size(); ++col) values[col] = floats[col].data();
        const auto quantity = std::isfinite(params[3])
            ? f40_quantity_table(floats[2], floats[5], total, params[4], params[5], options.quantity_scale)
            : F40QuantityTable{};
        const bool cached = !quantity.terms.empty();
        for (std::int64_t begin = 0; begin < total; begin += tile) {
            const auto episode = std::upper_bound(cumulative.begin(), cumulative.end(), begin) - cumulative.begin();
            const auto order = starts[episode] + begin - (episode ? cumulative[episode-1] : 0);
            const auto count = std::min(tile, total-begin);
            std::array<std::int64_t, 2> counts;
            const auto status = cached
                ? pair_f40_finite_cached_features(episode, order, count, integers.data(), values.data(), params.data(),
                    quantity.order_rank.data(), quantity.episode_base.data(), quantity.terms.data(),
                    output_episode.data(), output_order.data(), base.data(), counts.data())
                : pair_f40_finite_linear_features(episode, order, count, integers.data(), values.data(), params.data(),
                    output_episode.data(), output_order.data(), base.data(), ratio.data(), counts.data());
            if (status) {
                throw std::runtime_error("F40 native feature cursor failed");
            }
            result[side].eligible += counts[1];
            const auto size = static_cast<std::size_t>(counts[0]);
            if (!cached) {
                opening_math::depth_log(std::span(ratio).first(size));
                for (std::size_t row = 0; row < size; ++row) {
                    base[row] = (base[row] - std::abs(ratio[row]) / options.quantity_scale) / 3.0;
                }
            }
            opening_math::phase_exp(std::span(base).first(size));
            for (std::size_t row = 0; row < size; ++row) {
                if (!(base[row] > options.penalty)) continue;
                ++result[side].positive;
                visitor(side == 0 ? Side::buy : Side::sell, ids[output_episode[row]], selected[output_order[row]], base[row]);
            }
        }
    }
    return result;
}

std::array<F40CandidateScan, 2> visit_f40_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40CandidateVisitor& visitor) {
    return visit_f40_positions(events, plan, day, episodes, options,
        [&](Side side, std::size_t episode, std::size_t order, double weight) {
            const auto& submit = events[plan.orders[order].event];
            visitor(side, {static_cast<std::int64_t>(episode), episodes[episode].end_sequence,
                submit.id, submit.sequence, weight});
        });
}
#endif

}  // namespace szse344
