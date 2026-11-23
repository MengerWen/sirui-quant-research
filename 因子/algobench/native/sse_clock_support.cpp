#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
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

CLOCK_EXPORT int sse_clock_strict_sequence(const Id* sequence, std::size_t size) noexcept {
    if (size < 2) return 1;
    if (!sequence) return 0;
    return std::adjacent_find(sequence, sequence + size, std::greater_equal<Id>{}) == sequence + size;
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

namespace {
struct StockOrder {
    Id add_seq = 0;
    Id birth_seq = 0;
    bool add_in_window = false;
    bool birth_in_window = false;
};
}

// Single-stock source rows need not be sorted. A native message id is unique within the channel.
// Status 1 delegates duplicate rows and legacy integer promotion to the general channel contract.
CLOCK_EXPORT int sse_stock_clock_v1(
    std::size_t nt, const Id* trade_seq, const Id* trade_time, const Id* active_id,
    std::size_t no, const Id* order_seq, const Id* order_time, const Id* order_id,
    std::size_t nc, const Id* cancel_seq, const Id* cancel_time,
    Id midnight, Id window, Id cutoff, Id* observed, Id* births, Id* residuals, Id* counts) noexcept {
    if (!counts || (nt && (!trade_seq || !trade_time || !active_id || !births))
            || (no && (!order_seq || !order_time || !order_id || !residuals))
            || (nc && (!cancel_seq || !cancel_time)) || ((nt || no || nc) && !observed)) return 2;
    try {
        std::fill(counts, counts + 6, 0);
        std::unordered_map<Id, StockOrder> book;
        book.reserve(no);
        const auto collect = [&](Id seq, Id ts) {
            if (ts < midnight || std::uint64_t(ts) - std::uint64_t(midnight) >= 86400000000000ULL) return -1;
            if (ts >= cutoff) return 0;
            if (seq <= 0 || seq > (Id{1} << 53)) return -1;
            observed[counts[0]++] = seq;
            counts[3] += ts >= window;
            return 1;
        };
        for (std::size_t i = 0; i < no; ++i) {
            const int keep = collect(order_seq[i], order_time[i]);
            if (keep < 0) return 1;
            if (keep && !book.emplace(order_id[i], StockOrder{order_seq[i], 0, order_time[i] >= window, false}).second)
                return 1;
        }
        for (std::size_t i = 0; i < nt; ++i) {
            const int keep = collect(trade_seq[i], trade_time[i]);
            if (keep < 0) return 1;
            if (!keep || active_id[i] <= 0) continue;
            auto& entry = book[active_id[i]];
            if ((!entry.add_seq || trade_seq[i] < entry.add_seq)
                    && (!entry.birth_seq || trade_seq[i] < entry.birth_seq)) {
                entry.birth_seq = trade_seq[i];
                entry.birth_in_window = trade_time[i] >= window;
            }
        }
        for (std::size_t i = 0; i < nc; ++i)
            if (collect(cancel_seq[i], cancel_time[i]) < 0) return 1;
        if (!counts[0]) return 1;
        std::sort(observed, observed + counts[0]);
        if (std::adjacent_find(observed, observed + counts[0]) != observed + counts[0]) return 1;
        for (const auto& item : book) {
            const auto& entry = item.second;
            if (!entry.birth_seq) continue;
            births[counts[1]++] = entry.birth_seq;
            counts[4] += entry.birth_in_window;
            if (entry.add_seq) {
                residuals[counts[2]++] = entry.add_seq;
                counts[5] += entry.add_in_window;
            }
        }
        if (counts[1]) std::sort(births, births + counts[1]);
        if (counts[2]) std::sort(residuals, residuals + counts[2]);
        return 0;
    } catch (...) { return 3; }
}
