#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>

#ifdef _WIN32
#define SUPPORT_EXPORT __declspec(dllexport)
#else
#define SUPPORT_EXPORT
#endif

static_assert(std::numeric_limits<double>::is_iec559 && sizeof(double) == 8);

// Both output arrays have capacity n. Values are compacted in their sort buffer.
extern "C" SUPPORT_EXPORT std::int64_t calibration_stock_support_v1(
    const double* input, std::int64_t n, double* values, double* weights,
    std::int64_t* eligible) noexcept {
    if (n < 0 || n > (std::int64_t{1} << 53) || !eligible ||
        (n && (!input || !values || !weights))) return -1;
    std::int64_t count = 0;
    double first_zero = 0.0;
    bool seen_zero = false;
    for (std::int64_t i = 0; i < n; ++i) {
        const double value = input[i];
        if (!std::isfinite(value)) continue;
        if (value == 0.0 && !seen_zero) {
            first_zero = value;
            seen_zero = true;
        }
        values[count++] = value;
    }
    *eligible = count;
    if (count == 0) return 0;

    std::sort(values, values + count);
    const double unit_weight = 1.0 / static_cast<double>(count);
    std::int64_t emitted = 0;
    for (std::int64_t begin = 0; begin < count;) {
        const double value = values[begin];
        std::int64_t end = begin + 1;
        while (end < count && values[end] == value) ++end;
        // A stable sort retains the first zero's sign. Every other tie is bit-identical.
        values[emitted] = value == 0.0 ? first_zero : value;
        // fsum of identical binary64 terms rounds the exact multiplicity product once.
        weights[emitted++] = static_cast<double>(end - begin) * unit_weight;
        begin = end;
    }
    return emitted;
}
