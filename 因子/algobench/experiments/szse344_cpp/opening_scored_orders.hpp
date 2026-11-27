#pragma once

#include "opening_aggressive.hpp"
#include "opening_cancel_lifecycle.hpp"
#include "opening_chains.hpp"
#include "opening_f40_matching.hpp"
#include "opening_response_templates.hpp"

#include <bitset>

namespace szse344 {

inline constexpr std::array opening_base_order_columns{
    "f02_cfrac_c", "f03_curg_hybrid_c", "f04_fastcancel_1s_c", "f04_fastcancel_3s_c", "f05_fleet_c",
    "f06_touchfleet_c", "f07_pfexit_c", "f10_repost_both_c", "f10_repost_cf_c", "f10_repost_rf_c",
    "f11_urgentrep_c", "f12_residrep_c", "f13_refresh_c", "f14_pricesave_c", "f15_aggrep_c",
    "f16_queueimp_same_c", "f16_priceprio_c", "f16_frontkeep_c", "f16_priorityworse_c", "f19_c2mkt_c",
    "f26_aggburst_c", "f27_childseq_c", "f29_softrun_c", "f30_longrun_c", "f31_hcrun_c", "f32_reprice_c",
    "f34_queueopt_c", "f35_costsave_c", "f37_complete_c", "f28_liqswitch_c", "f33_bbofollow_c", "f36_escalate_c",
    "f38_adaptive_c", "f41_reactive_c", "f51_revcycle_c", "f40_iceberg_c", "f43_qdformal_c", "f44_deplete_c",
    "f45_spread_nar_c", "f45_spread_wid_c", "f46_imbflip_c", "f47_voljump_c", "f42_bq_own_c", "f42_bq_opp_c"};

inline constexpr auto opening_scored_order_columns = [] {
    std::array<const char*, opening_base_order_columns.size() + opening_template_columns.size()> result{};
    for (std::size_t i = 0; i < opening_base_order_columns.size(); ++i) result[i] = opening_base_order_columns[i];
    for (std::size_t i = 0; i < opening_template_columns.size(); ++i) result[opening_base_order_columns.size() + i] = opening_template_columns[i];
    return result;
}();

struct OpeningScoredOrder {
    std::int64_t id;
    Side side;
    std::bitset<opening_scored_order_columns.size()> observed;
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
    double episode_wall, iceberg_length, refresh_ticks, repost_price_ticks, priority_price_ticks, priority_queue, bbo_penalty;
    TemplateOptions templates;
    std::span<const std::byte> scoring, repost, impact_scoring;
    bool parallel_iceberg = false;
    std::counting_semaphore<16>* idle_slots = nullptr;
    bool early_bbo = false;
    std::int64_t bounded_bbo_limit = 0;
};

struct OpeningF40AuditEdge {
    F40Candidate match;
    std::int64_t source_order_id;
};

struct OpeningStockMatchingEvidence {
    std::int64_t repost_nanoseconds, chain_nanoseconds, impact_response_nanoseconds;
    std::int64_t chain_candidates_examined, chain_candidates_retained, chain_matches;
    std::int64_t f40_episodes, f40_candidates, f40_positive_edges, f40_matches, f40_valid_paths, f40_max_component_edges;
    std::int64_t f40_candidate_nanoseconds, f40_graph_nanoseconds, f40_assignment_nanoseconds;
    std::int64_t bbo_transitions, bbo_edges, bbo_matches, bbo_nanoseconds;
    std::int64_t bbo_ordering_nanoseconds, bbo_assignment_nanoseconds;
    std::int64_t bbo_enumerated_candidates, bbo_scored_candidates;
    std::int64_t response_template_assignments, response_template_nanoseconds;
    std::int64_t aggressive_nodes, censored_nodes, special_positive_gap_edges;
    double positive_count_numerator, censored_positive_count_numerator;
    std::vector<OpeningF40AuditEdge> f40_edges;
};

std::vector<OpeningScoredOrder> opening_scored_orders(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningScoredOrderOptions& options, std::vector<OpeningRetreat>* retreat = nullptr,
    OpeningStockMatchingEvidence* evidence = nullptr, const OpeningPrestate* tape = nullptr);

inline constexpr std::array opening_consensus_columns{
    "f54_algo_union_strength", "f55_algo_family_breadth", "f56_algo_second_strongest_family", "f57_algo_third_strongest_family"};
inline constexpr std::array opening_context_columns{
    "f58_algo_spread_wide", "f59_algo_queue_crowded", "f60_algo_opponent_thin", "f61_algo_book_align",
    "f62_algo_book_oppose", "f63_algo_passive_neartouch", "f64_algo_stale_quote_250ms", "f65_algo_stale_quote_1000ms",
    "f66_algo_ofi8_align", "f67_algo_ofi8_oppose", "f68_algo_ofi32_align", "f69_algo_ofi32_oppose",
    "f70_algo_tradeflow8_align", "f71_algo_tradeflow8_oppose", "f72_algo_aggressive", "f73_algo_depth_consuming",
    "f74_algo_multilevel_sweep", "f75_algo_instant_fill", "f76_algo_trend8_align", "f77_algo_trend8_oppose",
    "f78_algo_trend32_align", "f79_algo_trend32_oppose", "f80_algo_short_volatility", "f81_algo_recent_jump",
    "f82_algo_same_book_frontloaded", "f83_algo_opponent_book_frontloaded", "f84_algo_same_best_thickness",
    "f85_algo_opponent_best_thickness"};
inline constexpr std::array opening_window_columns{
    "f87_algo_return_excess_kurtosis", "f88_algo_realized_semivariance_balance", "f89_algo_contiguous_path_efficiency",
    "f90_algo_max_drawdown_strength", "f135_algo_max_runup_strength", "f91_algo_trade_price_concentration",
    "f92_algo_trade_direction_price_change_alignment", "f93_algo_spread_normalized_realized_volatility",
    "f94_algo_detected_jump_path_share", "f95_algo_trade_count_impact_illiquidity", "f96_algo_time_weighted_spread_wide"};
inline constexpr std::array opening_purpose_columns{
    "f98_maker_wide_spread", "f99_maker_refresh", "f100_maker_depletion_refill", "f101_maker_against_book",
    "f103_maker_balanced_sides", "f104_stale_quote_refresh", "f105_queue_competition",
    "f106_taker_aggressive", "f107_taker_depth_consuming", "f108_taker_multilevel_sweep",
    "f109_taker_child_execution", "f110_taker_buy_pressure", "f111_taker_sell_pressure",
    "f112_trend_execution_buy", "f113_trend_execution_sell", "f114_counterflow_buy_liquidity",
    "f115_counterflow_sell_liquidity", "f118_withdraw_spread_widening", "f119_withdraw_volatility_jump",
    "f120_withdraw_imbalance_flip", "f121_cancel_impact_signed_250ms", "f122_cancel_impact_abs_250ms",
    "f123_algo_refill_100ms", "f124_algo_refill_500ms", "f125_algo_refill_1000ms",
    "f126_algo_shock_withdrawal", "f127_algo_herding_follow", "f128_algo_herding_contrarian",
    "f131_maker_minus_taker", "f132_refill_minus_withdrawal", "f133_directional_taker_net"};

struct MechanismRow {
    std::array<double, 4> family;
    std::bitset<4> observed;
};

std::vector<MechanismRow> opening_mechanisms(std::span<const OpeningScoredOrder> orders);

struct ProxyColumns {
    std::array<std::array<double, opening_consensus_columns.size()>, 2> consensus;
    std::array<std::array<double, opening_context_columns.size()>, 2> contexts;
    std::array<std::array<double, opening_window_columns.size()>, 2> windows;
    std::array<std::array<double, opening_purpose_columns.size()>, 2> purposes;
};

ProxyColumns reduce_opening_proxies(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const OpeningScoredOrder> orders, const OpeningContextOptions& context_options, double lambda_rv,
    std::span<const OpeningRetreat> retreat = {}, double depletion_scale = 0.0,
    const OpeningPrestate* tape = nullptr);

}  // namespace szse344
