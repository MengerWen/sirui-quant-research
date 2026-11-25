#include "opening_window_states.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <map>

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000LL;
constexpr auto open = (9 * 3600 + 30 * 60) * second;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr double minimum_coverage = 0.8;

enum State : std::size_t { kurtosis, semivariance, path_efficiency, drawdown, runup, concentration,
    trade_alignment, volatility, jump_share, illiquidity, spread_wide };

struct Quote {
    double micro = missing, spread = missing;
    bool valid() const { return std::isfinite(spread); }
};

Quote quote(const OpeningBestQuotes& book) {
    const auto [bid, bid_qty] = book.bid;
    const auto [ask, ask_qty] = book.ask;
    if (bid <= 0 || ask <= bid || bid_qty < 0 || ask_qty < 0) return {};
    const auto total = static_cast<double>(bid_qty) + static_cast<double>(ask_qty);
    if (!(total > 0.0)) return {};
    const auto spread = static_cast<double>(ask) - static_cast<double>(bid);
    return {static_cast<double>(bid) + spread * static_cast<double>(bid_qty) / total, spread};
}

struct Observation {
    std::int64_t timestamp, trade_price;
    Quote before, after;
    int trade_direction;
};

std::vector<Observation> observations(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const OpeningPrestate* tape) {
    std::optional<OpeningReplay> replay;
    if (!tape) replay.emplace(events, plan, day);
    std::vector<Observation> result;
    result.reserve(events.size());
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, other] = plan.slots[i];
        if (event.timestamp < day + open || !is_observable_opening_event(event, plan.orders[first])) {
            if (replay) replay->apply_next();
            continue;
        }
        const auto before = quote(tape ? tape->quotes(i) : best_quotes(replay->depth()));
        if (replay) replay->apply_next();
        const auto trade = event.kind == Kind::trade;
        const auto direction = trade ? (plan.orders[first].event > plan.orders[other].event ? 1 : -1) : 0;
        const auto after = quote(tape ? tape->quotes(i + 1) : best_quotes(replay->depth()));
        result.push_back({event.timestamp, trade ? event.price : 0, before, after, direction});
    }
    const auto earlier = [](const auto& lhs, const auto& rhs) { return lhs.timestamp < rhs.timestamp; };
    if (!std::is_sorted(result.begin(), result.end(), earlier)) std::stable_sort(result.begin(), result.end(), earlier);
    return result;
}

double numpy_sum(std::span<const double> values) {
    return 0.0 + opening_math::numpy_pairwise_sum(values);
}

double variance_adjusted_kurtosis(std::span<const double> values) {
    const auto count = static_cast<double>(values.size());
    const auto mean = numpy_sum(values) / count;
    std::vector<double> centered, squares;
    centered.reserve(values.size());
    squares.reserve(values.size());
    for (auto value : values) {
        const auto delta = value - mean;
        centered.push_back(delta);
        squares.push_back(delta * delta);
    }
    const auto energy = numpy_sum(squares);
    const auto epsilon = std::numeric_limits<double>::epsilon();
    if (energy / (count - 1.0) <= 64.0 * epsilon) return missing;
    const auto m2 = energy / count;
    if (m2 <= (epsilon * mean) * (epsilon * mean)) return missing;
    opening_math::fourth_power(centered);
    const auto fourth = numpy_sum(centered) / count;
    const auto factor = 1.0 / (count - 2.0) / (count - 3.0);
    const auto corrected = factor * ((count * count - 1.0) * fourth / (m2 * m2)
        - 3.0 * ((count - 1.0) * (count - 1.0)));
    const auto excess = (corrected + 3.0) - 3.0;
    return excess / (1.0 + std::abs(excess));
}

void publish(OpeningWindowStates& state, State slot, double value) {
    if (std::isfinite(value)) {
        state.values[slot] = value;
        state.observed[slot] = true;
    }
}

