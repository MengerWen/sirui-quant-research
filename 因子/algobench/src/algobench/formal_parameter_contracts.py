"""Mathematical identities shared by calibration and score-only execution."""

PARAMETER_CONTRACTS = {
    "f16_priority_scales": {"observation": "eligible_residual_no_price_priority_v2", "units": ["queue_ratio", "quote_tick"], "estimator": "positive_median_div_ln2"},
    "f31_bottleneck_threshold": {"observation": "directed_simple_path_minimum_quality_v2", "units": ["dimensionless"], "estimator": "positive_p75"},
    "f40_matching_gates": {"observation": "passive_episode_first_legal_anchor_single_match_v2", "units": ["seconds", "events", "quote_tick", "path_edges"], "estimator": "episode_p99_anchor_p999_path_p50"},
    "lambda40": {"observation": "complete_candidate_max_per_episode_v2", "units": ["dimensionless"], "estimator": "positive_p05"},
    "lambda42": {"observation": "all_eligible_single_side_bbo_responses_own_opp_v2", "units": ["dimensionless"], "estimator": "combined_positive_p05"},
    "f85_depth_scale": {"observation": "causal_order_prestate_two_sided_depth_v1", "units": ["shares"], "estimator": "positive_median_div_ln2_group_fallback"},
    "lambda_RV": {"observation": "contiguous_32_second_spread_normalized_return_energy_v2", "units": ["dimensionless_squared"], "estimator": "positive_p10"},
    "z12_depth_scales": {"observation": "causal_event_prestate_bid_ask_top5_depth_v1", "units": ["shares"], "estimator": "positive_median_div_ln2_stock_group_fallback"},
    "p03_depletion_scale": {"observation": "strongest_kernel_weighted_shock_observable_recovery_v2", "units": ["shares"], "estimator": "positive_median"},
}

PARAMETER_EXECUTION_CONTRACT = {
    "window": "[09:30:00,09:35:00)", "exchange": "XSHE", "pair_horizon_seconds": 3.11,
    "candidate_quantity_fraction": .1, "weighting": "equal_event_then_stock_day_then_selected_date",
    "quantiles": "right_continuous_exact_generalized_inverse_ties_merged",
    "kernel_exponent": 1, "unseen_stock_depth": "exchange_board_then_exchange_then_global",
    "raw_price_conversion": "raw_units_per_tick", "quote_grid": "one_second_causal_max_age_one_second",
}
