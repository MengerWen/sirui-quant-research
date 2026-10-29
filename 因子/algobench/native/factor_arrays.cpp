#include <cmath>
#include <cstdint>
#include <limits>

extern "C" std::int64_t factor_arrays_abi() { return 1; }

extern "C" int factor_maximum_primitives(
    std::int64_t rows, std::int64_t members,
    const double* const* values, const std::int64_t* value_strides,
    const std::uint8_t* const* observed, const std::int64_t* observed_strides,
    double* maximum, double* runner_up, std::uint64_t* ties,
    std::int16_t* observed_count) {
    if (rows < 0 || members < 1 || members > 63) return 1;
    const double missing = -std::numeric_limits<double>::infinity();
    for (std::int64_t row = 0; row < rows; ++row) {
        double best = missing, second = missing;
        std::uint64_t bits = 0;
        std::int16_t count = 0;
        for (std::int64_t member = 0; member < members; ++member) {
            const auto* address = reinterpret_cast<const char*>(values[member])
                + row * value_strides[member];
            const double raw = *reinterpret_cast<const double*>(address);
            const bool valid = observed[member][row * observed_strides[member]] != 0
                && std::isfinite(raw);
            const double value = valid ? raw : missing;
            const bool greater = valid && value > best;
            const bool equal = valid && value == best;
            // NumPy maximum 在相等时保留右侧值，包括有符号零。
            second = greater ? best : (second > value ? second : value);
            const auto bit = std::uint64_t{1} << member;
            bits = greater ? bit : (equal ? bits | bit : bits);
            best = best > value ? best : value;
            count += static_cast<std::int16_t>(valid);
        }
        maximum[row] = best;
        runner_up[row] = second;
        ties[row] = bits;
        observed_count[row] = count;
    }
    return 0;
}
