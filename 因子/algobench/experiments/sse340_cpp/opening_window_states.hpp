#pragma once

#include "sse_opening_replay.hpp"

#include <array>

namespace sse340 {

inline constexpr std::array opening_window_state_ids{
    "z02_return_excess_kurtosis", "z03_realized_semivariance_balance",
    "z04_contiguous_path_efficiency", "z05_max_drawdown_strength",
    "z05b_max_runup_strength", "z06_trade_price_concentration",
    "z07_trade_direction_price_change_alignment", "z08_spread_normalized_realized_volatility",
    "z09_detected_jump_path_share", "z10_trade_count_impact_illiquidity", "z11_time_weighted_spread_wide"};

struct OpeningPricePath {
    std::array<double, 300> microprice, spread;
    std::array<bool, 300> observed;
    std::array<double, 299> returns;
    std::array<bool, 299> return_observed;
};

struct OpeningWindowStates {
    std::array<double, 11> values{};
    std::array<bool, 11> observed{};
    std::int64_t changes = 0, trades = 0, trade_pairs = 0, impact_trades = 0;
};

OpeningWindowStates opening_window_states(const OpeningReplay& replay, const Window& window,
    double raw_units_per_tick, double lambda_rv, OpeningPricePath* path = nullptr);

}  // namespace sse340
