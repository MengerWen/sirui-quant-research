#!/usr/bin/env python3
"""Validate a completed Open5m proxy run and publish its result contract."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Mapping
from uuid import uuid4

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from algobench.cancel_phase_registry import CANCEL_PHASE_FAMILY_SIZES
from algobench.formal_preregister_loader import (
    load_count_proxy_registry,
    require_approved_formal_registry,
)
from algobench.historical_factor_retention import (
    logical_hash,
    read_retained_day_summaries,
)


SCHEMA_VERSION = "open5m-count-proxy-study-result-v3"
DEFAULT_FROZEN_GATE_BUNDLE_HASH = (
    "809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004"
)
RUN_PERIODS = {
    "canary": ("2026-04-01", "2026-04-01"),
    "q2": ("2026-04-01", "2026-06-30"),
    "full_history": ("2025-01-02", "2026-06-30"),
}
DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})\.telemetry\.json")


def build_result(
    *,
    expected_revision: str,
    output_root: str | Path,
    scratch_root: str | Path,
    run_kind: str,
    start: str,
    end: str,
    result_json: str | Path,
    observed_revision: str | None = None,
    registry_path: str | Path,
    expected_frozen_gate_bundle_hash: str = DEFAULT_FROZEN_GATE_BUNDLE_HASH,
    interval_contract_path: str | Path | None = None,
    allow_unapproved_research_canary: bool = False,
    retention_summary_path: str | Path | None = None,
) -> Path:
    if not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
        raise ValueError("expected_revision must be a full lowercase Git SHA")
    if run_kind not in RUN_PERIODS or (start, end) != RUN_PERIODS[run_kind]:
        raise ValueError("run kind and interval do not match the frozen contract")
    root = Path(output_root).expanduser().resolve()
    scratch = Path(scratch_root).expanduser().resolve()
    result_path = Path(result_json).expanduser().resolve()
    if result_path != root / "FORMAL_STUDY_RESULT.json":
        raise ValueError("result_json must be OUTPUT_ROOT/FORMAL_STUDY_RESULT.json")
    revision = observed_revision or _git_revision()
    if revision != expected_revision:
        raise ValueError("business revision differs from the expected revision")
    registry = load_count_proxy_registry(registry_path)
    require_approved_formal_registry(
        registry,
        allow_unapproved_research_canary=(
            allow_unapproved_research_canary and run_kind == "canary"
        ),
    )
    family_counts = phase_family_counts(registry)
    expected_gate_hash = str(expected_frozen_gate_bundle_hash).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_gate_hash):
        raise ValueError("expected frozen gate bundle hash must be SHA-256")
    panel_only = run_kind == "canary"

    formal_guard = _read_guard(root / "run/guards/formal_panel.manifest_path")
    evaluation_guard = (
        None
        if panel_only
        else _read_guard(root / "run/guards/evaluation.manifest_path")
    )
    guards = [("formal", formal_guard)]
    if evaluation_guard is not None:
        guards.append(("evaluation", evaluation_guard))
    for name, guard in guards:
        if int(guard.get("exit_code", -1)) != 0:
            raise ValueError(f"{name} guard did not exit successfully")
        watchdog = guard.get("watchdog", {})
        if not isinstance(watchdog, Mapping) or not watchdog.get("enabled"):
            raise ValueError(f"{name} guard watchdog was not enabled")
        if watchdog.get("triggered"):
            raise ValueError(f"{name} guard watchdog triggered")
        if guard.get("lock_name") != "heavy_task":
            raise ValueError(f"{name} guard lacks the heavy_task lock contract")
        if _memory_max_bytes(guard.get("memory_max")) != 100 * 1024**3:
            raise ValueError(f"{name} guard memory limit differs from 100G")
        if _oom_events(guard) > 0:
            raise ValueError(f"{name} guard observed an OOM event")

    evaluation_path = root / "evaluation/EVALUATION_RESULT.json"
    evaluation: dict[str, object] | None = None
    if panel_only:
        if evaluation_path.exists() or (root / "evaluation").exists():
            raise ValueError("panel-only canary may not create evaluation outputs")
    else:
        evaluation = _read_json(evaluation_path)
        if evaluation.get("status") != "success":
            raise ValueError("evaluation result is incomplete")
        expected_evaluation = {
            "run_kind": run_kind,
            "start": start,
            "end": end,
            "registry_hash": registry.registry_hash,
            "factor_count": len(registry.factor_ids),
            "min_names": 30,
        }
        for key, value in expected_evaluation.items():
            if evaluation.get(key) != value:
                raise ValueError(f"evaluation result differs at {key}")

    telemetry_paths = sorted(
        (root / "output/panel_win0930_0935/shards").glob(
            "date=*.telemetry.json"
        )
    )
    retained_evidence: list[str] = []
    retained_mode = False
    retained_rows: list[dict[str, object]] = []
    if not telemetry_paths:
        if retention_summary_path is None:
            raise ValueError("no panel telemetry or retained day summary was published")
        retained_mode = True
        retained = read_retained_day_summaries(retention_summary_path)
        marker = f"/{root.name}/output/panel_win0930_0935/shards/"
        retained = retained[retained["source_key"].astype(str).str.contains(marker, regex=False)]
        for raw in retained.to_dict(orient="records"):
            payload = {
                key: (None if pd.isna(value) else value)
                for key, value in raw.items()
                if not key.endswith("_json")
            }
            for column in ("timing_seconds", "multi_window_execution"):
                encoded = raw.get(f"{column}_json")
                payload[column] = json.loads(encoded) if isinstance(encoded, str) else {}
            retained_rows.append(payload)
            retained_evidence.append(str(raw["source_key"]))
        if not retained_rows:
            raise ValueError("retained day summary has no rows for this output root")
    panel_days: list[str] = []
    panel_telemetry: list[dict[str, object]] = []
    telemetry_inputs = (
        [(DATE_RE.fullmatch(path.name).group(1), _read_json(path)) for path in telemetry_paths]
        if telemetry_paths
        else [(str(payload["date"]), payload) for payload in retained_rows]
    )
    for day, payload in telemetry_inputs:
        if not start <= day <= end:
            continue
        if day in {"2026-03-23", "2026-03-24", "2026-03-25", "2026-03-26", "2026-03-27"}:
            raise ValueError("calibration dates may not enter the evaluation panel")
        if payload.get("status") != "success":
            raise ValueError(f"panel day is incomplete: {day}")
        if retained_mode:
            if payload.get("formal_column_count") != len(registry.factor_ids) or payload.get(
                "formal_columns_sha256"
            ) != logical_hash(list(registry.factor_ids)):
                raise ValueError(f"retained panel factor inventory mismatch: {day}")
        else:
            columns = payload.get("formal_columns")
            if columns != list(registry.factor_ids):
                raise ValueError(f"panel factor inventory mismatch: {day}")
        if payload.get("registry_hash") != registry.registry_hash:
            raise ValueError(f"panel registry hash mismatch: {day}")
        if payload.get("quantity_gate_fraction") != 0.10:
            raise ValueError(f"panel does not bind the exact 10% quantity gate: {day}")
        if payload.get("limit_price_gate_ticks") is not None:
            raise ValueError(f"panel unexpectedly applies an ordinary price hard gate: {day}")
        if (
            payload.get("pair_candidate_window_seconds") != 3.0
            or payload.get("pair_candidate_window_events") is not None
            or payload.get("response_lookback_seconds") != 1.0
        ):
            raise ValueError(f"panel candidate horizon contract mismatch: {day}")
        if payload.get("frozen_gate_bundle_hash") != expected_gate_hash:
            raise ValueError(f"panel frozen gate bundle hash mismatch: {day}")
        if panel_only:
            execution = payload.get("multi_window_execution")
            consumers = (
                execution.get("consumer_order")
                if isinstance(execution, Mapping)
                else None
            )
            if consumers != ["formal_panel_win0930_0935"]:
                raise ValueError(f"panel-only consumer contract mismatch: {day}")
            if execution.get("query_data_time_upper_bound") != f"{day} 09:35:00":
                raise ValueError(f"panel-only query cutoff mismatch: {day}")
        block_manifest = Path(str(payload.get("factor_block_manifest", "")))
        if not block_manifest.is_file():
            raise ValueError(f"factor block manifest is missing: {day}")
        block = _read_json(block_manifest)
        metadata = block.get("metadata", {})
        if not isinstance(metadata, Mapping) or metadata.get("factor_count") != len(
            registry.factor_ids
        ):
            raise ValueError(f"factor block count mismatch: {day}")
        if metadata.get("registry_hash") != registry.registry_hash:
            raise ValueError(f"factor block registry hash mismatch: {day}")
        block_rows = metadata.get("blocks")
        if not isinstance(block_rows, list):
            raise ValueError(f"factor block inventory is missing: {day}")
        block_factor_ids = [
            str(factor_id)
            for row in block_rows
            if isinstance(row, Mapping)
            for factor_id in row.get("factor_ids", ())
        ]
        if block_factor_ids != list(registry.factor_ids):
            raise ValueError(f"factor block ids mismatch: {day}")
        panel_days.append(day)
        panel_telemetry.append(payload)
    if not panel_days:
        raise ValueError("no panel days fall inside the requested interval")
    expected_panel_days = _expected_interval_dates(
        run_kind=run_kind,
        start=start,
        end=end,
        interval_contract_path=interval_contract_path,
    )
    if expected_panel_days is not None and tuple(panel_days) != expected_panel_days:
        raise ValueError("panel days differ from interval contract")
    if evaluation is not None and evaluation.get("day_count") != len(panel_days):
        raise ValueError("evaluation day count differs from panel days")
    quantity_rejected = sum(
        int(payload.get("pair_qty_gate_rejected_count", 0))
        for payload in panel_telemetry
    )
    if quantity_rejected <= 0:
        raise ValueError("10% quantity gate did not reject any enumerated pair")

    forbidden = (
        root / "output/pair_candidates",
        root / "output/.pair-candidate-staging",
    )
    if any(path.exists() for path in forbidden):
        raise ValueError("forbidden pair candidate artifacts were persisted")
    started_epoch = float(
        (root / "run/started_epoch").read_text(encoding="utf-8").strip()
    )
    now_epoch = datetime.now(timezone.utc).timestamp()
    formal_resource = _resource_usage(formal_guard)
    evaluation_resource = (
        _resource_usage(evaluation_guard)
        if evaluation_guard is not None
        else None
    )
    formal_wall_seconds = float(formal_resource.get("wall_seconds", float("inf")))
    if run_kind == "canary" and formal_wall_seconds > 360.0:
        raise ValueError(
            "single-day formal panel exceeded the required 360-second limit"
        )
    timing = [
        payload.get("timing_seconds", {}) for payload in panel_telemetry
    ]
    modes = _observed_modes(panel_telemetry[0])
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "measurement_scope": (
            "panel_factor_only" if panel_only else "panel_and_evaluation"
        ),
        "revision": revision,
        "run_kind": run_kind,
        "start": start,
        "end": end,
        "wall_seconds": max(0.0, now_epoch - started_epoch),
        **modes,
        "factor_contract": {
            "formal_candidates": len(registry.formal_factor_ids),
            "diagnostics": 5,
            "total_columns": len(registry.factor_ids),
        },
        "phase_family_counts": family_counts,
        "resource_usage": {
            "formal_panel": formal_resource,
            **(
                {"evaluation": evaluation_resource}
                if evaluation_resource is not None
                else {}
            ),
        },
        "outputs": {
            "panel_day_count": len(panel_days),
            "panel_days": panel_days,
            **(
                {
                    "evaluation_result": str(evaluation_path),
                    "daily_ic": evaluation.get("outputs", {}).get("daily_ic"),
                    "period_summary": evaluation.get("outputs", {}).get(
                        "period_summary"
                    ),
                }
                if evaluation is not None
                else {}
            ),
            "scratch_root": str(scratch),
        },
        "validations": {
            "revision_matches": True,
            "date_contract_matches": True,
            "factor_contract_matches": True,
            "formal_guard_success": True,
            "evaluation_guard_success": (
                evaluation_guard is not None if not panel_only else True
            ),
            "watchdogs_clear": True,
            "oom_events_clear": True,
            "forbidden_pair_artifacts_absent": True,
            "evaluation_complete": evaluation is not None if not panel_only else True,
            "registry_hash_matches": True,
            "factor_ids_match_registry": True,
            "fixed_10pct_quantity_gate_bound": True,
            "quantity_gate_observed_rejecting_pairs": quantity_rejected > 0,
            "frozen_gate_bundle_hash_matches": True,
            "panel_only_consumer_scope": True if panel_only else None,
            "single_day_formal_panel_under_360_seconds": (
                formal_wall_seconds <= 360.0 if run_kind == "canary" else True
            ),
        },
        "performance_comparisons": {
            "interpretation": "observed values only; not a causal A/B and not a PASS/FAIL gate",
            "daily_extraction_seconds": [
                float(value.get("daily_extraction", 0.0)) for value in timing
            ],
            "daily_compute_seconds": [
                float(value.get("daily_compute", 0.0)) for value in timing
            ],
            "daily_write_seconds": [
                float(value.get("shard_write", 0.0)) for value in timing
            ],
            "single_day_formal_panel_wall_seconds": (
                formal_wall_seconds if run_kind == "canary" else None
            ),
            "single_day_required_limit_seconds": 360.0,
            "quantity_gate_rejected_count": quantity_rejected,
        },
        "execution_observability": {
            "formal_guard_manifest": formal_guard.get("manifest_path"),
            "formal_log": str(root / "run/logs/formal_panel.log"),
            **(
                {
                    "evaluation_guard_manifest": evaluation_guard.get(
                        "manifest_path"
                    ),
                    "evaluation_log": str(root / "run/logs/evaluation.log"),
                }
                if evaluation_guard is not None
                else {}
            ),
            **(
                {
                    "panel_telemetry_retention_summary": str(
                        Path(retention_summary_path).resolve()
                    ),
                    "retired_panel_telemetry_keys": retained_evidence,
                }
                if retained_mode
                else {"panel_telemetry": [str(path) for path in telemetry_paths]}
            ),
        },
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(payload, result_path)
    return result_path


def phase_family_counts(registry) -> dict[str, int]:
    """Return and validate the frozen cancel-phase family inventory."""

    counts = {family_id: 0 for family_id in CANCEL_PHASE_FAMILY_SIZES}
    for spec in registry.cancel_phase_specs:
        if spec.family_id not in counts:
            raise ValueError(f"unexpected cancel phase family: {spec.family_id}")
        counts[spec.family_id] += 1
    if counts != CANCEL_PHASE_FAMILY_SIZES:
        raise ValueError(
            "cancel phase family inventory differs from the frozen contract"
        )
    return counts


def _expected_interval_dates(
    *,
    run_kind: str,
    start: str,
    end: str,
    interval_contract_path: str | Path | None,
) -> tuple[str, ...] | None:
    if run_kind != "full_history":
        if interval_contract_path is not None:
            raise ValueError("interval contract is valid only for full_history")
        return None
    if interval_contract_path is None:
        raise ValueError("full_history requires an interval contract")
    payload = _read_json(Path(interval_contract_path).expanduser().resolve())
    dates = payload.get("trading_dates")
    if not isinstance(dates, list) or not dates:
        raise ValueError("interval contract has no trading_dates")
    expected = tuple(str(value) for value in dates)
    if (
        len(expected) != len(set(expected))
        or tuple(sorted(expected)) != expected
        or payload.get("actual_start") != expected[0]
        or payload.get("actual_end") != expected[-1]
        or payload.get("trading_date_count") != len(expected)
        or any(not start <= day <= end for day in expected)
    ):
        raise ValueError("interval contract trading dates are inconsistent")
    return expected


def _observed_modes(telemetry: Mapping[str, object]) -> dict[str, object]:
    pair = telemetry.get("pair_execution_plan", {})
    fingerprint = telemetry
    return {
        "train_artifact_mode": fingerprint.get(
            "train_artifact_mode", pair.get("train_artifact_mode", "observed_unknown")
        ),
        "pair_scoring_mode": fingerprint.get(
            "pair_scoring_mode", pair.get("pair_scoring_mode", "observed_unknown")
        ),
        "event_replay_mode": fingerprint.get("event_replay_mode", "observed_unknown"),
        "response_execution_mode": fingerprint.get(
            "response_execution_mode", "observed_unknown"
        ),
    }


def _read_guard(pointer: Path) -> dict[str, object]:
    if not pointer.is_file():
        raise FileNotFoundError(pointer)
    manifest = Path(pointer.read_text(encoding="utf-8").strip())
    payload = _read_json(manifest)
    payload["manifest_path"] = str(manifest)
    return payload


def _read_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


def _resource_usage(guard: Mapping[str, object]) -> Mapping[str, object]:
    value = guard.get("resource_usage", {})
    return value if isinstance(value, Mapping) else {}


def _memory_max_bytes(value: object) -> int:
    """Normalize the exact formats emitted by current and legacy guards."""

    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        return 0
    match = re.fullmatch(r"([1-9][0-9]*)([KMGT]?)", value.strip(), re.IGNORECASE)
    if match is None:
        return 0
    multiplier = {
        "": 1,
        "K": 1024,
        "M": 1024**2,
        "G": 1024**3,
        "T": 1024**4,
    }[match.group(2).upper()]
    return int(match.group(1)) * multiplier


def _oom_events(value: object) -> int:
    if isinstance(value, Mapping):
        return sum(
            int(item)
            for key, item in value.items()
            if key in {"oom", "oom_kill"} and isinstance(item, (int, float))
        ) + sum(_oom_events(item) for item in value.values())
    if isinstance(value, list):
        return sum(_oom_events(item) for item in value)
    return 0


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    if path.exists():
        raise FileExistsError(f"refusing to overwrite result: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--run-kind", choices=tuple(RUN_PERIODS), required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path)
    parser.add_argument(
        "--allow-unapproved-research-canary",
        action="store_true",
    )
    parser.add_argument(
        "--expected-frozen-gate-bundle-hash",
        default=DEFAULT_FROZEN_GATE_BUNDLE_HASH,
    )
    parser.add_argument("--result-json", type=Path, required=True)
    parser.add_argument("--retention-summary", type=Path)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    result = build_result(
        expected_revision=args.expected_revision,
        output_root=args.output_root,
        scratch_root=args.scratch_root,
        run_kind=args.run_kind,
        start=args.start,
        end=args.end,
        result_json=args.result_json,
        registry_path=args.registry,
        expected_frozen_gate_bundle_hash=(
            args.expected_frozen_gate_bundle_hash
        ),
        interval_contract_path=args.interval_contract,
        allow_unapproved_research_canary=(
            args.allow_unapproved_research_canary
        ),
        retention_summary_path=args.retention_summary,
    )
    print(json.dumps({"status": "complete", "result_json": str(result)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
