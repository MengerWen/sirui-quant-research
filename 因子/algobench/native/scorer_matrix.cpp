#include <cmath>
#include <cstdint>

extern "C" int factor_finalize_score_matrix(
    std::int64_t rows, std::int64_t columns, const double* raw,
    const std::uint8_t* quality, const std::uint8_t* horizons,
    double* contributions, std::uint8_t* available,
    std::int64_t* missing, std::int64_t* censored) noexcept {
    bool outside_bounds = false;
    for (std::int64_t row = 0; row < rows; ++row) {
        const bool reliable = quality[row] != 0;
        for (std::int64_t column = 0; column < columns; ++column) {
            const auto at = row * columns + column;
            const auto score = raw[at];
            const bool finite = std::isfinite(score);
            const bool observed = horizons[at] != 0;
            outside_bounds |= finite && (score < 0.0 || score > 1.0);
            const bool usable = reliable && observed && finite;
            contributions[at] = usable ? score : 0.0;
            available[at] = usable;
            missing[column] += std::isnan(score);
            censored[column] += reliable && !observed;
        }
    }
    return outside_bounds;
}
