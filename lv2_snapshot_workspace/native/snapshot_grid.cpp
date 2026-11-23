#include <charconv>
#include <cstdint>
#include <iostream>
#include <string_view>

#ifdef _WIN32
#define GRID_EXPORT extern "C" __declspec(dllexport)
#else
#define GRID_EXPORT extern "C"
#endif

#ifndef SNAPSHOT_GRID_SOURCE_HASH
#define SNAPSHOT_GRID_SOURCE_HASH unbound
#endif
#define STR_INNER(value) #value
#define STR(value) STR_INNER(value)

namespace {
constexpr int64_t ms(int64_t hour, int64_t minute, int64_t second = 0, int64_t fraction = 0) {
    return ((hour * 60 + minute) * 60 + second) * 1000 + fraction;
}

struct Session {
    int64_t start;
    int64_t last;
};

constexpr Session sessions[] = {
    {ms(9, 15), ms(9, 24, 59, 900)},
    {ms(9, 25), ms(9, 25)},
    {ms(9, 30), ms(11, 30)},
    {ms(13, 0), ms(14, 56, 59, 900)},
    {ms(14, 57), ms(14, 59, 59, 900)},
    {ms(15, 0), ms(15, 0)},
};

template<class Emit>
void offsets(int64_t step, Emit emit) {
    for (const auto& session : sessions) {
        const auto intervals = (session.last - session.start) / step;
        for (int64_t index = 0; index <= intervals; ++index) {
            emit(session.start + index * step);
        }
    }
}
}  // namespace

GRID_EXPORT const char* snapshot_grid_source() noexcept { return STR(SNAPSHOT_GRID_SOURCE_HASH); }

// A null output queries the required capacity. A short buffer is left untouched.
GRID_EXPORT int64_t snapshot_grid_offsets(int64_t step, int64_t* output, int64_t capacity) noexcept {
    if (step <= 0) return -1;
    int64_t count = 0;
    for (const auto& session : sessions) count += (session.last - session.start) / step + 1;
    if (!output) return count;
    if (capacity < count) return -1;
    offsets(step, [&](int64_t point) { *output++ = point; });
    return count;
}

#ifdef SNAPSHOT_GRID_CLI
int main(int argc, char** argv) {
    if (argc != 2) {
        std::cerr << "usage: snapshot_grid STEP_MS\n";
        return 2;
    }
    const std::string_view argument(argv[1]);
    int64_t step = 0;
    const auto end = argument.data() + argument.size();
    const auto parsed = std::from_chars(argument.data(), end, step);
    if (parsed.ec != std::errc{} || parsed.ptr != end || step <= 0) {
        std::cerr << "STEP_MS must be a positive integer\n";
        return 2;
    }
    offsets(step, [](int64_t point) { std::cout << point << '\n'; });
    return std::cout ? 0 : 1;
}
#endif
