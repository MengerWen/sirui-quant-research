#pragma once

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <initializer_list>
#include <limits>
#include <span>
#include <stdexcept>

#ifdef SZSE344_OPENING_CANDIDATES
#include "opening_numpy_tanh_coefficients.hpp"
#endif

#ifdef SZSE344_DEPTH_SVML
#include <immintrin.h>

extern "C" __m512d __svml_exp28_ha(__m512d);
extern "C" __m512d __svml_exp8_ha(__m512d);
extern "C" __m512d __svml_log8_ha(__m512d);
#ifdef SZSE344_OPENING_CANDIDATES
extern "C" __m512d __svml_expm18_ha(__m512d);
#endif
#endif

#ifdef SZSE344_OPENING_PHASE
extern "C" double scipy_cblas_ddot64_(std::int64_t length, const double* lhs, std::int64_t lx,
                                      const double* rhs, std::int64_t rx);
extern "C" __m512d __svml_pow8_ha(__m512d x, __m512d exponent);
#endif

namespace szse344 {
namespace opening_math {

struct CompensatedSum {
    double sum = 0.0, correction = 0.0;
    void add(double value) {
        const auto total = sum + value;
        correction += std::abs(sum) >= std::abs(value) ? (sum-total)+value : (value-total)+sum;
        sum = total;
    }
    double value() const { return correction != 0.0 && std::isfinite(correction) ? sum+correction : sum; }
};

inline double geometric_mean(std::initializer_list<double> values) {
    if (values.size() == 0 || std::any_of(values.begin(), values.end(),
        [](double value) { return !std::isfinite(value) || value < 0.0; })) {
        return std::numeric_limits<double>::quiet_NaN();
    }
    if (std::find(values.begin(), values.end(), 0.0) != values.end()) return 0.0;
    CompensatedSum total;
    for (auto value : values) total.add(std::log(value));
    return std::exp(total.value() / static_cast<double>(values.size()));
}

class ScalarEventDecay {
public:
    void prepare(double scale) {
        if (scale_ == scale) return;
        scale_ = scale;
        for (std::size_t gap = 0; gap < values_.size(); ++gap) values_[gap] = scalar(gap, scale_);
    }

    // Candidate and response event gaps come from integer sequence differences.
    double at(double gap) const {
        if (0 <= gap && gap < values_.size()) return values_[static_cast<std::size_t>(gap)];
        return scalar(gap, scale_);
    }

