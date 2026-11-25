#pragma once

// Metadata from the signed SSE public-340 runtime and calibration configuration.
namespace sse_calibration {
inline constexpr auto frozen_contract = R"contract(
{
  "candidate_policy": {
    "pair_candidate_window_events": null,
    "pair_candidate_window_nanoseconds": 3110000000,
    "sequence": "seq_both",
    "sequence_pooling": "shared",
    "wall_boundary": "inclusive"
  },
  "config_hash": "f06c7664b29679d4b58224b38d4b7caf945e4eeba3394f1a35ee2e7209bf297c",
  "estimator": {
    "anchor_weight": 0.5,
    "kernel": "exp(-d/theta)",
    "levels": [
      "stock_day",
      "date",
      "full_period"
    ],
    "p": 1,
    "positive_distance_only": true
  },
  "execution_contract": {
    "candidate_quantity_fraction": 0.1,
    "exchange": "XSHE",
    "kernel_exponent": 1,
    "pair_horizon_seconds": 3.11,
    "quantiles": "right_continuous_exact_generalized_inverse_ties_merged",
    "quote_grid": "one_second_causal_max_age_one_second",
    "raw_price_conversion": "raw_units_per_tick",
    "unseen_stock_depth": "exchange_board_then_exchange_then_global",
    "weighting": "equal_event_then_stock_day_then_selected_date",
    "window": "[09:30:00,09:35:00)"
  },
  "parameter_contracts": {
    "f16_priority_scales": {
      "estimator": "positive_median_div_ln2",
      "observation": "eligible_residual_no_price_priority_v2",
      "units": [
        "queue_ratio",
        "quote_tick"
      ]
    },
    "f31_bottleneck_threshold": {
      "estimator": "positive_p75",
      "observation": "directed_simple_path_minimum_quality_v2",
      "units": [
        "dimensionless"
      ]
    },
    "f40_matching_gates": {
      "estimator": "episode_p99_anchor_p999_path_p50",
      "observation": "passive_episode_first_legal_anchor_single_match_v2",
      "units": [
        "seconds",
        "events",
        "quote_tick",
        "path_edges"
      ]
    },
    "f85_depth_scale": {
      "estimator": "positive_median_group_fallback",
      "observation": "causal_order_prestate_two_sided_depth_v1",
      "units": [
        "shares"
      ]
    },
    "lambda40": {
      "estimator": "positive_p05",
      "observation": "complete_candidate_max_per_episode_v2",
      "units": [
        "dimensionless"
      ]
    },
    "lambda42": {
      "estimator": "combined_positive_p05",
      "observation": "all_eligible_single_side_bbo_responses_own_opp_v2",
      "units": [
        "dimensionless"
      ]
    },
    "lambda_RV": {
      "estimator": "positive_p10",
      "observation": "contiguous_32_second_spread_normalized_return_energy_v2",
      "units": [
        "dimensionless_squared"
      ]
    },
    "p03_depletion_scale": {
      "estimator": "positive_median",
      "observation": "strongest_kernel_weighted_resting_residual_shock_recovery_v3",
      "units": [
        "shares"
      ]
    }
  },
  "period": [
    "2024-01-02",
    "2026-06-30"
  ]
}
)contract";
}
