#include <cmath>
#include <cstdint>

extern "C" std::int64_t directional_reduction_abi() { return 1; }

extern "C" int factor_directional_sums(
    std::int64_t rows, std::int64_t columns, std::int64_t row_stride,
    std::int64_t column_stride, const double* values,
    const std::uint8_t* base, const std::uint8_t* buy,
    const std::uint8_t* sell, const std::uint8_t* unknown,
    double lower, double upper, double* buy_sum, double* sell_sum) {
    int errors = 0;
    for (std::int64_t row = 0; row < rows; ++row) {
        const auto* address = reinterpret_cast<const char*>(values) + row * row_stride;
        const bool to_buy = base[row] && buy[row], to_sell = base[row] && sell[row];
        const bool unclassified = base[row] && unknown[row];
        for (std::int64_t column = 0; column < columns; ++column) {
            const double value = *reinterpret_cast<const double*>(address + column * column_stride);
            if (!std::isfinite(value)) errors |= 1;
            if (value < lower || value > upper) errors |= 2;
            if (unclassified && value != 0.) errors |= 4;
            // 多列布尔行选择交付 C 连续矩阵；沿非连续归约轴保留逐行相加次序。
            if (to_buy) buy_sum[column] += value;
            if (to_sell) sell_sum[column] += value;
        }
    }
    return errors;
}
