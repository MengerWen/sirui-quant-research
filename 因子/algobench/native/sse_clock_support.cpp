#include <cstddef>
#include <cstdint>
#include <new>
#include <unordered_map>
#include <vector>

#if defined(_WIN32)
#define CLOCK_EXPORT extern "C" __declspec(dllexport)
#else
#define CLOCK_EXPORT extern "C" __attribute__((visibility("default")))
#endif
#define CLOCK_STRING_(x) #x
#define CLOCK_STRING(x) CLOCK_STRING_(x)

CLOCK_EXPORT const char* sse_clock_source_sha256() noexcept {
    return CLOCK_STRING(CLOCK_SOURCE_HASH);
}

namespace {
using Id = std::int64_t;
struct Order {
    std::size_t add = 0;  // One-based row; zero for an unpublished active order.
    bool has_birth = false;
};
}

// Each table is in increasing native sequence order and belongs to one channel.
// Codes use a shared dictionary across both tables. Output buffers start at zero.
CLOCK_EXPORT int sse_clock_support_v1(
    std::size_t codes, std::size_t trades, const Id* trade_code,
    const Id* trade_seq, const Id* active_id, std::size_t orders,
    const Id* order_code, const Id* order_seq, const Id* order_id,
    std::uint8_t* births, std::uint8_t* residuals) noexcept {
    if ((trades && (!trade_code || !trade_seq || !active_id || !births)) ||
        (orders && (!order_code || !order_seq || !order_id || !residuals))) return 2;
    try {
        std::vector<std::unordered_map<Id, Order>> books(codes);
        for (std::size_t i = 0; i < orders; ++i) {
            const auto code = order_code[i];
            if (code < 0 || static_cast<std::size_t>(code) >= codes) return 2;
            auto& book = books[static_cast<std::size_t>(code)];
            if (!book.emplace(order_id[i], Order{i + 1, false}).second) return 1;
        }
        for (std::size_t i = 0; i < trades; ++i) {
            const auto code = trade_code[i];
            if (code < 0 || static_cast<std::size_t>(code) >= codes) return 2;
            if (active_id[i] <= 0) continue;
            auto& entry = books[static_cast<std::size_t>(code)][active_id[i]];
            if (entry.has_birth || (entry.add && order_seq[entry.add - 1] <= trade_seq[i])) continue;
            births[i] = 1;
            entry.has_birth = true;
            if (entry.add) residuals[entry.add - 1] = 1;
        }
        return 0;
    } catch (...) {
        return 3;
    }
}
