#!/usr/bin/env python3
"""Build the fail-closed acceptance result for an intraday continuation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tarfile
from typing import Any, Mapping, Sequence
import uuid

import yaml


SCHEMA_VERSION = "intraday_feasibility_resume_result_v1"
BUSINESS_SHA = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
STAGES = ("panel_labels", "factor_evaluation", "output_validation")
EXPECTED_EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
EXPECTED_SUMMARY = (
    "formal-multiwindow dates=60 windows=1 "
    "processed=19 skipped=41 failed=0"
)
SUMMARY_PATTERN = re.compile(
    r"formal-multiwindow dates=\d+ windows=\d+ "
    r"processed=\d+ skipped=\d+ failed=\d+"
)


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must be an object: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _load_evidence(
    path: Path,
    name: str,
    failures: list[str],
) -> dict[str, Any]:
    try:
        return _json(path.resolve())
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append(f"{name}_unreadable")
        return {}


def _artifact_identity(items: object) -> list[tuple[str, str, str]]:
    if not isinstance(items, list):
        return []
    identities: list[tuple[str, str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            return []
        relative = item.get("relative_path", item.get("path"))
        identities.append(
            (
                str(item.get("date")),
                str(relative),
                str(item.get("sha256")),
            )
        )
    return sorted(identities)


def _all_zero(mapping: object, keys: Sequence[str]) -> bool:
    return isinstance(mapping, Mapping) and all(
        int(mapping.get(key, 0)) == 0 for key in keys
    )


def _automatic_retain_reject(value: object) -> bool | None:
    if isinstance(value, Mapping):
        if "automatic_retain_reject" in value:
            candidate = value["automatic_retain_reject"]
            return candidate if isinstance(candidate, bool) else None
        for child in value.values():
            result = _automatic_retain_reject(child)
            if result is not None:
                return result
    elif isinstance(value, list):
        for child in value:
            result = _automatic_retain_reject(child)
            if result is not None:
                return result
    return None


def _guard_evidence(
    pointer_path: Path,
    failures: list[str],
) -> dict[str, Any]:
    try:
        target = Path(
            pointer_path.resolve().read_text(encoding="utf-8").strip()
        ).resolve()
        guard = _json(target)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append("guard_evidence_unreadable")
        return {}
    usage = guard.get("resource_usage")
    scope = guard.get("scope")
    parent = guard.get("parent_slice")
    watchdog = guard.get("watchdog")
    events = scope.get("events_delta") if isinstance(scope, Mapping) else None
    parent_events = (
        parent.get("events_delta") if isinstance(parent, Mapping) else None
    )
    resource_ok = (
        isinstance(usage, Mapping)
        and int(usage.get("swap_peak_bytes", -1)) == 0
        and float(usage.get("cpu_throttled_seconds", -1)) == 0.0
        and _all_zero(events, ("max", "oom", "oom_kill"))
        and _all_zero(parent_events, ("oom_kill",))
    )
    watchdog_ok = (
        isinstance(watchdog, Mapping)
        and watchdog.get("enabled") is True
        and float(watchdog.get("timeout_seconds", 0)) == 7200.0
        and watchdog.get("triggered") is False
        and watchdog.get("termination_reason") is None
    )
    peak = guard.get("scope_memory_peak_bytes")
    if (
        guard.get("exit_code") != 0
        or guard.get("sentinel_exit_code") != 0
        or guard.get("killed_by_guard") is not False
        or guard.get("guard_error") is not None
        or guard.get("termination_reason") is not None
        or guard.get("memory_max") != "100G"
        or not isinstance(peak, int)
        or peak >= 100 * 1024**3
        or not resource_ok
        or not watchdog_ok
    ):
        failures.append("guard_resource_violation")
    return {
        "pointer_path": str(pointer_path.resolve()),
        "manifest_path": str(target),
        "manifest_sha256": _sha256(target),
        "exit_code": guard.get("exit_code"),
        "memory_peak_bytes": peak,
        "memory_max": guard.get("memory_max"),
        "resource_usage": usage,
        "watchdog": watchdog,
    }


def _evaluation_evidence(
    source_output: Path,
    business_revision: str,
    expected_dates: list[str],
    failures: list[str],
) -> dict[str, Any]:
    roots = sorted(
        (
            source_output
            / "algobench"
            / "evaluations"
        ).glob("evaluation=*/manifest.json")
    )
    if len(roots) != 1:
        failures.append("evaluation_manifest_inventory_mismatch")
        return {"manifest_count": len(roots), "bundle_count": 0}
    manifest_path = roots[0]
    try:
        manifest = _json(manifest_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append("evaluation_manifest_unreadable")
        return {"manifest_count": 1, "bundle_count": 0}
    bundles = manifest.get("result_bundles")
    bundle_count = len(bundles) if isinstance(bundles, Mapping) else 0
    observed = manifest.get("date_range", {}).get("observed_days")
    failed_factors = manifest.get("failed_factors")
    if (
        manifest.get("schema_version") != "formal-factor-evaluation-v2"
        or manifest.get("business_revision") != business_revision
        or manifest.get("revision") != business_revision
        or manifest.get("evaluation_id") != EXPECTED_EVALUATION_ID
        or manifest.get("date_count") != 60
        or observed != expected_dates
        or manifest.get("expected_factors") != 165
        or bundle_count != 165
        or manifest.get("study_scope_inventory", {}).get(
            "final_evaluation_bundle_count"
        )
        != 165
        or (
            int(manifest.get("evaluated_factors", -1))
            + int(manifest.get("no_valid_value_factors", -1))
            + int(failed_factors if isinstance(failed_factors, int) else -1)
            != 165
        )
    ):
        failures.append("evaluation_manifest_contract_failed")
    if failed_factors != 0:
        failures.append("evaluation_failed_factors")
    if manifest.get("research_result_thresholds_applied") is not False:
        failures.append("automatic_retain_reject_enabled")
    return {
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": _sha256(manifest_path),
        "bundle_count": bundle_count,
        "failed_factor_count": failed_factors,
        "observed_dates": observed,
    }


def _notebook_evidence(
    *,
    source_output: Path,
    continuation_root: Path,
    notebook_archive: Path,
    business_revision: str,
    evaluation_manifest_sha256: object,
    failures: list[str],
) -> dict[str, Any]:
    algobench = source_output / "algobench"
    notebook_root = continuation_root / "notebooks"
    manifest_path = notebook_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    pre_path = algobench / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
    study_result_path = algobench / "FORMAL_STUDY_RESULT.json"
    manifest = _load_evidence(
        manifest_path, "notebook_manifest", failures
    )
    pre = _load_evidence(pre_path, "pre_notebook_result", failures)
    study = _load_evidence(
        study_result_path, "formal_study_result", failures
    )
    expected_hashes = {
        EXPECTED_EVALUATION_ID: evaluation_manifest_sha256
    }
    notebooks = manifest.get("notebooks")
    if not (
        manifest.get("schema_version")
        == "formal-notebook-execution-v1"
        and manifest.get("status") == "complete"
        and manifest.get("revision") == business_revision
        and Path(str(manifest.get("output_root", ""))).resolve()
        == algobench
        and Path(
            str(manifest.get("notebook_target_root", ""))
        ).resolve()
        == notebook_root
        and manifest.get("expected") == 165
        and manifest.get("generated") == 165
        and manifest.get("executed") == 165
        and manifest.get("failed") == 0
        and manifest.get("evaluation_ids") == [EXPECTED_EVALUATION_ID]
        and manifest.get("evaluation_manifest_hashes") == expected_hashes
        and isinstance(notebooks, list)
        and len(notebooks) == 165
    ):
        failures.append("notebook_manifest_contract_failed")
    if (
        pre.get("status") != "pending_notebooks"
        or pre.get("revision") != business_revision
        or Path(str(pre.get("output_root", ""))).resolve() != algobench
    ):
        failures.append("pre_notebook_result_contract_failed")
    validations = study.get("validations")
    notebook_validation = (
        validations.get("notebooks")
        if isinstance(validations, Mapping)
        else None
    )
    manifest_sha256 = (
        _sha256(manifest_path) if manifest_path.is_file() else None
    )
    if not (
        study.get("status") == "complete"
        and study.get("revision") == business_revision
        and Path(str(study.get("output_root", ""))).resolve() == algobench
        and isinstance(validations, Mapping)
        and validations.get("evaluation_bindings")
        == [EXPECTED_EVALUATION_ID]
        and isinstance(notebook_validation, Mapping)
        and notebook_validation.get("executed") == 165
        and notebook_validation.get("failed") == 0
        and Path(
            str(notebook_validation.get("manifest_path", ""))
        ).resolve()
        == manifest_path
        and notebook_validation.get("manifest_sha256")
        == manifest_sha256
    ):
        failures.append("formal_study_result_contract_failed")

    archive_path = Path(notebook_archive).resolve()
    archive_sha256: str | None = None
    archive_notebooks: list[str] = []
    archive_names: set[str] = set()
    try:
        archive_sha256 = _sha256(archive_path)
        with tarfile.open(archive_path, "r:gz") as stream:
            archive_names = {
                member.name.removeprefix("./") for member in stream
            }
        archive_notebooks = sorted(
            name for name in archive_names if name.endswith(".ipynb")
        )
    except (OSError, tarfile.TarError, ValueError):
        failures.append("notebook_archive_unreadable")
    if (
        len(archive_notebooks) != 165
        or "notebooks/NOTEBOOK_EXECUTION_MANIFEST.json"
        not in archive_names
    ):
        failures.append("notebook_archive_contract_failed")
    return {
        "count": (
            manifest.get("executed")
            if isinstance(manifest.get("executed"), int)
            else 0
        ),
        "executed": manifest.get("executed"),
        "failed": manifest.get("failed"),
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha256,
        "pre_notebook_result_path": str(pre_path),
        "formal_study_result_path": str(study_result_path),
        "archive_path": str(archive_path),
        "archive_sha256": archive_sha256,
    }


def build_resume_result(
    *,
    source_evidence_path: Path,
    post_panel_evidence_path: Path,
    readiness_path: Path,
    stage_ledger_path: Path,
    guard_pointer_path: Path,
    formal_log_path: Path,
    source_output: Path,
    continuation_root: Path,
    hot_root: Path,
    study_config: Path,
    notebook_archive: Path,
    business_revision: str,
    execution_revision: str,
    continuation_id: str,
    business_exit_code: int,
) -> dict[str, Any]:
    failures: list[str] = []
    source_output = Path(source_output).resolve()
    continuation_root = Path(continuation_root).resolve()
    hot_root = Path(hot_root).resolve()
    if business_revision != BUSINESS_SHA:
        failures.append("business_revision_mismatch")
    if not SHA40.fullmatch(execution_revision):
        failures.append("execution_revision_invalid")
    if int(business_exit_code) != 0:
        failures.append(f"business_nonzero_exit:{int(business_exit_code)}")

    source = _load_evidence(
        Path(source_evidence_path), "source_evidence", failures
    )
    post = _load_evidence(
        Path(post_panel_evidence_path), "post_panel_evidence", failures
    )
    readiness = _load_evidence(
        Path(readiness_path), "resume_readiness", failures
    )
    ledger = _load_evidence(
        Path(stage_ledger_path), "stage_ledger", failures
    )

    if (
        source.get("schema_version")
        != "intraday_resume_source_evidence_v1"
        or source.get("status") != "passed"
        or source.get("business_revision") != business_revision
        or Path(str(source.get("source_output", ""))).resolve()
        != source_output
        or source.get("reused_date_count") != 41
        or source.get("missing_date_count") != 19
        or len(source.get("expected_dates", [])) != 60
    ):
        failures.append("source_evidence_contract_failed")
    root_cause = source.get("root_cause")
    if (
        not isinstance(root_cause, Mapping)
        or root_cause.get("verification")
        != "externally_observed_not_independently_verified_in_source_logs"
        or root_cause.get("approved_exception") is not True
        or root_cause.get("claim_as_source_native_evidence") is not False
    ):
        failures.append("source_root_cause_exception_mismatch")

    expected_dates = list(map(str, source.get("expected_dates", [])))
    reused_dates = list(map(str, source.get("reused_dates", [])))
    processed_dates = list(map(str, source.get("missing_dates", [])))
    if (
        post.get("schema_version")
        != "intraday_resume_post_panel_evidence_v1"
        or post.get("status") != "passed"
        or post.get("business_revision") != business_revision
        or post.get("expected_dates") != expected_dates
        or post.get("complete_dates") != expected_dates
        or post.get("missing_dates") != []
        or post.get("reused_dates") != reused_dates
        or post.get("processed_dates") != processed_dates
        or post.get("reused_date_count") != 41
        or post.get("processed_date_count") != 19
        or post.get("complete_date_count") != 60
        or post.get("missing_date_count") != 0
    ):
        failures.append("post_panel_evidence_contract_failed")
    if post.get("reused_artifacts_unchanged") is not True:
        failures.append("reused_artifacts_changed")
    if _artifact_identity(source.get("reused_artifacts")) != (
        _artifact_identity(post.get("reused_artifacts"))
    ):
        failures.append("reused_artifact_hash_mismatch")

    if (
        readiness.get("schema_version") != "intraday_resume_readiness_v1"
        or readiness.get("status") != "passed"
        or readiness.get("ready") is not True
        or readiness.get("business_revision") != business_revision
        or readiness.get("execution_revision") != execution_revision
        or readiness.get("reused_date_count") != 41
        or readiness.get("missing_date_count") != 19
        or readiness.get("failures") != []
    ):
        failures.append("resume_readiness_contract_failed")
    if (
        readiness.get("semantic_diff_empty") is not True
        or readiness.get("semantic_diff", {}).get("status") != "passed"
        or readiness.get("semantic_diff", {}).get("paths") != []
    ):
        failures.append("semantic_diff_not_empty")

    stages = ledger.get("stages")
    if (
        ledger.get("schema_version") != "intraday_evaluation_stages_v1"
        or ledger.get("status") != "completed"
        or ledger.get("stage_order") != list(STAGES)
        or not isinstance(stages, Mapping)
        or set(stages) != set(STAGES)
        or any(
            not isinstance(stages.get(stage), Mapping)
            or stages[stage].get("status") != "completed"
            or stages[stage].get("exit_code") != 0
            or stages[stage].get("failures") != []
            for stage in STAGES
        )
    ):
        failures.append("stage_ledger_not_completed")

    guard = _guard_evidence(Path(guard_pointer_path), failures)
    try:
        log_text = Path(formal_log_path).resolve().read_text(
            encoding="utf-8", errors="replace"
        )
        summaries = SUMMARY_PATTERN.findall(log_text)
    except OSError:
        summaries = []
    if summaries != [EXPECTED_SUMMARY]:
        failures.append("panel_resume_summary_mismatch")

    evaluation = _evaluation_evidence(
        source_output, business_revision, expected_dates, failures
    )
    validation_path = source_output / "INTRADAY_VALIDATION.json"
    validation = _load_evidence(
        validation_path, "intraday_validation", failures
    )
    if (
        validation.get("schema_version")
        != "formal-intraday-validation-v1"
        or validation.get("status") != "complete"
        or validation.get("revision") != business_revision
        or validation.get("inventory", {}).get(
            "final_evaluation_bundle_count"
        )
        != 165
        or validation.get("panel", {}).get("dates") != expected_dates
        or validation.get("panel", {}).get("date_count") != 60
    ):
        failures.append("intraday_validation_contract_failed")

    try:
        study = yaml.safe_load(
            Path(study_config).resolve().read_text(encoding="utf-8")
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        study = {}
        failures.append("study_config_unreadable")
    if (
        _automatic_retain_reject(study) is not False
        or validation.get("automatic_retain_reject", False) is not False
    ):
        failures.append("automatic_retain_reject_enabled")

    notebooks = _notebook_evidence(
        source_output=source_output,
        continuation_root=continuation_root,
        notebook_archive=Path(notebook_archive),
        business_revision=business_revision,
        evaluation_manifest_sha256=evaluation.get("manifest_sha256"),
        failures=failures,
    )

    algobench = source_output / "algobench"
    forbidden = (
        algobench / "panel_win09301030",
        algobench / "labels_d1_1030",
        algobench
        / "evaluations"
        / "evaluation=interday_open1h_formal9_v1",
        algobench / "calibration" / "open1h_v1",
        algobench
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_1030",
        algobench
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_1030",
    )
    present_forbidden = [str(path) for path in forbidden if path.exists()]
    if present_forbidden:
        failures.append("forbidden_artifacts_present")
    hot_files = (
        sorted(str(path) for path in hot_root.rglob("*") if path.is_file())
        if hot_root.is_dir()
        else ["<hot-root-missing>"]
    )
    if hot_files:
        failures.append("hot_root_not_file_empty")

    failures = sorted(set(failures))
    passed = not failures
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "completed" if passed else "failed",
        "acceptance_status": "passed" if passed else "failed",
        "acceptance_failures": failures,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "source_run_id": source_output.name,
        "continuation_id": continuation_id,
        "source_output": str(source_output),
        "continuation_root": str(continuation_root),
        "business_exit_code": int(business_exit_code),
        "resume": {
            "reused_date_count": 41 if passed else len(reused_dates),
            "processed_date_count": 19 if passed else len(processed_dates),
            "failed_date_count": 0 if passed else None,
        },
        "source_root_cause": root_cause,
        "panel_summary": summaries,
        "evaluation": evaluation,
        "validation": {
            "path": str(validation_path.resolve()),
            "status": validation.get("status"),
            "bundle_count": validation.get("inventory", {}).get(
                "final_evaluation_bundle_count"
            ),
        },
        "notebooks": notebooks,
        "guard": guard,
        "forbidden_paths_present": present_forbidden,
        "hot_files": hot_files,
        "evidence": {
            "source": str(Path(source_evidence_path).resolve()),
            "post_panel": str(Path(post_panel_evidence_path).resolve()),
            "readiness": str(Path(readiness_path).resolve()),
            "stage_ledger": str(Path(stage_ledger_path).resolve()),
            "formal_log": str(Path(formal_log_path).resolve()),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-evidence", type=Path, required=True)
    parser.add_argument("--post-panel-evidence", type=Path, required=True)
    parser.add_argument("--resume-readiness", type=Path, required=True)
    parser.add_argument("--stage-ledger", type=Path, required=True)
    parser.add_argument("--guard-pointer", type=Path, required=True)
    parser.add_argument("--formal-log", type=Path, required=True)
    parser.add_argument("--source-output", type=Path, required=True)
    parser.add_argument("--continuation-root", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--notebook-archive", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--continuation-id", required=True)
    parser.add_argument("--business-exit-code", type=int, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_resume_result(
        source_evidence_path=args.source_evidence,
        post_panel_evidence_path=args.post_panel_evidence,
        readiness_path=args.resume_readiness,
        stage_ledger_path=args.stage_ledger,
        guard_pointer_path=args.guard_pointer,
        formal_log_path=args.formal_log,
        source_output=args.source_output,
        continuation_root=args.continuation_root,
        hot_root=args.hot_root,
        study_config=args.study_config,
        notebook_archive=args.notebook_archive,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        continuation_id=args.continuation_id,
        business_exit_code=args.business_exit_code,
    )
    _atomic_json(args.json_output.resolve(), payload)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "acceptance_status": payload["acceptance_status"],
                "failure_count": len(payload["acceptance_failures"]),
            },
            sort_keys=True,
        )
    )
    return 0 if payload["acceptance_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