void grid_states(OpeningWindowStates& result, const std::array<Quote, 300>& grid, double tick, double lambda) {
    std::array<double, 299> changes;
    std::vector<double> returns, squares, positive, negative, spreads;
    for (std::size_t i = 0; i < grid.size(); ++i) {
        if (grid[i].valid()) spreads.push_back(grid[i].spread);
        if (!i) continue;
        changes[i - 1] = missing;
        if (grid[i - 1].valid() && grid[i].valid()) {
            const auto value = (grid[i].micro - grid[i - 1].micro) / std::max(grid[i].spread, tick);
            changes[i - 1] = value;
            returns.push_back(value);
            const auto square = value * value;
            squares.push_back(square);
            if (value > 0.0) positive.push_back(square);
            if (value < 0.0) negative.push_back(square);
        }
    }
    result.changes = static_cast<std::int64_t>(returns.size());
    const auto count = static_cast<double>(returns.size());
    if (count / changes.size() >= minimum_coverage) {
        if (returns.size() >= 30) publish(result, kurtosis, variance_adjusted_kurtosis(returns));
        const auto plus = numpy_sum(positive), minus = numpy_sum(negative);
        publish(result, semivariance, (plus - minus) / (plus + minus + count * lambda));
        double displacement = 0.0, variation = 0.0, loss = 0.0, gain = 0.0;
        double begin_price = missing, last = missing, high = missing, low = missing;
        std::vector<double> steps;
        for (std::size_t i = 0; i <= grid.size(); ++i) {
            if (i == grid.size() || !grid[i].valid()) {
                if (!steps.empty()) {
                    displacement += std::abs(last - begin_price);
                    variation += numpy_sum(steps);
                    steps.clear();
                }
                begin_price = missing;
                continue;
            }
            const auto price = grid[i].micro;
            if (std::isnan(begin_price)) {
                begin_price = high = low = price;
            } else {
                steps.push_back(std::abs(price - last));
                high = std::max(high, price);
                low = std::min(low, price);
                loss = std::max(loss, high - price);
                gain = std::max(gain, price - low);
            }
            last = price;
        }
        publish(result, path_efficiency, variation > 0.0 ? displacement / variation : 0.0);
        std::sort(spreads.begin(), spreads.end());
        const auto median_spread = (spreads[(spreads.size() - 1) / 2] + spreads[spreads.size() / 2]) / 2.0;
        publish(result, drawdown, loss / (median_spread + loss));
        publish(result, runup, gain / (median_spread + gain));
        const auto energy = std::sqrt(changes.size() / count * numpy_sum(squares));
        publish(result, volatility, energy / (1.0 + energy));
    }

    constexpr std::size_t width = 36;
    std::vector<double> amplitude, strength;
    for (std::size_t start = 0; start + width <= changes.size(); ++start) {
        const auto window = std::span(changes).subspan(start, width);
        if (!std::all_of(window.begin(), window.end(), [](double x) { return std::isfinite(x); })) continue;
        std::array<double, width> energy;
        std::transform(window.begin(), window.end(), energy.begin(), [](double x) { return x * x; });
        const auto long_mean = numpy_sum(std::span(energy).first(32)) / 32.0;
        const auto short_mean = numpy_sum(std::span(energy).last(4)) / 4.0;
        amplitude.push_back(std::abs(window.back()));
        strength.push_back(std::clamp((short_mean - long_mean) / (short_mean + long_mean + lambda), 0.0, 1.0));
    }
    if (amplitude.size() >= 30 && static_cast<double>(amplitude.size()) / (changes.size() - width + 1) >= minimum_coverage) {
        const auto normalizer = numpy_sum(amplitude);
        publish(result, jump_share, normalizer > 0.0 ? opening_math::frozen_dot(amplitude, strength) / normalizer : 0.0);
    }
}
}  // namespace

OpeningWindowStates opening_window_states(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double tick, double lambda, const OpeningPrestate* tape) {
    if (!(std::isfinite(tick) && tick > 0.0 && std::isfinite(lambda) && lambda > 0.0)) {
        throw std::invalid_argument("invalid frozen opening window scales");
    }
    opening_math::require_frozen_svml();
    const auto rows = observations(events, plan, day, tape);
    OpeningWindowStates result;
    if (rows.empty()) return result;
    const auto start = day + open, end = start + 300 * second;
    std::array<Quote, 300> grid{};
    std::size_t current = 0;
    for (std::size_t i = 0; i < grid.size(); ++i) {
        const auto timestamp = start + static_cast<std::int64_t>(i) * second;
        while (current < rows.size() && rows[current].timestamp <= timestamp) ++current;
        if (current && timestamp - rows[current - 1].timestamp <= second) grid[i] = rows[current - 1].after;
    }
    grid_states(result, grid, tick, lambda);

    std::map<std::int64_t, std::int64_t> price_counts;
    std::vector<double> impact, held_wide, duration;
    std::int64_t last_price = 0, aligned = 0;
    for (std::size_t i = 0; i < rows.size(); ++i) {
        const auto& row = rows[i];
        if (row.after.valid()) {
            const auto next = i + 1 < rows.size() ? rows[i + 1].timestamp : end;
            duration.push_back(static_cast<double>(std::min(next - row.timestamp, second)) / 1e9);
            const auto spread_ticks = row.after.spread / tick;
            held_wide.push_back(std::max(spread_ticks - 1.0, 0.0) / std::max(spread_ticks, 1.0));
        }
        if (row.trade_price <= 0) continue;
        ++result.trades;
        ++price_counts[row.trade_price];
        if (last_price && row.trade_direction) {
            ++result.trade_pairs;
            aligned += row.trade_direction * ((row.trade_price > last_price) - (row.trade_price < last_price));
        }
        last_price = row.trade_price;
        if (i + 1 < rows.size() && row.before.valid() && rows[i + 1].before.valid()) {
            impact.push_back(std::abs(rows[i + 1].before.micro - row.before.micro) / std::max(row.before.spread, tick));
        }
    }
    if (result.trades) {
        std::vector<double> probabilities;
        probabilities.reserve(price_counts.size());
        for (const auto& [price, count] : price_counts) {
            static_cast<void>(price);
            probabilities.push_back(static_cast<double>(count) / static_cast<double>(result.trades));
        }
        auto logs = probabilities;
        opening_math::depth_log(logs);
        const auto value = probabilities.size() == 1 ? 1.0 : 1.0
            + opening_math::frozen_dot(probabilities, logs) / std::log(static_cast<double>(probabilities.size()));
        publish(result, concentration, std::clamp(value, 0.0, 1.0));
    }
    if (result.trade_pairs >= 10) publish(result, trade_alignment, static_cast<double>(aligned) / result.trade_pairs);
    result.impact_trades = static_cast<std::int64_t>(impact.size());
    if (impact.size() >= 10 && static_cast<double>(impact.size()) / result.trades >= minimum_coverage) {
        const auto mean = numpy_sum(impact) / static_cast<double>(impact.size());
        publish(result, illiquidity, mean / (1.0 + mean));
    }
    const auto span = numpy_sum(duration);
    if (span / 300.0 >= minimum_coverage) publish(result, spread_wide, opening_math::frozen_dot(held_wide, duration) / span);
    return result;
}

}  // namespace szse344
