from __future__ import annotations

import ast
import inspect
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.ml import development
from algobench.ml.development import DevelopmentDay, RawLinearCandidate, run_raw_linear
from algobench.ml.raw_linear_runtime import run_raw_linear_scheduled
from algobench.ml.linear_models import LinearFit
from algobench.ml.contracts import ContractError, load_contract_bundle
from algobench.ml.model_adapters import (
    CandidateFailure, CheckpointGroupDiagnostics, CheckpointGroupResult,
    PredictiveCandidate, render_predictive_candidates,
)


CONFIG_DIR = Path(__file__).parents[1] / "configs"


class _FakeDataset:
    def __init__(self, manifest, feature_root, label_root) -> None:
        self.days: dict[str, DevelopmentDay] = {}

    def day(self, value: str) -> DevelopmentDay:
        if value not in self.days:
            x = np.linspace(-1, 1, 1000)
            features = np.column_stack([x, x**2])
            raw_return = x + 0.01 * np.sin(np.arange(1000))
            self.days[value] = DevelopmentDay(
                value=value, codes=np.asarray([f"{index:06d}" for index in range(1000)]),
                features=features, target=raw_return, raw_return=raw_return,
                prediction_mask=np.ones(1000, dtype=bool), evaluation_mask=np.ones(1000, dtype=bool),
                data_valid=True, alpha_feature_valid_count=np.full(1000, 2, dtype=np.int16),
            )
        return self.days[value]


def _fit(candidate: RawLinearCandidate) -> LinearFit:
    return LinearFit(
        family=candidate.family, coefficient=np.array([1.0, 0.01]), intercept=0.0,
        normalized_lambda=1.0, raw_alpha=1.0, converged=True, iterations=None,
        dual_gap=None, residual=0.0, nonzero_count=2,
    )


