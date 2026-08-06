from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

import algobench.formal_parameter_semantics as parameter_semantics
from algobench.formal_parameter_semantics import (
    load_parameter_semantics,
    validate_parameter_semantics,
    validate_resolved_active_parameters,
)
from algobench.formal_preregister_loader import (
    load_preregister_document,
    select_study_registry,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
SEMANTICS = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_parameter_semantics_v1.yaml"
)
Q2_REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"
INTRADAY_V2_SEMANTICS = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_parameter_semantics_intraday_2026q2_v2.yaml"
)
INTRADAY_V2_STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)
OPEN5M_SEMANTICS = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_parameter_semantics_intraday_open5m_2025_2026h1_v1.yaml"
)


def test_parameter_inventory_freezes_thresholds_and_fallback_ladders():
    config = load_parameter_semantics(SEMANTICS)

    assert config.calibration_dates == (
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
    )
    assert config.return_labels_read is False
    assert set(config.window_ids) == {"open1h_v1", "open3m_v1"}
    assert config.activity_thresholds == {
        "stock_min_distinct_dates": 3,
        "group_min_stock_days": 100,
        "group_min_distinct_dates": 3,
    }
    assert config.event_thresholds == {
        "stock_min_events": 50,
        "stock_min_distinct_dates": 3,
        "group_min_events": 200,
        "group_min_distinct_dates": 3,
    }
    assert config.response_thresholds == {
        "stock_level_enabled": False,
        "group_min_events": 200,
        "group_min_distinct_dates": 3,
    }
    assert tuple(config.general_fallback_levels) == (1, 2, 3, 4, 5, 6)
    assert tuple(config.response_fallback_levels) == (1, 2, 3, 4, 5, 6, 7, 8)
    for level in config.response_fallback_ladder[:-1]:
        assert "response_kind" in level["keys"]
        assert "response_direction" in level["keys"]
    assert config.stable_plateau_quantiles == tuple(
        round(value / 100, 2) for value in range(10, 91, 5)
    )
    assert config.stable_plateau_fraction == 0.95
    assert len(config.config_hash) == 64


def test_parameter_inventory_rejects_one_field_with_multiple_units():
    document = deepcopy(dict(load_parameter_semantics(SEMANTICS).document))
    document["parameters"]["theta_qty"]["unit"] = ["log_qty", "shares"]

    with pytest.raises(ValueError, match="exactly one unit"):
        validate_parameter_semantics(document)


def test_parameter_inventory_rejects_an_undeclared_implicit_alias():
    document = deepcopy(dict(load_parameter_semantics(SEMANTICS).document))
    document["parameters"]["c_state_response_ratio"]["legacy_aliases"] = ["c_x"]

    with pytest.raises(ValueError, match="legacy alias"):
        validate_parameter_semantics(document)


def test_pending_calibration_in_study_active_parameter_set_is_rejected():
    document = load_preregister_document(Q2_REGISTRY)
    selection = select_study_registry(document)
    resolved = deepcopy(document["parameter_sets"])

    with pytest.raises(ValueError, match="pending_calibration"):
        validate_resolved_active_parameters(
            selection,
            resolved_parameter_sets=resolved,
        )


def test_study_excluded_pending_parameters_do_not_block_q2():
    document = load_preregister_document(Q2_REGISTRY)
    selection = select_study_registry(document)
    resolved = deepcopy(document["parameter_sets"])
    active_parameter_sets = {
        str(row["params_set_id"]) for row in selection.active_records
    }
    for parameter_set_id in active_parameter_sets:
        for key, value in tuple(resolved[parameter_set_id].items()):
            if value == "pending_calibration":
                resolved[parameter_set_id][key] = 1.0

    validate_resolved_active_parameters(
        selection,
        resolved_parameter_sets=resolved,
    )
    assert resolved["params_set08"]["theta_time"] == "pending_calibration"
    assert resolved["params_set09"]["theta_time"] == "pending_calibration"
    assert resolved["params_set48"]["theta_time"] == "pending_calibration"
    assert resolved["params_set49"]["theta_time"] == "pending_calibration"
    assert resolved["params_set50"]["theta_time"] == "pending_calibration"
    assert resolved["params_set53"]["theta_time"] == "pending_calibration"


