from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.ml import development
from algobench.ml.development import DevelopmentDay, RawLinearCandidate, run_raw_linear
from algobench.ml.linear_models import LinearFit
from algobench.ml.contracts import load_contract_bundle
from algobench.ml.model_adapters import render_predictive_candidates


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
        development, "_fit_family_path",
        lambda dataset, train_dates, family, half_life, subset: {item.candidate_id: _fit(item) for item in subset},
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
