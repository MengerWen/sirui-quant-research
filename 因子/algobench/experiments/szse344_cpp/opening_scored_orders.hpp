#pragma once

#include "opening_aggressive.hpp"
#include "opening_cancel_lifecycle.hpp"
#include "opening_chains.hpp"
#include "opening_f40_matching.hpp"

namespace szse344 {

inline constexpr std::array opening_scored_order_columns{
    "f02_cfrac_c", "f03_curg_hybrid_c", "f04_fastcancel_1s_c", "f04_fastcancel_3s_c", "f05_fleet_c",
    "f06_touchfleet_c", "f07_pfexit_c", "f10_repost_both_c", "f10_repost_cf_c", "f10_repost_rf_c",
    "f11_urgentrep_c", "f12_residrep_c", "f13_refresh_c", "f14_pricesave_c", "f15_aggrep_c",
    "f16_queueimp_same_c", "f16_priceprio_c", "f16_frontkeep_c", "f16_priorityworse_c", "f19_c2mkt_c",
    "f26_aggburst_c", "f27_childseq_c", "f29_softrun_c", "f30_longrun_c", "f31_hcrun_c", "f32_reprice_c",
    "f34_queueopt_c", "f35_costsave_c", "f37_complete_c", "f28_liqswitch_c", "f33_bbofollow_c", "f36_escalate_c",
    "f38_adaptive_c", "f41_reactive_c", "f51_revcycle_c", "f40_iceberg_c", "f43_qdformal_c", "f44_deplete_c",
    "f45_spread_nar_c", "f45_spread_wid_c", "f46_imbflip_c", "f47_voljump_c"};

struct OpeningScoredOrder {
    std::int64_t id;
    Side side;
    std::uint64_t observed;
    std::array<double, opening_scored_order_columns.size()> contributions;
};

struct OpeningScoredOrderOptions {
    CancelLifecycleOptions cancellation;
    AggressiveOptions aggressive;
    CandidateOptions candidate;
    ChainOptions chain;
    ImpactResponseOptions impact_response;
    F40CandidateOptions iceberg;
    std::int64_t iceberg_graph_budget, episode_event_gate;
    double episode_wall, iceberg_length, refresh_ticks, repost_price_ticks, priority_price_ticks, priority_queue;
    std::span<const std::byte> scoring, repost, impact_scoring;
};

std::vector<OpeningScoredOrder> opening_scored_orders(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningScoredOrderOptions& options);

}  // namespace szse344
