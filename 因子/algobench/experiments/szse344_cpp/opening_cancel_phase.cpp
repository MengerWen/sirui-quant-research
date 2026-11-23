#include "opening_cancel_phase.hpp"
#include "opening_math.hpp"

#define POCKETFFT_NO_MULTITHREADING
#include <algorithm>
#include <cmath>
#include <complex>
#include <limits>
#include <numbers>
#include <numeric>
#include <stdexcept>

#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wmaybe-uninitialized"
#endif
#include "pocketfft_hdronly.h"

namespace szse344 {
namespace {
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr std::int64_t start_ns = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::int64_t lag_tick_ns = 10000000;
constexpr std::int64_t age_min_tick = 100, age_max_tick = 1000;
constexpr std::size_t order_block_rows = 256;
using Spectrum = std::vector<std::complex<double>>;

struct PhaseEvents {
    std::vector<std::int64_t> lag_ticks, owner;
    std::vector<std::int64_t> order_counts;
};

using opening_math::frozen_dot;

std::int64_t squares(std::span<const std::int64_t> counts) {
    return std::inner_product(counts.begin(), counts.end(), counts.begin(), std::int64_t{0});
}

Spectrum forward(std::span<const double> rows, std::size_t width) {
    if (rows.empty() || rows.size() % width) throw std::logic_error("invalid cancel phase FFT input");
    const auto height = rows.size() / width;
    const auto frequencies = width / 2 + 1;
    Spectrum output(height * frequencies);
    pocketfft::r2c({height, width},
        {static_cast<std::ptrdiff_t>(width * sizeof(double)), sizeof(double)},
        {static_cast<std::ptrdiff_t>(frequencies * sizeof(std::complex<double>)), sizeof(std::complex<double>)},
        1, pocketfft::FORWARD, rows.data(), output.data(), 1.0, 1);
    return output;
}

std::vector<double> heat_smooth(std::vector<double> probabilities, std::span<const double> heat) {
    const auto width = probabilities.size();
    auto spectrum = forward(probabilities, width);
    for (std::size_t k = 0; k < heat.size(); ++k) spectrum[k + 1] *= heat[k];
    pocketfft::c2r({width}, {sizeof(std::complex<double>)}, {sizeof(double)}, 0, pocketfft::BACKWARD,
                  spectrum.data(), probabilities.data(), 1.0 / static_cast<double>(width), 1);
    return probabilities;
}

#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic pop
#endif

double cross_fit(std::span<const double> even, std::span<const double> odd, std::span<const double> heat) {
    const auto n_even = std::accumulate(even.begin(), even.end(), 0.0);
    const auto n_odd = std::accumulate(odd.begin(), odd.end(), 0.0);
    if (n_even <= 0 || n_odd <= 0) return missing;
    std::vector<double> a(even.size()), b(odd.size());
    std::vector<double> sign_a(a.size()), sign_b(b.size());
    for (std::size_t index = 0; index < a.size(); ++index) {
        a[index] = even[index] / n_even;
        b[index] = odd[index] / n_odd;
    }
    a = heat_smooth(std::move(a), heat);
    b = heat_smooth(std::move(b), heat);
    const auto uniform = 1.0 / static_cast<double>(a.size());
    for (std::size_t index = 0; index < a.size(); ++index) {
        a[index] -= uniform;
        b[index] -= uniform;
        sign_a[index] = (a[index] > 0) - (a[index] < 0);
        sign_b[index] = (b[index] > 0) - (b[index] < 0);
    }
    return 0.5 * (0.5 * frozen_dot(sign_a, b) + 0.5 * frozen_dot(sign_b, a));
}

std::vector<double> order_power(const PhaseEvents& events, std::size_t bins) {
    const auto nf = bins / 2;
    std::vector<double> total(nf);
    std::vector<std::int64_t> offsets(events.order_counts.size() + 1);
    std::partial_sum(events.order_counts.begin(), events.order_counts.end(), offsets.begin() + 1);
    std::vector<std::size_t> order(events.owner.size());
    auto insertion = offsets;
    for (std::size_t i = 0; i < order.size(); ++i) order[insertion[events.owner[i]]++] = i;
    for (std::size_t begin = 0; begin < events.order_counts.size(); begin += order_block_rows) {
        const auto end = std::min(begin + order_block_rows, events.order_counts.size());
        std::vector<double> histogram((end - begin) * bins);
        for (auto i = offsets[begin]; i < offsets[end]; ++i) {
            const auto index = order[i];
            ++histogram[(events.owner[index] - begin) * bins + events.lag_ticks[index] % bins];
        }
        const auto spec = forward(histogram, bins);
        std::vector<double> block(nf);
        for (std::size_t i = 0; i < end - begin; ++i) {
            for (std::size_t k = 0; k < nf; ++k) {
                const auto v = spec[i * (nf + 1) + k + 1];
                block[k] += v.real() * v.real() + v.imag() * v.imag();
            }
        }
        for (std::size_t k = 0; k < nf; ++k) total[k] += block[k];
    }
    return total;
}

struct PeriodKernel {
    std::vector<double> factor_two, heat_short, heat_long, sharp;
};

PeriodKernel kernel(std::size_t bins) {
    const auto nfreq = bins / 2;
    PeriodKernel result{std::vector<double>(nfreq, 2.0), std::vector<double>(nfreq),
                        std::vector<double>(nfreq), std::vector<double>(nfreq)};
    result.factor_two.back() = 1.0;
    const double period = static_cast<double>(bins * 10);
    const double scale = -2.0 * (std::numbers::pi * std::numbers::pi);
    for (std::size_t k = 0; k < nfreq; ++k) {
        const auto s = static_cast<double>(k + 1) * 20.0 / period;
        const auto l = static_cast<double>(k + 1) * 50.0 / period;
        result.heat_short[k] = scale * (s * s);
        result.heat_long[k] = scale * (l * l);
    }
    opening_math::phase_exp(result.heat_short);
    opening_math::phase_exp(result.heat_long);
    for (std::size_t k = 0; k < nfreq; ++k) result.sharp[k] = result.heat_short[k] - result.heat_long[k];
    return result;
}

double ratio(double value, double denominator) {
    return denominator <= 0.0 ? missing : value / denominator;
}

void calculate(const PhaseEvents& input, std::size_t bins, std::size_t period, CancelPhaseSide& output) {
    const auto nf = bins / 2;
    static const std::array kernels{kernel(50), kernel(100)};
    const auto& k = kernels[period];
    std::vector<double> raw_histogram((age_max_tick / bins) * bins);
    std::vector<std::int64_t> counts(age_max_tick / bins);
    std::vector<bool> phases(bins);
    for (auto lag : input.lag_ticks) {
        ++raw_histogram[lag];
        ++counts[lag / bins];
        phases[lag % bins] = true;
    }
    auto& diag = output.periods[period];
    diag.nonempty_phases = std::count(phases.begin(), phases.end(), true);
    diag.cross_cycle_pairs = output.cancel_events * output.cancel_events - squares(counts);
    std::vector<double> histogram, even(bins), odd(bins);
    for (std::size_t cycle = 0; cycle < counts.size(); ++cycle) {
        if (!counts[cycle]) continue;
        ++diag.nonempty_cycles;
        auto block = std::span(raw_histogram).subspan(cycle * bins, bins);
        histogram.insert(histogram.end(), block.begin(), block.end());
        auto& group = cycle % 2 == 0 ? even : odd;
        for (std::size_t i = 0; i < bins; ++i) group[i] += block[i];
    }

    const auto spectrum = forward(histogram, bins);
    std::vector<std::complex<double>> pooled(nf);
    std::vector<double> self(nf), event_power(nf), cycle_power(nf);
    auto cross_order = order_power(input, bins);
    for (std::int64_t cycle = 0; cycle < diag.nonempty_cycles; ++cycle) {
        for (std::size_t i = 0; i < nf; ++i) {
            const auto v = spectrum[cycle * (nf + 1) + i + 1];
            pooled[i] += v;
            self[i] += v.real() * v.real() + v.imag() * v.imag();
        }
    }
    for (std::size_t i = 0; i < nf; ++i) {
        const auto power = pooled[i].real() * pooled[i].real() + pooled[i].imag() * pooled[i].imag();
        event_power[i] = power - static_cast<double>(output.cancel_events);
        cycle_power[i] = power - self[i];
        cross_order[i] = power - cross_order[i];
    }

    const std::array weights{std::span(k.heat_short), std::span(k.heat_long), std::span(k.sharp)};
    std::vector<double> weighted(nf);
    for (std::size_t kind = 0; kind < weights.size(); ++kind) {
        const auto heat = weights[kind];
        const auto normalizer = frozen_dot(k.factor_two, heat);
        for (std::size_t i = 0; i < nf; ++i) weighted[i] = k.factor_two[i] * heat[i];
        const auto numerator = frozen_dot(weighted, event_power);
        const auto event_energy = ratio(numerator, static_cast<double>(output.event_pairs) * normalizer);
        const auto order_energy = ratio(frozen_dot(weighted, cross_order),
            static_cast<double>(output.cross_order_pairs) * normalizer);
        if (kind == 2) {
            output.values[20 + period] = event_energy;
            output.values[22 + period] = order_energy;
            continue;
        }
        const auto offset = period * 2 + kind;
        output.values[offset] = event_energy;
        output.values[4 + offset] = ratio(frozen_dot(weighted, cycle_power),
            static_cast<double>(diag.cross_cycle_pairs) * normalizer);
        output.values[8 + offset] = cross_fit(even, odd, heat);
        if (output.cancel_events >= 2 && output.eligible_orders > 0) {
            output.values[12 + offset] = ratio(numerator,
                static_cast<double>(output.eligible_orders * output.eligible_orders) * normalizer);
        }
        output.values[16 + offset] = order_energy;
    }
}

CancelPhaseSide reduce_phase_events(const PhaseEvents& input, std::int64_t eligible_orders) {
    CancelPhaseSide side{};
    side.values.fill(missing);
    side.eligible_orders = eligible_orders;
    side.cancel_events = static_cast<std::int64_t>(input.lag_ticks.size());
    side.cancel_orders = static_cast<std::int64_t>(input.order_counts.size());
    side.event_pairs = side.cancel_events * (side.cancel_events - 1);
    const auto total_pairs = side.cancel_events * side.cancel_events;
    const auto same_order = squares(input.order_counts);
    side.cross_order_pairs = total_pairs - same_order;
    side.effective_orders = same_order > 0 ? static_cast<double>(total_pairs) / static_cast<double>(same_order) : 0;
    if (side.cancel_events > 0) {
        calculate(input, 50, 0, side);
        calculate(input, 100, 1, side);
    }
    return side;
}

}  // namespace

extern "C" int opening_cancel_phase_reduce_v1(std::size_t count, const std::int64_t* lag_ns,
    const std::int64_t* owner, std::int64_t eligible_orders, double* values, std::int64_t* audit) noexcept {
    try {
        constexpr std::int64_t maximum_square_root = 3037000499LL;
        if (eligible_orders < 0 || eligible_orders > maximum_square_root || count > maximum_square_root
            || !values || !audit || (count && (!lag_ns || !owner))) return 1;
        opening_math::require_frozen_svml();

        PhaseEvents input;
        input.lag_ticks.reserve(count);
        input.owner.reserve(count);
        const auto owner_limit = std::min<std::size_t>(count, eligible_orders);
        for (std::size_t row = 0; row < count; ++row) {
            const auto lag = lag_ns[row];
            const auto tick = lag / lag_tick_ns;
            const auto code = owner[row];
            if (tick < age_min_tick || tick >= age_max_tick || lag % lag_tick_ns
                || code < 0 || static_cast<std::size_t>(code) >= owner_limit) return 1;
            if (static_cast<std::size_t>(code) >= input.order_counts.size()) input.order_counts.resize(code + 1);
            ++input.order_counts[code];
            input.lag_ticks.push_back(tick);
            input.owner.push_back(code);
        }
        if (std::find(input.order_counts.begin(), input.order_counts.end(), 0) != input.order_counts.end()) return 1;

        const auto side = reduce_phase_events(input, eligible_orders);
        std::copy(side.values.begin(), side.values.end(), values);
        values[side.values.size()] = side.effective_orders;
        const auto& short_period = side.periods[0];
        const auto& long_period = side.periods[1];
        const std::array counts{side.cancel_events, side.eligible_orders, side.cancel_orders, side.event_pairs,
            side.cross_order_pairs, short_period.nonempty_phases, short_period.nonempty_cycles,
            short_period.cross_cycle_pairs, long_period.nonempty_phases, long_period.nonempty_cycles,
            long_period.cross_cycle_pairs};
        std::copy(counts.begin(), counts.end(), audit);
        return 0;
    } catch (...) {
        return 2;
    }
}

std::array<CancelPhaseSide, 2> opening_cancel_phase(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day) {
    opening_math::require_frozen_svml();
    std::array<CancelPhaseSide, 2> result{};
    std::array<PhaseEvents, 2> input;
    const auto start = day + start_ns;
    std::vector<std::int64_t> owner(plan.orders.size(), -1);
    for (const auto& order : plan.orders) {
        if (events[order.event].timestamp >= start) ++result[order.side == Side::buy ? 0 : 1].eligible_orders;
    }
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.kind != Kind::cancel || event.timestamp < start) continue;
        const auto slot = plan.slots[i].first;
        const auto& order = plan.orders[slot];
        const auto submitted = events[order.event].timestamp;
        if (submitted < start) continue;
        const auto delay = event.timestamp - submitted;
        if (delay < 0 || delay % lag_tick_ns) {
            throw std::runtime_error("SZSE cancellation age lies outside the native 10 ms grid");
        }
        const auto tick = delay / lag_tick_ns;
        if (tick < age_min_tick || tick >= age_max_tick) continue;
        auto& side = input[order.side == Side::buy ? 0 : 1];
        if (owner[slot] < 0) {
            owner[slot] = static_cast<std::int64_t>(side.order_counts.size());
            side.order_counts.push_back(0);
        }
        side.owner.push_back(owner[slot]);
        side.lag_ticks.push_back(tick);
        ++side.order_counts[owner[slot]];
    }
    for (std::size_t i = 0; i < input.size(); ++i) result[i] = reduce_phase_events(input[i], result[i].eligible_orders);
    return result;
}

}  // namespace szse344
