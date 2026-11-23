#pragma once

#include "pair_frozen_loop.hpp"

#include <algorithm>
#include <cmath>
#include <immintrin.h>

extern "C" __m512d __svml_exp8_ha(__m512d x);
extern "C" __m512d __svml_pow8_ha(__m512d x, __m512d exponent);

namespace algobench::svml {
using Extent = const std::intptr_t*;

template <__m512d (*Operation)(__m512d), int Padding = 0>
[[gnu::target("avx512f,avx512dq,avx512bw,avx512vl,avx512cd,fma")]]
int vector_unary(void*, char* const* args, Extent extent, Extent, void*) {
    auto* input = reinterpret_cast<const double*>(args[0]);
    auto* output = reinterpret_cast<double*>(args[1]);
    for (std::intptr_t i = 0; i < *extent; i += 8) {
        const auto width = std::min<std::intptr_t>(8, *extent - i);
        const auto mask = static_cast<__mmask8>((1u << width) - 1);
        const auto values = _mm512_mask_loadu_pd(_mm512_set1_pd(Padding), mask, input + i);
        _mm512_mask_storeu_pd(output + i, mask, Operation(values));
    }
    return 0;
}

[[gnu::target("avx512f,avx512dq,avx512bw,avx512vl,avx512cd,fma")]]
inline int vector_power(void*, char* const* args, Extent extent, Extent, void*) {
    auto* input = reinterpret_cast<const double*>(args[0]);
    auto* output = reinterpret_cast<double*>(args[2]);
    const auto exponent = _mm512_set1_pd(*reinterpret_cast<const double*>(args[1]));
    for (std::intptr_t i = 0; i < *extent; i += 8) {
        const auto width = std::min<std::intptr_t>(8, *extent - i);
        const auto mask = static_cast<__mmask8>((1u << width) - 1);
        const auto values = _mm512_mask_loadu_pd(_mm512_set1_pd(1.0), mask, input + i);
        _mm512_mask_storeu_pd(output + i, mask, __svml_pow8_ha(values, exponent));
    }
    return 0;
}

inline int scalar_sqrt(void*, char* const* args, Extent extent, Extent, void*) {
    auto* input = reinterpret_cast<const double*>(args[0]);
    auto* output = reinterpret_cast<double*>(args[1]);
    for (std::intptr_t i = 0; i < *extent; ++i) {
        output[i] = std::sqrt(input[i]);
    }
    return 0;
}

// The pair kernel supplies contiguous in-place float64 arrays and a broadcast exponent.
inline const NumpyLoop* const* matching_math_loops() noexcept {
    if (!__builtin_cpu_supports("avx512f") || !__builtin_cpu_supports("avx512dq")
        || !__builtin_cpu_supports("avx512bw") || !__builtin_cpu_supports("avx512vl")
        || !__builtin_cpu_supports("avx512cd") || !__builtin_cpu_supports("fma")) {
        return nullptr;
    }
    static const NumpyLoop exp{vector_unary<__svml_exp8_ha>, nullptr, nullptr, 0, 0};
    static const NumpyLoop sqrt{scalar_sqrt, nullptr, nullptr, 0, 0};
    static const NumpyLoop power{vector_power, nullptr, nullptr, 0, 0};
    static const NumpyLoop* const loops[]{&exp, nullptr, &sqrt, &power};
    return loops;
}
}