def test_raw_linear_runner_publishes_label_free_oof_and_evaluation(tmp_path: Path, monkeypatch) -> None:
    candidates = tuple(
        RawLinearCandidate(f"{family}__id", family, "base", 120, {
            "normalized_lambda": 1.0,
            "lambda_max_fraction": 0.1,
            "l1_ratio": 0.5,
        }, order)
        for order, family in enumerate(("raw_ridge", "raw_lasso", "raw_elastic_net"))
    )
    monkeypatch.setattr(development, "DevelopmentDataset", _FakeDataset)
    monkeypatch.setattr(development, "render_raw_linear_candidates", lambda table, feature_hash: candidates)
    monkeypatch.setattr(
        development, "_fit_family_path_candidates",
        lambda dataset, train_dates, family, half_life, subset: (
            {item.candidate_id: _fit(item) for item in subset}, {},
        ),
    )
    monkeypatch.setattr(
        development, "_fit_family_path",
        lambda dataset, train_dates, family, half_life, subset: {
            item.candidate_id: _fit(item) for item in subset
        },
    )
    manifest_path = tmp_path / "dataset.json"
    manifest_path.write_text(json.dumps({
        "feature_ids": ["a", "b"], "feature_inventory_logical_hash": "feature",
        "development_dates": [(date(2025, 1, 1) + timedelta(days=index)).isoformat() for index in range(61)],
    }), encoding="utf-8")
    fold_path = tmp_path / "folds.json"
    fold_path.write_text(json.dumps({
        "outer_folds": [{
            "fold_id": "outer_01", "train_dates": ["2025-01-02"], "validation_dates": ["2025-01-09"],
        }],
        "inner_folds": [{
            "outer_fold_id": "outer_01", "fold_id": "inner_01", "train_dates": ["2025-01-02"],
            "validation_dates": ["2025-01-03", "2025-01-04", "2025-01-05", "2025-01-06", "2025-01-07"],
        }],
    }), encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    result = run_raw_linear(
        manifest_path, fold_path, {"families": [
            {"family_slug": family, "base_configs": [{"id": "base"}]}
            for family in ("raw_ridge", "raw_lasso", "raw_elastic_net")
        ]}, feature_root=tmp_path, label_root=tmp_path,
        output_root=output, business_revision="a" * 40,
    )
    assert result["status"] == "complete"
    assert result["prediction_row_count"] == 3000
    predictions = pd.read_parquet(output / "predictions/RAW_LINEAR_OUTER_OOF.parquet")
    assert {"raw_return", "target_mad_z"}.isdisjoint(predictions.columns)
    assert predictions.groupby("pipeline_id").size().to_dict() == {
        "raw_elastic_net": 1000, "raw_lasso": 1000, "raw_ridge": 1000,
    }
    daily = pd.read_parquet(output / "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet")
    assert len(daily) == 3 and np.isfinite(daily["daily_rankic"]).all()


def test_raw_inner_selection_isolates_only_the_nonconverged_path_candidate(monkeypatch) -> None:
    candidates = tuple(
        RawLinearCandidate(
            f"raw_elastic_net__{name}", "raw_elastic_net", name, 120,
            {"lambda_max_fraction": fraction, "l1_ratio": 0.1}, order,
        )
        for order, (name, fraction) in enumerate((("strong", 0.3), ("weak", 0.001)))
    )
    dataset = _FakeDataset({}, Path(), Path())
    observed_paths = []

    def partial_path(*args, **_kwargs):
        observed_paths.append(tuple(item.candidate_id for item in args[4]))
        return (
            {candidates[0].candidate_id: _fit(candidates[0])},
            {candidates[1].candidate_id: "raw_elastic_net coordinate descent did not satisfy convergence contract"},
        )

    monkeypatch.setattr(
        development, "_fit_family_path_candidates",
        partial_path,
    )
    selected, records, failures = development._raw_inner_selection(
        dataset,
        tuple({
            "fold_id": f"inner_{fold:02d}", "train_dates": ["2025-01-01"],
            "validation_dates": [f"2025-01-{day:02d}" for day in range(start, start + 5)],
        } for fold, start in ((1, 2), (2, 7))),
        {"raw_elastic_net": candidates}, candidates, failure_stage="inner",
    )
    assert selected["raw_elastic_net"] == candidates[0]
    assert records[0]["selected_candidate_id"] == candidates[0].candidate_id
    assert [item["candidate_id"] for item in failures] == [candidates[1].candidate_id]
    assert observed_paths == [
        tuple(item.candidate_id for item in candidates),
        tuple(item.candidate_id for item in candidates),
    ]


def test_raw_linear_entrypoint_keywords_match_runner_signature() -> None:
    """Keep the formal CLI wired to the concrete raw-linear runner contract."""

    script_path = Path(__file__).resolve().parents[3] / "scripts/run_intraday_ml_development.py"
    tree = ast.parse(script_path.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_raw_linear_scheduled"
    ]
    assert len(calls) == 1
    declared = set(inspect.signature(run_raw_linear_scheduled).parameters)
    passed = {keyword.arg for keyword in calls[0].keywords if keyword.arg is not None}
    assert passed <= declared


def test_formal_raw_linear_entrypoint_uses_frozen_process_scheduler() -> None:
    """The formal stage must not fall back to the legacy one-process runner."""

    script_path = Path(__file__).resolve().parents[3] / "scripts/run_intraday_ml_development.py"
    tree = ast.parse(script_path.read_text(encoding="utf-8"))
    calls = [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"run_raw_linear", "run_raw_linear_scheduled"}
    ]
    assert calls.count("run_raw_linear_scheduled") == 1
    assert "run_raw_linear" not in calls

    raw_branch = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and any(
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id == "run_raw_linear_scheduled"
            for branch_item in node.body
            for item in ast.walk(branch_item)
        )
    )
    branch_names = {
        item.id for item in ast.walk(raw_branch)
        if isinstance(item, ast.Name)
    }
    assert {"runtime_compute", "scratch_root", "task_progress"}.issubset(branch_names)


def test_all_predictive_batch_candidate_cross_products_are_typed_and_unique() -> None:
    table = load_contract_bundle(CONFIG_DIR).candidates
    groups = {
        "structural_predictive": (("pcr_ridge", "weighted_pls"), 212),
        "nonlinear": (("regression_tree", "random_forest", "adaboost", "hist_gbrt", "pspline_gam", "lightgbm", "xgboost"), 728),
        "advanced_sparse": (("adaptive_lasso", "sparse_group_lasso"), 144),
        "autoencoder": (("ae_ridge", "raw_plus_ae_ridge"), 288),
    }
    for families, count in groups.values():
        rendered = render_predictive_candidates(table, families, feature_hash="feature")
        assert len(rendered) == count
        assert len({item.candidate_id for item in rendered}) == count


def test_current_predictive_batches_have_zero_revoked_family_members() -> None:
    required = (
        "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
        "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
        "pspline_gam", "ae_ridge", "raw_plus_ae_ridge", "hist_gbrt",
        "lightgbm", "xgboost",
    )
    batches = development.no_rf_predictive_batch_families(required)
    flattened = tuple(family for cohort in batches.values() for family in cohort)
    assert set(flattened) == set(required) - {
        "raw_ridge", "raw_lasso", "raw_elastic_net",
    }
    assert "random_forest" not in flattened
    assert "adaboost" not in flattened


