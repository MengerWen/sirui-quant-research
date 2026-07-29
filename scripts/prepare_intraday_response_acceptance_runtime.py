#!/usr/bin/env python3
"""Prepare the minimal frozen runtime used by response acceptance runs.

The calibration study is read-only.  This command reads only committed
calibration-sufficient and active historical-observation components, builds a
fresh local runtime, then publishes only frozen parameters and frozen
historical baselines to the requested runtime bundle root.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Mapping, Sequence
from uuid import uuid4

import pandas as pd
import yaml


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
SCRIPTS_ROOT = REPO_ROOT / "scripts"
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, ALGOBENCH_SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

import build_hist_baselines  # noqa: E402
import build_hist_observations  # noqa: E402
import calibrate_kernel_scales  # noqa: E402

from algobench.formal_artifact_commit import COMMIT_SCHEMA_VERSION  # noqa: E402
from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION  # noqa: E402
from algobench.formal_derived_fragments import (  # noqa: E402
    CALIBRATION_KIND,
    HIST_OBSERVATION_FRAME_TO_KIND,
)
from algobench.formal_engine import (  # noqa: E402
    PreregisterCatalog,
    load_frozen_gate_bundle,
    required_historical_baseline_kinds,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_scorers import build_formal_scorer_registry  # noqa: E402
from algobench.formal_study import (  # noqa: E402
    EXPECTED_EVALUATIONS,
    INTRADAY_ONLY_EVALUATIONS,
    load_formal_study,
)
from algobench.historical_baselines import (  # noqa: E402
    _load_frozen_hist_baseline_store,
)
from algobench.paths import (  # noqa: E402
    hist_baseline_frozen_manifest_path,
    hist_baseline_frozen_root,
)


SCHEMA_VERSION = "formal_response_runtime_bundle_v1"
WINDOW_ID = "open3m_v1"
WINDOW_TOKEN = "win_0930_0933"
RUNTIME_MANIFEST_NAME = "RUNTIME_BUNDLE.json"
PARAMETER_RELATIVE_ROOT = Path(
    "calibration/open3m_v1/parameters"
)
BASELINE_RELATIVE_ROOT = Path(
    "hist_baselines/hist_baseline_v1/win_0930_0933/frozen"
)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _load_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _path_record(path: Path, *, root: Path) -> dict[str, object]:
    return {
        "path": str(path),
        "relative_path": path.relative_to(root).as_posix(),
        "bytes": int(path.stat().st_size),
        "sha256": file_sha256(path),
    }


def _guard_evidence(
    source_root: Path,
    *,
    source_run_id: str,
    source_revision: str,
) -> tuple[dict[str, object], tuple[Path, ...]]:
    run_root = source_root / "reports" / "study_runs" / source_run_id
    pointer = (
        run_root
        / "guards"
        / f"q2_calibration_panel_{source_revision[:8]}.manifest_path"
    )
    if not pointer.is_file():
        raise FileNotFoundError(pointer)
    manifest = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
    if not manifest.is_file():
        raise FileNotFoundError(manifest)
    payload = _load_json(manifest)
    watchdog = payload.get("watchdog")
    if (
        payload.get("git_revision") != source_revision
        or payload.get("exit_code") != 0
        or payload.get("termination_reason") is not None
        or payload.get("guard_error") not in (None, "")
        or not isinstance(watchdog, Mapping)
        or watchdog.get("triggered") is not False
    ):
        raise ValueError("source calibration guard did not finish naturally")
    return (
        {
            "pointer": str(pointer),
            "pointer_sha256": file_sha256(pointer),
            "manifest": str(manifest),
            "manifest_sha256": file_sha256(manifest),
            "exit_code": 0,
            "natural_completion": True,
            "watchdog_triggered": False,
        },
        (pointer, manifest),
    )


def _selected_components(
    day_root: Path,
    *,
    manifest: Mapping[str, object],
    required_fragment_kinds: Sequence[str],
) -> dict[str, Path]:
    if manifest.get("commit_schema_version") != COMMIT_SCHEMA_VERSION:
        raise ValueError(f"unsupported day-bucket commit schema: {day_root}")
    generation_id = str(manifest.get("generation_id", ""))
    if not generation_id or Path(generation_id).name != generation_id:
        raise ValueError(f"invalid day-bucket generation id: {day_root}")
    component_rows = manifest.get("components")
    if not isinstance(component_rows, list):
        raise ValueError(f"day-bucket component inventory is missing: {day_root}")
    selected: dict[str, Path] = {}
    for kind in required_fragment_kinds:
        matching = []
        for row in component_rows:
            if not isinstance(row, Mapping):
                raise ValueError(
                    f"day-bucket component entry must be an object: {day_root}"
                )
            name = str(row.get("name", ""))
            if not name.startswith(f"{kind}__"):
                continue
            relative = Path(str(row.get("relative_path", "")))
            if (
                relative.is_absolute()
                or not relative.parts
                or any(part in {"", ".", ".."} for part in relative.parts)
            ):
                raise ValueError(
                    f"day-bucket component path is unsafe: {day_root}"
                )
            path = (
                day_root / "generations" / generation_id / relative
            ).resolve()
            try:
                path.relative_to(day_root.resolve())
            except ValueError as exc:
                raise ValueError(
                    f"day-bucket component escapes its root: {path}"
                ) from exc
            expected_bytes = row.get("byte_size")
            if (
                not path.is_file()
                or isinstance(expected_bytes, bool)
                or not isinstance(expected_bytes, int)
                or int(path.stat().st_size) != expected_bytes
            ):
                raise ValueError(
                    f"selected day-bucket component is invalid: {path}"
                )
            matching.append((name, path))
        if not matching:
            raise ValueError(
                f"day bucket is missing required component {kind}: {day_root}"
            )
        for name, path in matching:
            selected[name] = path
    return selected


def _validate_source(
    *,
    source_root: Path,
    source_run_id: str,
    source_revision: str,
    study,
    window,
    required_baseline_kinds: Sequence[str],
) -> tuple[dict[str, object], tuple[Path, ...]]:
    identity_path = source_root / "RUN_IDENTITY.json"
    feasibility_result_path = (
        source_root.parent / "INTRADAY_FEASIBILITY_RESULT.json"
    )
    if identity_path.is_file():
        identity = _load_json(identity_path)
        if (
            identity.get("run_id") != source_run_id
            or identity.get("revision") != source_revision
            or Path(str(identity.get("output_root", ""))).resolve()
            != source_root
            or tuple(identity.get("evaluation_ids", ()))
            != EXPECTED_EVALUATIONS
        ):
            raise ValueError("source run identity mismatch")
        source_window = identity.get("factor_windows", {})
        source_window = (
            source_window.get(WINDOW_ID)
            if isinstance(source_window, Mapping)
            else None
        )
        if (
            not isinstance(source_window, Mapping)
            or source_window.get("output_token") != window.output_token
            or source_window.get("spec_hash") != window.spec_hash
        ):
            raise ValueError("source runtime window identity mismatch")
        guard, guard_paths = _guard_evidence(
            source_root,
            source_run_id=source_run_id,
            source_revision=source_revision,
        )
        boundary_path = (
            source_root
            / "reports"
            / "study_runs"
            / source_run_id
            / "evidence"
            / "intraday_scope_boundary.json"
        )
        boundary = _load_json(boundary_path)
        if (
            boundary.get("status") != "complete"
            or boundary.get("reason")
            != "scope_narrowed_to_intraday_only_without_interrupting_calibration"
            or boundary.get("source_run_id") != source_run_id
            or boundary.get("source_revision") != source_revision
            or boundary.get("calibration_natural_completion") is not True
            or not isinstance(boundary.get("old_orchestration"), Mapping)
            or boundary["old_orchestration"].get("next_stage_started")
            is not False
        ):
            raise ValueError(
                "source calibration scope-boundary evidence mismatch"
            )
    else:
        identity_path = feasibility_result_path
        identity = _load_json(identity_path)
        run_manifest_path = source_root.parent / "RUN_MANIFEST.json"
        run_manifest = _load_json(run_manifest_path)
        guard = identity.get("guard")
        no_label = identity.get("no_label_audit")
        run_contract = identity.get("run_contract")
        if (
            identity.get("task") != "five_day_kernel_calibration"
            or identity.get("status") != "completed"
            or identity.get("business_status") != "completed"
            or identity.get("acceptance_status") != "passed"
            or identity.get("business_revision") != source_revision
            or identity.get("start") != "2026-03-23"
            or identity.get("end") != "2026-03-27"
            or source_run_id != source_root.parent.name
            or not isinstance(no_label, Mapping)
            or no_label.get("confirmed") is not True
            or not isinstance(run_contract, Mapping)
            or run_contract.get("factor_window_id") != WINDOW_ID
            or run_contract.get("pair_schema") != "pair_candidates_v5"
            or not isinstance(guard, Mapping)
            or guard.get("exit_code") != 0
            or run_manifest.get("business_revision") != source_revision
            or Path(str(run_manifest.get("output_root", ""))).resolve()
            != source_root.parent
        ):
            raise ValueError("source feasibility calibration identity mismatch")
        guard_paths = (run_manifest_path, feasibility_result_path)
        boundary_path = feasibility_result_path
        boundary = {
            "status": "complete",
            "reason": (
                "scope_narrowed_to_intraday_only_without_interrupting_calibration"
            ),
            "source_run_id": source_run_id,
            "source_revision": source_revision,
            "calibration_natural_completion": True,
            "old_orchestration": {"next_stage_started": False},
        }
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(
            study.calibration.start,
            study.calibration.end,
            freq="D",
        )
    )
    window_root = (
        source_root
        / "derived_day_buckets"
        / DAY_BUCKET_SCHEMA_VERSION
        / window.output_token
    )
    observed_dates = tuple(
        path.name.removeprefix("date=")
        for path in sorted(window_root.glob("date=*"))
        if path.is_dir()
    )
    if observed_dates != expected_dates:
        raise ValueError(
            "source intraday calibration coverage mismatch: "
            f"expected {expected_dates}, found {observed_dates}"
        )
    required_fragment_kinds = (
        CALIBRATION_KIND,
        *(
            HIST_OBSERVATION_FRAME_TO_KIND[kind]
            for kind in required_baseline_kinds
        ),
    )
    day_records: list[dict[str, object]] = []
    tracked_paths: list[Path] = [
        identity_path,
        boundary_path,
        *guard_paths,
    ]
    for day in expected_dates:
        day_root = window_root / f"date={day}"
        manifest_path = day_root / "manifest.json"
        manifest = _load_json(manifest_path)
        metadata = manifest.get("metadata")
        if (
            manifest.get("artifact_schema_version")
            != DAY_BUCKET_SCHEMA_VERSION
            or not isinstance(metadata, Mapping)
            or metadata.get("date") != day
            or metadata.get("factor_window_id") != window.window_id
            or metadata.get("factor_window_token") != window.output_token
            or metadata.get("factor_window_spec_hash") != window.spec_hash
            or metadata.get("return_labels_read") is not False
            or metadata.get("contains_raw_l2_rows") is not False
        ):
            raise ValueError(f"source day-bucket contract mismatch: {day}")
        components = _selected_components(
            day_root,
            manifest=manifest,
            required_fragment_kinds=required_fragment_kinds,
        )
        component_records = [
            {
                "component_name": name,
                "path": str(path),
                "relative_path": path.relative_to(source_root).as_posix(),
                "bytes": int(path.stat().st_size),
            }
            for name, path in sorted(components.items())
        ]
        day_records.append(
            {
                "date": day,
                "manifest_path": str(manifest_path),
                "manifest_sha256": file_sha256(manifest_path),
                "selected_component_kinds": list(required_fragment_kinds),
                "selected_components": component_records,
            }
        )
        tracked_paths.append(manifest_path)
        tracked_paths.extend(components.values())
    liquidity_root = source_root / "calibration" / "liquidity"
    liquidity_paths = (
        liquidity_root / "liquidity_group_2026q2_calibweek_v1.parquet",
        liquidity_root / "liquidity_group_2026q2_dates_v1.parquet",
        liquidity_root / "MANIFEST.json",
    )
    for path in liquidity_paths:
        if not path.is_file():
            raise FileNotFoundError(path)
    tracked_paths.extend(liquidity_paths)
    reference_root = source_root / "anchors" / "raw" / "reference"
    if not reference_root.is_dir():
        raise FileNotFoundError(reference_root)
    reference_paths = tuple(
        reference_root / name
        for name in ("manifest.md", "batch_manifest.jsonl", "preflight.parquet")
    )
    for path in reference_paths:
        if not path.is_file():
            raise FileNotFoundError(path)
    tracked_paths.extend(reference_paths)
    evidence = {
        "source_identity_path": str(identity_path),
        "source_identity_sha256": file_sha256(identity_path),
        "guard": guard,
        "scope_boundary_path": str(boundary_path),
        "scope_boundary_sha256": file_sha256(boundary_path),
        "source_dates": list(expected_dates),
        "source_day_manifests": day_records,
        "source_liquidity_artifacts": [
            _path_record(path, root=source_root) for path in liquidity_paths
        ],
        "source_reference": {
            "path": str(reference_root),
            "resolved_path": str(reference_root.resolve()),
            "artifacts": [
                _path_record(path, root=source_root)
                for path in reference_paths
            ],
        },
        "source_window_root": str(window_root),
    }
    return evidence, tuple(dict.fromkeys(tracked_paths))


def _run_parameter_build(
    *,
    source_window_root: Path,
    local_root: Path,
    study_config: Path,
    evaluation_config: Path,
    registry: Path,
    target_revision: str,
    window,
    frozen_parameters_path: Path | None = None,
    **_kwargs,
) -> None:
    if frozen_parameters_path is not None:
        source = Path(frozen_parameters_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        source_document = yaml.safe_load(source.read_text(encoding="utf-8"))
        if not isinstance(source_document, Mapping):
            raise ValueError("frozen parameter bundle must be a mapping")
        study_document = yaml.safe_load(
            Path(study_config).read_text(encoding="utf-8")
        )
        if not isinstance(study_document, Mapping):
            raise ValueError("study config must be a mapping")
        binding = study_document.get("frozen_parameter_binding")
        if not isinstance(binding, Mapping):
            raise ValueError(
                "study config is missing frozen_parameter_binding"
            )
        bundle = load_frozen_gate_bundle(
            source,
            window_spec=window,
        )
        provenance = source_document.get("provenance")
        if not isinstance(provenance, Mapping):
            raise ValueError("frozen parameter provenance is missing")
        expected_binding = {
            "schema_version": "intraday_fixed_candidate_policy_binding_v1",
            "status": "frozen",
            "calibration_revision": source_document.get(
                "calibration_business_revision"
            ),
            "quantity_gate_fraction": (
                bundle.gate.quantity_gate_fraction
            ),
            "ordinary_price_hard_gate": False,
            "price_semantics_version": (
                "continuous_price_no_hard_gate_v1"
            ),
            "candidate_policy_hash": source_document.get(
                "candidate_policy_hash"
            ),
            "fixed_policy_report_sha256": provenance.get(
                "fixed_policy_report_sha256"
            ),
            "kernel_scale_report_sha256": provenance.get(
                "kernel_scale_report_sha256"
            ),
            "candidate_hash": bundle.candidate_hash,
            "frozen_parameters_sha256": file_sha256(source),
            "bundle_sha256": bundle.bundle_sha256,
        }
        mismatches = {
            key: (expected, binding.get(key))
            for key, expected in expected_binding.items()
            if binding.get(key) != expected
        }
        if mismatches:
            raise ValueError(
                "frozen parameter binding mismatch: "
                f"{mismatches}"
            )
        PreregisterCatalog.from_path(
            registry,
            frozen_parameters_path=source,
            window_spec=window,
        )
        root = local_root / PARAMETER_RELATIVE_ROOT
        root.mkdir(parents=True)
        target = root / "params_frozen.yaml"
        shutil.copyfile(source, target)
        target.chmod(0o444)
        manifest = {
            "schema_version": "formal_runtime_parameter_manifest_v2",
            "status": "complete",
            "revision": target_revision,
            "return_labels_read": False,
            "placebo_read": False,
            "factor_window_id": window.window_id,
            "factor_window_token": window.output_token,
            "factor_window_spec_hash": window.spec_hash,
            "source_frozen_parameters": {
                "path": str(source),
                "sha256": file_sha256(source),
                "bundle_content_sha256": bundle.bundle_sha256,
                "calibration_revision": source_document.get("revision"),
                "candidate_hash": bundle.candidate_hash,
            },
            "files": {
                target.name: {
                    "bytes": int(target.stat().st_size),
                    "sha256": file_sha256(target),
                }
            },
        }
        _atomic_write_json(root / "PARAMETER_MANIFEST.json", manifest)
        return
    exit_code = calibrate_kernel_scales.main(
        [
            "--candidate-root",
            str(source_window_root),
            "--output-root",
            str(local_root),
            "--evaluation-config",
            str(evaluation_config),
            "--window-id",
            window.window_id,
            "--registry",
            str(registry),
            "--revision",
            target_revision,
        ]
    )
    if exit_code != 0:
        raise RuntimeError("frozen parameter preparation failed")


def _run_hist_observation_build(
    *,
    source_root: Path,
    local_root: Path,
    evaluation_config: Path,
    registry: Path,
    window,
    source_revision: str,
    **_kwargs,
) -> None:
    liquidity_path = (
        source_root
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_calibweek_v1.parquet"
    )
    exit_code = build_hist_observations.main(
        [
            "--source-output-root",
            str(source_root),
            "--output-root",
            str(local_root),
            "--evaluation-config",
            str(evaluation_config),
            "--window-id",
            window.window_id,
            "--liquidity-membership",
            str(liquidity_path),
            "--source-revision",
            source_revision,
            "--registry",
            str(registry),
        ]
    )
    if exit_code != 0:
        raise RuntimeError("historical observation preparation failed")


def _run_baseline_build(
    *,
    local_root: Path,
    study_config: Path,
    evaluation_config: Path,
    window,
    **_kwargs,
) -> None:
    exit_code = build_hist_baselines.main(
        [
            "--output-root",
            str(local_root),
            "--evaluation-config",
            str(evaluation_config),
            "--study-config",
            str(study_config),
            "--window-id",
            window.window_id,
        ]
    )
    if exit_code != 0:
        raise RuntimeError("frozen historical baseline preparation failed")


def _validate_runtime_artifacts(
    local_root: Path,
    *,
    window,
    registry: Path,
    required_kinds: Sequence[str],
    target_revision: str,
) -> dict[str, object]:
    parameter_root = local_root / PARAMETER_RELATIVE_ROOT
    parameter = parameter_root / "params_frozen.yaml"
    parameter_manifest = parameter_root / "PARAMETER_MANIFEST.json"
    catalog = PreregisterCatalog.from_path(
        registry,
        frozen_parameters_path=parameter,
        window_spec=window,
    )
    pending = sum(
        1 for specification in catalog.specifications
        if specification.pending_calibration
    )
    if pending:
        raise ValueError(
            f"runtime has pending calibration specifications: {pending}"
        )
    parameter_payload = _load_json(parameter_manifest)
    if (
        parameter_payload.get("status") != "complete"
        or parameter_payload.get("revision") != target_revision
    ):
        raise ValueError("runtime parameter manifest identity mismatch")
    frames, _references = _load_frozen_hist_baseline_store(
        str(local_root),
        window.window_id,
        window.output_token,
        window.spec_hash,
    )
    if set(frames) != set(required_kinds):
        raise ValueError(
            "runtime frozen baseline kind mismatch: "
            f"expected {tuple(required_kinds)}, found {tuple(sorted(frames))}"
        )
    baseline_manifest = hist_baseline_frozen_manifest_path(
        local_root,
        window_token=window.output_token,
    )
    return {
        "pending_parameter_set_count": pending,
        "required_baseline_kinds": list(required_kinds),
        "parameter_manifest_path": parameter_manifest,
        "parameter_manifest_sha256": file_sha256(parameter_manifest),
        "params_frozen_path": parameter,
        "params_frozen_sha256": file_sha256(parameter),
        "baseline_manifest_path": baseline_manifest,
        "baseline_manifest_sha256": file_sha256(baseline_manifest),
    }


def _remove_observation_intermediates(local_root: Path, *, window) -> None:
    observation_root = (
        local_root
        / "calibration"
        / window.window_id
        / "historical"
        / "observations"
    ).resolve()
    expected_parent = (
        local_root / "calibration" / window.window_id / "historical"
    ).resolve()
    if observation_root.parent != expected_parent:
        raise ValueError("historical observation cleanup path mismatch")
    if observation_root.exists():
        shutil.rmtree(observation_root)
    if expected_parent.is_dir() and not any(expected_parent.iterdir()):
        expected_parent.rmdir()


def _runtime_file_inventory(root: Path) -> list[dict[str, object]]:
    allowed_roots = (
        (root / PARAMETER_RELATIVE_ROOT).resolve(),
        (root / BASELINE_RELATIVE_ROOT).resolve(),
    )
    rows: list[dict[str, object]] = []
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        if path.name == RUNTIME_MANIFEST_NAME and path.parent == root:
            continue
        resolved = path.resolve()
        if not any(
            resolved == allowed or allowed in resolved.parents
            for allowed in allowed_roots
        ):
            raise ValueError(f"runtime contains a forbidden file: {path}")
        rows.append(_path_record(path, root=root))
    if not rows:
        raise ValueError("runtime file inventory is empty")
    return rows


def _publish_runtime_files(
    *,
    local_root: Path,
    runtime_root: Path,
    inventory: Sequence[Mapping[str, object]],
) -> None:
    runtime_root.mkdir(parents=True)
    for row in inventory:
        relative = Path(str(row["relative_path"]))
        source = local_root / relative
        target = runtime_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if (
            int(target.stat().st_size) != int(row["bytes"])
            or file_sha256(target) != row["sha256"]
        ):
            raise RuntimeError(f"runtime publish verification failed: {target}")


def prepare_runtime_bundle(
    *,
    source_output_root: str | Path,
    source_run_id: str,
    source_revision: str,
    target_revision: str,
    local_staging_root: str | Path,
    runtime_bundle_root: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    frozen_parameters_path: str | Path | None = None,
) -> dict[str, object]:
    source_root = Path(source_output_root).expanduser().resolve()
    local_root = Path(local_staging_root).expanduser().resolve()
    runtime_root = Path(runtime_bundle_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    evaluation_path = Path(evaluation_config).expanduser().resolve()
    registry_path = Path(registry).expanduser().resolve()
    frozen_path = (
        Path(frozen_parameters_path).expanduser().resolve()
        if frozen_parameters_path is not None
        else None
    )
    if target_revision != git_revision():
        raise ValueError("target revision must match the current checkout")
    if not source_root.is_dir():
        raise FileNotFoundError(source_root)
    if len({source_root, local_root, runtime_root}) != 3:
        raise ValueError("source, local staging, and runtime roots must differ")
    if local_root.exists() or runtime_root.exists():
        raise FileExistsError("runtime roots must be fresh")
    study = load_formal_study(study_path)
    if (
        study.evaluation_ids != INTRADAY_ONLY_EVALUATIONS
        or study.evaluation_config != evaluation_path
        or study.registry != registry_path
    ):
        raise ValueError("runtime study identity mismatch")
    specs = load_formal_evaluation_specs(evaluation_path)
    binding = specs.evaluation(INTRADAY_ONLY_EVALUATIONS[0])
    window = specs.factor_windows[binding.factor_window_id]
    if (window.window_id, window.output_token) != (WINDOW_ID, WINDOW_TOKEN):
        raise ValueError("runtime window identity mismatch")
    catalog = PreregisterCatalog.from_path(
        registry_path,
        frozen_parameters_path=None,
    )
    required_kinds = required_historical_baseline_kinds(
        catalog,
        build_formal_scorer_registry(),
    )
    source_evidence, tracked_source_paths = _validate_source(
        source_root=source_root,
        source_run_id=source_run_id,
        source_revision=source_revision,
        study=study,
        window=window,
        required_baseline_kinds=required_kinds,
    )
    if frozen_path is not None:
        if not frozen_path.is_file():
            raise FileNotFoundError(frozen_path)
        tracked_source_paths = (*tracked_source_paths, frozen_path)
    source_hashes_before = {
        str(path): file_sha256(path) for path in tracked_source_paths
    }
    local_root.mkdir(parents=True)
    source_window_root = Path(
        str(source_evidence["source_window_root"])
    )
    build_kwargs = {
        "source_root": source_root,
        "source_window_root": source_window_root,
        "local_root": local_root,
        "study_config": study_path,
        "evaluation_config": evaluation_path,
        "registry": registry_path,
        "target_revision": target_revision,
        "source_revision": source_revision,
        "window": window,
        "required_kinds": required_kinds,
        "frozen_parameters_path": frozen_path,
    }
    _run_parameter_build(**build_kwargs)
    _run_hist_observation_build(**build_kwargs)
    _run_baseline_build(**build_kwargs)
    runtime_validation = _validate_runtime_artifacts(
        local_root,
        window=window,
        registry=registry_path,
        required_kinds=required_kinds,
        target_revision=target_revision,
    )
    _remove_observation_intermediates(local_root, window=window)
    inventory = _runtime_file_inventory(local_root)
    source_hashes_after = {
        str(path): file_sha256(path) for path in tracked_source_paths
    }
    if source_hashes_after != source_hashes_before:
        raise RuntimeError("source calibration artifacts changed during preparation")
    _publish_runtime_files(
        local_root=local_root,
        runtime_root=runtime_root,
        inventory=inventory,
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_run_id": source_run_id,
        "source_revision": source_revision,
        "source_output_root": str(source_root),
        "target_revision": target_revision,
        "local_staging_root": str(local_root),
        "runtime_bundle_root": str(runtime_root),
        "study_config": str(study_path),
        "study_config_sha256": file_sha256(study_path),
        "evaluation_config": str(evaluation_path),
        "evaluation_config_sha256": file_sha256(evaluation_path),
        "registry": str(registry_path),
        "registry_sha256": file_sha256(registry_path),
        "source_frozen_parameters": (
            {
                "path": str(frozen_path),
                "sha256": file_sha256(frozen_path),
            }
            if frozen_path is not None
            else None
        ),
        "factor_window_id": window.window_id,
        "factor_window_token": window.output_token,
        "factor_window_spec_hash": window.spec_hash,
        "source_dates": source_evidence["source_dates"],
        "source_day_manifests": source_evidence[
            "source_day_manifests"
        ],
        "source_identity": {
            "path": source_evidence["source_identity_path"],
            "sha256": source_evidence["source_identity_sha256"],
        },
        "source_guard": source_evidence["guard"],
        "source_scope_boundary": {
            "path": source_evidence["scope_boundary_path"],
            "sha256": source_evidence["scope_boundary_sha256"],
        },
        "source_liquidity_artifacts": source_evidence[
            "source_liquidity_artifacts"
        ],
        "source_reference": source_evidence["source_reference"],
        "pending_parameter_set_count": runtime_validation[
            "pending_parameter_set_count"
        ],
        "required_baseline_kinds": runtime_validation[
            "required_baseline_kinds"
        ],
        "parameter_manifest": {
            "relative_path": Path(
                runtime_validation["parameter_manifest_path"]
            )
            .relative_to(local_root)
            .as_posix(),
            "sha256": runtime_validation[
                "parameter_manifest_sha256"
            ],
        },
        "params_frozen": {
            "relative_path": Path(
                runtime_validation["params_frozen_path"]
            )
            .relative_to(local_root)
            .as_posix(),
            "sha256": runtime_validation["params_frozen_sha256"],
        },
        "baseline_manifest": {
            "relative_path": Path(
                runtime_validation["baseline_manifest_path"]
            )
            .relative_to(local_root)
            .as_posix(),
            "sha256": runtime_validation[
                "baseline_manifest_sha256"
            ],
        },
        "runtime_files": inventory,
        "runtime_file_count": len(inventory),
        "runtime_bytes": sum(int(row["bytes"]) for row in inventory),
        "pending_calibration_specification_count": 0,
        "contains_raw_l2_rows": False,
        "copied_source_day_bucket_files": 0,
        "contains_derived_day_buckets": False,
    }
    _atomic_write_json(local_root / RUNTIME_MANIFEST_NAME, manifest)
    _atomic_write_json(runtime_root / RUNTIME_MANIFEST_NAME, manifest)
    if file_sha256(local_root / RUNTIME_MANIFEST_NAME) != file_sha256(
        runtime_root / RUNTIME_MANIFEST_NAME
    ):
        raise RuntimeError("runtime manifest publish verification failed")
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--target-revision", required=True)
    parser.add_argument("--local-staging-root", type=Path, required=True)
    parser.add_argument("--runtime-bundle-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--frozen-parameters", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        manifest = prepare_runtime_bundle(
            source_output_root=args.source_output_root,
            source_run_id=args.source_run_id,
            source_revision=args.source_revision,
            target_revision=args.target_revision,
            local_staging_root=args.local_staging_root,
            runtime_bundle_root=args.runtime_bundle_root,
            study_config=args.study_config,
            evaluation_config=args.evaluation_config,
            registry=args.registry,
            frozen_parameters_path=args.frozen_parameters,
        )
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f"response runtime preparation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
