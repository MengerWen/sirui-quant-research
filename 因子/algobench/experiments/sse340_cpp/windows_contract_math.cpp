#include "windows_contract_math.hpp"

#include <cmath>
#include <cstdint>
#include <immintrin.h>
#include <intrin.h>

bool sse340_contract_cpu() {
    static const bool supported = [] {
        int info[4];
        __cpuidex(info, 1, 0);
        if (!(info[2] & (1 << 27)) || (_xgetbv(0) & 0xe6) != 0xe6) return false;
        __cpuidex(info, 7, 0);
        return (info[1] & (1 << 16)) != 0;
    }();
    return supported;
}

namespace {
template <class Operation>
__m512d map(__m512d x, Operation operation) {
    for (auto& value : x.m512d_f64) value = operation(value);
    return x;
}
}

extern "C" __m512d __svml_exp28_ha(__m512d x) {
    return map(x, [](double v) { return std::exp2(v); });
}
extern "C" __m512d __svml_exp8_ha(__m512d x) {
    return map(x, [](double v) { return std::exp(v); });
}

extern "C" __m512d __svml_expm18_ha(__m512d x) {
    return map(x, [](double v) { return std::expm1(v); });
}
extern "C" __m512d __svml_log8_ha(__m512d x) {
    return map(x, [](double v) { return std::log(v); });
}
extern "C" __m512d __svml_pow8_ha(__m512d x, __m512d exponent) {
    for (unsigned i = 0; i < 8; ++i) x.m512d_f64[i] = std::pow(x.m512d_f64[i], exponent.m512d_f64[i]);
    return x;
}
