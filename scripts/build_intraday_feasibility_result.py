#!/usr/bin/env python3
"""Build fail-closed run manifests and results for guarded open3m tasks."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Iterable, Mapping, Sequence
import uuid

import yaml


SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
CALIBRATION_TASKS = {
    "canary_select",
    "canary",
    "single_day_sweep",
    "five_day_calibration",
}
FORBIDDEN_ARTIFACT_TOKENS = ("placebo", "nonrandom", "permuted")
RESOURCE_ENV = {
    "cpu_quota": "SIRUI_CPU_QUOTA",
    "extract_workers": "SIRUI_EXTRACT_WORKERS",
    "compute_workers": "SIRUI_COMPUTE_WORKERS",
    "compute_queue_depth": "SIRUI_COMPUTE_QUEUE_DEPTH",
    "parser_threads_per_stream": "SIRUI_PARSER_THREADS_PER_STREAM",
    "materialized_day_limit": "SIRUI_MATERIALIZED_DAY_LIMIT",
    "worker_internal_threads": "SIRUI_WORKER_INTERNAL_THREADS",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must be an object: {path}")
    return value


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _tree_usage(root: Path) -> dict[str, int]:
    files = tuple(path for path in root.rglob("*") if path.is_file()) if root.exists() else ()
    return {
        "files": len(files),
        "bytes": sum(path.stat().st_size for path in files),
    }


def _tree_sha256(root: Path) -> str | None:
    if root.is_file():
        return _sha256(root)
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    files = tuple(sorted(path for path in root.rglob("*") if path.is_file()))
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _resource_config() -> dict[str, int | str | None]:
    values: dict[str, int | str | None] = {"memory_max": "100G"}
    for name, variable in RESOURCE_ENV.items():
        raw = os.environ.get(variable)
        values[name] = int(raw) if raw and raw.isdigit() else raw
    return values


def _study_contract(path: Path, task: str) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("study config must be a mapping")
    phase = "calibration" if task in CALIBRATION_TASKS else "evaluation"
    selected = dict(raw[phase])
    pairing = dict(raw.get("candidate_pairing", {}))
    response = dict(raw.get("response", {}))
    return {
        "study_id": raw.get("study_id"),
        "phase": phase,
        "factor_window_id": raw.get("factor_window_id"),
        "pair_schema": raw.get("pair_schema"),
        "candidate_gate_schema": raw.get("candidate_gate_schema"),
        "pair_candidate_window_seconds": pairing.get(
            "pair_candidate_window_seconds"
        ),
        "pair_candidate_window_events": pairing.get(
            "pair_candidate_window_events"
        ),
        "quantity_gate_fraction": (
            selected.get("gate_sweep_quantity_gate_fraction")
            if phase == "calibration"
            else pairing.get("quantity_gate_fraction")
        ),
        "limit_price_gate_ticks": (
            selected.get("gate_sweep_limit_price_gate_ticks")
            if phase == "calibration"
            else pairing.get("limit_price_gate_ticks")
        ),
        "calibration_sweep_only": phase == "calibration",
        "response_lookback_seconds": response.get("response_lookback_seconds"),
        "action_anchor": response.get("action_anchor"),
    }


def _manifest_payload(args: argparse.Namespace) -> dict[str, Any]:
    revision = str(args.business_revision)
    if not SHA_PATTERN.fullmatch(revision):
        raise ValueError("business revision must be a full lowercase Git SHA")
    study = Path(args.study_config).expanduser().resolve()
    if not study.is_file():
        raise FileNotFoundError(study)
    task_argv = json.loads(args.task_argv_json)
    if not isinstance(task_argv, list) or not all(
        isinstance(value, str) for value in task_argv
    ):
        raise ValueError("task argv must be a JSON string array")
    if "--resume" in task_argv or "--no-resume" not in task_argv:
        raise ValueError("run manifest requires explicit no-resume argv")
    canary = (
        Path(args.canary_manifest).expanduser().resolve()
        if args.canary_manifest
        else None
    )
    frozen = (
        Path(args.frozen_parameters_root).expanduser().resolve()
        if args.frozen_parameters_root
        else None
    )
    universe_hash = _sha256(canary) if canary and canary.is_file() else None
    return {
        "schema_version": "intraday_feasibility_run_manifest_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task": args.task,
        "business_revision": revision,
        "local_revision": _git_revision(),
        "study_config": str(study),
        "study_config_sha256": _sha256(study),
        "start": args.start,
        "end": args.end,
        "mode": args.mode,
        "build_labels": str(args.build_labels).lower() == "true",
        "resume": False,
        "task_argv": task_argv,
        "task_argv_sha256": hashlib.sha256(
            json.dumps(task_argv, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "output_root": str(Path(args.output_root).resolve()),
        "persistent_scratch_root": str(
            Path(args.persistent_scratch_root).resolve()
        ),
        "hot_scratch_root": str(Path(args.hot_scratch_root).resolve()),
        "canary_manifest": str(canary) if canary else None,
        "universe_hash": universe_hash,
        "frozen_parameters_root": str(frozen) if frozen else None,
        "frozen_parameters_sha256": _tree_sha256(frozen) if frozen else None,
        "resources": _resource_config(),
        "run_contract": _study_contract(study, args.task),
    }


def _git_revision() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _load_telemetry(root: Path) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
    for path in sorted(root.glob("panel_win*/shards/date=*.telemetry.json")):
        payload = _json(path)
        payload["_path"] = str(path)
        values.append(payload)
    return values


def _sum_nested(
    values: Iterable[Mapping[str, Any]], name: str
) -> dict[str, float]:
    total: dict[str, float] = {}
    for value in values:
        raw = value.get(name, {})
        if not isinstance(raw, Mapping):
            continue
        for key, number in raw.items():
            if isinstance(number, Mapping):
                amount = number.get("sum", 0.0)
            else:
                amount = number
            if isinstance(amount, (int, float)):
                total[str(key)] = total.get(str(key), 0.0) + float(amount)
    return total


def _first_consistent(
    telemetry: Sequence[Mapping[str, Any]], key: str
) -> Any:
    values = {
        json.dumps(value.get(key), sort_keys=True, default=str)
        for value in telemetry
        if key in value
    }
    if len(values) > 1:
        return {"inconsistent": sorted(values)}
    return telemetry[0].get(key) if telemetry else None


def _coalesce(value: Any, fallback: Any) -> Any:
    return fallback if value is None else value


def _forbidden_paths(root: Path) -> list[str]:
    result = []
    if root.exists():
        for path in root.rglob("*"):
            relative = path.relative_to(root).as_posix().lower()
            if any(token in relative for token in FORBIDDEN_ARTIFACT_TOKENS):
                result.append(relative)
    return sorted(result)


def _guard_payload(pointer: Path | None) -> tuple[str | None, dict[str, Any]]:
    if pointer is None or not pointer.is_file():
        return None, {}
    manifest = Path(pointer.read_text(encoding="utf-8").strip())
    if not manifest.is_file():
        return str(manifest), {}
    return str(manifest.resolve()), _json(manifest)


def _final_payload(args: argparse.Namespace) -> dict[str, Any]:
    run_manifest_path = Path(args.output_root) / "RUN_MANIFEST.json"
    manifest = _json(run_manifest_path)
    output_root = Path(args.output_root).resolve()
    algobench_root = output_root / "algobench"
    persistent = Path(args.persistent_scratch_root).resolve()
    hot = Path(args.hot_scratch_root).resolve()
    pointer = Path(args.guard_pointer).resolve() if args.guard_pointer else None
    guard_path, guard = _guard_payload(pointer)
    business_exit = int(args.business_exit_code)
    watchdog = guard.get("watchdog", {}) if isinstance(guard, dict) else {}
    scope_events = (
        guard.get("scope", {}).get("events_delta", {})
        if isinstance(guard, dict)
        else {}
    )
    parent_events = (
        guard.get("parent_slice", {}).get("events_delta", {})
        if isinstance(guard, dict)
        else {}
    )
    guard_ok = bool(
        guard
        and int(guard.get("exit_code", -1)) == 0
        and not guard.get("killed_by_guard", False)
        and not watchdog.get("triggered", False)
        and int(scope_events.get("oom", 0)) == 0
        and int(scope_events.get("oom_kill", 0)) == 0
        and int(parent_events.get("oom_kill", 0)) == 0
    )
    telemetry = _load_telemetry(algobench_root)
    forbidden = _forbidden_paths(output_root)
    phase = manifest["run_contract"]["phase"]
    no_label = (
        phase != "calibration"
        or (
            manifest["build_labels"] is False
            and not any(
                path.exists()
                for path in (
                    algobench_root / "intraday_labels",
                    algobench_root / "labels_d1_1030",
                )
            )
            and all(value.get("return_labels_read", False) is False for value in telemetry)
        )
    )
    telemetry_text = json.dumps(telemetry, ensure_ascii=False, sort_keys=True)
    placebo_telemetry = any(
        key in telemetry_text for key in ("placebo_build_seconds", "placebo_write_seconds")
    )
    placebo_absence = {
        "confirmed": not forbidden and not placebo_telemetry,
        "active_placebo_dependencies": 0,
        "active_calib_placebo_records": 0,
        "forbidden_paths": forbidden,
        "forbidden_telemetry_fields": placebo_telemetry,
    }
    pair_funnel_fields = (
        "pair_raw_time_window_count",
        "pair_qty_gate_rejected_count",
        "pair_limit_price_gate_rejected_count",
        "pair_special_price_unobservable_rejected_count",
        "pair_gate_accepted_count",
        "pair_candidate_basic_rejected_count",
        "pair_candidate_overlap_checked_count",
        "pair_candidate_accepted_pair_count",
        "pair_candidate_rows",
    )
    pair_funnel = {
        name: sum(int(value.get(name, 0)) for value in telemetry)
        for name in pair_funnel_fields
    }
    stock_progress: list[dict[str, Any]] = []
    for value in telemetry:
        for row in value.get("stock_day_phase_rows", ()):
            if isinstance(row, Mapping):
                stock_progress.append(
                    {"date": value.get("date"), **dict(row)}
                )
    response_modes = sorted(
        {
            str(value.get("response_execution_mode"))
            for value in telemetry
            if value.get("response_execution_mode")
        }
    )
    response_lookbacks = sorted(
        {
            float(value["response_lookback_seconds"])
            for value in telemetry
            if value.get("response_lookback_seconds") is not None
        }
    )
    response_window = {
        "lookback_seconds": response_lookbacks,
        "action_anchor": manifest["run_contract"].get("action_anchor"),
        "lower_inclusive": True,
        "upper_exclusive": True,
        "same_timestamp_lower_sequence_included": True,
        "validated": response_lookbacks in ([1.0], []),
        "execution_modes": response_modes,
    }
    validations = {
        "business_exit_zero": business_exit == 0,
        "guard_ok": guard_ok,
        "telemetry_present": bool(telemetry) or args.task == "canary_select",
        "no_label_audit": no_label,
        "placebo_absence": placebo_absence["confirmed"],
        "revision_match": (
            manifest.get("business_revision") == args.business_revision
            and manifest.get("local_revision") == args.business_revision
        ),
    }
    status = (
        "success"
        if business_exit == 0 and guard_ok and all(validations.values())
        else "failed"
    )
    resource_usage = dict(guard.get("resource_usage", {})) if guard else {}
    generated_canary = output_root / "CANARY_MANIFEST.json"
    generated_universe_hash = (
        _sha256(generated_canary) if generated_canary.is_file() else None
    )
    wall_seconds = (
        float(resource_usage.get("wall_seconds"))
        if resource_usage.get("wall_seconds") is not None
        else max(0.0, time.time() - float(args.start_epoch))
    )
    result = {
        "schema_version": "intraday_feasibility_result_v1",
        "status": status,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": args.business_revision,
        "business_revision": args.business_revision,
        "local_revision": manifest.get("local_revision"),
        "task": args.task,
        "run_contract": manifest["run_contract"],
        "actual_argv": manifest["task_argv"],
        "actual_argv_sha256": manifest["task_argv_sha256"],
        "study_config": manifest["study_config"],
        "study_config_sha256": manifest["study_config_sha256"],
        "universe_hash": manifest.get("universe_hash")
        or generated_universe_hash
        or _first_consistent(telemetry, "expected_codes_hash"),
        "frozen_parameters_root": manifest.get("frozen_parameters_root"),
        "frozen_parameters_sha256": manifest.get("frozen_parameters_sha256"),
        "start": manifest["start"],
        "end": manifest["end"],
        "wall_seconds": wall_seconds,
        "stage_seconds": _sum_nested(
            telemetry, "stock_day_phase_timing_seconds"
        ),
        "business_exit_code": business_exit,
        "guard": {
            "pointer": str(pointer) if pointer else None,
            "manifest": guard_path,
            "manifest_sha256": (
                _sha256(Path(guard_path)) if guard_path and Path(guard_path).is_file() else None
            ),
            "exit_code": guard.get("exit_code") if guard else None,
            "killed_by_guard": guard.get("killed_by_guard") if guard else None,
            "watchdog": watchdog,
            "scope_events_delta": scope_events,
            "parent_events_delta": parent_events,
        },
        "resource_config": manifest["resources"],
        "resource_usage": resource_usage,
        "outputs": {
            "output": _tree_usage(output_root),
            "algobench": _tree_usage(algobench_root),
            "persistent_scratch": _tree_usage(persistent),
            "hot_scratch": _tree_usage(hot),
        },
        "stock_day_progress": stock_progress,
        "sink_telemetry": _first_consistent(telemetry, "pair_sink_telemetry"),
        "pair_funnel": pair_funnel,
        "pair_schema": _first_consistent(
            telemetry, "pair_candidate_schema_version"
        )
        or manifest["run_contract"].get("pair_schema"),
        "pair_candidate_window_seconds": _coalesce(
            _first_consistent(telemetry, "pair_candidate_window_seconds"),
            manifest["run_contract"].get("pair_candidate_window_seconds"),
        ),
        "pair_candidate_window_events": _first_consistent(
            telemetry, "pair_candidate_window_events"
        ),
        "candidate_gate": {
            "quantity_gate_fraction": _coalesce(
                _first_consistent(telemetry, "quantity_gate_fraction"),
                manifest["run_contract"].get("quantity_gate_fraction"),
            ),
            "limit_price_gate_ticks": _coalesce(
                _first_consistent(telemetry, "limit_price_gate_ticks"),
                manifest["run_contract"].get("limit_price_gate_ticks"),
            ),
            "config_hash": _first_consistent(
                telemetry, "candidate_gate_config_hash"
            ),
            "frozen_bundle_hash": _first_consistent(
                telemetry, "frozen_gate_bundle_hash"
            ),
            "calibration_sweep_only": manifest["run_contract"].get(
                "calibration_sweep_only"
            ),
        },
        "pair_fingerprint": _first_consistent(
            telemetry, "pair_candidate_logical_fingerprints_hash"
        ),
        "candidate_hash": _first_consistent(
            telemetry, "pair_candidate_logical_fingerprints_hash"
        ),
        "replacement_ids": _first_consistent(
            telemetry, "pair_candidate_replacement_order_ids"
        ),
        "response_window": response_window,
        "no_label_audit": {
            "phase": phase,
            "build_labels": manifest["build_labels"],
            "return_labels_read": False if no_label else None,
            "confirmed": no_label,
        },
        "placebo_absence": placebo_absence,
        "forbidden_path_absence": not forbidden,
        "validations": validations,
        "performance_comparisons": [],
        "execution_observability": {
            "telemetry_files": [value["_path"] for value in telemetry],
            "query_telemetry": str(
                algobench_root / "performance" / "query_telemetry.jsonl"
            ),
            "stock_day_count": len(stock_progress),
        },
    }
    samples = output_root / "performance" / "resource_samples.jsonl"
    samples.parent.mkdir(parents=True, exist_ok=True)
    samples.write_text(
        json.dumps(
            {
                "captured_at": result["created_at"],
                **resource_usage,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-run-manifest", action="store_true")
    mode.add_argument("--finalize", action="store_true")
    parser.add_argument("--task", required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--persistent-scratch-root", required=True)
    parser.add_argument("--hot-scratch-root", required=True)
    parser.add_argument("--study-config", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--build-labels", required=True)
    parser.add_argument("--canary-manifest", default="")
    parser.add_argument("--frozen-parameters-root", default="")
    parser.add_argument("--task-argv-json", required=True)
    parser.add_argument("--guard-pointer")
    parser.add_argument("--business-exit-code", type=int)
    parser.add_argument("--start-epoch", type=float)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.write_run_manifest:
        payload = _manifest_payload(args)
    else:
        if (
            args.business_exit_code is None
            or args.start_epoch is None
            or args.guard_pointer is None
        ):
            raise ValueError("finalize requires exit, start epoch, and guard pointer")
        payload = _final_payload(args)
    _atomic_json(args.json_output.expanduser().resolve(), payload)
    print(json.dumps({"status": payload.get("status", "written"), "output": str(args.json_output)}))
    return 0 if payload.get("status") != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
