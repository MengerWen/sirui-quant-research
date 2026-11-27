#pragma once

#include "opening_replay.hpp"

#include <array>

namespace arrow {
class RecordBatch;
}

namespace szse344 {

inline constexpr std::int64_t probe_second = 1'000'000'000;
inline constexpr std::int64_t probe_open = 9 * 3600 + 30 * 60;
inline constexpr std::int64_t probe_close = 14 * 3600 + 57 * 60;

enum class CageBinding { all, ten_ticks, proportion, tie };
enum class CageReference { opposite, own, last_trade, previous_close };

struct CageBound {
    std::int64_t cents;
    CageBinding binding;
    CageReference reference;
};

// The two Shenzhen rule editions have the same numerical formula.
int probe_rule_edition(std::int64_t day);
std::optional<CageBound> cage_bound(Side side, std::int64_t opposite_cents, std::int64_t own_cents,
    std::int64_t last_trade_cents, std::int64_t previous_close_cents);

struct NativeProbeOptions {
    std::int64_t cut_seconds;
    std::int64_t previous_close_cents;  // Zero denotes an unavailable reference.
    std::int64_t reference_shares;
};

struct LimitSweepStats {
    std::int64_t raw_orders = 0, eligible = 0, exposed = 0;
    std::int64_t gap_observed = 0, zero_fill = 0;
    std::int64_t sweepable_levels = 0, actual_levels = 0, gap_levels = 0;
    double submitted_amount = 0, weighted_distance = 0;
};

struct CageStats {
    std::int64_t eligible = 0, outside = 0;
    std::array<std::int64_t, 3> clustered{};
    std::array<std::int64_t, 4> references{};
    std::int64_t depth_ns = 0;
    double outside_share_ns = 0, reference_blocked_share_ns = 0;
};

struct NativeProbeSide {
    LimitSweepStats sweep;
    std::array<CageStats, 4> cage{};
};

struct NativeProbeResult {
    std::array<NativeProbeSide, 2> sides{};  // Buy, sell.
    std::int64_t continuous_ns = 0;
};

// A complete single-channel stock prefix of a regular session, including
// opening-auction messages. Cut and rule dates use exchange-local time.
NativeProbeResult collect_native_probes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const NativeProbeOptions& options);
void validate_native_probe_options(std::string_view code, std::int64_t day, const NativeProbeOptions& options);
std::shared_ptr<arrow::RecordBatch> encode_native_probe_result(const NativeProbeResult& result,
    std::string_view code, std::int64_t day, const NativeProbeOptions& options);

}  // namespace szse344
