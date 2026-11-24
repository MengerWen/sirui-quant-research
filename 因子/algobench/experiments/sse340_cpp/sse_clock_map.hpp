#pragma once

#include <cstdint>
#include <span>
#include <string_view>
#include <vector>

namespace sse340 {

using Integer = std::int64_t;
inline constexpr Integer second = 1'000'000'000;
inline constexpr Integer day_ns = 86'400 * second;
inline constexpr std::string_view equity_clock = "sse-reconstructed-seq-equity-v1";
inline constexpr Integer absent = -1;

struct Window {
    explicit Window(Integer midnight);
    Integer day, start, end;
    bool evidence(Integer ts) const { return ts >= start && ts < end; }
};

enum class Kind : std::int8_t { order, trade, cancel };
enum class Side : std::int8_t { sell = -1, unknown = 0, buy = 1 };

struct Event {
    Integer seq, ts, qty, price, order, bid, ask;
    Kind kind;
    Side side;
    char native_order_type = 0;
    bool operator==(const Event&) const = default;
};

struct ClockPosition {
    Integer native, mapped;
    bool birth, residual;
};

struct ClockSliceRow {
    Integer native, observed_rank, births_through, residuals_through;
    bool birth, residual;
};

bool equity_code(std::string_view code);
void sort_source(std::vector<Event>& events, Integer channel, const Window& window);

// The supplied channel axis includes all observed equity messages before the cutoff.
std::vector<ClockPosition> align_clock(std::span<const Event> stock,
    std::span<const Integer> observed, std::span<const Integer> births,
    std::span<const Integer> residuals);
std::vector<ClockPosition> align_clock_slice(std::span<const Event> stock,
    std::span<const ClockSliceRow> slice);
// Used only with independently identified single-security contract fixtures.
std::vector<ClockPosition> single_stock_clock(std::span<const Event> stock, const Window& window);

}  // namespace sse340
