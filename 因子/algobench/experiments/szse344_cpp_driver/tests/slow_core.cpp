#include "page_core.hpp"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <dlfcn.h>
#include <string_view>
#include <thread>

namespace {
std::atomic_bool blocked{};

void* core() {
    static auto* loaded = dlopen(std::getenv("B2_TEST_REAL_CORE"), RTLD_NOW | RTLD_LOCAL);
    return loaded;
}

template<class T> T symbol(const char* name) {
    return core() ? reinterpret_cast<T>(dlsym(core(), name)) : nullptr;
}
bool reject_or_delay(std::string_view code) {
    if (std::getenv("B2_TEST_FAIL_STOCK")) {
        if (code == "000003") {
            blocked.store(true);
            blocked.notify_all();
            std::this_thread::sleep_for(std::chrono::seconds(4));
        } else if (code == "000001") {
            blocked.wait(false);
            std::fputs("injected score failure while sibling core is blocked\n", stderr);
            return true;
        }
    } else if (code == "000003") {
        std::this_thread::sleep_for(std::chrono::milliseconds(520));
    }
    return false;
}

std::string_view stock_code(const void* input, std::int64_t bytes) {
    return bytes >= 14 ? std::string_view(static_cast<const char*>(input) + 8, 6) : "";
}
}  // namespace

int szse344_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output, std::int64_t* output_bytes, void** lease) noexcept {
    static const auto call = symbol<decltype(&szse344_page_run)>("szse344_page_run");
    if (!call || reject_or_delay(stock_code(input, input_bytes))) return 1;
    return call(input, input_bytes, mode, count, config, output, output_bytes, lease);
}

int szse344_page_run_with_slots(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output, std::int64_t* output_bytes, void** lease,
    std::counting_semaphore<16>* slots, bool early_bbo) noexcept {
    static const auto call = symbol<decltype(&szse344_page_run_with_slots)>(
        "_Z27szse344_page_run_with_slotsPKvlPKciPKS2_PS0_PlPPvPSt18counting_semaphoreILl16EEb");
    const auto code = stock_code(input, input_bytes);
    if (!call || reject_or_delay(code)) return 1;
    if (std::getenv("B2_EXPECT_SHARED_SLOTS") && code == "000003") {
        if (early_bbo || std::string_view(mode) != "opening-four-sources-fast-parallel-iceberg" ||
            count != 47 || std::string_view(config[26]) != "51539607552" ||
            std::string_view(config[34]) != "25769803776" || !slots || !slots->try_acquire()) {
            std::fputs("missing parallel F40 with sequential BBO, graph budgets, or idle slot\n", stderr);
            return 1;
        }
        slots->release();
        std::fputs("real Track S ABI received sequential BBO, 48/24 GiB, and a borrowable slot\n", stderr);
    }
    return call(input, input_bytes, mode, count, config, output, output_bytes, lease, slots, early_bbo);
}

void szse344_page_release(void* lease) noexcept {
    static const auto call = symbol<decltype(&szse344_page_release)>("szse344_page_release");
    call(lease);
}

const char* szse344_page_last_error() noexcept {
    static const auto call = symbol<decltype(&szse344_page_last_error)>("szse344_page_last_error");
    return call ? call() : "test could not load the native Track S core";
}
