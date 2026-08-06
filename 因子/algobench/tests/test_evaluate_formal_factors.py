from __future__ import annotations

import importlib.util
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest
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


def _write_open5m_inputs(
    tmp_path: Path,
    valid_column: str,
    nan_column: str,
    evaluation_config: Path,
) -> None:
    specs = load_formal_evaluation_specs(evaluation_config)
    binding = specs.evaluations[0]
    window = specs.factor_windows[binding.factor_window_id]
    label = specs.label_families[binding.label_family_id]
    panel_root = formal_panel_root(tmp_path, window_token=window.output_token) / "shards"
    label_root = intraday_label_root(tmp_path, label.family_id) / "shards"
    panel_root.mkdir(parents=True)
    label_root.mkdir(parents=True)
    for day_index, day in enumerate(("2026-04-01", "2026-04-02", "2026-04-03")):
        panel_rows = []
        label_rows = []
        for rank in range(1, 32):
            value = rank / 100.0 + day_index / 1_000.0
            panel_rows.append(
                {
                    "code": f"{rank:06d}",
                    "date": day,
                    render_formal_column_for_window(
                        valid_column, window.output_token
                    ): value,
                    render_formal_column_for_window(
                        nan_column, window.output_token
                    ): np.nan,
                }
            )
            label_rows.append(
                {
                    "code": f"{rank:06d}",
                    "date": day,
                    label.price_columns[0]: 10.0,
                    label.price_columns[1]: 10.0 * (1.0 + value / 100.0),
                    label.return_columns[0]: value / 100.0,
                }
            )
        pd.DataFrame(panel_rows).to_parquet(panel_root / f"date={day}.parquet", index=False)
        pd.DataFrame(label_rows).to_parquet(label_root / f"date={day}.parquet", index=False)


def test_batch_evaluator_uses_only_frozen_bindings_and_preserves_availability(
    tmp_path,
):
    module = _load_script()
    registry, valid_column, nan_column = _registry(tmp_path)
    _write_inputs(tmp_path, valid_column, nan_column)
    revision = module._git_revision()

    manifests = module.evaluate_all_bindings(
        output_root=tmp_path,
        registry_path=registry,
        start="2026-04-01",
        end="2026-04-03",
        groups=3,
        plots=False,
        business_revision=revision,
    )

    specs = load_formal_evaluation_specs()
    assert len(manifests) == len(specs.evaluations) == 2
    for binding, manifest_path in zip(specs.evaluations, manifests):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["evaluation_id"] == binding.evaluation_id
        assert manifest["factor_window_id"] == binding.factor_window_id
        assert manifest["label_family_id"] == binding.label_family_id
        assert manifest["business_revision"] == revision
        assert manifest["output_root"] == str(tmp_path.resolve())
        assert manifest["date_count"] == 3
        assert manifest["expected_factors"] == 2
        assert manifest["evaluated_factors"] == 1
        assert manifest["no_valid_value_factors"] == 1
        assert manifest["failed_factors"] == 0
        assert manifest["result_table_count"] == 14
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
        for record_id in ("active_valid", "active_nan"):
            bundle = manifest["result_bundles"][record_id]
            assert bundle["availability_state"] == states[record_id]
            assert set(bundle["tables"]) == set(module.RESULT_TABLES)
            for declaration in bundle["tables"].values():
                table_path = manifest_path.parent / declaration["path"]
                assert table_path.is_file()
                assert hashlib.sha256(table_path.read_bytes()).hexdigest() == declaration["sha256"]
        no_valid_summary = pd.read_parquet(
            manifest_path.parent / "factor=active_nan" / "summary.parquet"
        )
        assert no_valid_summary["sample_count"].eq(0).all()
        assert (
            manifest["study_exclusions"]["excluded_records"] == 0
        )
    intraday_manifest = manifests[1]
    intraday_summary = pd.read_parquet(
        intraday_manifest.parent / "factor=active_valid" / "summary.parquet"
    )
    assert len(intraday_summary) == 1


