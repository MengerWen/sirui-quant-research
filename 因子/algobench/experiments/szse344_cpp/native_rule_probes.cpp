#include "native_rule_probes.hpp"
#include "opening_prestate.hpp"

#include <algorithm>
#include <chrono>
#include <stdexcept>

namespace szse344 {
namespace {

constexpr std::int64_t day_ns = 86'400 * probe_second;
constexpr std::int64_t morning_end = 11 * 3600 + 30 * 60;
constexpr std::int64_t afternoon_start = 13 * 3600;
constexpr std::int64_t raw_units_per_cent = 100;
constexpr std::array directions{Side::buy, Side::sell};

constexpr std::int64_t midnight(std::chrono::year_month_day date) {
    return std::chrono::sys_days(date).time_since_epoch().count() * day_ns;
}

std::int64_t continuous_before(std::int64_t offset) {
    return std::clamp(offset - probe_open * probe_second, std::int64_t{0},
                      (morning_end - probe_open) * probe_second)
        + std::clamp(offset - afternoon_start * probe_second, std::int64_t{0},
                     (probe_close - afternoon_start) * probe_second);
}

bool in_continuous(std::int64_t offset) {
    return (offset >= probe_open * probe_second && offset < morning_end * probe_second)
        || (offset >= afternoon_start * probe_second && offset < probe_close * probe_second);
}

std::int64_t cents(std::int64_t raw_price) {
    if (raw_price <= 0 || raw_price % raw_units_per_cent != 0) {
        throw std::runtime_error("native probes require positive stock prices on the cent grid");
    }
    return raw_price / raw_units_per_cent;
}

std::int64_t quote_cents(const DepthLevel& level) {
    return level.second > 0 ? cents(level.first) : 0;
}

std::size_t binding_index(CageBinding value) {
    return static_cast<std::size_t>(value);
}

std::int64_t directional_gap(Side side, std::int64_t price, std::int64_t reference) {
    return static_cast<int>(side) * (price - reference);
}

void add_depth(CageStats& stats, std::int64_t duration, double outside, double blocked) {
    stats.depth_ns += duration;
    stats.outside_share_ns += outside * static_cast<double>(duration);
    stats.reference_blocked_share_ns += blocked * static_cast<double>(duration);
}

void observe_depth(NativeProbeSide& result, Side side, std::span<const DepthLevel> levels,
    const CageBound& bound, std::int64_t duration, double reference_shares) {
    double total = 0, outside = 0;
    for (const auto& level : levels) {
        const auto quantity = static_cast<double>(level.second);
        total += quantity;
        if (directional_gap(side, cents(level.first), bound.cents) > 0) outside += quantity;
    }
    if (total == 0) return;
    const auto available = std::min(total, reference_shares);
    const auto blocked = 1.0 - std::min(total - outside, reference_shares) / available;
    add_depth(result.cage[0], duration, outside / total, blocked);
    add_depth(result.cage[binding_index(bound.binding)], duration, outside / total, blocked);
}

void observe_cage_order(CageStats& stats, std::int64_t distance, CageReference reference) {
    ++stats.eligible;
    ++stats.references[static_cast<std::size_t>(reference)];
    if (distance < 0) ++stats.outside;
    for (std::size_t k = 0; k < stats.clustered.size(); ++k) {
        if (distance >= 0 && distance <= static_cast<std::int64_t>(k)) ++stats.clustered[k];
    }
}

void observe_sweep(LimitSweepStats& stats, const Event& event, const Order& order,
    std::span<const DepthLevel> levels, std::int64_t limit, std::int64_t opposite, bool has_successor) {
    const auto distance = directional_gap(order.side, limit, opposite);
    const auto sweepable = std::count_if(levels.begin(), levels.end(), [&](const DepthLevel& level) {
        return directional_gap(order.side, limit, cents(level.first)) >= 0;
    });
    ++stats.eligible;
    if (distance >= 1) ++stats.exposed;
    stats.sweepable_levels += sweepable;
    const auto amount = static_cast<double>(limit) * static_cast<double>(event.quantity) / 100.0;
    stats.submitted_amount += amount;
    stats.weighted_distance += amount * static_cast<double>(distance);
    const bool unproven_zero = !has_successor && order.initial_quantity == 0 && distance >= 0;
    if (order.terminal || unproven_zero) return;
    ++stats.gap_observed;
    if (order.initial_levels == 0) ++stats.zero_fill;
    stats.actual_levels += order.initial_levels;
    stats.gap_levels += sweepable - order.initial_levels;
}

}  // namespace

int probe_rule_edition(std::int64_t day) {
    using namespace std::chrono;
    if (day < midnight(2023y / April / 10) || day >= midnight(2026y / November / 1)
        || day % day_ns != 0) {
        throw std::invalid_argument("native probe date is outside the supported rule editions or research cutoff");
    }
    return day < midnight(2026y / July / 6) ? 2023 : 2026;
}

std::optional<CageBound> cage_bound(Side side, std::int64_t opposite_cents, std::int64_t own_cents,
    std::int64_t last_trade_cents, std::int64_t previous_close_cents) {
    const std::array references{opposite_cents, own_cents, last_trade_cents, previous_close_cents};
    const auto selected = std::find_if(references.begin(), references.end(), [](auto price) { return price > 0; });
    if (selected == references.end()) return std::nullopt;

    const auto base = *selected;
    const auto binding = base < 500 ? CageBinding::ten_ticks : base > 500 ? CageBinding::proportion : CageBinding::tie;
    // 2% is 1/50. Half-up of the SELL bound rounds a half-cent toward the base.
    const auto offset = side == Side::buy ? std::max<std::int64_t>(10, (base + 25) / 50)
                                         : -std::max<std::int64_t>(10, (base + 24) / 50);
    return CageBound{std::max<std::int64_t>(1, base + offset), binding,
                     static_cast<CageReference>(selected - references.begin())};
}

void validate_native_probe_options(std::string_view code, std::int64_t day, const NativeProbeOptions& options) {
    probe_rule_edition(day);
    if (code.size() != 6 || (!code.starts_with("00") && !code.starts_with("30"))
        || !std::all_of(code.begin(), code.end(), [](char ch) { return ch >= '0' && ch <= '9'; })) {
        throw std::invalid_argument("native probes require a Shenzhen main-board or ChiNext stock");
    }
    if (options.cut_seconds < probe_open || options.cut_seconds > probe_close
        || (options.cut_seconds > morning_end && options.cut_seconds < afternoon_start)
        || options.previous_close_cents < 0 || options.previous_close_cents > INT64_MAX / raw_units_per_cent
        || options.reference_shares <= 0) {
        throw std::invalid_argument("invalid native probe cut, previous close or reference shares");
    }
}

NativeProbeResult collect_native_probes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const NativeProbeOptions& options) {
    OpeningReplay replay(events, plan, day);
    NativeProbeResult result;
    const auto cut = options.cut_seconds * probe_second;
    std::int64_t last_trade = 0, clock = 0;
    const auto observe_interval = [&](std::int64_t next) {
        const auto elapsed = continuous_before(next) - continuous_before(clock);
        clock = next;
        if (elapsed == 0) return;
        const auto quotes = best_quotes(replay.depth());
        // An unresolved match may leave a locked or crossed replay state.
        if (quotes.ask.first && quotes.bid.first >= quotes.ask.first) return;
        for (std::size_t i = 0; i < directions.size(); ++i) {
            const auto side = directions[i];
            const auto& other = side == Side::buy ? replay.depth().asks : replay.depth().bids;
            if (other.empty()) continue;
            const auto bound = cage_bound(side, cents(other.front().first), 0, 0, 0);
            observe_depth(result.sides[i], side, std::span(other).first(std::min<std::size_t>(10, other.size())),
                *bound, elapsed, static_cast<double>(options.reference_shares));
        }
    };
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto offset = event.timestamp - day;
        if (offset < clock || offset >= cut) throw std::runtime_error("native probe prefix is out of time order");
        observe_interval(offset);
        if (event.kind == Kind::order && event.order_type == "L" && in_continuous(offset)) {
            const auto& order = plan.orders[plan.slots[i].first];
            const auto index = order.side == Side::buy ? 0 : 1;
            auto& stats = result.sides[index];
            ++stats.sweep.raw_orders;
            const auto quotes = best_quotes(replay.depth());
            const auto other = quote_cents(quotes.opposite(order.side));
            const auto own = quote_cents(index == 0 ? quotes.bid : quotes.ask);
            const auto limit = cents(event.price);
            const bool crossed = other && own && directional_gap(order.side, other, own) <= 0;
            if (other && own && !crossed) {
                const auto& levels = index == 0 ? replay.depth().asks : replay.depth().bids;
                observe_sweep(stats.sweep, event, order, std::span(levels).first(std::min<std::size_t>(10, levels.size())),
                    limit, other, order.initial_end + 1 < events.size());
            }
            const auto bound = crossed ? std::nullopt
                : cage_bound(order.side, other, own, last_trade, options.previous_close_cents);
            if (bound) {
                const auto distance = directional_gap(order.side, bound->cents, limit);
                observe_cage_order(stats.cage[0], distance, bound->reference);
                observe_cage_order(stats.cage[binding_index(bound->binding)], distance, bound->reference);
            }
        } else if (event.kind == Kind::trade) {
            last_trade = cents(event.price);
        }
        replay.apply_next();
    }
    observe_interval(cut);
    result.continuous_ns = continuous_before(cut);
    return result;
}

}  // namespace szse344
