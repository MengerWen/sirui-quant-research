from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path

import pandas as pd
import pytest

from algobench.formal_panel import _engine_phase, resolve_phase_bounds
from algobench.formal_engine import _merge_frozen_parameters
from algobench.formal_preregister_loader import load_preregister_document
from algobench.formal_preregister_loader import select_study_registry
from algobench.formal_study import (
    EXPECTED_EVALUATIONS,
    INTRADAY_ONLY_EVALUATIONS,
    completion_payload,
    expected_evaluation_dates,
    load_formal_study,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
INTRADAY_STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_2026q2.yaml"
)
OPEN5M_STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_open5m_2025_2026h1_v1.yaml"
)
Q2_REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"
BASE_REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister.yaml"


def test_q2_study_contract_is_fully_frozen():
    config = load_formal_study(STUDY_CONFIG)

    assert (config.calibration.start, config.calibration.end) == (
        "2026-03-23",
        "2026-03-27",
    )
    assert (config.evaluation.start, config.evaluation.end) == (
        "2026-04-01",
        "2026-06-30",
    )
    assert config.price_margin_end == "2026-07-10"
    assert config.evaluation_ids == EXPECTED_EVALUATIONS
    assert (
        config.calibration.train_artifact_mode,
        config.calibration.pair_scoring_mode,
        config.calibration.event_replay_mode,
    ) == ("sufficient", "stream", "fused")
    assert (
        config.evaluation.train_artifact_mode,
        config.evaluation.pair_scoring_mode,
        config.evaluation.event_replay_mode,
    ) == ("sufficient", "stream", "fused")
    assert dict(config.resources) == {
        "workers": 2,
        "compute_workers": 16,
        "compute_queue_depth": 32,
        "parser_threads": 4,
        "materialized_day_limit": 2,
        "worker_internal_threads": 1,
        "memory_max": "100G",
        "watchdog_timeout_seconds": 7200,
        "watchdog_cpu_progress": True,
    }
    assert len(config.config_hash) == 64


@pytest.mark.parametrize('kinds', [(), ('activity',)])
def test_q2_historical_inputs_are_limited_to_the_active_activity_requirement(monkeypatch, kinds):
    import algobench.formal_study as module
    monkeypatch.setattr(module, 'required_historical_baseline_kinds', lambda *args: kinds)
    assert load_formal_study(STUDY_CONFIG).study_id == 'formal_logic_eval_2026q2_v1'


@pytest.mark.parametrize('kinds', [('lifetime',), ('activity', 'cancel_intensity')])
def test_q2_rejects_historical_inputs_outside_its_frozen_scope(monkeypatch, kinds):
    import algobench.formal_study as module
    monkeypatch.setattr(module, 'required_historical_baseline_kinds', lambda *args: kinds)
    with pytest.raises(ValueError, match='not activity-only'):
        load_formal_study(STUDY_CONFIG)


def test_q2_intraday_scope_is_dynamic_and_has_one_binding():
    config = load_formal_study(INTRADAY_STUDY_CONFIG)

    assert config.evaluation_ids == INTRADAY_ONLY_EVALUATIONS
    assert config.formal_label_config is None
    assert config.price_margin_end == "2026-06-30"
    assert config.scope_inventory.base_active_records == 177
    assert config.scope_inventory.factor_exclusion_records == 12
    assert len(config.scope_inventory.scope_filtered_records) == 0
    assert config.scope_inventory.final_study_active_records == 165
    assert config.scope_inventory.scope_filtered_evaluation_ids == (
        "interday_open1h_formal9_v1",
    )
    assert config.scope_inventory.scope_filtered_evaluation_bundles == 165
    assert config.scope_inventory.final_evaluation_bundle_count == 165
    assert config.scope_inventory.final_notebook_count == 165


def test_open5m_history_contract_stops_before_2026_july():
    config = load_formal_study(OPEN5M_STUDY_CONFIG)

    assert config.study_id == "formal_logic_intraday_open5m_2025_2026h1_v1"
    assert config.evaluation_ids == ("intraday_open5m_vwap0944_0945_v1",)
    assert (config.history_start, config.history_end) == (
        "2025-01-02",
        "2026-06-30",
    )
    assert config.history_excluded_dates == (
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
    )
    assert config.price_margin_end == "2026-06-30"
    assert dict(config.resources) == {
        "workers": 2,
        "compute_workers": 16,
        "compute_queue_depth": 32,
        "parser_threads": 5,
        "materialized_day_limit": 2,
        "worker_internal_threads": 1,
        "memory_max": "100G",
        "watchdog_timeout_seconds": 7200,
        "watchdog_cpu_progress": True,
    }
    assert config.scope_inventory.active_window_tokens == ("win_0930_0935",)
    assert config.frozen_parameter_binding == {
        "schema_version": "intraday_fixed_candidate_policy_binding_v1",
        "status": "frozen",
        "calibration_revision": "493ee169d1ed17196384bb7b982e652ff42955ff",
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "candidate_policy_hash": (
            "a186b24df8c315124d95a4a3f460f2f8c912ed5f8c0cce72f9d8406c591a2ead"
        ),
        "fixed_policy_report_sha256": (
            "e86f18086a2625abe11fe9619abc17a90633de7332616872e94c1c8078918e7e"
        ),
        "kernel_scale_report_sha256": (
            "827a0f3b3fcd31bd4bc60e6d472bab6e35705d7685eb6d4106d47e7bcde0a965"
        ),
        "candidate_hash": (
            "e1ef0cad2a46c750e39c917e226d88da506229dbcba05319c6fe95da2e94016f"
        ),
        "frozen_parameters_sha256": (
            "c17e8f58a4d85a664833bc0a06e7d9dd727091f7e803da00c97a00c5dac7b9db"
        ),
        "bundle_sha256": (
            "809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004"
        ),
    }