# Retained only as executable documentation for the terminated legacy identity;
# these helpers are deliberately not pytest tests for the current no-RF/no-Ada study.
def legacy_seed_promotion_reuses_broad_seed_with_bitwise_identical_selection(monkeypatch) -> None:
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=f"random_forest__{index}", family="random_forest",
            base_id="base", half_life=120, hyperparameters={"index": index},
            checkpoint=None, order=index,
        )
        for index in range(6)
    )
    validation_dates = tuple(f"2025-01-{index:02d}" for index in range(1, 21))
    inner_folds = ({
        "fold_id": "inner_01", "train_dates": ("2024-12-31",),
        "validation_dates": validation_dates,
    },)

    class Dataset:
        def day(self, value: str) -> DevelopmentDay:
            day_index = validation_dates.index(value)
            raw = np.linspace(-1.0, 1.0, 1000) + day_index * 1.0e-6
            return DevelopmentDay(
                value=value, codes=np.arange(1000).astype(str),
                features=np.empty((1000, 0)), target=raw, raw_return=raw,
                prediction_mask=np.ones(1000, dtype=bool),
                evaluation_mask=np.ones(1000, dtype=bool), data_valid=True,
                alpha_feature_valid_count=np.zeros(1000, dtype=np.int16),
            )

    calls: list[tuple[int, tuple[str, ...]]] = []

    def fake_fit(_dataset, _dates, group, _table, seed, **_kwargs):
        calls.append((seed, tuple(item.candidate_id for item in group)))
        checkpoints = tuple(
            int(item.checkpoint) for item in group if item.checkpoint is not None
        )
        return CheckpointGroupResult(
            {item.candidate_id: (item.order, seed) for item in group}, (),
            CheckpointGroupDiagnostics(
                group[0].family, checkpoints,
                max(checkpoints) if checkpoints else None,
                checkpoints, (), "test_fixture",
            ),
        )

    def fake_predictions(_dataset, dates, predictor):
        order, seed = predictor
        seed_offset = development.MODEL_SEEDS.index(seed) * 1.0e-7
        score_maps = {
            value: np.linspace(-1.0, 1.0, 1000) * (1.0 + order * 1.0e-4) + seed_offset
            for value in dates
        }
        return development._rankics_from_scores(_dataset, score_maps), score_maps

    monkeypatch.setattr(development, "_fit_generic_groups", fake_fit)
    monkeypatch.setattr(development, "_daily_prediction_values", fake_predictions)
    chosen, record, failures = development._generic_inner_selection(
        Dataset(), inner_folds, candidates, {}, outer_fold_id="outer_01",
        ae_representation_cache={}, pca_representation_cache={}, pspline_design_cache={},
        sparse_precompute_cache={}, pspline_gram_row_block_size=50_000,
        ae_device="cpu",
        rf_study_identity={"study_identity": "s" * 64},
        rf_input_hashes={"fixture": "f" * 64},
        rf_screening_decision={
            "selection_context": {
                "context_id": "outer_01", "kind": "outer_oof",
                "outer_fold": "outer_01", "inner_folds": ["inner_01"],
            },
            "screening_decision_hash": "d" * 64,
        },
        _rf_screening_applied=True,
    )
    assert not failures
    assert chosen.candidate_id == record["selected_candidate_id"]
    broad_calls = [item for item in calls if item[0] == development.MODEL_SEEDS[0]]
    assert len(broad_calls) == len(candidates)
    assert all(seed != development.MODEL_SEEDS[0] for seed, _ in calls[len(candidates):])

    # The former implementation recomputed this map.  Reusing the already computed
    # broad map must feed np.mean in the same seed order and remain bitwise identical.
    candidate = candidates[0]
    old_maps = [
        fake_predictions(Dataset(), validation_dates, (candidate.order, seed))[1]
        for seed in development.MODEL_SEEDS
    ]
    cached_maps = [old_maps[0], *old_maps[1:]]
    old_ensemble = development._ensemble_seed_scores(old_maps)
    cached_ensemble = development._ensemble_seed_scores(cached_maps)
    assert all(np.array_equal(old_ensemble[key], cached_ensemble[key]) for key in validation_dates)


