#!/usr/bin/env python3
"""Summarize one guarded full-day open3m feasibility benchmark."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
import uuid


MAX_MEMORY_BYTES = 100 * 1024**3
AUTO_PROCEED_SECONDS = 60 * 60
HARD_STOP_SECONDS = 120 * 60
PAIR_STAGE_NAMES = ("pair_dispatch_total", "pair_sink_finish")
RESPONSE_STAGE_NAMES = (
    "response_fused_scan_seconds",
    "response_block_query_seconds",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must contain an object: {path}")
    return value


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"required {name} evidence is missing")
    return value


def _number(
    values: Mapping[str, Any],
    name: str,
    *,
    integer: bool = False,
    nullable: bool = False,
) -> int | float | None:
    if name not in values:
        raise ValueError(f"required resource metric is missing: {name}")
    raw = values[name]
    if raw is None and nullable:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"resource metric is not numeric: {name}")
    if float(raw) < 0:
        raise ValueError(f"resource metric is negative: {name}")
    return int(raw) if integer else float(raw)


def _resource_samples(path: Path) -> tuple[Mapping[str, Any], ...]:
    if not path.is_file():
        raise FileNotFoundError(path)
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, Mapping):
            raise ValueError("resource sample must be a JSON object")
        rows.append(value)
    if not rows:
        raise ValueError("resource samples are empty")
    return tuple(rows)


def _telemetry(root: Path) -> tuple[dict[str, Any], ...]:
    values = tuple(
        _json(path)
        for path in sorted(
            (root / "algobench").glob(
                "panel_win*/shards/date=*.telemetry.json"
            )
        )
    )
    if not values:
        raise ValueError("required day telemetry is missing")
    return values


def _response_observations(
    telemetry: Iterable[Mapping[str, Any]],
) -> tuple[float, int]:
    seconds = 0.0
    selected_rows = 0
    observed = 0
    for day in telemetry:
        stock_values = day.get("stock_response_telemetry")
        if not isinstance(stock_values, list):
            continue
        for stock in stock_values:
            if not isinstance(stock, Mapping):
                continue
            evaluator = stock.get("response_evaluator")
            if not isinstance(evaluator, Mapping):
                continue
            observed += 1
            for name in RESPONSE_STAGE_NAMES:
                raw = evaluator.get(name, 0.0)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    raise ValueError(f"invalid response telemetry: {name}")
                seconds += float(raw)
            raw_rows = evaluator.get("response_selected_impact_rows", 0)
            if isinstance(raw_rows, bool) or not isinstance(
                raw_rows, (int, float)
            ):
                raise ValueError("invalid response selected-impact telemetry")
            selected_rows += int(raw_rows)
    if observed == 0:
        raise ValueError("required stock response telemetry is missing")
    return seconds, selected_rows


def _contains_true_key(value: object, key: str) -> bool:
    if isinstance(value, Mapping):
        return value.get(key) is True or any(
            _contains_true_key(child, key) for child in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_true_key(child, key) for child in value)
    return False


def _events_clean(guard: Mapping[str, Any]) -> bool:
    for container in ("scope", "parent_slice"):
        raw = guard.get(container, {})
        events = raw.get("events_delta", {}) if isinstance(raw, Mapping) else {}
        if not isinstance(events, Mapping):
            return False
        for name in ("oom", "oom_kill", "oom_group_kill"):
            if int(events.get(name, 0)) != 0:
                return False
    return True


def _forbidden_candidate_paths_absent(root: Path) -> bool:
    pair_root = root / "algobench" / "pair_candidates"
    if pair_root.exists():
        return False
    return not any(
        path.name == ".pair-candidate-staging"
        for path in root.rglob(".pair-candidate-staging")
    )


def summarize(output_root: str | Path) -> dict[str, Any]:
    root = Path(output_root).expanduser().resolve()
    result_path = root / "INTRADAY_FEASIBILITY_RESULT.json"
    result = _json(result_path)
    if result.get("task") != "single_day_sweep":
        raise ValueError("performance summary requires task=single_day_sweep")
    guard_result = _mapping(result.get("guard"), "result guard")
    guard_path = Path(str(guard_result.get("manifest", ""))).expanduser()
    if not guard_path.is_absolute():
        raise ValueError("guard manifest path must be absolute")
    guard_path = guard_path.resolve()
    guard = _json(guard_path)
    guard_hash = _sha256(guard_path)
    if guard_result.get("manifest_sha256") != guard_hash:
        raise ValueError("guard manifest SHA-256 mismatch")

    samples_path = root / "performance" / "resource_samples.jsonl"
    samples = _resource_samples(samples_path)
    telemetry = _telemetry(root)
    stock_progress = result.get("stock_day_progress")
    if not isinstance(stock_progress, list) or not stock_progress:
        raise ValueError("required stock-day progress is missing")
    sink_telemetry = _mapping(result.get("sink_telemetry"), "sink telemetry")
    if not any(
        isinstance(value, Mapping) and int(value.get("instance_count", 0)) > 0
        for value in sink_telemetry.values()
    ):
        raise ValueError("sink telemetry has no completed instances")

    resources = _mapping(guard.get("resource_usage"), "guard resources")
    wall_seconds = float(_number(resources, "wall_seconds"))
    cpu_seconds = float(_number(resources, "cpu_usage_seconds"))
    peak_rss_bytes = int(
        _number(resources, "memory_peak_bytes", integer=True)
    )
    swap_peak_bytes = int(
        _number(resources, "swap_peak_bytes", integer=True)
    )
    io_read_bytes = _number(
        resources, "io_read_bytes", integer=True, nullable=True
    )
    io_write_bytes = _number(
        resources, "io_write_bytes", integer=True, nullable=True
    )
    for required in (
        "wall_seconds",
        "cpu_usage_seconds",
        "memory_peak_bytes",
        "swap_peak_bytes",
        "io_read_bytes",
        "io_write_bytes",
    ):
        if not any(required in sample for sample in samples):
            raise ValueError(f"resource samples omit {required}")

    funnel = _mapping(result.get("pair_funnel"), "pair funnel")
    raw_pairs = int(funnel.get("pair_raw_time_window_count", -1))
    accepted_pairs = int(funnel.get("pair_gate_accepted_count", -1))
    reject_names = (
        "pair_qty_gate_rejected_count",
        "pair_limit_price_gate_rejected_count",
        "pair_special_price_unobservable_rejected_count",
    )
    rejects = sum(int(funnel.get(name, -1)) for name in reject_names)
    pair_funnel_conserved = (
        raw_pairs >= 0
        and accepted_pairs >= 0
        and all(int(funnel.get(name, -1)) >= 0 for name in reject_names)
        and raw_pairs == accepted_pairs + rejects
    )
    pair_reduction_ratio = (
        1.0 - accepted_pairs / raw_pairs if raw_pairs else 0.0
    )

    stages = _mapping(result.get("stage_seconds"), "stage breakdown")
    if any(name not in stages for name in PAIR_STAGE_NAMES):
        raise ValueError("pair stage breakdown is incomplete")
    pair_seconds = sum(float(stages[name]) for name in PAIR_STAGE_NAMES)
    response_seconds, selected_impact_rows = _response_observations(telemetry)
    response_share = (
        response_seconds / pair_seconds if pair_seconds > 0 else 0.0
    )

    progress_rows = [
        row for row in stock_progress if isinstance(row, Mapping)
    ]
    if len(progress_rows) != len(stock_progress):
        raise ValueError("stock-day progress contains a non-object row")
    stock_ids = {
        (str(row.get("date", "")), str(row.get("code", "")))
        for row in progress_rows
    }
    if any(not day or not code for day, code in stock_ids):
        raise ValueError("stock-day progress identity is incomplete")
    hottest = max(
        progress_rows,
        key=lambda row: (
            float(row.get("worker_total", -1.0)),
            str(row.get("code", "")),
        ),
    )

    response = result.get("response_window", {})
    no_label = result.get("no_label_audit", {})
    placebo = result.get("placebo_absence", {})
    forbidden_candidates = _forbidden_candidate_paths_absent(root)
    telemetry_and_result = (result, *telemetry)
    checks = {
        "business_result_success": result.get("status") == "success",
        "guard_exit_zero": int(guard.get("exit_code", -1)) == 0,
        "guard_not_killed": guard.get("killed_by_guard") is False,
        "watchdog_not_triggered": (
            isinstance(guard.get("watchdog"), Mapping)
            and guard["watchdog"].get("triggered") is False
        ),
        "oom_absent": _events_clean(guard),
        "memory_within_100gib": peak_rss_bytes <= MAX_MEMORY_BYTES,
        "pair_funnel_conserved": pair_funnel_conserved,
        "candidate_not_truncated": not any(
            _contains_true_key(value, "candidate_truncated")
            for value in telemetry_and_result
        ),
        "response_exactly_one_second": (
            isinstance(response, Mapping)
            and response.get("lookback_seconds") in ([1.0], (1.0,), 1.0)
            and response.get("validated") is True
            and response.get("lower_inclusive") is True
            and response.get("upper_exclusive") is True
        ),
        "no_label_reads": (
            isinstance(no_label, Mapping)
            and no_label.get("build_labels") is False
            and no_label.get("return_labels_read") is False
            and no_label.get("confirmed") is True
        ),
        "placebo_absent": (
            isinstance(placebo, Mapping)
            and placebo.get("confirmed") is True
            and placebo.get("active_placebo_dependencies") == 0
            and placebo.get("active_calib_placebo_records") == 0
            and not placebo.get("forbidden_paths")
            and placebo.get("forbidden_telemetry_fields") is False
        ),
        "forbidden_candidate_paths_absent": forbidden_candidates,
    }
    correctness_passed = all(checks.values())
    if not correctness_passed or wall_seconds > HARD_STOP_SECONDS:
        decision = "hard_stop"
    elif wall_seconds > AUTO_PROCEED_SECONDS:
        decision = "require_user_approval"
    else:
        decision = "proceed_five_day_calibration"

    outputs = result.get("outputs")
    if not isinstance(outputs, Mapping):
        raise ValueError("output/scratch usage is missing")
    mechanical = {
        "method": "single_day_observation_multiplied_by_five",
        "observed_days": 1,
        "projected_days": 5,
        "five_day_wall_seconds": wall_seconds * 5,
        "five_day_cpu_seconds": cpu_seconds * 5,
        "five_day_io_read_bytes": (
            int(io_read_bytes) * 5 if io_read_bytes is not None else None
        ),
        "five_day_io_write_bytes": (
            int(io_write_bytes) * 5 if io_write_bytes is not None else None
        ),
        "five_day_output_bytes": (
            int(outputs.get("output", {}).get("bytes", 0)) * 5
            if isinstance(outputs.get("output"), Mapping)
            else None
        ),
        "is_observed": False,
    }
    slowest = sorted(
        (dict(row) for row in progress_rows),
        key=lambda row: (
            -float(row.get("worker_total", 0.0)),
            str(row.get("code", "")),
        ),
    )[:20]
    return {
        "schema_version": "intraday_feasibility_performance_summary_v1",
        "status": (
            "pass"
            if correctness_passed and wall_seconds <= HARD_STOP_SECONDS
            else "fail"
        ),
        "decision": decision,
        "business_revision": result.get("business_revision"),
        "result_json": str(result_path),
        "result_json_sha256": _sha256(result_path),
        "guard_manifest": str(guard_path),
        "guard_manifest_sha256": guard_hash,
        "resource_samples": str(samples_path),
        "resource_samples_sha256": _sha256(samples_path),
        "wall_seconds": wall_seconds,
        "cpu_seconds": cpu_seconds,
        "peak_rss_bytes": peak_rss_bytes,
        "swap_peak_bytes": swap_peak_bytes,
        "io_read_bytes": io_read_bytes,
        "io_write_bytes": io_write_bytes,
        "stock_count": len(stock_ids),
        "raw_time_window_pairs": raw_pairs,
        "gate_accepted_pairs": accepted_pairs,
        "gate_calibration_input_rows": accepted_pairs,
        "pair_reduction_ratio": pair_reduction_ratio,
        "pair_seconds": pair_seconds,
        "response_seconds": response_seconds,
        "response_share": response_share,
        "selected_impact_rows": selected_impact_rows,
        "hottest_stock_wall_seconds": float(hottest["worker_total"]),
        "hottest_stock_candidate_count": int(
            hottest.get("accepted_pair_count", 0)
        ),
        "no_placebo_confirmed": checks["placebo_absent"],
        "forbidden_candidate_paths_absent": forbidden_candidates,
        "output_and_scratch_usage": dict(outputs),
        "stage_breakdown_seconds": dict(stages),
        "slowest_stocks": slowest,
        "correctness_checks": checks,
        "mechanical_extrapolations": mechanical,
    }


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = summarize(args.output_root)
    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {"status": "fail", "error": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1
    if args.json_output:
        _atomic_json(args.json_output.expanduser().resolve(), payload)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
