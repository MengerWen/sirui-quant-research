from __future__ import annotations

from datetime import date, timedelta
import json

import numpy as np
import pytest

from algobench.ml.bootstrap import derive_seed, mbb_indices, paired_one_se, promotion_set
from algobench.ml.contracts import ContractError
from algobench.ml.development import build_nested_fold_manifest, build_weight_audit
from algobench.ml.freeze import CapabilityError, authorize_label_role, build_design_freeze
from algobench.ml.metrics import (
    average_rank, daily_rankic, daily_rankic_against_ranked_returns,
    daily_rankic_columns_against_ranked_returns,
    data_validity, equal_date_losses,
)
from algobench.ml.registry import append_registry_event, validate_registry
from algobench.ml.splits import inner_walk_forward, outer_walk_forward, validate_label_horizon
from algobench.ml.weights import date_balanced_decay_weights, normalized_weighted_loss, sklearn_ridge_raw_alpha


def business_dates(start: date, count: int) -> list[date]:
    result: list[date] = []
    current = start
    while len(result) < count:
        if current.weekday() < 5:
            result.append(current)
        current += timedelta(days=1)
    return result


def test_outer_180_20_short_tail_and_inner_3x20() -> None:
    dates = business_dates(date(2025, 1, 2), 292)
    outer = outer_walk_forward(dates)
    assert [len(fold.validation_dates) for fold in outer] == [20, 20, 20, 20, 20, 12]
    assert tuple(day for fold in outer for day in fold.validation_dates) == tuple(dates[180:])
    inner = inner_walk_forward(outer[0].train_dates)
    assert [len(fold.train_dates) for fold in inner] == [120, 140, 160]
    assert [len(fold.validation_dates) for fold in inner] == [20, 20, 20]
    assert all(max(fold.train_dates) < min(fold.validation_dates) for fold in (*outer, *inner))


def test_formal_nested_manifest_and_weight_audit_cover_all_folds() -> None:
    accepted = business_dates(date(2025, 1, 2), 354)
    # Replace calendar-business approximation with the exact frozen phase counts:
    development = business_dates(date(2025, 1, 2), 292)
    final = business_dates(date(2026, 4, 1), 60)
    values = [item.isoformat() for item in (*development, date(2026, 3, 30), date(2026, 3, 31), *final)]
    manifest = build_nested_fold_manifest(values)
    assert manifest["development_date_count"] == 292
    assert len(manifest["outer_folds"]) == 6
    assert len(manifest["inner_folds"]) == 18
    assert len(manifest["outer_oof_dates"]) == 112
    eligible = {value: 1000 + index for index, value in enumerate(values[:292])}
    audit = build_weight_audit(manifest, eligible)
    assert len(audit["records"]) == (6 + 18) * 4
    assert all(item["normalized_weight_mean"] == pytest.approx(1.0) for item in audit["records"])
    assert all(item["date_mass_monotone"] for item in audit["records"])


def test_split_rejects_nonforward_and_label_horizon_drift() -> None:
    dates = business_dates(date(2025, 1, 2), 181)
    with pytest.raises(ContractError, match="strictly increasing"):
        outer_walk_forward(dates[::-1])
    validate_label_horizon(feature_end="09:35", label_start="09:44", label_end="09:45", crosses_trading_date=False)
    with pytest.raises(ContractError, match="horizon"):
        validate_label_horizon(feature_end="09:45", label_start="09:44", label_end="09:45", crosses_trading_date=False)


def test_decay_is_date_balanced_monotone_and_mean_one() -> None:
    dates = [date(2025, 1, 2)] * 2 + [date(2025, 1, 3)] * 5 + [date(2025, 1, 6)] * 3
    result = date_balanced_decay_weights(dates, [True] * 10, half_life=20)
    assert result.ages.tolist() == [2, 2, 1, 1, 1, 1, 1, 0, 0, 0]
    assert result.values.mean() == pytest.approx(1.0)
    raw_totals = [result.raw_values[:2].sum(), result.raw_values[2:7].sum(), result.raw_values[7:].sum()]
    np.testing.assert_allclose(raw_totals, [2 ** (-2 / 20), 2 ** (-1 / 20), 1.0])
    assert normalized_weighted_loss([1, 3], [1, 3]) == pytest.approx(2.5)
    assert sklearn_ridge_raw_alpha(0.5, 10) == 5.0


