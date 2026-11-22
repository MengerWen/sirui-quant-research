#pragma once
#include <cstdint>

#if defined(_WIN32) && defined(FACTOR_LAB_EXPORTS)
#define FACTOR_LAB_API __declspec(dllexport)
#else
#define FACTOR_LAB_API
#endif

extern "C" FACTOR_LAB_API int factor_lab_ofi_l1(
    std::int64_t rows, const std::int64_t* timestamp_ns, const double* bid, const double* bid_qty,
    const double* ask, const double* ask_qty, std::int64_t window_ns,
    std::int64_t* segment, double* increment, double* rolling) noexcept;
