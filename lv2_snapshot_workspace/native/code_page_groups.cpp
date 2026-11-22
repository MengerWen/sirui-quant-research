#include <algorithm>
#include <chrono>
#include <cerrno>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <unistd.h>
#endif
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <vector>

#ifdef _WIN32
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C" __attribute__((visibility("default")))
#endif
#define STR_INNER(x) #x
#define STR(x) STR_INNER(x)

EXPORT const char* code_page_group_source() noexcept { return STR(PAGE_GROUP_HASH); }

namespace {
template<class Id>
int group(const Id* ids, std::size_t rows, const std::int32_t* mapping, std::size_t dictionary,
          std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    if (!offsets || (rows && (!ids || !permutation)) || (dictionary && !mapping) ||
        rows > static_cast<std::size_t>(std::numeric_limits<std::int64_t>::max())) return 1;
    try {
        std::fill(offsets,offsets+groups+1,0);
        for (std::size_t d=0; d<dictionary; ++d)
            if (mapping[d]<-1 || (mapping[d]>=0 && static_cast<std::size_t>(mapping[d])>=groups)) return 1;
        for (std::size_t i=0; i<rows; ++i) {
            if (ids[i]<0 || static_cast<std::size_t>(ids[i])>=dictionary) return 1;
            const auto dest=mapping[ids[i]];
            if (dest>=0) ++offsets[dest+1];
        }
        for (std::size_t g=1; g<=groups; ++g) offsets[g]+=offsets[g-1];
        std::vector<std::int64_t> cursor(offsets,offsets+groups);
        for (std::size_t i=0; i<rows; ++i) {
            const auto dest=mapping[ids[i]];
            if (dest>=0) permutation[cursor[dest]++]=static_cast<std::int64_t>(i);
        }
        return 0;
    } catch (const std::bad_alloc&) { return 2; }
    catch (...) { return 3; }
}
}
// The caller owns the pipe and at least max_bytes + 1 bytes of storage.
struct PageRead {
    std::uint64_t bytes, newlines;
    double first_seconds, last_seconds;
    int partial_line, system_error;
};

EXPORT int bounded_page_read(std::intptr_t handle, char* data, std::size_t max_bytes,
                             std::size_t max_rows, PageRead* observed) noexcept {
    if (!observed || !data || !max_bytes || max_bytes > 64 * 1024 * 1024 || !max_rows || max_rows > 1'000'000)
        return 1;
    *observed = {};
    const auto start = std::chrono::steady_clock::now();
    for (;;) {
        const auto capacity = std::min<std::size_t>(1024 * 1024, max_bytes + 1 - observed->bytes);
        auto dest = data + observed->bytes;
#ifdef _WIN32
        DWORD bytes = 0;
        if (!ReadFile(reinterpret_cast<HANDLE>(handle), dest, static_cast<DWORD>(capacity), &bytes, nullptr)) {
            const auto error = GetLastError();
            if (error == ERROR_BROKEN_PIPE || error == ERROR_HANDLE_EOF) return 0;
            observed->system_error = static_cast<int>(error);
            return 3;
        }
#else
        const auto bytes = ::read(static_cast<int>(handle), dest, capacity);
        if (bytes < 0) {
            if (errno == EINTR) continue;
            observed->system_error = errno;
            return 3;
        }
#endif
        if (bytes == 0) return 0;
        const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
        if (observed->bytes == 0) observed->first_seconds = elapsed;
        observed->last_seconds = elapsed;
        observed->bytes += bytes;
        observed->newlines += std::count(dest, dest + bytes, '\n');
        observed->partial_line = dest[bytes - 1] != '\n';
        if (observed->bytes > max_bytes || observed->newlines + observed->partial_line > max_rows) return 2;
    }
}

EXPORT int code_page_group32(const std::int32_t* ids, std::size_t rows, const std::int32_t* mapping,
    std::size_t dictionary, std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    return group(ids,rows,mapping,dictionary,groups,offsets,permutation);
}
EXPORT int code_page_group64(const std::int64_t* ids, std::size_t rows, const std::int32_t* mapping,
    std::size_t dictionary, std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    return group(ids,rows,mapping,dictionary,groups,offsets,permutation);
}
