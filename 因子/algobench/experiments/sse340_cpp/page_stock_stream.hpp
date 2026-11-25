#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <string_view>

namespace sse340 {

using StreamHeader = std::array<std::uint64_t, 4>;
inline constexpr std::uint64_t stream_fatal_ordinal = std::numeric_limits<std::uint64_t>::max();
inline constexpr std::uint64_t stream_max_reply = 512ULL << 20;
inline constexpr std::uint64_t default_graph_bytes = 512ULL << 20;
inline constexpr std::uint64_t max_graph_bytes = 80ULL << 30;
inline constexpr std::uint64_t stream_fixed_bytes = 16ULL << 20;
inline constexpr std::array stream_metrics{
    "decode_ns", "replay_ns", "auxiliary_ns", "old_score_ns", "audit_ns", "encode_ns",
    "f40_episodes_ns", "f40_match_ns", "f40_reduce_ns", "f42_moves_ns", "f42_match_ns",
    "f40_workers", "f42_workers", "admission_wait_ns", "concurrent_stocks", "stock_thread_cpu_ns",
    "f40_buy_scan_ns", "f40_buy_graph_ns", "f40_buy_solve_ns",
    "f40_sell_scan_ns", "f40_sell_graph_ns", "f40_sell_solve_ns",
    "f42_own_buy_scan_ns", "f42_own_buy_solve_ns", "f42_own_sell_scan_ns", "f42_own_sell_solve_ns",
    "f42_opp_buy_scan_ns", "f42_opp_buy_solve_ns", "f42_opp_sell_scan_ns", "f42_opp_sell_solve_ns"
};
enum StreamMetric : std::size_t {
    decode_ns, replay_ns, auxiliary_ns, old_score_ns, audit_ns, encode_ns,
    f40_episodes_ns, f40_match_ns, f40_reduce_ns, f42_moves_ns, f42_match_ns,
    f40_workers, f42_workers, admission_wait_ns, concurrent_stocks, stock_thread_cpu_ns,
    f40_buy_scan_ns, f40_buy_graph_ns, f40_buy_solve_ns,
    f40_sell_scan_ns, f40_sell_graph_ns, f40_sell_solve_ns,
    f42_own_buy_scan_ns, f42_own_buy_solve_ns, f42_own_sell_scan_ns, f42_own_sell_solve_ns,
    f42_opp_buy_scan_ns, f42_opp_buy_solve_ns, f42_opp_sell_scan_ns, f42_opp_sell_solve_ns
};
using StreamTimings = std::array<std::uint64_t, stream_metrics.size()>;

// Input [ordinal, raw rows, graph override bytes (0 = default), SHPAGES1 bytes].
// Output [ordinal, status, payload bytes, scoring ns]. Success carries fixed
// StreamTimings before the IPC bytes. Errors carry only a UTF-8 message.
// Status 1 rejects one stock; status 2 ends the stream on a malformed frame.
int run_opening_stock_stream(int argc, char** argv);
std::string_view calibrated_runtime_sha(int& argc, char** argv);

}  // namespace sse340
