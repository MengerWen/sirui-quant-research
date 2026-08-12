from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.ml.selection import (
    FAMILY_PRIORITY, automatic_final_set, build_freeze_payload,
    representation_gates_from_oof,
)


def selections() -> dict[str, dict[str, object]]:
    return {
        family: {
            "candidate_id": f"{family}__abc", "base_id": "B01", "half_life_H": 120,
            "hyperparameters": {}, "checkpoint": None, "candidate_order": index,
            "base_config": {"id": "B01"},
        }
        for index, family in enumerate(FAMILY_PRIORITY)
    }


def test_automatic_selector_fallback_deduplicates_without_filling() -> None:
    daily = {family: -0.01 + np.sin(np.arange(80)) * 1e-4 for family in FAMILY_PRIORITY}
    selected = automatic_final_set(
        daily, selections(), representation_gates={name: False for name in (
            "pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge",
        )}, reporting_replicates=100,
    )
    assert selected["status"] == "no_development_positive_champion"
    assert selected["primary_role"] == "preregistered_confirmatory_fallback"
    assert len(selected["final_pipelines"]) == 3
    assert selected["pipelines"][0]["family"] == "raw_ridge"


def test_freeze_payload_contains_exact_executable_specs() -> None:
    daily = {family: 0.01 + index * 1e-4 + np.sin(np.arange(80)) * 1e-4 for index, family in enumerate(FAMILY_PRIORITY)}
    selected = automatic_final_set(
        daily, selections(), representation_gates={
            "pcr_ridge": True, "weighted_pls": False, "ae_ridge": False,
            "raw_plus_ae_ridge": False,
        }, reporting_replicates=100,
    )
    payload = build_freeze_payload(
        selected, study_id="study", feature_hash="f", data_hash="d",
        candidate_table_hash="c", code_revision="a" * 40, environment_hash="e",
        selection_rules={}, weight_rules={}, cv_rules={}, metric_rules={},
        factor_signs={f"f{index:03d}": 1 for index in range(127)},
        factor_order=[f"f{index:03d}" for index in range(127)],
    )
    assert set(payload["pipeline_specs"]) == set(payload["final_pipelines"])
    assert set(payload["pipeline_base_configs"]) == set(payload["final_pipelines"])
    assert payload["primary_pipeline"] == payload["final_pipelines"][0]


def test_representation_gates_use_fold_month_and_stochastic_stability() -> None:
    dates = pd.bdate_range("2025-10-01", periods=80).strftime("%Y-%m-%d")
    folds = np.repeat(["o1", "o2", "o3", "o4"], 20)
    deltas = {
        "raw_ridge": 0.0, "pcr_ridge": 0.02, "weighted_pls": 0.0,
        "ae_ridge": 0.03, "raw_plus_ae_ridge": 0.03,
    }
    oof = pd.concat([
        pd.DataFrame({"date": dates, "fold_id": folds, "family": family, "daily_rankic": delta})
        for family, delta in deltas.items()
    ], ignore_index=True)
    seed = pd.concat([
        pd.DataFrame({
            "date": dates, "family": family,
            "seed_20260804_daily_rankic": 0.03,
            "seed_20260817_daily_rankic": 0.03,
            "seed_20260831_daily_rankic": (0.03 if family == "ae_ridge" else 0.20),
            "seed_pairwise_score_spearman_median": (0.95 if family == "ae_ridge" else 0.50),
        }) for family in ("ae_ridge", "raw_plus_ae_ridge")
    ], ignore_index=True)
    gates = representation_gates_from_oof(oof, seed)["representation_gates"]
    assert gates == {
        "pcr_ridge": True, "weighted_pls": False,
        "ae_ridge": True, "raw_plus_ae_ridge": False,
    }
