#pragma once

#include <array>
#include <cstdint>

namespace stage2b {

struct Projection {
    const char* field;
    std::int64_t binding;
    const char* denominator = nullptr;
};

// The two sides use the same contract. Binding 0 is all three cage cases;
// bindings 1 and 2 are the ten-tick and percentage constraints respectively.
inline constexpr std::array projections{
    Projection{"sweep_exposed_share", 0},
    Projection{"sweep_amount_weighted_ticks", 0},
    Projection{"sweep_mean_visible_levels", 0},
    Projection{"sweep_mean_actual_levels", 0},
    Projection{"sweep_mean_gap_levels", 0},
    Projection{"sweep_zero_fill_orders", 0, "sweep_gap_observed_orders"},
    Projection{"cage_outside_orders", 0, "cage_eligible_orders"},
    Projection{"cage_cluster_share_0_to_0", 0},
    Projection{"cage_cluster_share_0_to_1", 0},
    Projection{"cage_cluster_share_0_to_2", 0},
    Projection{"cage_visible_time_coverage", 0},
    Projection{"cage_outside_visible_share", 0},
    Projection{"cage_reference_blocked_share", 0},
    Projection{"cage_cluster_share_0_to_1", 1},
    Projection{"cage_cluster_share_0_to_1", 2},
};

}  // namespace stage2b