def test_validity_rank_average_ties_and_candidate_failures() -> None:
    assert average_rank([1, 1, 3]).tolist() == [1.5, 1.5, 3.0]
    assert data_validity(n_prediction=1500, n_evaluation=1000, x_valid=True, target_valid=True) == (True, 1000)
    score = np.arange(1000, dtype=float)
    assert daily_rankic(score, score[::-1]) == pytest.approx(-1.0)
    tied_returns = np.repeat(np.arange(500, dtype=np.float64), 2)
    tied_score = np.sin(np.arange(1000, dtype=np.float64))
    assert daily_rankic_against_ranked_returns(
        tied_score, average_rank(tied_returns),
    ) == daily_rankic(tied_score, tied_returns)
    score_matrix = np.column_stack((tied_score, tied_score[::-1], tied_score // 0.1))
    batched = daily_rankic_columns_against_ranked_returns(
        score_matrix, average_rank(tied_returns),
    )
    independent = np.asarray([
        daily_rankic(score_matrix[:, column], tied_returns)
        for column in range(score_matrix.shape[1])
    ])
    assert np.max(np.abs(batched - independent)) <= 1.0e-15
    with pytest.raises(ContractError, match="constant candidate"):
        daily_rankic(np.ones(1000), score)
    with pytest.raises(ContractError, match="nonfinite"):
        daily_rankic(np.r_[score[:-1], np.nan], score)
    losses = equal_date_losses([np.array([0.0, 2.0]), np.array([1.0])], [np.array([1.0, 1.0]), np.array([3.0])])
    assert losses["mean_daily_mad_z_MSE"] == pytest.approx(2.5)


def test_seed_vector_and_non_circular_mbb_are_deterministic() -> None:
    seed = derive_seed("selection_mbb", fold="outer_01", candidate="c1", replicate="all")
    assert seed.seed64 == derive_seed("selection_mbb", fold="outer_01", candidate="c1", replicate="all").seed64
    indices = mbb_indices(11, block_length=5, replicates=8, seed=seed)
    assert indices.shape == (8, 11)
    # Every length-five full block is consecutive and begins in 0..T-L.
    assert all(np.all(np.diff(row[:5]) == 1) and row[0] <= 6 for row in indices)


def test_paired_one_se_fixes_observed_best_and_promotion_union() -> None:
    t = np.linspace(-0.01, 0.01, 80)
    series = {
        "simple": 0.02 + t,
        "best": 0.021 + t,
        "far": -0.02 + t,
        "c4": 0.018 + t,
        "c5": 0.017 + t,
        "c6": 0.016 + t,
    }
    order = ["simple", "best", "far", "c4", "c5", "c6"]
    result = paired_one_se(series, order, replicates=200)
    assert result["observed_best"] == "best"
    assert result["parsimony_heuristic"] is True
    assert "far" not in result["acceptance_set"]
    promoted = promotion_set(series, order)
    assert len(promoted) >= 5
    assert "far" not in promoted


def test_registry_is_append_only_and_detects_mutation(tmp_path) -> None:
    registry = tmp_path / "registry.jsonl"
    event = {"study_id": "s", "run_id": "r1", "stage": "protocol_core", "result_sha256": "a" * 64}
    append_registry_event(registry, event)
    append_registry_event(registry, {**event, "run_id": "r2"})
    assert validate_registry(registry) == 2
    lines = registry.read_text(encoding="utf-8").splitlines()
    changed = json.loads(lines[0])
    changed["stage"] = "tampered"
    lines[0] = json.dumps(changed)
    registry.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ContractError, match="content hash"):
        validate_registry(registry)


def test_design_freeze_and_label_capabilities_fail_closed() -> None:
    payload = {
        "study_id": "study", "feature_hash": "f", "data_hash": "d", "preprocessing": "clip10",
        "candidate_table_hash": "c", "selection_rules": {}, "weight_rules": {}, "cv_rules": {},
        "metric_rules": {}, "primary_pipeline": "ridge", "final_pipelines": ["ridge"],
        "seeds": [20260804], "code_revision": "a" * 40, "environment_hash": "e",
        "design_contract_hash": "b" * 64, "protocol_contract_hash": "c" * 64,
        "screening_contract_hash": "1" * 64,
        "selection_universe_hash": "2" * 64, "study_identity": "3" * 64,
        "compatible_with_intraday_ml_exact_contract_v1": False,
    }
    freeze = build_design_freeze(payload)
    assert freeze["schema_version"] == "intraday_ml_design_freeze_v2"
    assert len(freeze["design_logical_hash"]) == 64
    authorize_label_role("development")
    with pytest.raises(CapabilityError):
        authorize_label_role("final", freeze=freeze, review={"step_id": "final_label_access", "verdict": "advance"})
    authorize_label_role("bridge", freeze=freeze, review={"step_id": "bridge_access", "verdict": "advance"})
    authorize_label_role("final", freeze=freeze, review={"step_id": "final_label_access", "verdict": "advance", "sealed_prediction_manifest_sha256": "p"})
    with pytest.raises(ContractError, match="one to five"):
        build_design_freeze({**payload, "final_pipelines": ["x"] * 6})
    with pytest.raises(ContractError, match="screened study identity"):
        build_design_freeze({
            key: value for key, value in payload.items()
            if key != "selection_universe_hash"
        })
