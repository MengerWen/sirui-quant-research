from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.ml import final_pipeline
from algobench.ml.final_pipeline import fit_development_only_and_generate_final_predictions


class _Predictor:
    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.asarray(x)[:, 0]


def _weekdays(start: date, end: date) -> list[str]:
    values = []
    current = start
    while current <= end:
        if current.weekday() < 5:
            values.append(current.isoformat())
        current += timedelta(days=1)
    return values


def test_development_only_refit_and_final_prediction_is_label_blind(tmp_path: Path, monkeypatch) -> None:
    development = _weekdays(date(2025, 1, 2), date(2026, 3, 20))[:292]
    blackout = _weekdays(date(2026, 3, 23), date(2026, 3, 27))
    bridge = ["2026-03-30", "2026-03-31"]
    final = _weekdays(date(2026, 4, 1), date(2026, 6, 30))[:60]
    assert len(development) == 292 and len(final) == 60
    feature_ids = [f"f{index:03d}" for index in range(127)]
    manifest_path = tmp_path / "MANIFEST.json"
    manifest_path.write_text(json.dumps({
        "feature_ids": feature_ids,
        "accepted_dates": development + blackout + bridge + final,
    }), encoding="utf-8")

    def read_fit(*args, **kwargs):
        x = np.tile(np.linspace(-1, 1, 3)[:, None], (1, 127))
        return x, x[:, 0], np.array(["1", "2", "3"]), np.full(3, date.fromisoformat(args[2]), dtype=object)

    def read_feature(root, value, names):
        values = np.tile(np.linspace(-1, 1, 3)[:, None], (1, 127))
        return pd.DataFrame({
            "date": value, "code": ["1", "2", "3"],
            "all_alpha_features_missing": False, "alpha_feature_valid_count": 127,
            **{name: values[:, index] for index, name in enumerate(names)},
        })

    fit_calls = []
    monkeypatch.setattr(final_pipeline, "_read_fit_day", read_fit)
    monkeypatch.setattr(final_pipeline, "_read_feature_day", read_feature)
    monkeypatch.setattr(final_pipeline, "fit_checkpoint_group", lambda candidates, x, y, weight, **kwargs: (
        fit_calls.append((len(x), tuple(np.unique(kwargs["row_dates"])))) or {candidates[0].candidate_id: _Predictor()}
    ))
    pipeline = "raw_ridge__abc__selection=123"
    freeze = {
        "freeze_sha256": "f" * 64, "primary_pipeline": pipeline, "final_pipelines": [pipeline],
        "pipeline_specs": {pipeline: {
            "candidate_id": "raw_ridge__abc", "family": "raw_ridge", "base_id": "R01",
            "half_life_H": 120, "hyperparameters": {"normalized_lambda": 1.0},
            "checkpoint": None, "candidate_order": 0,
        }},
        "pipeline_base_configs": {pipeline: {"id": "R01", "normalized_lambda": 1.0}},
        "single_factor_signs": {name: 1 for name in feature_ids},
        "single_factor_order": feature_ids,
    }
    output = tmp_path / "output"
    result = fit_development_only_and_generate_final_predictions(
        freeze, manifest_path,
        development_feature_root=tmp_path / "x-dev", development_label_root=tmp_path / "y-dev",
        final_feature_root=tmp_path / "x-final", output_root=output,
    )
    assert result["status"] == "complete" and result["final_label_values_opened"] is False
    assert result["BRIDGE_EXECUTED"] is False
    assert result["REFIT_SCOPE"] == "development_only"
    assert len(fit_calls) == 1 and fit_calls[0][0] == 292 * 3
    refit = json.loads((output / "DEVELOPMENT_ONLY_REFIT_MANIFEST.json").read_text(encoding="utf-8"))
    assert refit["BRIDGE_EXECUTED"] is False
    assert refit["fit_date_count"] == 292
    prediction = pd.read_parquet(output / f"predictions/{pipeline}.parquet")
    assert len(prediction) == 55 * 3 and prediction["date"].nunique() == 55
    assert tuple(sorted(prediction["date"].unique())) == tuple(final[:55])
