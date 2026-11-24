#pragma once

#include <cstdint>

#if defined(_WIN32)
#if defined(SSE340_BUILDING)
#define SSE340_API __declspec(dllexport)
#else
#define SSE340_API __declspec(dllimport)
#endif
#else
#define SSE340_API __attribute__((visibility("default")))
#endif

extern "C" {

// Borrow input for the duration of the call. Output remains valid until release.
SSE340_API int sse340_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    const char* runtime_path, const void** output, std::int64_t* output_bytes, void** lease) noexcept;
SSE340_API void sse340_page_release(void* lease) noexcept;
SSE340_API const char* sse340_page_last_error() noexcept;

}
