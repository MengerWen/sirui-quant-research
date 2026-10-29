#include <algorithm>
#include <cstdint>
#include <exception>
#include <numeric>
#include <string>

namespace { thread_local std::string error; }

extern "C" {
int sse_event_order_abi() noexcept { return 1; }
const char* sse_event_order_error() noexcept { return error.c_str(); }
int sse_event_order(std::int64_t rows, const std::int64_t* channels,
        const std::int64_t* sequences, std::int64_t* positions) noexcept {
    try {
        std::iota(positions,positions+rows,std::int64_t{0});
        std::stable_sort(positions,positions+rows,[&](std::int64_t a,std::int64_t b) {
            return channels[a]<channels[b] || (channels[a]==channels[b] && sequences[a]<sequences[b]);
        });
        return 0;
    } catch (const std::exception& failure) {
        error=failure.what();
        return 1;
    }
}
}
