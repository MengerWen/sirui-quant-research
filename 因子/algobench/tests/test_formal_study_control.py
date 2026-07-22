from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_preregister_loader import (
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_study import EXPECTED_EVALUATIONS, load_formal_study
from algobench.paths import formal_panel_root


REPO_ROOT = Path(__file__).resolve().parents[3]
STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)


def _load_control():
    path = REPO_ROOT / "scripts" / "formal_study_control.py"
    spec = importlib.util.spec_from_file_location("formal_study_control_contract", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _study_inventory():
    study = load_formal_study(STUDY_CONFIG)
    selection = select_study_registry(load_preregister_document(study.registry))
    active = tuple(str(row["record_id"]) for row in selection.active_records)
    return study, selection, active


def _write_panel_and_evaluations(
    output_root: Path,
    *,
    revision: str,
    days: tuple[str, ...],
) -> None:
    study, selection, active = _study_inventory()
    specs = load_formal_evaluation_specs(study.evaluation_config)
    liquidity = (
        output_root
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_dates_v1.parquet"
    )
    liquidity.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(liquidity, index=False)

    for binding in specs.evaluations:
        window = specs.factor_windows[binding.factor_window_id]
        label = specs.label_families[binding.label_family_id]
        shard_root = formal_panel_root(
            output_root, window_token=window.output_token
        ) / "shards"
        shard_root.mkdir(parents=True, exist_ok=True)
        for day in days:
            (shard_root / f"date={day}.parquet").write_bytes(b"fixture")
        manifest_path = (
            output_root
            / "evaluations"
            / f"evaluation={binding.evaluation_id}"
            / "manifest.json"
        )
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": "formal-factor-evaluation-v2",
                    "business_revision": revision,
                    "revision": revision,
                    "output_root": str(output_root.resolve()),
                    "evaluation_id": binding.evaluation_id,
                    "factor_window_id": window.window_id,
                    "factor_window_token": window.output_token,
                    "factor_window_spec_hash": window.spec_hash,
                    "label_family_id": label.family_id,
                    "label_spec_hash": label.spec_hash,
                    "evaluation_config_hash": specs.config_hash,
                    "date_range": {
                        "start": study.evaluation.start,
                        "end": study.evaluation.end,
                        "observed_days": list(days),
                    },
                    "date_count": len(days),
                    "panel_rows": 20,
                    "label_rows": 20,
                    "expected_factors": 195,
                    "evaluated_factors": 194,
                    "no_valid_value_factors": 1,
                    "failed_factors": 0,
                    "study_exclusions": {
                        "base_factor_ids": list(
                            selection.excluded_base_factor_ids
                        ),
                        "record_ids": list(selection.excluded_record_ids),
                        "reason": selection.exclusion_reason,
                        "excluded_records": 6,
                        "base_active_records": 201,
                        "study_active_records": 195,
                    },
                    "result_bundles": {record_id: {} for record_id in active},
                    "research_result_thresholds_applied": False,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )


def _write_notebooks(
    output_root: Path,
    *,
    revision: str,
    pre_result: Path,
    notebook_root: Path,
) -> Path:
    _, selection, active = _study_inventory()
    notebooks = []
    for record_id in active:
        relative = Path(f"{record_id}.ipynb")
        path = notebook_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "nbformat": 4,
                    "nbformat_minor": 5,
                    "metadata": {
                        "sirui": {
                            "record_id": record_id,
                            "template_state": "executed",
                            "evaluations": [
                                {"evaluation_id": value}
                                for value in EXPECTED_EVALUATIONS
                            ],
                        }
                    },
                    "cells": [
                        {
                            "cell_type": "code",
                            "execution_count": 1,
                            "metadata": {},
                            "source": ["print('formal')"],
                            "outputs": [
                                {
                                    "output_type": "stream",
                                    "name": "stdout",
                                    "text": ["formal\n"],
                                }
                            ],
                        }
                    ],
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        notebooks.append(
            {
                "record_id": record_id,
                "formal_column": f"formal__{record_id}",
                "relative_path": relative.as_posix(),
                "sha256": _sha256(path),
            }
        )
    hashes = {
        evaluation_id: _sha256(
            output_root
            / "evaluations"
            / f"evaluation={evaluation_id}"
            / "manifest.json"
        )
        for evaluation_id in EXPECTED_EVALUATIONS
    }
    manifest_path = notebook_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "formal-notebook-execution-v1",
                "status": "complete",
                "revision": revision,
                "output_root": str(output_root.resolve()),
                "notebook_target_root": str(notebook_root.resolve()),
                "expected": 195,
                "generated": 195,
                "executed": 195,
                "failed": 0,
                "excluded": 6,
                "excluded_record_ids": list(selection.excluded_record_ids),
                "evaluation_manifest_hashes": hashes,
                "formal_study_result": {
                    "path": str(pre_result.resolve()),
                    "sha256": _sha256(pre_result),
                },
                "notebooks": notebooks,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return manifest_path


def _guard_names(revision: str, days: tuple[str, ...]) -> set[str]:
    short = revision[:8]
    names = {
        f"q2_liquidity_groups_{short}",
        f"q2_calibration_panel_{short}",
        f"q2_evaluation_panel_{short}",
        f"q2_factor_evaluation_{short}",
        f"q2_notebooks_{short}",
    }
    for window in ("open1h_v1", "open3m_v1"):
        names.update(
            {
                f"q2_observations_{window}_{short}",
                f"q2_theta_{window}_{short}",
                f"q2_baseline_{window}_{short}",
            }
        )
        names.update(
            f"q2_idio_{window}_{day.replace('-', '')}" for day in days
        )
    return names


