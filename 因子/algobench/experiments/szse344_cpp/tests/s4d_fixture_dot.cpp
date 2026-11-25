#include <cstdint>

extern "C" double scipy_cblas_ddot64_(std::int64_t length, const double* lhs, std::int64_t lx,
    const double* rhs, std::int64_t rx) {
    double sum = 0.0;
    for (std::int64_t i = 0; i < length; ++i) sum += lhs[i * lx] * rhs[i * rx];
    return sum;
}