def test_intraday_v2_semantics_register_candidate_gate_parameters():
    config = load_parameter_semantics(INTRADAY_V2_SEMANTICS)
    parameters = config.document["parameters"]

    assert config.window_ids == ("open3m_v1",)
    assert parameters["pair_candidate_window_seconds"] == {
        "consumers": ["CandidateGateConfig.pair_horizon_seconds"],
        "formula_sources": ["absolute_cancel_replacement_time_gate"],
        "raw_columns": ["abs_delta_t_seconds"],
        "unit": "seconds",
        "calibrator": "fixed_three_seconds",
        "window_scope": "open3m_v1",
        "fallback": "fail_closed",
        "eligibility_parameter": True,
        "frozen_value": 3.0,
    }
    assert parameters["pair_candidate_window_events"]["frozen_value"] is None
    assert parameters["pair_candidate_window_events"]["eligibility_parameter"] is False
    assert (
        parameters["quantity_gate_fraction"]["calibrator"]
        == "candidate_gate_pareto_knee_v1"
    )
    assert (
        parameters["limit_price_gate_ticks"]["calibrator"]
        == "candidate_gate_pareto_knee_v1"
    )
    assert parameters["response_lookback_seconds"]["frozen_value"] == 1.0


def test_open5m_semantics_scope_every_window_bound_parameter():
    config = load_parameter_semantics(OPEN5M_SEMANTICS)

    assert config.window_ids == ("open5m_v1",)
    window = config.document["calibration"]["windows"]["open5m_v1"]
    assert window == {
        "start_inclusive": "09:30:00",
        "end_exclusive": "09:35:00",
    }
    assert {
        declaration["window_scope"]
        for declaration in config.document["parameters"].values()
    } == {"open5m_v1"}


def test_intraday_v2_pending_candidate_gates_fail_closed_for_evaluation():
    study = parameter_semantics.load_intraday_feasibility_study_document(
        INTRADAY_V2_STUDY,
        phase="calibration",
    )
    pending = deepcopy(study)
    pending["candidate_pairing"]["quantity_gate_fraction"] = "pending_calibration"
    pending["candidate_pairing"]["limit_price_gate_ticks"] = "pending_calibration"
    pending.pop("frozen_parameter_binding", None)
    parameter_semantics.validate_intraday_feasibility_study_document(
        pending,
        phase="calibration",
    )

    with pytest.raises(
        ValueError,
        match="evaluation requires frozen quantity_gate_fraction",
    ):
        parameter_semantics.validate_intraday_feasibility_study_document(
            pending,
            phase="evaluation",
        )


def test_intraday_v2_frozen_candidate_gates_require_hashed_approval_binding():
    study = parameter_semantics.load_intraday_feasibility_study_document(
        INTRADAY_V2_STUDY,
        phase="calibration",
    )
    frozen = deepcopy(study)
    frozen["candidate_pairing"]["quantity_gate_fraction"] = 0.2
    frozen["candidate_pairing"]["limit_price_gate_ticks"] = 3

    with pytest.raises(ValueError, match="frozen_parameter_binding"):
        parameter_semantics.validate_intraday_feasibility_study_document(
            frozen,
            phase="evaluation",
        )

    frozen["frozen_parameter_binding"] = {
        "schema_version": "intraday_candidate_gate_binding_v1",
        "approval_record": "user_instruction_2026-07-27_complete_tasks_15_17",
        "calibration_revision": "a" * 40,
        "approved_quantity_gate_fraction": 0.2,
        "approved_limit_price_gate_ticks": 3,
        "gate_report_sha256": "b" * 64,
        "candidate_gate_matrix_sha256": "c" * 64,
        "candidate_hash": "d" * 64,
        "frozen_parameters_sha256": "e" * 64,
    }
    validated = (
        parameter_semantics.validate_intraday_feasibility_study_document(
            frozen,
            phase="evaluation",
        )
    )
    assert validated["frozen_parameter_binding"]["gate_report_sha256"] == "b" * 64

    mismatched = deepcopy(frozen)
    mismatched["frozen_parameter_binding"]["approved_quantity_gate_fraction"] = 0.3
    with pytest.raises(ValueError, match="approved quantity gate"):
        parameter_semantics.validate_intraday_feasibility_study_document(
            mismatched,
            phase="evaluation",
        )