def _write_guards(
    output_root: Path,
    run_dir: Path,
    *,
    revision: str,
    days: tuple[str, ...],
) -> None:
    guard_root = output_root / "reports" / "guard"
    pointer_root = run_dir / "guards"
    log_root = run_dir / "logs"
    guard_root.mkdir(parents=True)
    pointer_root.mkdir(parents=True)
    log_root.mkdir(parents=True)
    for name in sorted(_guard_names(revision, days)):
        manifest_path = guard_root / f"{name}.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "name": name,
                    "git_revision": revision,
                    "exit_code": 0,
                    "memory_max": "100G",
                    "scope_memory_peak_bytes": 1024,
                    "watchdog": {
                        "enabled": True,
                        "triggered": False,
                        "timeout_seconds": 7200,
                    },
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        (pointer_root / f"{name}.manifest_path").write_text(
            f"{manifest_path.resolve()}\n", encoding="utf-8"
        )
        (log_root / f"{name}.log").write_text("complete\n", encoding="utf-8")


def test_prepare_and_complete_require_every_terminal_artifact(tmp_path: Path):
    control = _load_control()
    revision = "a" * 40
    days = ("2026-04-01", "2026-04-02")
    output_root = (tmp_path / "algobench").resolve()
    run_dir = output_root / "reports" / "study_runs" / "formal-test"
    _write_panel_and_evaluations(output_root, revision=revision, days=days)

    pre = control.prepare_study_result(
        STUDY_CONFIG,
        output_root,
        revision=revision,
        run_dir=run_dir,
        start_epoch=0,
    )
    assert pre["status"] == "pending_notebooks"
    assert pre["evaluation_dates"] == list(days)
    assert set(pre["evaluation_manifests"]) == set(EXPECTED_EVALUATIONS)
    pre_path = output_root / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
    control.atomic_write_json(pre, pre_path)

    notebook_manifest = _write_notebooks(
        output_root,
        revision=revision,
        pre_result=pre_path,
        notebook_root=tmp_path / "published-notebooks",
    )
    _write_guards(
        output_root,
        run_dir,
        revision=revision,
        days=days,
    )
    baseline = (
        output_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_1030"
        / "date=2026-04-01"
        / "activity.parquet"
    )
    baseline.parent.mkdir(parents=True)
    pd.DataFrame({"fallback_level": [1, 2, 6]}).to_parquet(
        baseline, index=False
    )

    result = control.complete_study_result(
        STUDY_CONFIG,
        output_root,
        revision=revision,
        run_dir=run_dir,
        start_epoch=0,
        pre_notebook_result=pre_path,
        notebook_manifest=notebook_manifest,
    )

    assert result["status"] == "complete"
    assert result["revision"] == revision
    assert result["train_artifact_mode"] == "sufficient"
    assert result["pair_scoring_mode"] == "stream"
    assert result["event_replay_mode"] == "fused"
    assert result["validations"]["evaluation_binding_count"] == 2
    assert result["validations"]["notebooks"]["executed"] == 195
    assert result["validations"]["study_exclusions"]["excluded_records"] == 6
    assert result["validations"]["fallback_distribution"][
        "fallback_level_counts"
    ] == {"1": 1, "2": 1, "6": 1}
    assert result["validations"]["automatic_retain_reject"] is False
    assert result["performance_comparisons"]["used_for_status"] is False
    assert result["resource_usage"]["guarded_stage_count"] == len(
        _guard_names(revision, days)
    )


def test_complete_rejects_incomplete_notebook_manifest(tmp_path: Path):
    control = _load_control()
    revision = "b" * 40
    days = ("2026-04-01",)
    output_root = (tmp_path / "algobench").resolve()
    run_dir = output_root / "reports" / "study_runs" / "formal-test"
    _write_panel_and_evaluations(output_root, revision=revision, days=days)
    pre_path = output_root / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
    control.atomic_write_json(
        control.prepare_study_result(
            STUDY_CONFIG,
            output_root,
            revision=revision,
            run_dir=run_dir,
            start_epoch=0,
        ),
        pre_path,
    )
    manifest = _write_notebooks(
        output_root,
        revision=revision,
        pre_result=pre_path,
        notebook_root=tmp_path / "published-notebooks",
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["executed"] = 194
    manifest.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    _write_guards(output_root, run_dir, revision=revision, days=days)

    with pytest.raises(ValueError, match="Notebook execution count mismatch"):
        control.complete_study_result(
            STUDY_CONFIG,
            output_root,
            revision=revision,
            run_dir=run_dir,
            start_epoch=0,
            pre_notebook_result=pre_path,
            notebook_manifest=manifest,
        )


def test_failed_result_has_the_formal_audit_shape(tmp_path: Path):
    control = _load_control()
    payload = control.failed_study_result(
        STUDY_CONFIG,
        tmp_path / "algobench",
        revision="c" * 40,
        run_dir=tmp_path / "run",
        start_epoch=0,
        error="synthetic failure",
    )
    assert payload["status"] == "failed"
    assert payload["validations"]["error"] == "synthetic failure"
    assert {
        "resource_usage",
        "outputs",
        "validations",
        "performance_comparisons",
        "execution_observability",
    }.issubset(payload)