def legacy_all_failed_family_is_retained_without_crashing_selection(monkeypatch) -> None:
    candidates = [
        PredictiveCandidate(
            candidate_id="ada_failed", family="adaboost", base_id="A01", half_life=120,
            hyperparameters={}, checkpoint=600, order=0,
        )
    ]

    def failed_fit(*_args, **_kwargs):
        raise ContractError("AdaBoost model did not reach the requested frozen checkpoint")

    monkeypatch.setattr(development, "_fit_generic_groups", failed_fit)
    chosen, record, failures = development._generic_inner_selection(
        object(), ({"fold_id": "inner_01", "train_dates": (), "validation_dates": ()},),
        candidates, {}, outer_fold_id="outer_01", ae_representation_cache={},
        pca_representation_cache={}, pspline_design_cache={}, sparse_precompute_cache={},
        pspline_gram_row_block_size=50_000, ae_device="cpu",
    )

    assert chosen is None
    assert record == {
        "family": "adaboost", "status": "unavailable_all_candidates_failed",
        "broad_observed_best": None, "promoted_candidate_ids": [],
        "selected_candidate_id": None, "final_observed_best": None,
        "final_acceptance_set": [], "selection_indices_sha256": None,
    }
    assert len(failures) == 1
    assert failures[0]["candidate_id"] == "ada_failed"
    assert failures[0]["error_type"] == "ContractError"


def legacy_formal_generic_selection_keeps_reached_adaboost_checkpoint(monkeypatch) -> None:
    candidates = tuple(PredictiveCandidate(
        f"ada_{checkpoint}", "adaboost", "AB01", 120,
        {"base_depth": 1, "learning_rate": 0.1}, checkpoint, order,
    ) for order, checkpoint in enumerate((100, 300, 600)))
    validation_dates = tuple(f"2025-01-{index:02d}" for index in range(1, 21))

    class Dataset:
        def day(self, value: str) -> DevelopmentDay:
            target = np.linspace(-1.0, 1.0, 1000)
            return DevelopmentDay(
                value=value, codes=np.arange(1000).astype(str),
                features=np.empty((1000, 0)), target=target, raw_return=target,
                prediction_mask=np.ones(1000, dtype=bool),
                evaluation_mask=np.ones(1000, dtype=bool), data_valid=True,
                alpha_feature_valid_count=np.zeros(1000, dtype=np.int16),
            )

    def partial_fit(_dataset, _dates, group, _table, _seed, **_kwargs):
        requested = tuple(int(item.checkpoint) for item in group)
        if len(group) == 3:
            failures = tuple(CandidateFailure(
                item.candidate_id, item.family, item.checkpoint,
                "checkpoint_reachability", "FrozenCheckpointUnavailable",
                "sklearn_next_weak_learner_weighted_error_at_least_half",
                "unreachable",
            ) for item in group[1:])
            return CheckpointGroupResult(
                {group[0].candidate_id: group[0].order}, failures,
                CheckpointGroupDiagnostics(
                    "adaboost", requested, 149, (100,), (300, 600),
                    "sklearn_next_weak_learner_weighted_error_at_least_half",
                ),
            )
        return CheckpointGroupResult(
            {group[0].candidate_id: group[0].order}, (),
            CheckpointGroupDiagnostics(
                "adaboost", requested, requested[-1], requested, (),
                "requested_maximum_reached",
            ),
        )

    def predictions(dataset, dates, _predictor):
        scores = {value: dataset.day(value).raw_return.copy() for value in dates}
        return [1.0] * len(dates), scores

    monkeypatch.setattr(development, "_fit_generic_groups", partial_fit)
    monkeypatch.setattr(development, "_daily_prediction_values", predictions)
    chosen, record, failures = development._generic_inner_selection(
        Dataset(), ({
            "fold_id": "inner_01", "train_dates": ("2024-12-31",),
            "validation_dates": validation_dates,
        },), candidates, {}, outer_fold_id="outer_01",
        ae_representation_cache={}, pca_representation_cache={},
        pspline_design_cache={}, sparse_precompute_cache={},
        pspline_gram_row_block_size=50_000, ae_device="cpu",
    )
    assert chosen == candidates[0]
    assert record["status"] == "selected"
    assert record["selected_candidate_id"] == candidates[0].candidate_id
    assert [item["candidate_id"] for item in failures] == [
        candidates[1].candidate_id, candidates[2].candidate_id,
    ]
    assert all(item["error_type"] == "FrozenCheckpointUnavailable" for item in failures)