    static double scalar(double gap, double scale) { return std::exp(-(gap / scale)); }

private:
    double scale_ = 0.0;
    std::array<double, 8192> values_{};
};

inline double numpy_pairwise_sum(std::span<const double> values) {
    if (values.size() < 8) {
        double result = -0.0;
        for (auto value : values) result += value;
        return result;
    }
    if (values.size() <= 128) {
        std::array<double, 8> sums;
        std::copy_n(values.begin(), sums.size(), sums.begin());
        const auto multiple = values.size() - values.size() % 8;
        for (std::size_t i = 8; i < multiple; i += 8) {
            for (std::size_t lane = 0; lane < 8; ++lane) sums[lane] += values[i + lane];
        }
        double result = ((sums[0] + sums[1]) + (sums[2] + sums[3])) +
                        ((sums[4] + sums[5]) + (sums[6] + sums[7]));
        for (auto i = multiple; i < values.size(); ++i) result += values[i];
        return result;
    }
    auto middle = values.size() / 2;
    middle -= middle % 8;
    return numpy_pairwise_sum(values.first(middle)) + numpy_pairwise_sum(values.subspan(middle));
}

#ifdef SZSE344_OPENING_PHASE
inline double frozen_dot(std::span<const double> lhs, std::span<const double> rhs) {
    if (lhs.size() != rhs.size()) throw std::logic_error("opening dot dimensions differ");
    return scipy_cblas_ddot64_(static_cast<std::int64_t>(lhs.size()), lhs.data(), 1, rhs.data(), 1);
}

[[gnu::target("avx512f,avx512dq,avx512bw,avx512vl,avx512cd,fma")]]
inline void fourth_power(std::span<double> values) {
    const auto exponent = _mm512_set1_pd(4.0);
    while (!values.empty()) {
        const auto width = std::min<std::size_t>(8, values.size());
        const auto mask = static_cast<__mmask8>((1u << width) - 1);
        const auto input = _mm512_mask_loadu_pd(_mm512_set1_pd(1.0), mask, values.data());
        _mm512_mask_storeu_pd(values.data(), mask, __svml_pow8_ha(input, exponent));
        values = values.subspan(width);
    }
}
#endif

inline void require_frozen_svml() {
#ifdef SZSE344_DEPTH_SVML
    if (__builtin_cpu_supports("avx512f") && __builtin_cpu_supports("avx512dq")
        && __builtin_cpu_supports("avx512bw") && __builtin_cpu_supports("avx512vl")
        && __builtin_cpu_supports("avx512cd") && __builtin_cpu_supports("fma")) return;
#endif
    throw std::runtime_error("opening factors require the frozen NumPy SVML math backend");
}

#ifdef SZSE344_DEPTH_SVML
template <__m512d (*Operation)(__m512d), int Padding>
[[gnu::target("avx512f,avx512dq,avx512bw,avx512vl,avx512cd,fma")]]
void unary(std::span<double> values) {
    while (!values.empty()) {
        const auto width = values.size() < 8 ? values.size() : 8;
        const auto mask = static_cast<__mmask8>((1u << width) - 1);
        const auto args = _mm512_mask_loadu_pd(_mm512_set1_pd(Padding), mask, values.data());
        _mm512_mask_storeu_pd(values.data(), mask, Operation(args));
        values = values.subspan(width);
    }
}
#endif

inline void depth_exp2([[maybe_unused]] std::span<double> values) {
#ifdef SZSE344_DEPTH_SVML
    unary<__svml_exp28_ha, 0>(values);
#else
    require_frozen_svml();
#endif
}

inline void depth_log([[maybe_unused]] std::span<double> values) {
#ifdef SZSE344_DEPTH_SVML
    unary<__svml_log8_ha, 1>(values);
#else
    require_frozen_svml();
#endif
}

inline void phase_exp([[maybe_unused]] std::span<double> values) {
#ifdef SZSE344_DEPTH_SVML
    unary<__svml_exp8_ha, 0>(values);
#else
    require_frozen_svml();
#endif
}

#ifdef SZSE344_OPENING_CANDIDATES
inline void numpy_expm1([[maybe_unused]] std::span<double> values) {
#ifdef SZSE344_DEPTH_SVML
    unary<__svml_expm18_ha, 1>(values);
#else
    require_frozen_svml();
#endif
}

[[gnu::target("fma")]]
inline double numpy_tanh(double value) {
    if (std::isnan(value)) return std::numeric_limits<double>::quiet_NaN();
    if (std::isinf(value)) return std::copysign(1.0, value);
    const auto bits = std::bit_cast<std::uint64_t>(value);
    const auto mask = static_cast<std::int32_t>((bits >> 32) & 0x7ff80000U);
    constexpr std::int32_t origin = 0x3fc00000, last = 15 << 19;
    const auto index = std::clamp(mask - origin, 0, last) >> 19;
    const auto& coefficients = numpy_tanh_coefficients[index];
    const auto delta = std::abs(value) - std::bit_cast<double>(coefficients.front());
    auto polynomial = std::bit_cast<double>(coefficients.back());
    for (std::size_t i = coefficients.size() - 1; i > 1; --i) {
        polynomial = std::fma(polynomial, delta, std::bit_cast<double>(coefficients[i - 1]));
    }
    return std::copysign(polynomial, value);
}
#endif

}  // namespace opening_math
}  // namespace szse344
