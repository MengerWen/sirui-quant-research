from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.ml import development, raw_linear_runtime
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.development import DevelopmentDay, run_raw_linear
from algobench.ml.splits import Fold


CONFIG_DIR = Path(__file__).parents[1] / "configs"


class _SmallDataset:
    def __init__(self, manifest, feature_root, label_root, **_kwargs) -> None:
        rng = np.random.default_rng(20260817)
        self.x = rng.normal(size=(1000, 7))
        self.y = self.x @ np.linspace(0.2, 0.8, 7) + rng.normal(scale=0.05, size=1000)
        self.dates = np.asarray([date(2025, 1, 1)] * len(self.y), dtype=object)
        self.days: dict[str, DevelopmentDay] = {}

    def fit_data(self, dates, half_life):
        weight = np.full(len(self.y), 1.0 + int(half_life) / 1000.0)
        return self.x, self.y, weight, self.dates

    def fit_arrays(self, dates, half_life):
        x, y, weight, _ = self.fit_data(dates, half_life)
        return x, y, weight

    def release_cached_arrays(self, *, clear_days, drop_file_cache):
        released_days = len(self.days) if clear_days else 0
        if clear_days:
            self.days.clear()
        return {
            "released_fit_cache_entries": 0,
            "released_weight_cache_entries": 0,
            "released_day_cache_entries": released_days,
            "released_mmap_count": 0,
            "dropped_file_cache_path_count": 0,
            "malloc_trim_result": 0,
        }

    def day(self, value: str) -> DevelopmentDay:
        if value not in self.days:
            offset = sum(map(ord, value)) * 1.0e-9
            raw = self.y + offset
            self.days[value] = DevelopmentDay(
                value=value,
                codes=np.asarray([f"{index:06d}" for index in range(len(raw))]),
                features=self.x,
                target=self.y,
                raw_return=raw,
                prediction_mask=np.ones(len(raw), dtype=bool),
                evaluation_mask=np.ones(len(raw), dtype=bool),
                data_valid=True,
                alpha_feature_valid_count=np.full(len(raw), 7, dtype=np.int16),
            )
        return self.days[value]


def _one_inner(_dates) -> tuple[Fold, ...]:
    return (Fold(
        "inner_final_01",
        (date(2025, 1, 1),),
        tuple(date(2025, 1, day) for day in range(2, 7)),
    ),)


def test_scheduled_formal_raw_linear_is_numerically_identical_to_legacy_runner(
    tmp_path: Path, monkeypatch,
) -> None:
    bundle = load_no_rf_contract_bundle(CONFIG_DIR)
    development_dates = [
        (date(2025, 1, 1) + timedelta(days=index)).isoformat()
        for index in range(61)
    ]
    manifest_path = tmp_path / "dataset.json"
    manifest_path.write_text(json.dumps({
        "feature_ids": [f"f{index}" for index in range(7)],
        "feature_inventory_logical_hash": "feature",
        "development_dates": development_dates,
    }), encoding="utf-8")
    fold_path = tmp_path / "folds.json"
    fold_path.write_text(json.dumps({
        "outer_folds": [{
            "fold_id": "outer_01",
            "train_dates": ["2025-01-01"],
            "validation_dates": ["2025-01-09"],
        }],
        "inner_folds": [{
            "outer_fold_id": "outer_01",
            "fold_id": "inner_01",
            "train_dates": ["2025-01-01"],
            "validation_dates": [f"2025-01-{day:02d}" for day in range(2, 7)],
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(development, "DevelopmentDataset", _SmallDataset)
    monkeypatch.setattr(raw_linear_runtime, "DevelopmentDataset", _SmallDataset)
    monkeypatch.setattr(development, "inner_walk_forward", _one_inner)
    monkeypatch.setattr(raw_linear_runtime, "inner_walk_forward", _one_inner)

    legacy = tmp_path / "legacy"
    scheduled = tmp_path / "scheduled"
    legacy.mkdir()
    scheduled.mkdir()
    run_raw_linear(
        manifest_path,
        fold_path,
        bundle.candidates,
        feature_root=tmp_path,
        label_root=tmp_path,
        output_root=legacy,
        business_revision="a" * 40,
    )
    events: list[tuple[str, str]] = []
    result = raw_linear_runtime.run_raw_linear_scheduled(
        manifest_path,
        fold_path,
        bundle.candidates,
        feature_root=tmp_path,
        label_root=tmp_path,
        output_root=scheduled,
        scratch_root=tmp_path / "scratch",
        business_revision="a" * 40,
        stage_contract=bundle.stages,
        numerical_contract=bundle.numerical["numerical_contract"],
        retry_limit=2,
        task_callback=lambda event, task, _detail: events.append((event, task.task_id)),
    )

    assert result["status"] == "complete"
    assert result["candidate_count"] == 132
    assert json.loads((scheduled / "RAW_LINEAR_INNER_SELECTIONS.json").read_text()) == json.loads(
        (legacy / "RAW_LINEAR_INNER_SELECTIONS.json").read_text()
    )
    assert json.loads((scheduled / "RAW_LINEAR_FINAL_CONFIG_SELECTIONS.json").read_text()) == json.loads(
        (legacy / "RAW_LINEAR_FINAL_CONFIG_SELECTIONS.json").read_text()
    )
    assert json.loads((scheduled / "RAW_LINEAR_FAILURES.json").read_text()) == json.loads(
        (legacy / "RAW_LINEAR_FAILURES.json").read_text()
    )
    pd.testing.assert_frame_equal(
        pd.read_parquet(scheduled / "predictions/RAW_LINEAR_OUTER_OOF.parquet"),
        pd.read_parquet(legacy / "predictions/RAW_LINEAR_OUTER_OOF.parquet"),
        check_exact=True,
    )
    pd.testing.assert_frame_equal(
        pd.read_parquet(scheduled / "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet"),
        pd.read_parquet(legacy / "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet"),
        check_exact=True,
    )
    scheduler = json.loads((scheduled / "RAW_LINEAR_SCHEDULER_RECORD.json").read_text())
    assert scheduler["worker_count"] == 12
    assert scheduler["retry_limit"] == 2
    assert scheduler["rf_dispatched_count"] == 0
    assert len({task_id for event, task_id in events if event == "complete"}) > 1