def test_result_bundle_loader_requires_explicit_root_identity_and_hash(tmp_path):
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
        business_revision=module._git_revision(),
    )
    manifest_path = manifests[0]
    manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    loaded = module.factor_lab.load_formal_result_bundle(
        output_root=tmp_path,
        evaluation_id="interday_open1h_formal9_v1",
        record_id="active_nan",
        manifest_sha256=manifest_hash,
    )

    assert loaded.availability_state == "no_valid_values"
    assert tuple(loaded.tables) == module.RESULT_TABLES
    assert loaded.tables["summary"]["sample_count"].eq(0).all()
    with pytest.raises(TypeError, match="output_root"):
        module.factor_lab.load_formal_result_bundle(
            evaluation_id="interday_open1h_formal9_v1",
            record_id="active_nan",
            manifest_sha256=manifest_hash,
        )
    with pytest.raises(ValueError, match="manifest hash mismatch"):
        module.factor_lab.load_formal_result_bundle(
            output_root=tmp_path,
            evaluation_id="interday_open1h_formal9_v1",
            record_id="active_nan",
            manifest_sha256="0" * 64,
        )

    table_path = manifest_path.parent / "factor=active_nan" / "summary.parquet"
    table_path.write_bytes(table_path.read_bytes() + b"tamper")
    with pytest.raises(ValueError, match="result table hash mismatch"):
        module.factor_lab.load_formal_result_bundle(
            output_root=tmp_path,
            evaluation_id="interday_open1h_formal9_v1",
            record_id="active_nan",
            manifest_sha256=manifest_hash,
        )


def test_q2_registry_exclusions_are_manifest_only_and_leave_current_records():
    module = _load_script()
    records, context = module._registry_context(
        module.REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml",
        "win_0930_1030",
    )

    assert len(records) == context["expected_factors"] == 165
    exclusions = context["study_exclusions"]
    assert exclusions["base_active_records"] == 177
    assert exclusions["study_active_records"] == 165
    assert exclusions["excluded_records"] == 12
    assert exclusions["base_factor_ids"] == [
        "f08", "f09", "f48", "f49", "f50", "f53"
    ]
    assert len(exclusions["record_ids"]) == 12
    assert not any(record["record_id"] in exclusions["record_ids"] for record in records)


def test_batch_evaluator_cli_returns_nonzero_on_missing_panel(tmp_path):
    module = _load_script()
    registry, _, _ = _registry(tmp_path)
    assert module.main(["--output-root", str(tmp_path), "--registry", str(registry)]) == 1


def test_batch_evaluator_accepts_the_intraday_only_q2_binding(tmp_path):
    module = _load_script()
    registry, valid_column, nan_column = _registry(tmp_path)
    _write_inputs(tmp_path, valid_column, nan_column)
    evaluation_config = (
        module.REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_2026q2_v1.yaml"
    )

    manifests = module.evaluate_all_bindings(
        output_root=tmp_path,
        evaluation_config=evaluation_config,
        registry_path=registry,
        start="2026-04-01",
        end="2026-04-03",
        groups=3,
        plots=False,
        business_revision=module._git_revision(),
    )

    assert len(manifests) == 1
    payload = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert payload["evaluation_id"] == "intraday_open3m_vwap0944_0945_v1"
    assert payload["factor_window_token"] == "win_0930_0933"
    assert payload["study_scope_inventory"]["final_evaluation_bundle_count"] == 2


def test_batch_evaluator_accepts_the_versioned_open5m_binding(tmp_path):
    module = _load_script()
    registry, valid_column, nan_column = _registry(tmp_path)
    evaluation_config = (
        module.REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    _write_open5m_inputs(
        tmp_path,
        valid_column,
        nan_column,
        evaluation_config,
    )

    manifests = module.evaluate_all_bindings(
        output_root=tmp_path,
        evaluation_config=evaluation_config,
        registry_path=registry,
        start="2026-04-01",
        end="2026-04-03",
        groups=3,
        plots=False,
        write_workers=4,
        fresh_output=True,
        business_revision=module._git_revision(),
    )

    payload = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert payload["evaluation_id"] == "intraday_open5m_vwap0944_0945_v1"
    assert payload["factor_window_token"] == "win_0930_0935"
    assert payload["label_family_id"] == "intraday_vwap_0944_0945_from_0935_v1"
    assert payload["evaluation_write_workers"] == 4
    assert payload["fresh_output_fast_writes"] is True

    with pytest.raises(FileExistsError, match="fresh evaluation output"):
        module.evaluate_all_bindings(
            output_root=tmp_path,
            evaluation_config=evaluation_config,
            registry_path=registry,
            start="2026-04-01",
            end="2026-04-03",
            groups=3,
            plots=False,
            write_workers=4,
            fresh_output=True,
            business_revision=module._git_revision(),
        )
