#pragma once

#include <cstdint>

// NumPy 2.4.6 的 numpy_1.24_ufunc_call_info。调用方负责保持循环及上下文存活。
struct NumpyLoop {
    int (*loop)(void*, char* const*, const std::intptr_t*, const std::intptr_t*, void*);
    void* context;
    void* auxdata;
    std::uint8_t requires_pyapi, no_floatingpoint_errors;
};
