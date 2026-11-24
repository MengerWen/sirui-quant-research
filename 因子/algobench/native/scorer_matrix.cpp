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

extern "C" int factor_score_family_maxima(
    std::int64_t rows, std::int64_t columns, std::int64_t groups,
    const double* contributions, const std::int64_t* offsets, const std::int64_t* members,
    const std::uint8_t* const* masks, const std::int64_t* mask_strides,
    double* maxima, std::uint8_t* observed, std::int64_t* wins) noexcept {
    bool reference_required = false;
    for (std::int64_t row = 0; row < rows; ++row) {
        const auto* values = contributions + row * columns;
        for (std::int64_t group = 0; group < groups; ++group) {
            double best = 0.0;
            std::int64_t winner = -1;
            bool any_observed = false;
            for (auto member = offsets[group]; member < offsets[group + 1]; ++member) {
                if (masks[member] && !masks[member][row * mask_strides[member]]) continue;
                any_observed = true;
                const auto score = values[members[member]];
                // The reference reduction owns signed-zero and exceptional-value semantics.
                reference_required |= std::signbit(score) || !std::isfinite(score);
                if (score > best) {
                    best = score;
                    winner = member;
                }
            }
            const auto at = row * groups + group;
            maxima[at] = best;
            observed[at] = any_observed;
            if (winner >= 0) ++wins[winner];
        }
    }
    return reference_required;
}
