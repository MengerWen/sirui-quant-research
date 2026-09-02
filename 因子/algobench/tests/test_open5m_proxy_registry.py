from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from algobench.cancel_phase_registry import (
    CANCEL_PHASE_FAMILY_SIZES,
    expand_cancel_phase_specs,
    parse_cancel_phase_column,
    render_cancel_phase_column,
)
from algobench.formal_preregister_loader import (
    apply_study_exclusions,
    load_count_proxy_registry,
    load_preregister_document,
)
from algobench.formal_study import load_formal_study, validate_count_proxy_study_contract


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
CANCEL_PHASE_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
)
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

EXPECTED_CANCEL_PHASE_COLUMNS = (
    "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935",
    "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935",
    "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935",
    "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935",
    "f137_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935",
    "f137_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935",
    "f137_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935",
    "f137_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935",
    "f138_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935",
    "f138_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935",
    "f138_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935",
    "f138_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935",
    "f139_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935",
    "f139_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935",
    "f139_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935",
    "f139_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935",
    "f140_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935",
    "f140_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935",
    "f140_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935",
    "f140_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935",
    "f141_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935",
    "f141_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935",
    "f142_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935",
    "f142_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935",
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

    assert study.registry == CANCEL_PHASE_REGISTRY.resolve()
    assert study.evaluation_config == EVALUATION.resolve()
    assert study.frozen_parameter_schema == "formal_kernel_params_intraday_fixed_policy_v1"
    assert study.frozen_parameter_binding["quantity_gate_fraction"] == 0.10
    assert study.frozen_parameter_binding["ordinary_price_hard_gate"] is False
    assert (
        study.frozen_parameter_binding["bundle_sha256"]
        == "809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004"
    )


def test_cancel_phase_overlay_expands_the_exact_frozen_inventory() -> None:
    registry = load_count_proxy_registry(CANCEL_PHASE_REGISTRY)
    specs = expand_cancel_phase_specs()
    phase_ids = tuple(render_cancel_phase_column(spec) for spec in specs)

    assert CANCEL_PHASE_FAMILY_SIZES == {
        "f136_cancel_phase_kernel_energy": 4,
        "f137_cancel_phase_cross_cycle_coherence": 4,
        "f138_cancel_phase_cross_fitted_total_variation": 4,
        "f139_cancel_phase_kernel_attention_energy": 4,
        "f140_cancel_phase_cross_order_kernel_energy": 4,
        "f141_cancel_phase_sharp_kernel_energy": 2,
        "f142_cancel_phase_cross_order_sharp_kernel_energy": 2,
    }
    assert phase_ids == EXPECTED_CANCEL_PHASE_COLUMNS
    assert registry.formal_factor_ids[-24:] == phase_ids
    assert len(registry.formal_factor_ids) == 515
    assert len(registry.diagnostic_factor_ids) == 5
    assert len(registry.factor_ids) == 520
    assert len(set(registry.factor_ids)) == 520
    assert tuple(parse_cancel_phase_column(value) for value in phase_ids) == specs


@pytest.mark.parametrize(
    "invalid",
    [
        "f136_cancel_phase_kernel_energy__period_500ms__age_1000_10000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935",
        "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935",
        "f136_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935",
        "F136_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935",
    ],
)
def test_cancel_phase_parser_fails_closed_for_non_contract_names(invalid: str) -> None:
    with pytest.raises(ValueError):
        parse_cancel_phase_column(invalid)


def test_cancel_phase_overlay_hash_binds_the_base_registry_bytes(tmp_path: Path) -> None:
    base_path = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v3.yaml"
    base_document = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    base_document["base_registry"] = os.path.relpath(
        REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml",
        tmp_path,
    ).replace("\\", "/")
    temporary_base = tmp_path / "base_v3.yaml"
    temporary_base.write_text(
        yaml.safe_dump(base_document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    overlay_document = yaml.safe_load(CANCEL_PHASE_REGISTRY.read_text(encoding="utf-8"))
    overlay_document["base_registry"] = temporary_base.name
    temporary_overlay = tmp_path / "overlay.yaml"
    temporary_overlay.write_text(
        yaml.safe_dump(overlay_document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    first_hash = load_count_proxy_registry(temporary_overlay).registry_hash
    temporary_base.write_text(
        temporary_base.read_text(encoding="utf-8") + "\n# byte-level contract evidence\n",
        encoding="utf-8",
    )

    assert load_count_proxy_registry(temporary_overlay).registry_hash != first_hash


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("output_contract", "formal_candidates"), 514),
        (("families", 0, "denominator"), "cross_order_pairs"),
        (("families", 0, "family_id"), "f54_algo_union_strength"),
    ],
)
def test_cancel_phase_overlay_rejects_contract_drift(
    tmp_path: Path,
    path: tuple[object, ...],
    value: object,
) -> None:
    document = yaml.safe_load(CANCEL_PHASE_REGISTRY.read_text(encoding="utf-8"))
    document["base_registry"] = os.path.relpath(
        REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v3.yaml",
        tmp_path,
    ).replace("\\", "/")
    target: object = document["cancel_phase_registry"]
    for key in path[:-1]:
        target = target[key]  # type: ignore[index]
    target[path[-1]] = value  # type: ignore[index]
    candidate = tmp_path / "invalid_overlay.yaml"
    candidate.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_count_proxy_registry(candidate)
