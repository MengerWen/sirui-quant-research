#include "sse_opening_depth.hpp"
#include "../../native/opening_cpp/opening_math.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace sse340 {
namespace {
constexpr auto nan = std::numeric_limits<double>::quiet_NaN();
constexpr auto minute = 60 * second;
constexpr auto recent = depth_columns.size() - 2;
constexpr auto persistent = depth_columns.size() - 1;

double conjunction(std::initializer_list<double> inputs) {
    if (std::find(inputs.begin(), inputs.end(), 0.0) != inputs.end()) return 0.0;
    return std::all_of(inputs.begin(), inputs.end(), [](double x) { return x == 1; }) ? 1.0 : nan;
}

double numpy_sum(std::span<const double> input) {
    // NumPy's zero-initialized reduction wraps the pairwise summation.
    return 0.0 + opening_cpp::opening_math::numpy_pairwise_sum(input);
}

double persistent_entropy(const std::array<Integer, 5>& counts, double total) {
    std::vector<double> probability;
    for (auto count : counts) {
        if (count) probability.push_back(static_cast<double>(count) / total);
    }
    auto log = probability;
    opening_cpp::opening_math::depth_log(log);
    for (std::size_t i = 0; i < log.size(); ++i) log[i] *= probability[i];
    return -numpy_sum(log) / std::log(5.0);
}

}  // namespace

double PublicDepthDiagnostics::pure_t_exhausted_rate() const {
    return pure_t_orders ? static_cast<double>(pure_t_exhausted_orders) / pure_t_orders : nan;
}

void PublicAggressiveness::add(Side direction, std::span<const Integer, atom_count> atom) {
    auto& out = side[direction == Side::buy ? 0 : 1];
    const double distance = static_cast<int>(direction) * (atom[farthest_price] - atom[first_price]);
    ++out[orders];
    out[unclosed] += atom[closed] == 0;
    out[level_sum] += atom[levels];
    out[level_ge2] += atom[levels] >= 2;
    out[level_max] = std::max(out[level_max], static_cast<double>(atom[levels]));
    if (atom[pre_d1] > 0) {
        const double quantity = atom[qty], d1 = atom[pre_d1], d2 = atom[pre_d2];
        out[l1_sum] += quantity / d1;
        ++out[l1_count];
        if (d2 > 0) {
            out[l2_sum] += quantity / (d1 + d2);
            ++out[l2_count];
        }
    }
    out[leg_sum] += atom[legs];
    out[leg_ge3] += atom[legs] >= 3;
    out[distance_ticks_sum] += distance / 100;
    out[distance_bps_sum] += 10000 * distance / atom[first_price];
}

DepthFactors opening_depth(std::span<const DepthRow> rows, const Window& window) {
    DepthFactors result;
    result.orders = rows.size();
    std::array<const DepthRow*, 2> previous{};
    std::array<double, 2> previous_exact{nan, nan};
    std::array<std::array<std::vector<double>, depth_columns.size()>, 2> contributions;
    std::array<std::vector<double>, 2> exponents;
    std::array<std::vector<std::size_t>, 2> recent_indices;
    std::array<std::array<Integer, 5>, 2> minutes{};
    for (const auto& r : rows) {
        if (!window.evidence(r.submit_time) || r.quantity <= 0 || r.d1 < 0 || r.d2 < 0
            || r.d1 > std::numeric_limits<Integer>::max() - r.d2)
            throw std::invalid_argument("invalid public depth row");
        result.population_observable &= r.origin_known != 0;
        const auto side = r.side == 1 ? 0 : 1;
        ++result.side_orders[side];
        const auto a = static_cast<double>(r.active);
        const auto exact = r.active < 0 ? nan : conjunction({a, double(r.quantity == r.d1)});
        auto repeat = 0.0;
        if (const auto* p = previous[side]) {
            if (r.submit_time < p->submit_time) throw std::invalid_argument("depth order time reverses");
            if (p->active < 0) repeat = nan;
            else if (r.submit_time - p->submit_time <= second && r.quantity != p->quantity)
                repeat = previous_exact[side];
            if ((!p->origin_known || !p->quantity_known) && exact != 0) repeat = nan;
        }
        if (r.active != 0) {
            previous[side] = &r;
            previous_exact[side] = exact;
        }
        const auto soft = r.quantity <= r.d1 && r.d1 > 0
            ? std::max(0.0, 1.0 - static_cast<double>(r.d1 - r.quantity) / (0.01 * static_cast<double>(r.d1)))
            : 0.0;
        const auto fresh = r.lag_known ? double(r.d1 != r.lag_d1 && r.p1 == r.lag_p1) : -1.0;
        const auto second_level = r.d2 > 0 && r.p2 > 0 ? 1.0 : -1.0;
        std::array scores{
            exact,
            conjunction({exact, double(r.execution)}),
            conjunction({a, double(r.d1 >= 100 && r.quantity == (r.d1 / 100) * 100)}),
            a * soft,
            conjunction({exact, fresh}),
            exact == 0 || repeat == 0 ? 0.0 : exact * repeat,
            conjunction({a, double(r.room), second_level, double(r.quantity == r.d1 + r.d2)}),
            conjunction({a, double(r.quantity > r.d1), double(r.cap), double(r.execution), double(r.excess_cancel)}),
            exact, exact
        };
        if (!r.quantity_known || r.active < 0) scores.fill(nan);
        if (!r.origin_known) {
            for (auto i : {std::size_t{4}, std::size_t{5}, recent, persistent}) scores[i] = nan;
        }
        if (scores[recent] == 1.0) {
            recent_indices[side].push_back(contributions[side][recent].size());
            exponents[side].push_back(-static_cast<double>(window.end - r.submit_time) / minute);
        }
        if (scores[persistent] == 1.0) ++minutes[side][(r.submit_time - window.start) / minute];
        for (std::size_t i = 0; i < scores.size(); ++i) {
            const bool valid = std::isfinite(scores[i]);
            result.observable[side][i] += valid;
            contributions[side][i].push_back(valid ? scores[i] : 0.0);
        }
    }
    for (std::size_t side = 0; side < result.values.size(); ++side) {
        if (!exponents[side].empty()) opening_cpp::opening_math::depth_exp2(exponents[side]);
        for (std::size_t i = 0; i < exponents[side].size(); ++i)
            contributions[side][recent][recent_indices[side][i]] = exponents[side][i];
        for (std::size_t i = 0; i < depth_columns.size(); ++i) {
            auto value = nan;
            if (result.orders && result.population_observable && result.observable[side][i] == result.side_orders[side]) {
                auto numerator = numpy_sum(contributions[side][i]);
                if (i == persistent && numerator != 0.0) numerator *= persistent_entropy(minutes[side], numerator);
                value = numerator / static_cast<double>(result.orders);
            }
            result.values[side][i] = value;
        }
    }
    return result;
}

}  // namespace sse340
