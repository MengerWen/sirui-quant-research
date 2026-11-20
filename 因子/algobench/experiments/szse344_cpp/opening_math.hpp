#pragma once

#include <span>
#include <stdexcept>

#ifdef SZSE344_DEPTH_SVML
#include <immintrin.h>

extern "C" __m512d __svml_exp28_ha(__m512d);
extern "C" __m512d __svml_exp8_ha(__m512d);
extern "C" __m512d __svml_log8_ha(__m512d);
#endif

namespace szse344 {
namespace opening_math {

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

}  // namespace opening_math
}  // namespace szse344
