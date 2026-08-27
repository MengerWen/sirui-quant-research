from __future__ import annotations

from pathlib import Path

from algobench.formal_preregister_loader import (
    apply_study_exclusions,
    load_count_proxy_registry,
    load_preregister_document,
)
from algobench.formal_study import load_formal_study, validate_count_proxy_study_contract


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
EVALUATION = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_open5m_count_proxy_v2.yaml"
)


def test_count_proxy_registry_freezes_the_research_contract_and_inventory() -> None:
    registry = load_count_proxy_registry(REGISTRY)

    assert registry.factor_window_id == "open5m_v1"
    assert registry.factor_window_token == "win_0930_0935"
    assert registry.label_family_id == "intraday_vwap_0944_0945_from_0935_v1"
    assert registry.evaluation_id == "intraday_open5m_vwap0944_0945_v1"
    assert registry.return_column == "ret_intraday_vwap_0944_0945_from_d1_0935_last"
    assert registry.aggregation_scope == ("count",)
    assert registry.denominator == "all_valid_deduplicated_new_orders"
    assert len(registry.scorers) == 50
    assert len(registry.contexts) == 28
    assert len(registry.window_states) == 12
    assert len(registry.purposes) == 36
    assert len(registry.formal_factor_ids) == 490
    assert len(registry.diagnostic_factor_ids) == 5
    assert len(registry.factor_ids) == 495
    assert len(set(registry.factor_ids)) == 495
    assert not any("__qty" in value or "__amount" in value for value in registry.factor_ids)
    assert registry.consensus_factor_ids == (
        "f54_algo_union_strength",
        "f55_algo_family_breadth",
        "f56_algo_second_strongest_family",
        "f57_algo_third_strongest_family",
    )
    assert registry.context_factor_ids[0] == "f58_algo_spread_wide"
    assert registry.context_factor_ids[-1] == "f85_algo_opponent_best_thickness"
    assert registry.window_state_factor_ids[0] == "f86_algo_return_skew_signed"
    assert registry.window_state_factor_ids[-1] == "f97_algo_average_opponent_thin"
    assert registry.purpose_factor_ids[0] == "f98_maker_wide_spread"
    assert registry.purpose_factor_ids[-1] == "f133_directional_taker_net"
    assert registry.formal_factor_ids[0].startswith("f02_cfrac_c__side_total__")
    assert not any(value.startswith("f01_cancel_c__") for value in registry.factor_ids)
    assert any(value.startswith("f04_fastcancel_1s_c__") for value in registry.factor_ids)
    assert any(value.startswith("f04_fastcancel_3s_c__") for value in registry.factor_ids)
    assert registry.diagnostic_factor_ids[0].startswith(
        "f22_mktfill_c__status_diagnostic__"
    )
    assert not any(value.startswith("f54_") for value in registry.formal_factor_ids[:250])
    assert len(registry.registry_hash) == 64


def test_count_proxy_overlay_selects_only_the_55_count_source_records() -> None:
    document = apply_study_exclusions(load_preregister_document(REGISTRY))

    records = document["records"]
    assert len(records) == 55
    assert {str(row["formal_column"]).rsplit("__", 1)[-1] for row in records} == {"count"}
    assert document["aggregation_scope"] == ["count"]
    assert document["denominator"] == "all_valid_deduplicated_new_orders"


def test_count_proxy_study_contract_matches_the_frozen_evaluation() -> None:
    contract = validate_count_proxy_study_contract(
        registry_path=REGISTRY,
        evaluation_config_path=EVALUATION,
    )

    assert contract["formal_candidates"] == 490
    assert contract["diagnostics"] == 5
    assert contract["total_columns"] == 495
    assert contract["evidence_start"] == "09:30:00"
    assert contract["evidence_end_exclusive"] == "09:35:00"
    assert contract["anchor_time"] == "09:35:00"
    assert contract["target_start_inclusive"] == "09:44:00"
    assert contract["target_end_exclusive"] == "09:45:00"


def test_count_proxy_study_binds_the_proxy_registry_and_fixed_gate() -> None:
    study = load_formal_study(STUDY)

    assert study.registry == REGISTRY.resolve()
    assert study.evaluation_config == EVALUATION.resolve()
    assert study.frozen_parameter_schema == "formal_kernel_params_intraday_fixed_policy_v1"
    assert study.frozen_parameter_binding["quantity_gate_fraction"] == 0.10
    assert study.frozen_parameter_binding["ordinary_price_hard_gate"] is False
    assert (
        study.frozen_parameter_binding["bundle_sha256"]
        == "809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004"
    )
