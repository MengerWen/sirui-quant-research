#pragma once

#include "sse_opening_replay.hpp"

namespace sse340 {

inline constexpr std::array<std::string_view, 10> depth_columns{
    "dm01_exact", "dm02_confirmed", "dm05_lot_floor", "dm06_soft_under", "dm07_fresh_match",
    "dm08_adaptive_repeat", "dm09_two_level", "dm10_excess_cancel", "dm11_recent", "dm12_persistent"
};

struct DepthFactors {
    std::array<std::array<double, depth_columns.size()>, 2> values{};
    std::array<std::array<Integer, depth_columns.size()>, 2> observable{};
    std::array<Integer, 2> side_orders{};
    Integer orders = 0;
    bool population_observable = true;
};

struct PublicDepthDiagnostics {
    Integer pure_t_orders = 0;
    Integer pure_t_exhausted_orders = 0;
    double pure_t_exhausted_rate() const;
};

DepthFactors opening_depth(std::span<const DepthRow> rows, const Window& window);

}  // namespace sse340
