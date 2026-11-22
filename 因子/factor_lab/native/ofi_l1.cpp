#include "ofi_l1.hpp"
#include <cmath>
#include <limits>

namespace {
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

double change(double price, double previous, double quantity, double previous_quantity, bool buy) {
    if (price == previous) return quantity - previous_quantity;
    if (price > previous) return buy ? quantity : -previous_quantity;
    if (price < previous) return buy ? -previous_quantity : quantity;
    return missing;
}

struct RollingSum {
    double sum = 0., add_error = 0., remove_error = 0., previous = missing;
    std::int64_t valid = 0, same = 0;

    void update(double value, double& error) {
        const double adjusted = value - error;
        const double next = sum + adjusted;
        error = (next - sum) - adjusted;
        sum = next;
    }

    void add(double value) {
        if (!std::isfinite(value)) return;
        ++valid;
        update(value, add_error);
        same = value == previous ? same + 1 : 1;
        previous = value;
    }

    void remove(double value) {
        if (!std::isfinite(value)) return;
        --valid;
        update(-value, remove_error);
    }

    double result() const {
        if (!valid) return missing;
        // Constant windows return their exact repeated value, including signed zero.
        return same >= valid ? previous * static_cast<double>(valid) : sum;
    }
};

std::uint64_t elapsed(std::int64_t later, std::int64_t earlier) {
    return static_cast<std::uint64_t>(later) - static_cast<std::uint64_t>(earlier);
}
}

extern "C" int factor_lab_ofi_l1(std::int64_t rows, const std::int64_t* ts,
        const double* bid, const double* bq, const double* ask, const double* aq,
        std::int64_t window, std::int64_t* segments, double* steps, double* output) noexcept {
    if (rows < 0 || (rows && (!ts || !bid || !bq || !ask || !aq || !segments || !steps || !output))) return 1;
    std::int64_t segment = 0, first = 0;
    RollingSum rolling;
    for (std::int64_t i = 0; i < rows; ++i) {
        if (ts[i] == INT64_MIN || (i && ts[i] < ts[i - 1])) return 2;
        const auto gap = i ? elapsed(ts[i], ts[i - 1]) : 0;
        if (gap < 50'000'000 || gap > 150'000'000) {
            ++segment;
            first = i;
            rolling = {};
            steps[i] = missing;
        } else {
            steps[i] = change(bid[i], bid[i-1], bq[i], bq[i-1], true)
                     - change(ask[i], ask[i-1], aq[i], aq[i-1], false);
        }
        while (first < i && (window <= 0 || elapsed(ts[i], ts[first]) >= static_cast<std::uint64_t>(window)))
            rolling.remove(steps[first++]);
        if (first == i) rolling = {};
        rolling.add(steps[i]);
        segments[i] = segment;
        output[i] = rolling.result();
    }
    return 0;
}
