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

// Stock-day sufficient statistics from the shared ledger's eight atom columns.
// Raw price units are 1/10000 yuan and Shanghai equity ticks are 0.01 yuan.
struct PublicAggressiveness {
    enum Atom { levels, pre_d1, pre_d2, legs, first_price, farthest_price, qty, closed, atom_count };
    enum Metric { orders, unclosed, level_sum, level_ge2, level_max, l1_sum, l1_count, l2_sum,
        l2_count, leg_sum, leg_ge3, distance_ticks_sum, distance_bps_sum, metric_count };
    static constexpr std::array<std::string_view, metric_count> names{
        "orders", "unclosed_orders", "sweep_levels_sum", "sweep_levels_ge2_orders",
        "sweep_levels_max", "depth_consumption_l1_sum", "depth_consumption_l1_orders",
        "depth_consumption_l1_l2_sum", "depth_consumption_l1_l2_orders", "trade_legs_sum",
        "trade_legs_ge3_orders", "leg_price_dispersion_ticks_sum", "leg_price_dispersion_bps_sum"
    };
    std::array<std::array<double, metric_count>, 2> side{};
    void add(Side direction, std::span<const Integer, atom_count> atoms);
};

struct PublicQvAudit {
    PublicDepthDiagnostics depth;
    PublicAggressiveness aggressiveness;
};

DepthFactors opening_depth(std::span<const DepthRow> rows, const Window& window);

}  // namespace sse340
