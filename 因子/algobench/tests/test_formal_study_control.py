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
from algobench.historical_baselines import baseline_kind_statuses
from algobench.paths import formal_panel_root


REPO_ROOT = Path(__file__).resolve().parents[3]
STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
INTRADAY_STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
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
    active_count = len(active)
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
                    "expected_factors": active_count,
                    "evaluated_factors": active_count - 1,
                    "no_valid_value_factors": 1,
                    "failed_factors": 0,
                    "study_exclusions": {
                        "base_factor_ids": list(
                            selection.excluded_base_factor_ids
                        ),
                        "record_ids": list(selection.excluded_record_ids),
                        "reason": selection.exclusion_reason,
                        "excluded_records": len(selection.excluded_records),
                        "base_active_records": len(selection.base_active_records),
                        "study_active_records": active_count,
                    },
                    "result_bundles": {record_id: {} for record_id in active},
                    "research_result_thresholds_applied": False,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )


def _write_historical_calibration(output_root: Path) -> None:
    study, _, _ = _study_inventory()
    specs = load_formal_evaluation_specs(study.evaluation_config)
    included = ("activity",)
    excluded = ("cancel_intensity", "lifetime", "response_latency")
    kind_status = baseline_kind_statuses(included)
    calibration_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(
            study.calibration.start, study.calibration.end, freq="D"
        )
    )
    window_ids = tuple(
        dict.fromkeys(
            specs.evaluation(value).factor_window_id
            for value in study.evaluation_ids
        )
    )
    fragment_kinds = {
        "activity": "hist_activity_observations",
        "cancel_intensity": "hist_cancel_observations",
        "lifetime": "hist_lifetime_observations",
    }
    for window_id in window_ids:
        window = specs.factor_windows[window_id]
        observation_root = (
            output_root
            / "calibration"
            / window_id
            / "historical"
            / "observations"
        )
        observation_root.mkdir(parents=True, exist_ok=True)
        observation_tables = {}
        for kind in included:
            path = observation_root / f"{kind}.parquet"
            pd.DataFrame({"fixture": [kind]}).to_parquet(path, index=False)
            observation_tables[kind] = {
                "path": path.name,
                "row_count": 1,
                "sha256": _sha256(path),
            }
        (observation_root / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "status": "complete",
                    "baseline_kinds": list(included),
                    "excluded_baseline_kinds": list(excluded),
                    "baseline_kind_status": kind_status,
                    "tables": observation_tables,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        frozen_root = (
            output_root
            / "hist_baselines"
            / "hist_baseline_v1"
            / window.output_token
            / "frozen"
        )
        frozen_root.mkdir(parents=True, exist_ok=True)
        baseline_tables = {}
        for kind in included:
            baseline = frozen_root / f"{kind}.parquet"
            references = frozen_root / f"{kind}_size_references.parquet"
            pd.DataFrame({"fallback_level": [1]}).to_parquet(
                baseline, index=False
            )
            pd.DataFrame({"fixture": [kind]}).to_parquet(
                references, index=False
            )
            baseline_tables[kind] = {
                "baseline_file": baseline.name,
                "baseline_sha256": _sha256(baseline),
                "baseline_rows": 1,
                "size_reference_file": references.name,
                "size_reference_sha256": _sha256(references),
                "size_reference_rows": 1,
            }
        (frozen_root / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "status": "complete",
                    "baseline_kinds": list(included),
                    "excluded_baseline_kinds": list(excluded),
                    "baseline_kind_status": kind_status,
                    "tables": baseline_tables,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        bucket_root = (
            output_root
            / "derived_day_buckets"
            / "formal_derived_day_buckets_v1"
            / window.output_token
        )
        selected_fragments = [
            fragment_kinds[kind] for kind in included
        ]
        for day in calibration_dates:
            manifest = bucket_root / f"date={day}" / "manifest.json"
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(
                json.dumps(
                    {
                        "metadata": {
                            "kinds": selected_fragments,
                            "entries": {
                                kind: {"000001": {}} for kind in selected_fragments
                            },
                        }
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
    active_count = len(active)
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
                "expected": active_count,
                "generated": active_count,
                "executed": active_count,
                "failed": 0,
                "excluded": len(selection.excluded_records),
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


def test_runtime_bundle_handoff_is_verified_without_rewriting_v2(
    tmp_path: Path,
) -> None:
    control = _load_control()
    revision = "a" * 40
    source_revision = "b" * 40
    source_run_id = "open3m_five_day_kernel_calibration_fixture"
    source_run_root = tmp_path / source_run_id
    source_root = source_run_root / "algobench"
    source_liquidity = source_root / "calibration" / "liquidity"
    source_liquidity.mkdir(parents=True)
    liquidity_manifest = source_liquidity / "MANIFEST.json"
    liquidity_manifest.write_text("liquidity\n", encoding="utf-8")
    source_reference = tmp_path / "shared-reference"
    source_reference.mkdir()
    reference_manifest = source_reference / "manifest.md"
    reference_manifest.write_text("reference\n", encoding="utf-8")
    frozen_parameters_root = tmp_path / "frozen-parameters"
    frozen_parameters_root.mkdir()
    frozen_parameters = frozen_parameters_root / "parameters.yaml"
    frozen_parameters.write_text("frozen: true\n", encoding="utf-8")

    output_root = tmp_path / "target" / "algobench"
    liquidity_link = output_root / "calibration" / "liquidity"
    liquidity_link.parent.mkdir(parents=True)
    reference_link = output_root / "anchors" / "raw" / "reference"
    reference_link.parent.mkdir(parents=True)
    try:
        liquidity_link.symlink_to(source_liquidity, target_is_directory=True)
        reference_link.symlink_to(source_reference, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")

    runtime_root = tmp_path / "runtime-bundle"
    runtime_files = []
    relative_paths = [
        Path(
            "hist_baselines/hist_baseline_v1/"
            "win_0930_0933/frozen/MANIFEST.json"
        ),
        Path("calibration/theta.yaml"),
        Path("calibration/kernel_scales.json"),
        Path("calibration/fixed_candidate_policy.json"),
        Path("calibration/fixed_candidate_policy.md"),
    ]
    for index, relative in enumerate(relative_paths):
        artifact = runtime_root / relative
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(f"fixture-{index}\n", encoding="utf-8")
        runtime_files.append(
            {
                "relative_path": relative.as_posix(),
                "bytes": artifact.stat().st_size,
                "sha256": _sha256(artifact),
            }
        )
    runtime_manifest = runtime_root / "RUNTIME_BUNDLE.json"
    runtime_manifest.write_text(
        json.dumps(
            {
                "schema_version": "formal_response_runtime_bundle_v1",
                "status": "complete",
                "target_revision": revision,
                "source_run_id": source_run_id,
                "source_revision": source_revision,
                "source_output_root": str(source_root.resolve()),
                "pending_parameter_set_count": 0,
                "pending_calibration_specification_count": 0,
                "runtime_file_count": len(runtime_files),
                "runtime_bytes": sum(row["bytes"] for row in runtime_files),
                "runtime_files": runtime_files,
                "source_frozen_parameters": {
                    "path": str(frozen_parameters.resolve()),
                    "sha256": _sha256(frozen_parameters),
                },
                "source_liquidity_artifacts": [
                    {
                        "path": str(liquidity_manifest.resolve()),
                        "bytes": liquidity_manifest.stat().st_size,
                        "sha256": _sha256(liquidity_manifest),
                    }
                ],
                "source_reference": {
                    "resolved_path": str(source_reference.resolve()),
                    "artifacts": [
                        {
                            "path": str(reference_manifest.resolve()),
                            "bytes": reference_manifest.stat().st_size,
                            "sha256": _sha256(reference_manifest),
                        }
                    ],
                },
                "baseline_manifest": {
                    "relative_path": relative_paths[0].as_posix(),
                    "sha256": runtime_files[0]["sha256"],
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    target_baseline = (
        output_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_0933"
        / "frozen"
    )
    target_baseline.parent.mkdir(parents=True)
    target_runtime_manifest = output_root / "RUNTIME_BUNDLE.json"
    try:
        target_baseline.symlink_to(
            (runtime_root / relative_paths[0]).parent,
            target_is_directory=True,
        )
        target_runtime_manifest.symlink_to(runtime_manifest)
    except OSError as exc:
        pytest.skip(f"runtime symlinks are unavailable: {exc}")

    source_run_root.mkdir(exist_ok=True)
    (source_run_root / "RUN_MANIFEST.json").write_text(
        json.dumps(
            {
                "task": "five_day_kernel_calibration",
                "business_revision": source_revision,
                "output_root": str(source_run_root.resolve()),
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    (source_run_root / "SERVER_TASK_RESULT.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "task": "five_day_kernel_calibration",
                "revision": source_revision,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    guard_manifest = tmp_path / "guard.json"
    guard_manifest.write_text(
        json.dumps(
            {
                "git_revision": source_revision,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "watchdog": {"triggered": False},
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    pointer = source_run_root / "guards" / "formal.manifest_path"
    pointer.parent.mkdir()
    pointer.write_text(f"{guard_manifest.resolve()}\n", encoding="utf-8")

    handoff_path = output_root / "CALIBRATION_HANDOFF.json"
    handoff = {
        "schema_version": "intraday_calibration_handoff_v2",
        "status": "complete",
        "revision": revision,
        "return_labels_read": False,
        "imports": {
            "window_id": "open3m_v1",
            "window_token": "win_0930_0933",
            "runtime_bundle": str(runtime_root.resolve()),
            "runtime_manifest_sha256": _sha256(runtime_manifest),
        },
        "source": {
            "run_id": source_run_id,
            "revision": source_revision,
            "output_root": str(source_root.resolve()),
        },
        "frozen_parameters_root": str(frozen_parameters_root.resolve()),
        "frozen_parameter_sha256": _sha256(frozen_parameters),
        "interday_calibration_artifacts": {"imported": False},
    }
    handoff_path.write_text(
        json.dumps(handoff, sort_keys=True),
        encoding="utf-8",
    )

    evidence = control.calibration_handoff_evidence(
        INTRADAY_STUDY_CONFIG,
        output_root,
        revision=revision,
    )

    assert evidence["status"] == "complete"
    assert evidence["handoff_schema_version"] == "intraday_calibration_handoff_v2"
    assert evidence["source_calibration_natural_completion"] is True
    assert evidence["runtime_manifest"]["artifact_count"] == 5

    (runtime_root / relative_paths[-1]).write_text(
        "tampered\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="runtime-bundle artifact mismatch"):
        control.calibration_handoff_evidence(
            INTRADAY_STUDY_CONFIG,
            output_root,
            revision=revision,
        )


def test_interval_reference_publication_accepts_only_bound_immutable_seed(
    tmp_path: Path,
) -> None:
    control = _load_control()
    source_output = tmp_path / "source" / "algobench"
    source_reference = source_output / "anchors" / "raw" / "reference"
    source_reference.mkdir(parents=True)
    (source_reference / "manifest.md").write_text(
        "immutable\n", encoding="utf-8"
    )
    output_root = tmp_path / "target" / "algobench"
    target_reference = output_root / "anchors" / "raw" / "reference"
    target_reference.parent.mkdir(parents=True)
    try:
        target_reference.symlink_to(
            source_reference.resolve(), target_is_directory=True
        )
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")
    seed_path = output_root / "REFERENCE_SEED_IMPORT.json"
    seed = {
        "schema_version": "intraday-reference-seed-import-v1",
        "status": "complete",
        "publication_mode": "absolute_symlink_no_clobber",
        "source_output_root": str(source_output.resolve()),
        "target_output_root": str(output_root.resolve()),
        "coverage": {
            "requested_start": "2025-01-02",
            "requested_end": "2026-07-31",
        },
        "links": [
            {
                "kind": "directory",
                "source": str(source_reference.resolve()),
                "target": str(target_reference),
                "target_is_absolute_symlink": True,
            }
        ],
    }
    seed_path.write_text(json.dumps(seed), encoding="utf-8")
    declaration = {
        "mode": "immutable_completed_interval_reference_seed",
        "root": str(source_reference.resolve()),
        "latest_complete_date": "2026-07-31",
        "reference_seed_import": {
            "path": str(seed_path),
            "sha256": _sha256(seed_path),
            "source_output_root": str(source_output.resolve()),
            "publication_mode": "absolute_symlink_no_clobber",
        },
    }
    evidence = control._interval_reference_publication_contract(
        declaration=declaration,
        target_reference=target_reference,
        output_root=output_root,
    )
    assert evidence == {
        "mode": "immutable_completed_interval_reference_seed",
        "expected_guard_script": (
            "scripts/import_intraday_reference_seed.py"
        ),
        "reference_seed_import": {
            "path": str(seed_path.resolve()),
            "sha256": _sha256(seed_path),
            "source_output_root": str(source_output.resolve()),
            "publication_mode": "absolute_symlink_no_clobber",
        },
        "source_artifacts_immutable": True,
    }
    declaration["reference_seed_import"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="immutable reference seed"):
        control._interval_reference_publication_contract(
            declaration=declaration,
            target_reference=target_reference,
            output_root=output_root,
        )


def _write_runtime_bundle_historical_calibration(
    output_root: Path,
) -> tuple[Path, list[Path]]:
    study = load_formal_study(INTRADAY_STUDY_CONFIG)
    specs = load_formal_evaluation_specs(study.evaluation_config)
    window = specs.factor_windows["open3m_v1"]
    included = ("activity",)
    excluded = ("cancel_intensity", "lifetime", "response_latency")
    kind_status = baseline_kind_statuses(included)

    observation_root = (
        output_root
        / "calibration"
        / window.window_id
        / "historical"
        / "observations"
    )
    observation_root.mkdir(parents=True)
    observation = observation_root / "activity.parquet"
    pd.DataFrame({"fixture": ["activity"]}).to_parquet(
        observation, index=False
    )
    (observation_root / "MANIFEST.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "baseline_kinds": list(included),
                "excluded_baseline_kinds": list(excluded),
                "baseline_kind_status": kind_status,
                "tables": {
                    "activity": {
                        "path": observation.name,
                        "row_count": 1,
                        "sha256": _sha256(observation),
                    }
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    frozen_root = (
        output_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / window.output_token
        / "frozen"
    )
    frozen_root.mkdir(parents=True)
    baseline = frozen_root / "activity.parquet"
    references = frozen_root / "activity_size_references.parquet"
    pd.DataFrame({"fallback_level": [1]}).to_parquet(
        baseline, index=False
    )
    pd.DataFrame({"fixture": ["activity"]}).to_parquet(
        references, index=False
    )
    (frozen_root / "MANIFEST.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "baseline_kinds": list(included),
                "excluded_baseline_kinds": list(excluded),
                "baseline_kind_status": kind_status,
                "tables": {
                    "activity": {
                        "baseline_file": baseline.name,
                        "baseline_sha256": _sha256(baseline),
                        "baseline_rows": 1,
                        "size_reference_file": references.name,
                        "size_reference_sha256": _sha256(references),
                        "size_reference_rows": 1,
                    }
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    dates = [
        day.date().isoformat()
        for day in pd.date_range(
            study.calibration.start, study.calibration.end, freq="D"
        )
    ]
    source_root = output_root.parent / "source-calibration" / "algobench"
    source_manifests: list[Path] = []
    declared_days = []
    for day in dates:
        manifest = (
            source_root
            / "derived_day_buckets"
            / "formal_derived_day_buckets_v1"
            / window.output_token
            / f"date={day}"
            / "manifest.json"
        )
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps(
                {
                    "metadata": {
                        "kinds": [
                            "calibration_sufficient",
                            "gate_calibration_candidates",
                            "hist_activity_observations",
                        ],
                        "entries": {
                            "calibration_sufficient": {},
                            "gate_calibration_candidates": {},
                            "hist_activity_observations": {},
                        },
                    }
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        source_manifests.append(manifest)
        declared_days.append(
            {
                "date": day,
                "manifest_path": str(manifest.resolve()),
                "manifest_sha256": _sha256(manifest),
                "selected_component_kinds": [
                    "calibration_sufficient",
                    "hist_activity_observations",
                ],
            }
        )

    runtime_manifest = output_root / "RUNTIME_BUNDLE.json"
    runtime_manifest.write_text(
        json.dumps(
            {
                "schema_version": "formal_response_runtime_bundle_v1",
                "status": "complete",
                "contains_derived_day_buckets": False,
                "copied_source_day_bucket_files": 0,
                "factor_window_id": window.window_id,
                "factor_window_token": window.output_token,
                "required_baseline_kinds": list(included),
                "source_output_root": str(source_root.resolve()),
                "source_dates": dates,
                "source_day_manifests": declared_days,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return runtime_manifest, source_manifests


def test_runtime_bundle_historical_calibration_uses_declared_source_manifests(
    tmp_path: Path,
) -> None:
    control = _load_control()
    output_root = tmp_path / "target" / "algobench"
    _, source_manifests = _write_runtime_bundle_historical_calibration(
        output_root
    )

    evidence = control.historical_calibration_evidence(
        INTRADAY_STUDY_CONFIG,
        output_root,
    )

    window = evidence["windows"]["open3m_v1"]
    assert window["day_bucket_source"] == "runtime_bundle_source_manifests"
    assert len(window["day_bucket_dates"]) == 5
    assert len(window["declared_day_bucket_manifests"]) == 5

    original = source_manifests[0].read_text(encoding="utf-8")
    source_manifests[0].write_text("tampered\n", encoding="utf-8")
    with pytest.raises(
        ValueError,
        match="runtime-bundle historical day-bucket identity mismatch",
    ):
        control.historical_calibration_evidence(
            INTRADAY_STUDY_CONFIG,
            output_root,
        )

    source_manifests[0].write_text(original, encoding="utf-8")
    partial = (
        output_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_0933"
        / "date=2026-03-23"
        / "manifest.json"
    )
    partial.parent.mkdir(parents=True)
    partial.write_text(original, encoding="utf-8")
    with pytest.raises(
        ValueError,
        match="historical day-bucket date inventory mismatch",
    ):
        control.historical_calibration_evidence(
            INTRADAY_STUDY_CONFIG,
            output_root,
        )


def test_intraday_validation_path_has_one_exact_feasibility_contract(
    tmp_path: Path,
) -> None:
    control = _load_control()
    output_root = tmp_path / "formal-run" / "algobench"
    output_root.mkdir(parents=True)
    run_root_validation = output_root.parent / "INTRADAY_VALIDATION.json"
    run_root_validation.write_text("{}\n", encoding="utf-8")

    path, contract = control._resolve_intraday_validation_path(output_root)

    assert path == run_root_validation
    assert contract == "feasibility_run_root_for_algobench_output"

    primary = output_root / "INTRADAY_VALIDATION.json"
    primary.write_text("{}\n", encoding="utf-8")
    with pytest.raises(
        ValueError,
        match="intraday validation evidence path is missing or ambiguous",
    ):
        control._resolve_intraday_validation_path(output_root)

    run_root_validation.unlink()
    path, contract = control._resolve_intraday_validation_path(output_root)
    assert path == primary
    assert contract == "algobench_output_root"

    unrelated_root = tmp_path / "not-algobench"
    unrelated_root.mkdir()
    primary.unlink()
    run_root_validation.write_text("{}\n", encoding="utf-8")
    with pytest.raises(
        ValueError,
        match="intraday validation evidence path is missing or ambiguous",
    ):
        control._resolve_intraday_validation_path(unrelated_root)


def _guard_names(revision: str, days: tuple[str, ...]) -> set[str]:
    short = revision[:8]
    names = {
        f"q2_l1_turnover_{short}",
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
    _write_historical_calibration(output_root)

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
    assert result["validations"]["notebooks"]["executed"] == 165
    assert result["validations"]["study_exclusions"]["excluded_records"] == 12
    assert result["validations"]["historical_calibration"][
        "response_observations_generated"
    ] is False
    assert result["validations"]["historical_calibration"][
        "response_latency_baseline_generated"
    ] is False
    assert result["validations"]["fallback_distribution"][
        "fallback_level_counts"
    ] == {"1": 3, "2": 1, "6": 1}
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
    _write_historical_calibration(output_root)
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
    payload["executed"] = 173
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