def test_q2_registry_overlay_preserves_the_complete_frozen_inventory():
    effective = load_preregister_document(Q2_REGISTRY)
    original = load_preregister_document(BASE_REGISTRY)

    assert effective["records"] == original["records"]
    assert effective["parameter_sets"] == original["parameter_sets"]
    assert "stage2_processor_registry" not in effective
    assert "stage2_processor_registry" not in original
    assert len(effective["records"]) == 213
    assert effective["periods"] == {
        "calibration": {"start": "2026-03-23", "end": "2026-03-27"},
        "evaluation": {"start": "2026-04-01", "end": "2026-06-30"},
    }
    assert effective["base_registry_source"] == "factor_preregister.yaml"
    assert effective["base_registry_sha256"] == hashlib.sha256(
        BASE_REGISTRY.read_bytes()
    ).hexdigest()
    assert effective["liquidity_turnover_reconstruction"] == {
        "approval": "user_instruction_2026-07-23",
        "calibration_dates": [
            "2026-03-23",
            "2026-03-24",
            "2026-03-25",
            "2026-03-26",
            "2026-03-27",
        ],
        "source_database": "l1",
        "source_tables": ["daily_bar", "share_structure"],
        "join_keys": ["order_book_id", "date"],
        "numerator": "daily_bar.volume",
        "denominator": "share_structure.circulation_a",
        "formula": "daily_bar.volume / share_structure.circulation_a",
        "unit": "fraction",
        "free_circulation_allowed": False,
        "total_turnover_allowed": False,
        "q2_backfill_allowed": False,
        "semantic_validation": "official_turnover_rate_example_rounding_match",
    }

    selection = select_study_registry(effective)
    assert len(selection.base_active_records) == 177
    assert len(selection.active_records) == 165
    assert len(selection.excluded_records) == 12
    assert selection.excluded_base_factor_ids == (
        "f08", "f09", "f48", "f49", "f50", "f53"
    )
    assert Counter(
        str(row["base_factor_id"]) for row in selection.excluded_records
    ) == {
        "f08": 6,
        "f09": 6,
    }
    assert {row["base_factor_id"] for row in selection.active_records}.isdisjoint(
        {"f08", "f09", "f48", "f49", "f50", "f53"}
    )
    assert selection.expected_base_active_records == 177
    assert selection.expected_excluded_records == 12
    assert selection.expected_study_active_records == 165


def test_calibration_and_evaluation_phases_preserve_requested_dates():
    assert resolve_phase_bounds(
        "2026-03-23", "2026-03-27", "calibration"
    ) == ("2026-03-23", "2026-03-27")
    assert resolve_phase_bounds(
        "2026-04-01", "2026-06-30", "evaluation"
    ) == ("2026-04-01", "2026-06-30")
    assert _engine_phase("calibration") == "train"
    assert _engine_phase("evaluation") == "score"


def test_q2_frozen_theta_dates_are_validated_against_the_study_overlay():
    preregister = load_preregister_document(Q2_REGISTRY)
    frozen = {
        "schema_version": "formal_kernel_params_v1",
        "calibration": {
            "train_start": "2026-03-23",
            "train_end": "2026-03-27",
            "return_labels_read": False,
        },
        "parameter_sets": {},
    }

    merged = _merge_frozen_parameters(preregister, frozen)
    assert merged["frozen_parameter_overlay"]["calibration"] == frozen["calibration"]

    frozen["calibration"]["train_start"] = "2020-01-02"
    with pytest.raises(ValueError, match="preregistered training split"):
        _merge_frozen_parameters(preregister, frozen)


def test_expected_dates_are_bounded_by_the_evaluation_period():
    config = load_formal_study(STUDY_CONFIG)
    calendar = pd.DataFrame(
        {
            "date": [
                "2026-03-31",
                "2026-04-01",
                "2026-04-02",
                "2026-06-30",
                "2026-07-01",
            ]
        }
    )

    assert expected_evaluation_dates(calendar, config) == (
        "2026-04-01",
        "2026-04-02",
        "2026-06-30",
    )


def test_completion_requires_both_frozen_evaluation_manifests(tmp_path: Path):
    config = load_formal_study(STUDY_CONFIG)
    paths = {}
    for evaluation_id in config.evaluation_ids:
        path = tmp_path / evaluation_id / "manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
        paths[evaluation_id] = str(path)

    payload = completion_payload(
        config,
        revision="abc123",
        evaluation_manifests=paths,
    )
    assert payload["status"] == "complete"
    assert payload["evaluation_ids"] == list(EXPECTED_EVALUATIONS)
    assert payload["automatic_retain_reject"] is False
    assert payload["return_labels_read_during_calibration"] is False

    with pytest.raises(ValueError, match="every frozen evaluation"):
        completion_payload(
            config,
            revision="abc123",
            evaluation_manifests={EXPECTED_EVALUATIONS[0]: paths[EXPECTED_EVALUATIONS[0]]},
        )
