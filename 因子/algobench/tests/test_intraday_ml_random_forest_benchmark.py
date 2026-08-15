from __future__ import annotations

from pathlib import Path

import numpy as np
import yaml

from algobench.ml.random_forest_benchmark import (
    RF_ARTIFACT_FILENAMES,
    build_candidate_scaling_cases,
    build_server_command_plan,
    depth_reuse_verdict,
    evaluate_equivalence_case,
)
from algobench.ml.random_forest_tasks import frozen_random_forest_candidates


CONFIG = Path(__file__).parents[1] / "configs" / "intraday_ml_candidate_tables_v2.yaml"


def _data() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(20260813)
    x = rng.normal(size=(180, 5))
    y = x[:, 0] - 0.4 * x[:, 1] ** 2 + rng.normal(scale=0.03, size=len(x))
    weight = np.linspace(0.5, 1.5, len(x))
    return x, y, weight


def test_rf_tree_structure_equivalence_harness_reports_exact_and_parallel_delta() -> None:
    x, y, weight = _data()
    result = evaluate_equivalence_case(
        x, y, weight,
        base_config={
            "id": "RF01", "max_depth": 6,
            "min_weight_fraction_leaf": 0.003, "max_features": "sqrt",
        },
        seed=20260804,
        tree_n_jobs=(1, 2, 4),
        n_estimators=16,
        representative_test=True,
    )
    assert result["production_eligible"] is False
    assert result["tree_structures_exact"] is True
    assert result["oob_deferral_tree_structures_exact"] is True
    assert result["oob_deferral_prediction_exact"] is True
    assert result["serial_prediction_exact_by_n_jobs"]["1"] is True
    assert result["max_abs_parallel_prediction_delta"]["1"] == 0.0
    assert set(result["tree_n_jobs"]) == {1, 2, 4}


def test_depth_reuse_is_fail_closed_on_any_representative_or_real_mismatch() -> None:
    assert depth_reuse_verdict((
        {"source_depth": None, "target_depth": 10, "prefix_exact": True},
        {"source_depth": None, "target_depth": 6, "prefix_exact": False},
    )) == {
        "status": "prohibited",
        "adopted": False,
        "reason": "at_least_one_real_or_representative_prefix_comparison_failed",
    }
    assert depth_reuse_verdict((
        {"source_depth": None, "target_depth": 6, "prefix_exact": True},
    ))["status"] == "research_only_not_adopted"


def test_scaling_inventory_is_all_72_frozen_candidates_at_500_trees() -> None:
    table = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    candidates = frozen_random_forest_candidates(table, feature_hash="f" * 64)
    cases = build_candidate_scaling_cases(candidates)
    assert len(cases) == 72
    assert {case["base_id"] for case in cases} == {f"RF{index:02d}" for index in range(1, 19)}
    assert {case["half_life_H"] for case in cases} == {20, 40, 60, 120}
    assert {case["n_estimators"] for case in cases} == {500}
    assert {case["n_jobs"] for case in cases} == {1}


def test_server_plan_has_worker_ladder_and_all_immutable_artifact_names() -> None:
    plan = build_server_command_plan(
        repo_path="/home/wenjie/src/sirui-quant-research",
        context_npz="/home/wenjie/hdd-store/scratch/sirui/rf-canary/context.npz",
        output_root="/home/wenjie/hdd-store/outputs/sirui/rf-canary/FEATURE_TIP_SHA",
    )
    assert plan["candidate_worker_ladder"] == [1, 2, 4, 8, 12]
    assert plan["tree_n_jobs_research_ladder"] == [1, 2, 4, 8]
    assert set(plan["artifacts"]) == set(RF_ARTIFACT_FILENAMES)
    rendered = "\n".join(plan["commands"])
    assert "--candidate-workers 1,2,4,8,12" in rendered
    assert "--tree-n-jobs 1,2,4,8" in rendered
    assert "formal-results" not in rendered
