#!/usr/bin/env python3
"""Import only the audited open3m calibration branch into a new Q2 run."""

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

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_artifact_commit import resolve_artifact_components  # noqa: E402
from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    apply_study_exclusions,
    load_preregister_document,
)
from algobench.formal_study import (  # noqa: E402
    EXPECTED_EVALUATIONS,
    INTRADAY_ONLY_EVALUATIONS,
    load_formal_study,
)


SCHEMA_VERSION = "formal-calibration-handoff-v1"
WINDOW_ID = "open3m_v1"
WINDOW_TOKEN = "win_0930_0933"
EXCLUDED_WINDOW_ID = "open1h_v1"
EXCLUDED_WINDOW_TOKEN = "win_0930_1030"
REQUIRED_FRAGMENT_KINDS = frozenset(
    {"calibration_sufficient", "hist_activity_observations"}
)
OMITTED_FRAGMENT_KINDS = frozenset(
    {
        "hist_cancel_observations",
        "hist_lifetime_observations",
        "hist_response_observations",
    }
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


def _guard_evidence(source_root: Path, source_run_id: str, revision: str) -> dict[str, object]:
    run_dir = source_root / "reports" / "study_runs" / source_run_id
    pointer = (
        run_dir
        / "guards"
        / f"q2_calibration_panel_{revision[:8]}.manifest_path"
    )
    if not pointer.is_file():
        raise FileNotFoundError(pointer)
    manifest = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
    payload = _load_json(manifest)
    if payload.get("git_revision") != revision:
        raise ValueError("source calibration guard revision mismatch")
    if payload.get("exit_code") != 0:
        raise ValueError("source calibration did not complete successfully")
    if payload.get("termination_reason") is not None or payload.get(
        "guard_error"
    ) not in (None, ""):
        raise ValueError("source calibration guard did not exit naturally")
    watchdog = payload.get("watchdog")
    if not isinstance(watchdog, Mapping) or watchdog.get("triggered") is not False:
        raise ValueError("source calibration watchdog evidence is invalid")
    return {
        "pointer": str(pointer),
        "pointer_sha256": file_sha256(pointer),
        "manifest": str(manifest),
        "manifest_sha256": file_sha256(manifest),
        "exit_code": 0,
        "termination_reason": None,
        "guard_error": None,
        "natural_completion": True,
    }


def _artifact(
    path: Path,
    *,
    source_root: Path,
    target_relative_root: Path,
    role: str,
    parent_manifest_sha256: str,
) -> dict[str, object]:
    relative = path.relative_to(source_root)
    return {
        "role": role,
        "source_path": str(path),
        "source_relative_path": relative.as_posix(),
        "target_path": str(target_relative_root / relative),
        "byte_size": path.stat().st_size,
        "sha256": file_sha256(path),
        "parent_manifest_sha256": parent_manifest_sha256,
    }


def _bucket_inventory(
    source_root: Path,
    *,
    expected_dates: tuple[str, ...],
    expected_spec_hash: str,
    target_root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    window_root = (
        source_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW_TOKEN
    )
    observed_dates = tuple(
        path.name.removeprefix("date=")
        for path in sorted(
            value
            for value in window_root.glob("date=*")
            if value.is_dir()
        )
    )
    if observed_dates != expected_dates:
        raise ValueError(
            f"source intraday calibration coverage mismatch: {observed_dates}"
        )
    artifacts: list[dict[str, object]] = []
    days: list[dict[str, object]] = []
    target_relative_root = (
        target_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW_TOKEN
    )
    for day in expected_dates:
        day_root = window_root / f"date={day}"
        manifest_path = day_root / "manifest.json"
        manifest = _load_json(manifest_path)
        metadata = manifest.get("metadata")
        if not isinstance(metadata, Mapping):
            raise ValueError(f"source day-bucket metadata is missing: {day}")
        kinds = set(metadata.get("kinds", ()))
        entries = metadata.get("entries")
        if (
            manifest.get("artifact_schema_version")
            != "formal_derived_day_buckets_v1"
            or metadata.get("factor_window_id") != WINDOW_ID
            or metadata.get("factor_window_token") != WINDOW_TOKEN
            or metadata.get("factor_window_spec_hash") != expected_spec_hash
            or metadata.get("contains_raw_l2_rows") is not False
            or not isinstance(entries, Mapping)
            or not REQUIRED_FRAGMENT_KINDS.issubset(kinds)
            or not REQUIRED_FRAGMENT_KINDS.issubset(entries)
            or OMITTED_FRAGMENT_KINDS.intersection(kinds)
            or OMITTED_FRAGMENT_KINDS.intersection(entries)
        ):
            raise ValueError(f"source intraday day-bucket contract mismatch: {day}")
        manifest_hash = file_sha256(manifest_path)
        artifacts.append(
            {
                "role": "day_bucket_manifest",
                "source_path": str(manifest_path),
                "source_relative_path": manifest_path.relative_to(
                    window_root
                ).as_posix(),
                "target_path": str(
                    target_relative_root / manifest_path.relative_to(window_root)
                ),
                "byte_size": manifest_path.stat().st_size,
                "sha256": manifest_hash,
                "parent_manifest_sha256": manifest_hash,
            }
        )
        components = resolve_artifact_components(
            day_root,
            expected_artifact_schema="formal_derived_day_buckets_v1",
        )
        generation_id = str(manifest.get("generation_id", ""))
        committed_marker = (
            day_root / "generations" / generation_id / ".committed"
        )
        allowed_files = {
            manifest_path.resolve(),
            committed_marker.resolve(),
            *(path.resolve() for path in components.values()),
        }
        actual_files = {
            path.resolve()
            for path in day_root.rglob("*")
            if path.is_file()
        }
        if not committed_marker.is_file() or actual_files != allowed_files:
            raise ValueError(
                f"source day-bucket contains uncommitted or untracked files: {day}"
            )
        artifacts.append(
            _artifact(
                committed_marker,
                source_root=window_root,
                target_relative_root=target_relative_root,
                role="day_bucket_committed_marker",
                parent_manifest_sha256=manifest_hash,
            )
        )
        for name, component in sorted(components.items()):
            artifacts.append(
                _artifact(
                    component,
                    source_root=window_root,
                    target_relative_root=target_relative_root,
                    role=f"day_bucket_component:{name}",
                    parent_manifest_sha256=manifest_hash,
                )
            )
        days.append(
            {
                "date": day,
                "manifest_path": str(manifest_path),
                "manifest_sha256": manifest_hash,
                "generation_id": generation_id,
                "component_count": len(components),
                "kinds": sorted(kinds),
            }
        )
    return artifacts, days


def _liquidity_inventory(
    source_root: Path,
    *,
    target_root: Path,
) -> list[dict[str, object]]:
    source = source_root / "calibration" / "liquidity"
    manifest_path = source / "MANIFEST.json"
    turnover_manifest_path = source / "input" / "MANIFEST.json"
    manifest = _load_json(manifest_path)
    turnover_manifest = _load_json(turnover_manifest_path)
    if (
        manifest.get("return_labels_read") is not False
        or manifest.get("source_dataset") != "locked_l1_turnover_rate"
        or turnover_manifest.get("formula")
        != "daily_bar.volume / share_structure.circulation_a"
    ):
        raise ValueError("source L1 turnover/liquidity contract mismatch")
    manifest_hash = file_sha256(manifest_path)
    turnover_manifest_hash = file_sha256(turnover_manifest_path)
    result: list[dict[str, object]] = []
    for path in sorted(value for value in source.rglob("*") if value.is_file()):
        parent_hash = (
            turnover_manifest_hash
            if turnover_manifest_path.parent in path.parents
            or path == turnover_manifest_path
            else manifest_hash
        )
        result.append(
            _artifact(
                path,
                source_root=source,
                target_relative_root=target_root / "calibration" / "liquidity",
                role="liquidity_or_l1_turnover",
                parent_manifest_sha256=parent_hash,
            )
        )
    return result


def _create_directory_symlink(source: Path, target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(source, target_is_directory=True)
    if target.resolve() != source.resolve():
        raise RuntimeError(f"handoff symlink target mismatch: {target}")


def _import_window_dates(
    source_window_root: Path,
    target_window_root: Path,
    expected_dates: Sequence[str],
) -> int:
    """Copy the committed tree under an independent writable window root."""
    if target_window_root.exists() or target_window_root.is_symlink():
        raise FileExistsError(target_window_root)
    target_window_root.mkdir(parents=True)
    imported_files = 0
    for day in expected_dates:
        source_day = source_window_root / f"date={day}"
        target_day = target_window_root / f"date={day}"
        if not source_day.is_dir() or source_day.is_symlink():
            raise ValueError(f"source calibration day must be a real directory: {source_day}")
        target_day.mkdir()
        for source_path in sorted(source_day.rglob("*")):
            relative = source_path.relative_to(source_day)
            target_path = target_day / relative
            if source_path.is_symlink():
                raise ValueError(f"source calibration tree contains a symlink: {source_path}")
            if source_path.is_dir():
                target_path.mkdir()
                continue
            if not source_path.is_file():
                raise ValueError(f"unsupported source calibration artifact: {source_path}")
            shutil.copy2(source_path, target_path)
            source_stat = source_path.stat()
            target_stat = target_path.stat()
            if source_stat.st_size != target_stat.st_size:
                raise RuntimeError(f"calibration copy size mismatch: {target_path}")
            imported_files += 1
    return imported_files


def _shared_reference_evidence(
    source_root: Path,
    target_root: Path,
) -> dict[str, object]:
    relative = Path("anchors") / "raw" / "reference"
    source_link = source_root / relative
    target_link = target_root / relative
    if not source_link.is_symlink() or not target_link.is_symlink():
        raise ValueError("source/target reference caches must be explicit symlinks")
    if source_link.resolve() != target_link.resolve():
        raise ValueError("source/target reference caches resolve differently")
    manifests: list[dict[str, object]] = []
    for name in ("manifest.md", "batch_manifest.jsonl", "preflight.parquet"):
        path = target_link / name
        if not path.is_file():
            raise FileNotFoundError(path)
        manifests.append(
            {
                "name": name,
                "source_path": str(source_link / name),
                "target_path": str(path),
                "resolved_path": str(path.resolve()),
                "byte_size": path.stat().st_size,
                "sha256": file_sha256(path),
            }
        )
    return {
        "logical_artifact": "validated_l1_reference_cache",
        "source_link": str(source_link),
        "target_link": str(target_link),
        "resolved_root": str(target_link.resolve()),
        "manifest_artifacts": manifests,
    }


def build_handoff(
    *,
    source_output_root: str | Path,
    source_run_id: str,
    source_revision: str,
    target_output_root: str | Path,
    target_study_config: str | Path,
    target_revision: str,
    execution_revision: str | None = None,
) -> dict[str, object]:
    source_root = Path(source_output_root).expanduser().resolve()
    target_root = Path(target_output_root).expanduser().resolve()
    if source_root == target_root:
        raise ValueError("source and target output roots must differ")
    resolved_execution_revision = validate_revision_provenance(
        target_revision=target_revision,
        execution_revision=execution_revision,
    )
    if source_revision == target_revision:
        raise ValueError("handoff requires a new target revision")
    config = load_formal_study(target_study_config)
    if config.evaluation_ids != INTRADAY_ONLY_EVALUATIONS:
        raise ValueError("handoff target must be intraday-only")
    specs = load_formal_evaluation_specs(config.evaluation_config)
    binding = specs.evaluation(INTRADAY_ONLY_EVALUATIONS[0])
    window = specs.factor_windows[binding.factor_window_id]
    if (window.window_id, window.output_token) != (WINDOW_ID, WINDOW_TOKEN):
        raise ValueError("handoff target window identity mismatch")
    identity_path = source_root / "RUN_IDENTITY.json"
    source_identity = _load_json(identity_path)
    if (
        source_identity.get("run_id") != source_run_id
        or source_identity.get("revision") != source_revision
        or Path(str(source_identity.get("output_root", ""))).resolve()
        != source_root
        or tuple(source_identity.get("evaluation_ids", ()))
        != EXPECTED_EVALUATIONS
    ):
        raise ValueError("source run identity mismatch")
    source_window = source_identity.get("factor_windows", {}).get(WINDOW_ID, {})
    if (
        not isinstance(source_window, Mapping)
        or source_window.get("output_token") != WINDOW_TOKEN
        or source_window.get("spec_hash") != window.spec_hash
    ):
        raise ValueError("source/target intraday window hash mismatch")
    guard = _guard_evidence(source_root, source_run_id, source_revision)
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
        or boundary.get("old_orchestration", {}).get("next_stage_started")
        is not False
    ):
        raise ValueError("source calibration scope-boundary evidence mismatch")
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(
            config.calibration.start,
            config.calibration.end,
            freq="D",
        )
    )
    bucket_artifacts, day_inventory = _bucket_inventory(
        source_root,
        expected_dates=expected_dates,
        expected_spec_hash=window.spec_hash,
        target_root=target_root,
    )
    liquidity_artifacts = _liquidity_inventory(
        source_root,
        target_root=target_root,
    )
    shared_reference = _shared_reference_evidence(source_root, target_root)
    if (
        target_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / EXCLUDED_WINDOW_TOKEN
    ).exists():
        raise ValueError("target already contains the excluded interday window")
    _create_directory_symlink(
        source_root / "calibration" / "liquidity",
        target_root / "calibration" / "liquidity",
    )
    source_window_root = (
        source_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW_TOKEN
    )
    target_window_root = (
        target_root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / WINDOW_TOKEN
    )
    imported_file_count = _import_window_dates(
        source_window_root,
        target_window_root,
        expected_dates,
    )
    if imported_file_count != len(bucket_artifacts):
        raise RuntimeError(
            "calibration handoff file-count mismatch: "
            f"{imported_file_count} != {len(bucket_artifacts)}"
        )
    for artifact in bucket_artifacts:
        target_path = Path(str(artifact["target_path"]))
        if (
            not target_path.is_file()
            or target_path.stat().st_size != int(artifact["byte_size"])
            or file_sha256(target_path) != artifact["sha256"]
        ):
            raise RuntimeError(
                f"calibration handoff post-copy hash mismatch: {target_path}"
            )
    inventory = config.scope_inventory
    target_registry = apply_study_exclusions(
        load_preregister_document(config.registry)
    )
    target_effective_registry_hash = hashlib.sha256(
        json.dumps(
            target_registry,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope_change_reason": (
            "scope_narrowed_to_intraday_only_without_interrupting_calibration"
        ),
        "calibration_execution_scope": "dual_window_already_in_progress",
        "formal_result_scope": "intraday_only",
        "source": {
            "run_id": source_run_id,
            "output_root": str(source_root),
            "revision": source_revision,
            "registry_overlay_hash": source_identity.get("registry_overlay_hash"),
            "effective_registry_hash": source_identity.get(
                "effective_registry_hash"
            ),
            "study_config_hash": source_identity.get("study_config_hash"),
            "evaluation_config_hash": source_identity.get(
                "evaluation_config_hash"
            ),
            "run_identity_path": str(identity_path),
            "run_identity_sha256": file_sha256(identity_path),
            "guard": guard,
            "scope_boundary_path": str(boundary_path),
            "scope_boundary_sha256": file_sha256(boundary_path),
            "date_coverage": list(expected_dates),
            "window_id": WINDOW_ID,
            "window_token": WINDOW_TOKEN,
            "window_spec_hash": window.spec_hash,
        },
        "target": {
            "output_root": str(target_root),
            "revision": target_revision,
            "business_revision": target_revision,
            "execution_revision": resolved_execution_revision,
            "study_config": str(config.source_path),
            "study_config_hash": config.config_hash,
            "evaluation_config_hash": specs.config_hash,
            "registry_overlay_hash": file_sha256(config.registry),
            "effective_registry_hash": target_effective_registry_hash,
            "study_inventory": {
                "base_active_records": inventory.base_active_records,
                "factor_exclusion_records": inventory.factor_exclusion_records,
                "interday_scope_filtered_records": len(
                    inventory.scope_filtered_records
                ),
                "interday_scope_filtered_evaluation_bundles": (
                    inventory.scope_filtered_evaluation_bundles
                ),
                "final_intraday_study_active_records": (
                    inventory.final_study_active_records
                ),
                "final_evaluation_bundle_count": (
                    inventory.final_evaluation_bundle_count
                ),
                "final_notebook_count": inventory.final_notebook_count,
            },
            "exclusion_scope": {
                "base_factor_ids": [
                    "f08",
                    "f09",
                    "f48",
                    "f49",
                    "f50",
                    "f53",
                ],
                "evaluation_ids": ["interday_open1h_formal9_v1"],
                "factor_window_ids": [EXCLUDED_WINDOW_ID],
                "factor_window_tokens": [EXCLUDED_WINDOW_TOKEN],
            },
        },
        "imports": {
            "window_id": WINDOW_ID,
            "window_token": WINDOW_TOKEN,
            "calibration_date_import_mode": (
                "verified_copy_immutable_committed_tree"
            ),
            "imported_file_count": imported_file_count,
            "dates": day_inventory,
            "artifact_count": (
                len(bucket_artifacts)
                + len(liquidity_artifacts)
                + len(shared_reference["manifest_artifacts"])
            ),
            "artifacts": bucket_artifacts + liquidity_artifacts,
            "shared_inputs": [shared_reference],
        },
        "interday_calibration_artifacts": {
            "status": "excluded",
            "reason": "not_selected_by_final_study_scope",
            "source_path": str(
                source_root
                / "derived_day_buckets"
                / "formal_derived_day_buckets_v1"
                / EXCLUDED_WINDOW_TOKEN
            ),
            "imported": False,
        },
    }


def validate_revision_provenance(
    *,
    target_revision: str,
    execution_revision: str | None,
) -> str:
    """Bind frozen business semantics to the checkout executing the handoff."""

    resolved_execution_revision = execution_revision or target_revision
    if resolved_execution_revision != git_revision():
        raise ValueError(
            "execution revision must match the current checkout"
        )
    return resolved_execution_revision


def atomic_write_json(payload: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--target-output-root", type=Path, required=True)
    parser.add_argument("--target-study-config", type=Path, required=True)
    parser.add_argument("--target-revision", required=True)
    parser.add_argument("--execution-revision")
    parser.add_argument("--manifest-out", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_handoff(
        source_output_root=args.source_output_root,
        source_run_id=args.source_run_id,
        source_revision=args.source_revision,
        target_output_root=args.target_output_root,
        target_study_config=args.target_study_config,
        target_revision=args.target_revision,
        execution_revision=args.execution_revision,
    )
    path = atomic_write_json(payload, args.manifest_out)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "manifest": str(path),
                "manifest_sha256": file_sha256(path),
                "artifact_count": payload["imports"]["artifact_count"],
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
