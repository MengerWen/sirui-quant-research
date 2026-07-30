#!/usr/bin/env python3
"""Fail-closed audit of the failed intraday run reused by a continuation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import uuid

import pandas as pd
import pyarrow.parquet as pq


PRE_SCHEMA = "intraday_resume_source_evidence_v1"
POST_SCHEMA = "intraday_resume_post_panel_evidence_v1"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
DATE_FILE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")

STUDY_CONFIG_SHA256 = (
    "57e3eabd369649294d3142da967ca36d4567f2ef9c75afffb4c714c960a3b25a"
)
FROZEN_ROOT_SHA256 = (
    "53fd75bad569d4bd0513d27a32d8e1516742ad8edf04b04b0999a6348851df5a"
)
BUNDLE_CONTENT_SHA256 = (
    "2c15e7f233753a4ba3fe4cc3b147bb1cf30412a02ba048db59b0de0e217c4010"
)
CANDIDATE_POLICY_SHA256 = (
    "a186b24df8c315124d95a4a3f460f2f8c912ed5f8c0cce72f9d8406c591a2ead"
)
CANDIDATE_SHA256 = (
    "d24d8fc6e1a2841171b1b28640823a600948b50501d54bdd15815a1c4d566fdc"
)
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"
WINDOW_TOKEN = "win_0930_0933"
PANEL_FINGERPRINT_FIELDS = (
    "date",
    "phase",
    "expected_codes_hash",
    "universe_version",
    "universe_fingerprint",
    "engine_config_hash",
    "pair_candidate_schema_version",
    "candidate_gate_config_hash",
    "frozen_gate_bundle_hash",
    "pair_candidate_window_seconds",
    "pair_candidate_window_events",
    "quantity_gate_fraction",
    "limit_price_gate_ticks",
    "response_lookback_seconds",
    "event_replay_mode",
    "response_execution_mode",
    "train_artifact_mode",
    "train_artifact_schema",
    "train_artifact_approval_status",
    "train_artifact_config_hash",
    "pair_scoring_mode",
    "l2_data_time_upper_bound",
    "l2_table_parallelism",
    "derived_bucket_count",
    "pair_sink_contract",
    "registry_hash",
    "rendered_catalog_hash",
    "factor_window_id",
    "factor_window_token",
    "factor_window_spec_hash",
    "scorer_registry_hash",
    "historical_baseline_kinds",
    "formal_columns_hash",
)
LABEL_FINGERPRINT_FIELDS = (
    "date",
    "label_family_id",
    "factor_window_id",
    "schema_version",
    "label_spec_hash",
    "code_revision",
    "expected_codes_hash",
    "expected_code_count",
    "query_data_time_upper_bound",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _codes_hash(values: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(values).encode("utf-8")).hexdigest()


def _json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _record(path: Path, *, root: Path | None = None) -> dict[str, Any]:
    stat = path.stat()
    relative = None
    if root is not None:
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError:
            relative = None
    return {
        "path": str(path.resolve()),
        "relative_path": relative,
        "bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sha256": _sha256(path),
    }


def _paths(
    source_output: Path,
    day: str,
) -> dict[str, Path]:
    from algobench.paths import (
        formal_l2_availability_manifest_path,
        formal_l2_availability_path,
        formal_panel_shard_path,
        formal_panel_telemetry_path,
        intraday_label_shard_manifest_path,
        intraday_label_shard_path,
    )

    bench = source_output / "algobench"
    return {
        "panel": formal_panel_shard_path(
            bench, day, window_token=WINDOW_TOKEN
        ),
        "telemetry": formal_panel_telemetry_path(
            bench, day, window_token=WINDOW_TOKEN
        ),
        "availability": formal_l2_availability_path(
            bench, day, window_token=WINDOW_TOKEN
        ),
        "availability_manifest": formal_l2_availability_manifest_path(
            bench, day, window_token=WINDOW_TOKEN
        ),
        "label": intraday_label_shard_path(
            bench, LABEL_FAMILY_ID, day
        ),
        "label_manifest": intraday_label_shard_manifest_path(
            bench, LABEL_FAMILY_ID, day
        ),
    }


def _artifact_dates(source_output: Path) -> set[str]:
    roots = (
        source_output / "algobench" / "panel_win0930_0933",
        source_output
        / "algobench"
        / "intraday_labels"
        / LABEL_FAMILY_ID,
    )
    dates: set[str] = set()
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("date=*"):
            match = DATE_FILE.search(path.as_posix())
            if match:
                dates.add(match.group(1))
    return dates


def _validate_panel_day(
    paths: Mapping[str, Path],
    day: str,
) -> list[str]:
    failures: list[str] = []
    try:
        telemetry = _json(paths["telemetry"])
        availability_manifest = _json(paths["availability_manifest"])
        panel_sha = _sha256(paths["panel"])
        availability_sha = _sha256(paths["availability"])
        panel_file = pq.ParquetFile(paths["panel"])
        availability_file = pq.ParquetFile(paths["availability"])
        panel_keys = pd.read_parquet(
            paths["panel"], columns=["date", "code"]
        )
        availability = pd.read_parquet(paths["availability"])
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return [f"panel_artifact_unreadable:{day}:{type(exc).__name__}"]

    fingerprint_payload = {
        key: telemetry.get(key) for key in PANEL_FINGERPRINT_FIELDS
    }
    if any(key not in telemetry for key in PANEL_FINGERPRINT_FIELDS):
        failures.append(f"panel_fingerprint_fields_missing:{day}")
    if telemetry.get("fingerprint") != _canonical_sha256(
        fingerprint_payload
    ):
        failures.append(f"panel_fingerprint_mismatch:{day}")
    expected_codes = telemetry.get("expected_codes")
    formal_columns = telemetry.get("formal_columns")
    if (
        telemetry.get("schema_version") != "formal_panel_runner_v3"
        or telemetry.get("status") != "success"
        or telemetry.get("date") != day
        or not isinstance(expected_codes, list)
        or expected_codes != sorted(set(map(str, expected_codes)))
        or not isinstance(formal_columns, list)
        or not formal_columns
    ):
        failures.append(f"panel_telemetry_contract_failed:{day}")
        expected_codes = [] if not isinstance(expected_codes, list) else expected_codes
        formal_columns = [] if not isinstance(formal_columns, list) else formal_columns
    expected = list(map(str, expected_codes))
    available = list(map(str, telemetry.get("available_codes", [])))
    no_evidence = list(map(str, telemetry.get("no_evidence_codes", [])))
    if (
        telemetry.get("expected_codes_hash") != _codes_hash(expected)
        or telemetry.get("formal_columns_hash")
        != _codes_hash(list(map(str, formal_columns)))
        or telemetry.get("output_rows") != len(expected)
        or telemetry.get("panel_parquet_sha256") != panel_sha
        or telemetry.get("availability_parquet_sha256")
        != availability_sha
        or telemetry.get("available_codes_hash") != _codes_hash(available)
        or telemetry.get("no_evidence_codes_hash")
        != _codes_hash(no_evidence)
        or sorted(available + no_evidence) != expected
        or set(available).intersection(no_evidence)
    ):
        failures.append(f"panel_telemetry_hash_or_count_failed:{day}")
    if (
        panel_file.metadata.num_rows != len(expected)
        or not {"date", "code", *formal_columns}.issubset(
            panel_file.schema_arrow.names
        )
        or panel_keys.duplicated(["date", "code"]).any()
        or not panel_keys["date"].astype(str).eq(day).all()
        or sorted(panel_keys["code"].astype(str).tolist()) != expected
    ):
        failures.append(f"panel_parquet_contract_failed:{day}")

    actual_available = sorted(availability["code"].astype(str).tolist())
    required_availability_columns = [
        "code",
        "date",
        "provider",
        "schema_version",
    ]
    if (
        list(availability.columns) != required_availability_columns
        or availability_file.schema_arrow.names
        != required_availability_columns
        or availability_file.metadata.num_rows != len(actual_available)
        or availability.duplicated(["date", "code"]).any()
        or not availability["date"].astype(str).eq(day).all()
        or actual_available != available
        or not availability["schema_version"]
        .astype(str)
        .eq("formal_l2_availability_v1")
        .all()
    ):
        failures.append(f"availability_parquet_contract_failed:{day}")
    if (
        availability_manifest.get("schema_version")
        != "formal_l2_availability_v1"
        or availability_manifest.get("status") != "success"
        or availability_manifest.get("date") != day
        or availability_manifest.get("database") != "l2"
        or availability_manifest.get("parquet_sha256") != availability_sha
        or availability_manifest.get("candidate_code_count")
        != len(expected)
        or availability_manifest.get("candidate_codes_hash")
        != _codes_hash(expected)
        or availability_manifest.get("available_code_count")
        != len(available)
        or availability_manifest.get("available_codes_hash")
        != _codes_hash(available)
        or availability_manifest.get("no_evidence_code_count")
        != len(no_evidence)
        or availability_manifest.get("no_evidence_codes_hash")
        != _codes_hash(no_evidence)
    ):
        failures.append(f"availability_manifest_contract_failed:{day}")
    return failures


def _validate_label_day(
    paths: Mapping[str, Path],
    day: str,
) -> list[str]:
    failures: list[str] = []
    try:
        manifest = _json(paths["label_manifest"])
        parquet_sha = _sha256(paths["label"])
        parquet = pq.ParquetFile(paths["label"])
        keys = pd.read_parquet(
            paths["label"], columns=["date", "code"]
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return [f"label_artifact_unreadable:{day}:{type(exc).__name__}"]
    fingerprint_payload = {
        key: manifest.get(key) for key in LABEL_FINGERPRINT_FIELDS
    }
    expected_codes = manifest.get("expected_codes")
    price_columns = manifest.get("price_columns")
    return_columns = manifest.get("return_columns")
    required_columns = {
        "code",
        "date",
        "label_schema_version",
        "label_spec_hash",
        "code_revision",
        *(
            list(map(str, price_columns))
            if isinstance(price_columns, list)
            else []
        ),
        *(
            list(map(str, return_columns))
            if isinstance(return_columns, list)
            else []
        ),
    }
    if (
        any(key not in manifest for key in LABEL_FINGERPRINT_FIELDS)
        or manifest.get("fingerprint")
        != _canonical_sha256(fingerprint_payload)
        or manifest.get("status") != "success"
        or manifest.get("date") != day
        or manifest.get("label_family_id") != LABEL_FAMILY_ID
        or not SHA256.fullmatch(str(manifest.get("label_spec_hash", "")))
        or not SHA256.fullmatch(str(manifest.get("code_revision", "")))
        or not isinstance(expected_codes, list)
        or expected_codes != sorted(set(map(str, expected_codes)))
    ):
        failures.append(f"label_manifest_contract_failed:{day}")
        expected_codes = [] if not isinstance(expected_codes, list) else expected_codes
    expected = list(map(str, expected_codes))
    if (
        manifest.get("expected_code_count") != len(expected)
        or manifest.get("expected_codes_hash") != _codes_hash(expected)
        or manifest.get("output_rows") != len(expected)
        or manifest.get("parquet_sha256") != parquet_sha
        or parquet.metadata.num_rows != len(expected)
        or not required_columns.issubset(parquet.schema_arrow.names)
        or keys.duplicated(["date", "code"]).any()
        or not keys["date"].astype(str).eq(day).all()
        or sorted(keys["code"].astype(str).tolist()) != expected
    ):
        failures.append(f"label_parquet_contract_failed:{day}")
    return failures


def _original_failure(
    source_output: Path,
    source_scratch: Path,
    source_hot: Path,
    business_revision: str,
    expected_dates: Sequence[str],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    failures: list[str] = []
    required = {
        "run_manifest": source_output / "RUN_MANIFEST.json",
        "stage_ledger": source_output / "EVALUATION_STAGES.json",
        "result": source_output / "INTRADAY_FEASIBILITY_RESULT.json",
        "guard_pointer": source_output / "guards" / "formal.manifest_path",
        "formal_log": source_output / "logs" / "formal.log",
        "resource_samples": (
            source_output / "performance" / "resource_samples.jsonl"
        ),
    }
    for name, path in required.items():
        if not path.is_file():
            failures.append(f"original_sidecar_missing:{name}")
    if failures:
        return {}, {}, failures
    manifest = _json(required["run_manifest"])
    result = _json(required["result"])
    ledger = _json(required["stage_ledger"])
    identity = manifest.get("frozen_parameter_identity")
    argv = manifest.get("task_argv")
    if (
        manifest.get("schema_version")
        != "intraday_feasibility_run_manifest_v1"
        or manifest.get("task") != "evaluation_full"
        or manifest.get("business_revision") != business_revision
        or manifest.get("local_revision") != business_revision
        or manifest.get("start") != "2026-04-01"
        or manifest.get("end") != "2026-06-30"
        or manifest.get("mode") != "sufficient_stream"
        or manifest.get("build_labels") is not True
        or manifest.get("resume") is not False
        or not isinstance(argv, list)
        or "--no-resume" not in argv
        or "--resume" in argv
        or manifest.get("study_config_sha256") != STUDY_CONFIG_SHA256
        or manifest.get("frozen_parameters_sha256")
        != FROZEN_ROOT_SHA256
        or not isinstance(identity, Mapping)
        or identity.get("bundle_content_sha256")
        != BUNDLE_CONTENT_SHA256
        or identity.get("candidate_policy_hash")
        != CANDIDATE_POLICY_SHA256
        or identity.get("candidate_hash") != CANDIDATE_SHA256
        or identity.get("quantity_gate_fraction") != 0.1
        or identity.get("ordinary_price_hard_gate") is not False
        or identity.get("price_semantics_version")
        != "continuous_price_no_hard_gate_v1"
        or identity.get("pair_schema") != "pair_candidates_v5"
    ):
        failures.append("source_run_manifest_identity_mismatch")
    stages = ledger.get("stages")
    panel_stage = (
        stages.get("panel_labels") if isinstance(stages, Mapping) else None
    )
    if (
        ledger.get("schema_version") != "intraday_evaluation_stages_v1"
        or ledger.get("status") != "failed"
        or not isinstance(stages, Mapping)
        or set(stages) != {"panel_labels"}
        or not isinstance(panel_stage, Mapping)
        or panel_stage.get("status") != "failed"
        or panel_stage.get("exit_code") == 0
    ):
        failures.append("source_panel_stage_failure_contract_mismatch")
    if (
        result.get("schema_version") != "intraday_feasibility_result_v1"
        or result.get("task") != "evaluation_full"
        or result.get("status") != "failed"
        or result.get("business_status") != "failed"
        or result.get("business_revision") != business_revision
    ):
        failures.append("source_failed_result_contract_mismatch")
    pointer_value = required["guard_pointer"].read_text(
        encoding="utf-8"
    ).strip()
    guard_path = Path(pointer_value)
    if not guard_path.is_file():
        failures.append("source_guard_manifest_missing")
        guard: dict[str, Any] = {}
    else:
        guard = _json(guard_path)
    scope = guard.get("scope", {})
    parent = guard.get("parent_slice", {})
    usage = guard.get("resource_usage", {})
    resource_failure = bool(
        guard.get("killed_by_guard")
        or guard.get("watchdog", {}).get("triggered")
        or scope.get("events_delta", {}).get("oom")
        or scope.get("events_delta", {}).get("oom_kill")
        or parent.get("events_delta", {}).get("oom")
        or parent.get("events_delta", {}).get("oom_kill")
        or usage.get("swap_peak_bytes")
        or usage.get("cpu_throttled_seconds")
    )
    if guard.get("exit_code") == 0 or resource_failure:
        failures.append("source_guard_is_not_non_resource_failure")
    log_text = required["formal_log"].read_text(
        encoding="utf-8", errors="replace"
    )
    missing_from_log = [
        day for day in expected_dates if f"FAILED {day}" in log_text
    ]
    expected_summary = (
        f"formal-multiwindow dates={len(expected_dates)} windows=1 "
        f"processed=41 skipped=0 failed=19"
    )
    if expected_summary not in log_text or len(missing_from_log) != 19:
        failures.append("source_formal_log_failure_summary_mismatch")
    if not source_hot.is_dir() or any(source_hot.iterdir()):
        failures.append("source_hot_not_empty_directory")
    optional = {
        "launcher_log": Path(f"{source_output}.launcher.log"),
        "launcher_pid": Path(f"{source_output}.launcher.pid"),
    }
    sidecars = {
        name: _record(path, root=source_output)
        for name, path in {**required, **optional}.items()
        if path.is_file()
    }
    if guard_path.is_file():
        sidecars["guard_manifest"] = _record(guard_path)
    return (
        {
            "panel_stage_failed": (
                isinstance(panel_stage, Mapping)
                and panel_stage.get("status") == "failed"
            ),
            "panel_stage_exit_code": (
                panel_stage.get("exit_code")
                if isinstance(panel_stage, Mapping)
                else None
            ),
            "formal_log_failed_dates": missing_from_log,
            "resource_failure": resource_failure,
            "guard_exit_code": guard.get("exit_code"),
            "source_scratch": str(source_scratch.resolve()),
        },
        sidecars,
        failures,
    )


def _load_expected_dates(
    *,
    bench_config: Path | None,
    expected_dates: Sequence[str] | None,
) -> list[str]:
    if expected_dates is not None:
        values = list(map(str, expected_dates))
    else:
        if bench_config is None:
            raise ValueError("bench_config is required without expected_dates")
        from algobench.config import load_config
        from algobench.formal_reference import load_formal_dates

        values = load_formal_dates(
            load_config(bench_config),
            start_date="2026-04-01",
            end_date="2026-06-30",
        )
    if values != sorted(set(values)) or len(values) != 60:
        raise ValueError("accepted formal calendar must contain 60 unique dates")
    return values


def _load_pre(value: Mapping[str, Any] | Path | str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return _json(Path(value))


def audit_resume_source(
    *,
    mode: str,
    source_output: str | Path,
    source_scratch: str | Path,
    source_hot: str | Path,
    business_revision: str,
    bench_config: Path | None = None,
    study_config: Path | None = None,
    expected_dates: Sequence[str] | None = None,
    pre_resume_evidence: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    if mode not in {"pre-resume", "post-panel"}:
        raise ValueError("mode must be pre-resume or post-panel")
    if not SHA40.fullmatch(str(business_revision)):
        raise ValueError("business_revision must be a full lowercase Git SHA")
    output = Path(source_output).resolve()
    scratch = Path(source_scratch).resolve()
    hot = Path(source_hot).resolve()
    dates = _load_expected_dates(
        bench_config=bench_config,
        expected_dates=expected_dates,
    )
    failures: list[str] = []
    if not output.is_dir():
        failures.append("source_output_missing")
    if not scratch.is_dir():
        failures.append("source_scratch_missing")
    if study_config is not None and (
        not study_config.is_file()
        or _sha256(study_config) != STUDY_CONFIG_SHA256
    ):
        failures.append("study_config_identity_mismatch")
    original_failure: dict[str, Any] = {}
    sidecars: dict[str, Any] = {}
    if not failures:
        original_failure, sidecars, original_failures = _original_failure(
            output,
            scratch,
            hot,
            business_revision,
            dates,
        )
        failures.extend(original_failures)
    actual_dates = _artifact_dates(output)
    extra_dates = sorted(actual_dates.difference(dates))
    if extra_dates:
        failures.append(f"unexpected_artifact_dates:{','.join(extra_dates)}")
    complete: list[str] = []
    missing: list[str] = []
    artifacts_by_day: dict[str, list[dict[str, Any]]] = {}
    for day in dates:
        day_paths = _paths(output, day)
        present = {name: path.is_file() for name, path in day_paths.items()}
        if not any(present.values()):
            missing.append(day)
            continue
        absent = sorted(name for name, exists in present.items() if not exists)
        if absent:
            failures.append(
                f"partial_artifacts:{day}:{','.join(absent)}"
            )
            continue
        day_failures = [
            *_validate_panel_day(day_paths, day),
            *_validate_label_day(day_paths, day),
        ]
        failures.extend(day_failures)
        if not day_failures:
            complete.append(day)
            artifacts_by_day[day] = [
                {
                    "date": day,
                    "kind": name,
                    **_record(path, root=output),
                }
                for name, path in day_paths.items()
            ]
    evaluation_manifest = (
        output
        / "algobench"
        / "evaluations"
        / "evaluation=intraday_open3m_vwap0944_0945_v1"
        / "manifest.json"
    )
    validation = output / "INTRADAY_VALIDATION.json"
    if evaluation_manifest.exists():
        failures.append("evaluation_started_before_post_panel_audit")
    if validation.exists():
        failures.append("validation_started_before_post_panel_audit")

    pre: dict[str, Any] | None = None
    reused_dates: list[str]
    processed_dates: list[str] = []
    reused_unchanged: bool | None = None
    if mode == "pre-resume":
        reused_dates = complete
        if len(complete) != 41 or len(missing) != 19:
            failures.append(
                f"pre_resume_partition_mismatch:{len(complete)}:{len(missing)}"
            )
    else:
        if pre_resume_evidence is None:
            raise ValueError("post-panel mode requires pre_resume_evidence")
        pre = _load_pre(pre_resume_evidence)
        if (
            pre.get("schema_version") != PRE_SCHEMA
            or pre.get("status") != "passed"
            or pre.get("business_revision") != business_revision
            or pre.get("source_output") != str(output)
            or pre.get("expected_dates") != dates
        ):
            failures.append("pre_resume_evidence_identity_mismatch")
        reused_dates = list(map(str, pre.get("reused_dates", [])))
        processed_dates = list(map(str, pre.get("missing_dates", [])))
        if complete != dates or missing:
            failures.append(
                f"post_panel_coverage_mismatch:{len(complete)}:{len(missing)}"
            )
        before = {
            str(item.get("relative_path")): str(item.get("sha256"))
            for item in pre.get("reused_artifacts", [])
            if isinstance(item, Mapping)
        }
        after = {
            str(item.get("relative_path")): str(item.get("sha256"))
            for day in reused_dates
            for item in artifacts_by_day.get(day, [])
        }
        reused_unchanged = bool(before) and before == after
        if not reused_unchanged:
            failures.append("reused_artifacts_changed")
        if (
            len(reused_dates) != 41
            or len(processed_dates) != 19
            or sorted(reused_dates + processed_dates) != dates
        ):
            failures.append("post_panel_partition_mismatch")

    reused_artifacts = [
        item for day in reused_dates for item in artifacts_by_day.get(day, [])
    ]
    processed_artifacts = [
        item
        for day in processed_dates
        for item in artifacts_by_day.get(day, [])
    ]
    payload: dict[str, Any] = {
        "schema_version": PRE_SCHEMA if mode == "pre-resume" else POST_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "passed" if not failures else "failed",
        "mode": mode,
        "business_revision": business_revision,
        "source_output": str(output),
        "source_scratch": str(scratch),
        "source_hot": str(hot),
        "expected_dates": dates,
        "complete_dates": complete,
        "missing_dates": missing,
        "reused_dates": reused_dates,
        "processed_dates": processed_dates,
        "complete_date_count": len(complete),
        "missing_date_count": len(missing),
        "reused_date_count": len(reused_dates),
        "processed_date_count": len(processed_dates),
        "reused_artifacts": reused_artifacts,
        "processed_artifacts": processed_artifacts,
        "original_sidecars": sidecars,
        "original_failure": original_failure,
        "root_cause": {
            "reported": "Doris Node catalog is not ready",
            "verification": (
                "externally_observed_not_independently_verified_in_source_logs"
            ),
            "approved_exception": True,
            "claim_as_source_native_evidence": False,
        },
        "source_hot_empty": hot.is_dir() and not any(hot.iterdir()),
        "evaluation_not_started": not evaluation_manifest.exists(),
        "validation_not_started": not validation.exists(),
        "failures": sorted(set(failures)),
    }
    if mode == "post-panel":
        payload["reused_artifacts_unchanged"] = reused_unchanged
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=("pre-resume", "post-panel"), required=True
    )
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-scratch-root", type=Path, required=True)
    parser.add_argument("--source-hot-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--bench-config", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--pre-resume-evidence", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit_resume_source(
        mode=args.mode,
        source_output=args.source_output_root,
        source_scratch=args.source_scratch_root,
        source_hot=args.source_hot_root,
        business_revision=args.business_revision,
        bench_config=args.bench_config,
        study_config=args.study_config,
        pre_resume_evidence=args.pre_resume_evidence,
    )
    _atomic_json(args.json_output.resolve(), payload)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "mode": payload["mode"],
                "complete_date_count": payload["complete_date_count"],
                "missing_date_count": payload["missing_date_count"],
                "reused_date_count": payload["reused_date_count"],
                "processed_date_count": payload["processed_date_count"],
            },
            sort_keys=True,
        )
    )
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
