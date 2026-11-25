#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct OpeningWindowStates {
    std::array<double, 11> values{};
    std::array<bool, 11> observed{};
    std::int64_t changes = 0, trades = 0, trade_pairs = 0, impact_trades = 0;
};

OpeningWindowStates opening_window_states(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double raw_units_per_tick, double lambda_rv, const OpeningPrestate* tape = nullptr);

}  // namespace szse344
