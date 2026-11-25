#include "page_core.hpp"

#include <chrono>
#include <cstring>
#include <cstdlib>
#include <dlfcn.h>
#include <string_view>
#include <thread>

namespace {
void* core() {
    static auto* loaded = dlopen(std::getenv("B2_TEST_REAL_CORE"), RTLD_NOW | RTLD_LOCAL);
    return loaded;
}

template<class T> T symbol(const char* name) {
    return core() ? reinterpret_cast<T>(dlsym(core(), name)) : nullptr;
}
}  // namespace

int szse344_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output, std::int64_t* output_bytes, void** lease) noexcept {
    static const auto call = symbol<decltype(&szse344_page_run)>("szse344_page_run");
    if (!call) return 1;
    if (input_bytes >= 14 && std::memcmp(static_cast<const char*>(input) + 8, "000003", 6) == 0)
        std::this_thread::sleep_for(std::chrono::milliseconds(520));
    return call(input, input_bytes, mode, count, config, output, output_bytes, lease);
}

void szse344_page_release(void* lease) noexcept {
    static const auto call = symbol<decltype(&szse344_page_release)>("szse344_page_release");
    call(lease);
}

const char* szse344_page_last_error() noexcept {
    static const auto call = symbol<decltype(&szse344_page_last_error)>("szse344_page_last_error");
    return call ? call() : "test could not load the native Track S core";
}
