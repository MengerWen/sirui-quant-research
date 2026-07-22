from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import yaml

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_labels import FORMAL_PRICE_COLUMNS, FORMAL_RETURN_COLUMNS
from algobench.formal_naming import render_formal_column_for_window
from algobench.paths import (
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    formal_label_root,
    formal_panel_root,
    intraday_label_root,
)


def _load_script():
    path = Path(__file__).resolve().parents[3] / "scripts" / "evaluate_formal_factors.py"
    spec = importlib.util.spec_from_file_location("evaluate_formal_factors_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _registry(tmp_path: Path) -> tuple[Path, str, str]:
    source = yaml.safe_load(DEFAULT_FORMAL_FACTOR_PREREGISTER.read_text(encoding="utf-8"))
    source_rows = source["records"]
    valid_column = source_rows[0]["formal_column"]
    nan_column = source_rows[1]["formal_column"]
    blocked_column = source_rows[2]["formal_column"]
    rejected_column = source_rows[3]["formal_column"]
    rows = [
        {
            "record_id": "active_valid",
            "specification_id": "synthetic_valid",
            "formal_column": valid_column,
            "status": "preregistered",
            "status_reason": None,
        },
        {
            "record_id": "active_nan",
            "specification_id": "synthetic_nan",
            "formal_column": nan_column,
            "status": "preregistered",
            "status_reason": None,
        },
        {
            "record_id": "blocked_factor",
            "specification_id": "synthetic_blocked",
            "formal_column": blocked_column,
            "status": "blocked",
            "status_reason": "synthetic engineering block",
        },
        {
            "record_id": "rejected_factor",
            "specification_id": "synthetic_rejected",
            "formal_column": rejected_column,
            "status": "rejected",
            "status_reason": "pre-existing registry decision",
        },
    ]
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump({"records": rows}, sort_keys=False), encoding="utf-8")
    return path, valid_column, nan_column


def _write_inputs(tmp_path: Path, valid_column: str, nan_column: str) -> None:
    specs = load_formal_evaluation_specs()
    days = ("2026-04-01", "2026-04-02", "2026-04-03")
    formal_family = specs.label_families["formal9_d1_1030_v1"]
    intraday_family = specs.label_families[
        "intraday_vwap_0944_0945_from_0933_v1"
    ]
    formal_root = formal_label_root(tmp_path) / "shards"
    intraday_root = intraday_label_root(
        tmp_path, intraday_family.family_id
    ) / "shards"
    formal_root.mkdir(parents=True)
    intraday_root.mkdir(parents=True)
    for window in specs.factor_windows.values():
        (formal_panel_root(tmp_path, window_token=window.output_token) / "shards").mkdir(
            parents=True
        )
    for day_index, day in enumerate(days):
        formal_rows: list[dict[str, object]] = []
        intraday_rows: list[dict[str, object]] = []
        panel_by_window = {window_id: [] for window_id in specs.factor_windows}
        for rank in range(1, 32):
            code = f"{rank:06d}"
            value = rank / 100.0 + day_index / 1_000.0
            formal_rows.append(
                {
                    "code": code,
                    "date": day,
                    **{column: 10.0 for column in FORMAL_PRICE_COLUMNS},
                    **{
                        column: value * offset / 100.0
                        for offset, column in enumerate(FORMAL_RETURN_COLUMNS, start=1)
                    },
                }
            )
            intraday_rows.append(
                {
                    "code": code,
                    "date": day,
                    intraday_family.price_columns[0]: 10.0,
                    intraday_family.price_columns[1]: 10.0 * (1.0 + value / 100.0),
                    intraday_family.return_columns[0]: value / 100.0,
                }
            )
            for window_id, window in specs.factor_windows.items():
                panel_by_window[window_id].append(
                    {
                        "code": code,
                        "date": day,
                        render_formal_column_for_window(
                            valid_column, window.output_token
                        ): value,
                        render_formal_column_for_window(
                            nan_column, window.output_token
                        ): np.nan,
                    }
                )
        pd.DataFrame(formal_rows).to_parquet(
            formal_root / f"date={day}.parquet", index=False
        )
        pd.DataFrame(intraday_rows).to_parquet(
            intraday_root / f"date={day}.parquet", index=False
        )
        for window_id, window in specs.factor_windows.items():
            pd.DataFrame(panel_by_window[window_id]).to_parquet(
                formal_panel_root(tmp_path, window_token=window.output_token)
                / "shards"
                / f"date={day}.parquet",
                index=False,
            )


def test_batch_evaluator_uses_only_frozen_bindings_and_preserves_availability(
    tmp_path,
):
    module = _load_script()
    registry, valid_column, nan_column = _registry(tmp_path)
    _write_inputs(tmp_path, valid_column, nan_column)

    manifests = module.evaluate_all_bindings(
        output_root=tmp_path,
        registry_path=registry,
        start="2026-04-01",
        end="2026-04-03",
        groups=3,
        plots=False,
    )

    specs = load_formal_evaluation_specs()
    assert len(manifests) == len(specs.evaluations) == 2
    for binding, manifest_path in zip(specs.evaluations, manifests):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["evaluation_id"] == binding.evaluation_id
        assert manifest["factor_window_id"] == binding.factor_window_id
        assert manifest["label_family_id"] == binding.label_family_id
        assert manifest["evaluated_factors"] == 1
        assert manifest["no_valid_value_factors"] == 1
        assert manifest["research_result_thresholds_applied"] is False
        inventory = pd.read_parquet(manifest_path.parent / "factor_inventory.parquet")
        states = dict(zip(inventory["record_id"], inventory["availability_state"]))
        assert states == {
            "active_valid": "evaluated",
            "active_nan": "no_valid_values",
            "blocked_factor": "registry_blocked",
            "rejected_factor": "registry_rejected",
        }
        summary = pd.read_parquet(
            manifest_path.parent / "factor=active_valid" / "summary.parquet"
        )
        expected_labels = list(
            specs.label_families[binding.label_family_id].return_columns
        )
        assert summary["label"].astype(str).tolist() == expected_labels
    intraday_manifest = manifests[1]
    intraday_summary = pd.read_parquet(
        intraday_manifest.parent / "factor=active_valid" / "summary.parquet"
    )
    assert len(intraday_summary) == 1


def test_batch_evaluator_cli_returns_nonzero_on_missing_panel(tmp_path):
    module = _load_script()
    registry, _, _ = _registry(tmp_path)
    assert module.main(["--output-root", str(tmp_path), "--registry", str(registry)]) == 1
