#include "../experiments/szse344_cpp/opening_math.hpp"

namespace {
using ScalarMath = double (*)(double);
using szse344::opening_math::CompensatedSum;
constexpr auto missing = std::numeric_limits<double>::quiet_NaN();

double geometric_mean(ScalarMath exp, ScalarMath log, std::initializer_list<double> values) {
    if (std::any_of(values.begin(), values.end(), [](double value) {
            return !std::isfinite(value) || value < 0.;
        })) return missing;
    if (std::find(values.begin(), values.end(), 0.) != values.end()) return 0.;
    CompensatedSum total;
    for (const auto value : values) total.add(log(value));
    return exp(total.value() / static_cast<double>(values.size()));
}

double saturation(ScalarMath exp, double value, double scale) {
    return 1. - exp(-value / scale);
}

double queue_gain(ScalarMath exp, double old_ahead, double new_ahead, double scale) {
    if (!std::isfinite(old_ahead) || !std::isfinite(new_ahead) || old_ahead < 0. || new_ahead < 0.)
        return missing;
    if (old_ahead == 0.) return 0.;
    return saturation(exp, std::max(old_ahead - new_ahead, 0.) / old_ahead, scale);
}
}

extern "C" void factor_active_revision_ring(std::int64_t rows, const double* const* axes,
        const std::uint8_t* available, ScalarMath exp, ScalarMath log, double theta_bbo,
        double queue_scale, double price_scale, double* output) noexcept {
    const auto* old_distance = axes[0];
    const auto* new_distance = axes[1];
    const auto* cancel_fraction = axes[2];
    const auto* urgency = axes[3];
    const auto* old_queue = axes[4];
    const auto* new_queue = axes[5];
    const auto* directed_price = axes[6];
    const auto* edge_score = axes[7];
    const auto* response = axes[8];
    for (std::int64_t row = 0; row < rows; ++row) {
        if (!available[row]) {
            output[row] = missing;
            continue;
        }
        const auto quotes = geometric_mean(exp, log,
            {exp(-old_distance[row] / theta_bbo), exp(-new_distance[row] / theta_bbo)});
        const auto cancellation = geometric_mean(exp, log, {cancel_fraction[row], urgency[row]});
        const auto queue = queue_gain(exp, old_queue[row], new_queue[row], queue_scale);
        const auto directed = directed_price[row];
        const auto cost = std::isfinite(directed) ? saturation(exp, std::abs(directed), price_scale) : missing;
        const auto cost_or_queue = std::isnan(cost) && std::isnan(queue) ? missing :
            1. - (1. - (std::isnan(cost) ? 0. : cost)) * (1. - (std::isnan(queue) ? 0. : queue));
        output[row] = geometric_mean(exp, log, {quotes, cancellation, edge_score[row], cost_or_queue, response[row]});
    }
}
