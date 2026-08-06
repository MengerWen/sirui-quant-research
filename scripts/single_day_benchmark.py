#!/usr/bin/env python3
"""Measure one guarded command and summarize a single-day formal benchmark."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence
import uuid

import pyarrow.parquet as pq


CGROUP_ROOT = Path("/sys/fs/cgroup")
FORMAL_BASELINE_REVISION = (
    "72ff7d27d0878f8259937241e430bf202e717084"
)
FORMAL_FAILED_GENERATION_REVISION = (
    "7878bea1a7beedad57cea15b4b88ab8dedb4266f"
)
FORMAL_HEAVY_STOCK_CODES = ("000725", "300059", "000955")
SIZE_PATTERN = re.compile(r"^([1-9][0-9]*)([KMGT]?)$", re.IGNORECASE)
FORMAL_SUMMARY_PATTERN = re.compile(
    r"formal-panel dates=1 processed=1 skipped=0 failed=0"
)
IO_KEYS = (
    "rbytes",
    "wbytes",
    "rios",
    "wios",
    "dbytes",
    "dios",
)
BASELINE_METRICS = (
    "wall_seconds",
    "peak_memory_gib",
    "average_cores",
    "output_gib",
    "accepted_pair_rows",
)
BASELINE_WRITE_PHASES = (
    "pair_parquet_write",
    "pair_finalize_write",
    "placebo_write",
)
GENERATION_BASELINE_METRICS = (
    "wall_seconds",
    "peak_memory_gib",
    "output_gib",
    "output_files",
    "accepted_pair_rows",
)
PERFORMANCE_FIXTURE_ROOT = (
    Path(__file__).resolve().parents[1]
    / "因子"
    / "algobench"
    / "tests"
    / "fixtures"
)
ORIGINAL_PERFORMANCE_BASELINE = (
    PERFORMANCE_FIXTURE_ROOT / "formal_perf_baseline_20200102.json"
)
FAILED_GENERATION_PERFORMANCE_BASELINE = (
    PERFORMANCE_FIXTURE_ROOT / "formal_perf_generation_full_20200102.json"
)
REVERTED_FULL_PERFORMANCE_BASELINE = (
    PERFORMANCE_FIXTURE_ROOT / "formal_perf_reverted_full_20200102.json"
)
FORMAL_WRITE_SUBPHASES = (
    "pair_writer_open",
    "pair_batch_encode",
    "pair_batch_write",
    "pair_writer_close",
    "pair_internal_finalize",
    "pair_external_finalize",
    "placebo_anchor_encode",
    "placebo_anchor_write",
    "placebo_order_encode",
    "placebo_order_write",
    "placebo_manifest_write",
    "placebo_data_finalize",
)
FORMAL_PAIR_TELEMETRY_PHASES = (
    "pair_stream_prepare",
    "pair_window_enumeration",
    "pair_overlap_lookup",
    "pair_arrow_encode",
    "pair_dispatch_total",
    "pair_dispatch_remainder",
    "pair_parquet_consume",
    "pair_summary_consume",
    "pair_calibration_derive",
    "pair_calibration_hash",
    "pair_calibration_reduce",
    "pair_score_derive",
    "pair_score_reduce",
    "pair_sink_finish",
    "pair_fingerprint",
    "shared_artifact_unattributed",
)
FORMAL_DAY_PHASES = (
    "day_preflight",
    "day_universe_prepare",
    "day_result_validation",
    "day_manifest_finalize",
    "day_cleanup",
)


def _numeric_value(
    values: Mapping[str, object],
    key: str,
    *,
    source: str,
) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{source}.{key} must be numeric")
    return float(value)


def _comparison_values(current: float, baseline: float) -> dict[str, object]:
    comparison: dict[str, object] = {
        "baseline": baseline,
        "current": current,
        "delta": current - baseline,
    }
    if baseline == 0:
        comparison.update(
            {
                "ratio": None,
                "ratio_unavailable_reason": "baseline_is_zero",
            }
        )
    else:
        comparison["ratio"] = current / baseline
    return comparison


def compare_to_baseline(
    current: Mapping[str, object],
    baseline: Mapping[str, object],
) -> dict[str, object]:
    """Return absolute values, deltas, and ratios without judging performance."""

    current_revision = str(current.get("revision", ""))
    baseline_revision = str(baseline.get("revision", ""))
    if not current_revision:
        raise ValueError("current.revision must be non-empty")
    if not baseline_revision:
        raise ValueError("baseline.revision must be non-empty")

    metrics = {
        name: _comparison_values(
            _numeric_value(current, name, source="current"),
            _numeric_value(baseline, name, source="baseline"),
        )
        for name in BASELINE_METRICS
    }

    current_phases = current.get("phase_worker_seconds")
    baseline_phases = baseline.get("phase_worker_seconds")
    if not isinstance(current_phases, Mapping):
        raise ValueError("current.phase_worker_seconds must be a mapping")
    if not isinstance(baseline_phases, Mapping):
        raise ValueError("baseline.phase_worker_seconds must be a mapping")
    phase_worker_seconds = {
        name: _comparison_values(
            _numeric_value(current_phases, name, source="current phases"),
            _numeric_value(baseline_phases, name, source="baseline phases"),
        )
        for name in baseline_phases
    }

    current_write_seconds = sum(
        _numeric_value(current_phases, name, source="current phases")
        for name in BASELINE_WRITE_PHASES
    )
    baseline_write_seconds = sum(
        _numeric_value(baseline_phases, name, source="baseline phases")
        for name in BASELINE_WRITE_PHASES
    )
    write_worker_seconds = _comparison_values(
        current_write_seconds,
        baseline_write_seconds,
    )

    return {
        "baseline_revision": baseline_revision,
        "current_revision": current_revision,
        "metrics": metrics,
        "phase_worker_seconds": phase_worker_seconds,
        "write_worker_seconds": write_worker_seconds,
    }


def compare_generation_baseline(
    current: Mapping[str, object],
    baseline: Mapping[str, object],
) -> dict[str, object]:
    """Compare with the frozen failed-generation run without applying gates."""

    schema_version = str(baseline.get("schema_version", ""))
    if schema_version != "formal_perf_generation_baseline_v1":
        raise ValueError(
            "baseline.schema_version must be "
            "formal_perf_generation_baseline_v1"
        )
    current_revision = str(current.get("revision", ""))
    baseline_revision = str(baseline.get("revision", ""))
    if not current_revision:
        raise ValueError("current.revision must be non-empty")
    if not baseline_revision:
        raise ValueError("baseline.revision must be non-empty")

    current_phases = current.get("phase_worker_seconds")
    baseline_phases = baseline.get("phase_worker_seconds")
    if not isinstance(current_phases, Mapping):
        raise ValueError("current.phase_worker_seconds must be a mapping")
    if not isinstance(baseline_phases, Mapping):
        raise ValueError("baseline.phase_worker_seconds must be a mapping")
    return {
        "baseline_schema_version": schema_version,
        "baseline_revision": baseline_revision,
        "current_revision": current_revision,
        "metrics": {
            name: _comparison_values(
                _numeric_value(current, name, source="current"),
                _numeric_value(baseline, name, source="baseline"),
            )
            for name in GENERATION_BASELINE_METRICS
        },
        "phase_worker_seconds": {
            name: _comparison_values(
                _numeric_value(current_phases, name, source="current phases"),
                _numeric_value(baseline_phases, name, source="baseline phases"),
            )
            for name in baseline_phases
        },
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _emit(message: str, *, file: Any | None = None) -> None:
    """Write paths safely even when a Windows console is not UTF-8."""

    stream = file or sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    safe = str(message).encode(encoding, errors="backslashreplace").decode(encoding)
    print(safe, file=stream)


def _normalise_returncode(returncode: int) -> int:
    return 128 + abs(returncode) if returncode < 0 else returncode


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _read_optional_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_optional_int(path: Path) -> int | None:
    text = _read_optional_text(path)
    if text is None or text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _read_counter_file(path: Path) -> dict[str, int]:
    text = _read_optional_text(path)
    if text is None:
        return {}
    values: dict[str, int] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        key, raw = fields
        try:
            values[key] = int(raw)
        except ValueError:
            continue
    return values


def parse_io_stat(text: str) -> dict[str, Any]:
    """Aggregate cgroup-v2 io.stat counters while retaining per-device rows."""

    totals = {key: 0 for key in IO_KEYS}
    devices: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        device = fields[0]
        counters: dict[str, int] = {}
        for field in fields[1:]:
            if "=" not in field:
                continue
            key, raw = field.split("=", 1)
            try:
                counters[key] = int(raw)
            except ValueError:
                continue
        devices[device] = counters
        for key in IO_KEYS:
            totals[key] += int(counters.get(key, 0))
    return {"totals": totals, "devices": devices}


def _read_io_stat(path: Path) -> dict[str, Any]:
    return parse_io_stat(_read_optional_text(path) or "")


def discover_current_cgroup() -> Path | None:
    """Resolve this process's unified cgroup without reading host-wide state."""

    text = _read_optional_text(Path("/proc/self/cgroup"))
    if text is None:
        return None
    unified: str | None = None
    for line in text.splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0" and fields[1] == "":
            unified = fields[2]
            break
    if unified is None:
        return None
    candidate = CGROUP_ROOT / unified.lstrip("/")
    try:
        root = CGROUP_ROOT.resolve()
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_dir() else None


def snapshot_cgroup(cgroup: Path | None) -> dict[str, Any]:
    """Read only counters belonging to the current guarded cgroup."""

    if cgroup is None or not cgroup.is_dir():
        return {"available": False, "path": None}
    memory = {
        key: _read_optional_int(cgroup / filename)
        for key, filename in {
            "current_bytes": "memory.current",
            "peak_bytes": "memory.peak",
            "swap_current_bytes": "memory.swap.current",
            "swap_peak_bytes": "memory.swap.peak",
        }.items()
    }
    return {
        "available": True,
        "path": str(cgroup),
        "memory": memory,
        "memory_events": _read_counter_file(cgroup / "memory.events"),
        "memory_stat": _read_counter_file(cgroup / "memory.stat"),
        "cpu_stat": _read_counter_file(cgroup / "cpu.stat"),
        "io_stat": _read_io_stat(cgroup / "io.stat"),
        "pids": {
            "current": _read_optional_int(cgroup / "pids.current"),
            "peak": _read_optional_int(cgroup / "pids.peak"),
            "events": _read_counter_file(cgroup / "pids.events"),
        },
        "pressure": {
            controller: _read_optional_text(cgroup / f"{controller}.pressure")
            for controller in ("cpu", "io", "memory")
        },
    }


def _counter_delta(
    start: Mapping[str, int],
    end: Mapping[str, int],
) -> dict[str, int]:
    return {
        key: int(end.get(key, 0)) - int(start.get(key, 0))
        for key in sorted(set(start) | set(end))
    }


def summarize_resource_usage(
    start: Mapping[str, Any],
    end: Mapping[str, Any],
    *,
    sampled_memory_current_peak_bytes: int,
    wall_seconds: float,
) -> dict[str, Any]:
    """Convert two cgroup snapshots into counters attributable to this run."""

    start_memory = dict(start.get("memory", {}))
    end_memory = dict(end.get("memory", {}))
    peak_candidates = [
        int(value)
        for value in (
            end_memory.get("peak_bytes"),
            sampled_memory_current_peak_bytes,
        )
        if value is not None
    ]
    cpu_delta = _counter_delta(
        dict(start.get("cpu_stat", {})),
        dict(end.get("cpu_stat", {})),
    )
    start_io = dict(dict(start.get("io_stat", {})).get("totals", {}))
    end_io = dict(dict(end.get("io_stat", {})).get("totals", {}))
    io_delta = _counter_delta(start_io, end_io)
    cpu_seconds = float(cpu_delta.get("usage_usec", 0)) / 1_000_000
    return {
        "memory_peak_bytes": max(peak_candidates, default=0),
        "memory_current_start_bytes": start_memory.get("current_bytes"),
        "memory_current_end_bytes": end_memory.get("current_bytes"),
        "memory_swap_peak_bytes": end_memory.get("swap_peak_bytes"),
        "memory_events_delta": _counter_delta(
            dict(start.get("memory_events", {})),
            dict(end.get("memory_events", {})),
        ),
        "cpu_usage_seconds": cpu_seconds,
        "cpu_user_seconds": (
            float(cpu_delta.get("user_usec", 0)) / 1_000_000
        ),
        "cpu_system_seconds": (
            float(cpu_delta.get("system_usec", 0)) / 1_000_000
        ),
        "cpu_throttled_seconds": (
            float(cpu_delta.get("throttled_usec", 0)) / 1_000_000
        ),
        "average_cpu_cores": (
            cpu_seconds / wall_seconds if wall_seconds > 0 else None
        ),
        "io_read_bytes": int(io_delta.get("rbytes", 0)),
        "io_write_bytes": int(io_delta.get("wbytes", 0)),
        "io_read_operations": int(io_delta.get("rios", 0)),
        "io_write_operations": int(io_delta.get("wios", 0)),
        "pids_peak": dict(end.get("pids", {})).get("peak"),
        "end_memory_stat": dict(end.get("memory_stat", {})),
        "end_pressure": dict(end.get("pressure", {})),
    }


def tree_stats(path: Path) -> dict[str, Any]:
    """Count generated files without following canonical-cache symlinks."""

    result = {
        "path": str(path),
        "exists": path.exists() or path.is_symlink(),
        "bytes": 0,
        "files": 0,
        "directories": 0,
        "symlinks": 0,
        "errors": [],
    }
    if not result["exists"]:
        return result
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            if current.is_symlink():
                result["symlinks"] += 1
                continue
            if current.is_file():
                result["files"] += 1
                result["bytes"] += int(current.stat(follow_symlinks=False).st_size)
                continue
            if current.is_dir():
                result["directories"] += 1
                pending.extend(current.iterdir())
        except OSError as exc:
            result["errors"].append(f"{current}: {exc}")
    return result


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _load_first_jsonl(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as handle:
            line = handle.readline()
    except OSError:
        return None
    try:
        payload = json.loads(line)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _load_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _parquet_artifact_summary(path: Path) -> dict[str, Any]:
    """Describe one derived Parquet artifact without materializing its rows."""

    if not path.is_file():
        return {
            "path": str(path),
            "exists": False,
            "rows": 0,
            "schema": [],
            "null_counts": {},
            "sha256": None,
        }
    try:
        parquet = pq.ParquetFile(path)
    except (OSError, ValueError) as exc:
        return {
            "path": str(path),
            "exists": True,
            "bytes": int(path.stat().st_size),
            "rows": None,
            "schema": [],
            "null_counts": {},
            "sha256": _sha256(path),
            "error": str(exc),
        }
    schema = [
        {
            "name": field.name,
            "dtype": str(field.type),
            "nullable": bool(field.nullable),
        }
        for field in parquet.schema_arrow
    ]
    null_counts: dict[str, int | None] = {}
    for column_index, name in enumerate(parquet.schema_arrow.names):
        total = 0
        available = True
        for row_group_index in range(parquet.metadata.num_row_groups):
            statistics = parquet.metadata.row_group(row_group_index).column(
                column_index
            ).statistics
            if statistics is None or statistics.null_count is None:
                available = False
                break
            total += int(statistics.null_count)
        null_counts[name] = total if available else None
    return {
        "path": str(path),
        "exists": True,
        "bytes": int(path.stat().st_size),
        "rows": int(parquet.metadata.num_rows),
        "row_groups": int(parquet.metadata.num_row_groups),
        "schema": schema,
        "null_counts": null_counts,
        "sha256": _sha256(path),
    }


def _tree_structure_fingerprint(path: Path) -> dict[str, Any]:
    """Hash derived artifact paths and sizes without reading their row payload."""

    digest = hashlib.sha256()
    files = 0
    total_bytes = 0
    if path.is_dir():
        for item in sorted(
            (candidate for candidate in path.rglob("*") if candidate.is_file()),
            key=lambda candidate: candidate.relative_to(path).as_posix(),
        ):
            relative = item.relative_to(path).as_posix()
            size = int(item.stat().st_size)
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(str(size).encode("ascii"))
            digest.update(b"\n")
            files += 1
            total_bytes += size
    return {
        "path": str(path),
        "files": files,
        "bytes": total_bytes,
        "structure_fingerprint": digest.hexdigest(),
    }


def _parse_size(value: str) -> int:
    match = SIZE_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"invalid size: {value}")
    multiplier = {
        "": 1,
        "K": 1024,
        "M": 1024**2,
        "G": 1024**3,
        "T": 1024**4,
    }[match.group(2).upper()]
    return int(match.group(1)) * multiplier


def _duration_from_guard(guard: Mapping[str, Any]) -> float | None:
    try:
        start = datetime.fromisoformat(
            str(guard["start_ts"]).replace("Z", "+00:00")
        )
        end = datetime.fromisoformat(
            str(guard["end_ts"]).replace("Z", "+00:00")
        )
    except (KeyError, TypeError, ValueError):
        return None
    return max(0.0, (end - start).total_seconds())


def _format_bytes(value: int | float | None) -> str:
    if value is None:
        return "unavailable"
    amount = float(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    for unit in units:
        if abs(amount) < 1024 or unit == units[-1]:
            return f"{amount:.2f} {unit}"
        amount /= 1024
    return f"{amount:.2f} PiB"


def _format_duration(value: float | None) -> str:
    if value is None:
        return "unavailable"
    seconds = max(0.0, float(value))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, remainder = divmod(remainder, 60)
    if days >= 1:
        return f"{int(days)}d {int(hours):02d}h {int(minutes):02d}m"
    if hours >= 1:
        return f"{int(hours)}h {int(minutes):02d}m {remainder:04.1f}s"
    return f"{int(minutes)}m {remainder:04.1f}s"


def _guard_passed(
    guard: Mapping[str, Any] | None,
    guard_returncode: int,
) -> bool:
    if guard is None or guard_returncode != 0:
        return False
    scope_delta = dict(dict(guard.get("scope", {})).get("events_delta", {}))
    parent_delta = dict(
        dict(guard.get("parent_slice", {})).get("events_delta", {})
    )
    return (
        guard.get("exit_code") == 0
        and guard.get("killed_by_guard") is False
        and guard.get("termination_reason") is None
        and int(scope_delta.get("max", 0)) == 0
        and int(scope_delta.get("oom", 0)) == 0
        and int(scope_delta.get("oom_kill", 0)) == 0
        and int(parent_delta.get("oom_kill", 0)) == 0
    )


def _scheduler_passed(scheduler: Mapping[str, Any] | None) -> bool:
    if scheduler is None:
        return False
    quota = dict(scheduler.get("resource_quota", {}))
    return (
        scheduler.get("record_type") == "run"
        and quota.get("cpu_cores") == 16
        and scheduler.get("extract_workers") == 2
        and scheduler.get("compute_workers") == 16
        and scheduler.get("compute_queue_depth") == 32
        and scheduler.get("parser_threads_per_stream") in {4, 5}
        and scheduler.get("materialized_day_limit") == 2
        and scheduler.get("worker_internal_threads") == 1
        and int(scheduler.get("max_materialized_days_observed", 2)) <= 1
        and int(scheduler.get("max_compute_tasks_in_flight_observed", 33))
        <= 32
        and int(scheduler.get("max_busy_workers_observed", 17)) <= 16
    )


def _command_option(command: Sequence[str], name: str) -> str | None:
    try:
        index = command.index(name)
        return command[index + 1]
    except (ValueError, IndexError):
        return None


def _write_summary_markdown(path: Path, report: Mapping[str, Any]) -> None:
    usage = dict(report.get("resource_usage", {}))
    outputs = dict(report.get("outputs", {}))
    total = dict(outputs.get("total", {}))
    projections = dict(report.get("naive_linear_projection", {}))
    validations = dict(report.get("validations", {}))
    pair_candidates = dict(report.get("pair_candidates", {}))
    largest_stock = dict(pair_candidates.get("largest_stock", {}))
    execution = dict(report.get("execution_observability", {}))
    resources = dict(execution.get("resource_configuration", {}))
    day_timing = dict(execution.get("daily_timing_seconds", {}))
    l2_query = dict(execution.get("l2_query", {}))
    derived_scratch = dict(execution.get("derived_scratch", {}))
    specification_counts = dict(execution.get("specification_counts", {}))
    cache_counts = dict(execution.get("cache_counts", {}))
    cache_retained_bytes = dict(
        execution.get("cache_retained_bytes", {})
    )
    pair_reduction_counts = dict(
        execution.get("pair_reduction_counts", {})
    )
    pair_sink_telemetry = dict(
        execution.get("pair_sink_telemetry", {})
    )
    top_cache_retained_stocks = list(
        execution.get("top_cache_retained_stocks", ())
    )
    scorer_phases = dict(execution.get("scorer_phase_seconds", {}))
    stock_phases = dict(
        execution.get("stock_day_phase_timing_seconds", {})
    )
    scheduler_phases = dict(
        execution.get("scheduler_phase_timing_seconds", {})
    )
    top_slow_stocks = list(execution.get("top_slow_stocks", ()))
    performance_comparisons = dict(
        report.get("performance_comparisons", {})
    )
    comparison_lines = [
        "",
        "## Performance comparisons (observational only)",
        "",
        "No performance threshold or PASS/FAIL is applied.",
    ]
    for label, comparison_value in (
        ("Original formal baseline", performance_comparisons.get("original_baseline")),
        (
            "Failed generation baseline",
            performance_comparisons.get("failed_generation_baseline"),
        ),
        (
            "Implementation-start reverted full baseline",
            performance_comparisons.get("reverted_full_baseline"),
        ),
    ):
        comparison = dict(comparison_value or {})
        comparison_lines.extend(
            [
                "",
                f"### {label}",
                "",
                f"Baseline revision: `{comparison.get('baseline_revision')}`",
                "",
                "| Metric | Baseline | Current | Delta | Ratio |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for name, values_value in dict(comparison.get("metrics", {})).items():
            values = dict(values_value)
            ratio = values.get("ratio")
            ratio_text = "n/a" if ratio is None else f"{float(ratio):.6f}"
            comparison_lines.append(
                f"| `{name}` | {float(values.get('baseline', 0)):.6f} | "
                f"{float(values.get('current', 0)):.6f} | "
                f"{float(values.get('delta', 0)):.6f} | {ratio_text} |"
            )
    lines = [
        "# Single-day formal benchmark",
        "",
        f"- Status: **{report.get('status', 'UNKNOWN')}**",
        f"- Execution pass: `{report.get('execution_pass')}`",
        f"- Correctness gate pass: `{report.get('correctness_gate_pass')}`",
        f"- Date: `{report.get('date')}`",
        f"- Current revision: `{report.get('current_revision')}`",
        f"- Baseline revision: `{report.get('baseline_revision')}`",
        (
            "- Failed-generation revision: "
            f"`{report.get('failed_generation_revision')}`"
        ),
        f"- Universe hash: `{report.get('universe_hash')}`",
        f"- Config hash: `{report.get('config_hash')}`",
        f"- Train artifact mode/schema: `{report.get('train_artifact_mode')}` / `{report.get('train_artifact_schema')}`",
        f"- Train artifact approval: `{report.get('train_artifact_approval_status')}`",
        f"- Pair scoring/storage mode: `{report.get('pair_scoring_mode')}` / `{report.get('pair_storage_schema')}`",
        f"- Event replay mode: `{report.get('event_replay_mode')}`",
        f"- Artifact commit schema: `{report.get('artifact_commit_schema')}`",
        f"- Wall time: {_format_duration(report.get('wall_seconds'))}",
        (
            "- Peak cgroup memory: "
            f"{_format_bytes(usage.get('memory_peak_bytes'))}"
        ),
        (
            "- Guard-limit utilization: "
            f"{float(usage.get('memory_limit_utilization', 0)) * 100:.1f}%"
        ),
        (
            "- CPU consumed / average cores: "
            f"{float(usage.get('cpu_usage_seconds', 0)) / 3600:.2f} "
            "core-hours / "
            f"{float(usage.get('average_cpu_cores', 0)):.2f}"
        ),
        f"- Cgroup read bytes: {_format_bytes(usage.get('io_read_bytes'))}",
        f"- Cgroup write bytes: {_format_bytes(usage.get('io_write_bytes'))}",
        (
            "- Peak swap / CPU throttled: "
            f"{_format_bytes(usage.get('memory_swap_peak_bytes'))} / "
            f"{float(usage.get('cpu_throttled_seconds', 0)):.3f}s"
        ),
        (
            "- Generated output: "
            f"{_format_bytes(total.get('bytes'))} in "
            f"{int(total.get('files', 0)):,} files"
        ),
        (
            "- Parquet sink instances / durable pair files: "
            f"{int(report.get('parquet_sink_instance_count', 0)):,} / "
            f"{int(report.get('durable_pair_file_count', 0)):,}"
        ),
        (
            "- Pair staging files: "
            f"{int(report.get('pair_staging_file_count', 0)):,}"
        ),
        (
            "- Pair source mode / enumerated / materialized stocks: "
            f"`{pair_candidates.get('store_mode')}` / "
            f"{int(pair_candidates.get('enumerated_stock_count', 0)):,} / "
            f"{int(pair_candidates.get('materialized_stock_count', 0)):,}"
        ),
        (
            "- Candidate logical/replacement map hashes: "
            f"`{pair_candidates.get('logical_fingerprints_hash', '')}` / "
            f"`{pair_candidates.get('replacement_order_ids_hash', '')}`"
        ),
        f"- Pair candidate rows: {int(pair_candidates.get('rows', 0)):,}",
        (
            "- Pair funnel raw / overlap checked / accepted: "
            f"{int(pair_candidates.get('raw_pair_count', 0)):,} / "
            f"{int(pair_candidates.get('overlap_checked_count', 0)):,} / "
            f"{int(pair_candidates.get('accepted_pair_count', 0)):,}"
        ),
        (
            "- Pair candidate schema/base/derived columns: "
            f"`{pair_candidates.get('schema_version')}` / "
            f"{int(pair_candidates.get('persisted_column_count', 0))} / "
            f"{int(pair_candidates.get('derived_column_count', 0))}"
        ),
        (
            "- Largest stock candidate rows/bytes: "
            f"`{largest_stock.get('code', '')}` / "
            f"{int(largest_stock.get('rows', 0)):,} / "
            f"{_format_bytes(largest_stock.get('arrow_bytes'))}"
        ),
        (
            "- Max candidate batch rows: "
            f"{int(pair_candidates.get('max_output_batch_rows', 0)):,}"
        ),
        (
            "- Batch bound respected: "
            f"{'PASS' if pair_candidates.get('batch_bound_respected') else 'FAIL'}"
        ),
        (
            "- Column-audit rejections (segment/missing segment): "
            f"{int(pair_candidates.get('segment_rejected_count', 0)):,} / "
            f"{int(pair_candidates.get('missing_segment_rejected_count', 0)):,}"
        ),
        *comparison_lines,
        "",
        "## Execution observability",
        "",
        (
            "- Fixed resources (CPU quota / extract / compute / parser / "
            "worker internal threads): "
            f"{resources.get('cpu_quota')} / "
            f"{resources.get('extract_workers')} / "
            f"{resources.get('compute_workers')} / "
            f"{resources.get('parser_threads_per_stream')} / "
            f"{resources.get('worker_internal_threads')}"
        ),
        (
            "- Compute queue depth / peak in-flight / peak busy workers: "
            f"{resources.get('compute_queue_depth')} / "
            f"{execution.get('max_compute_tasks_in_flight_observed')} / "
            f"{execution.get('max_busy_workers_observed')}"
        ),
        (
            "- Materialized-day limit / observed peak: "
            f"{resources.get('materialized_day_limit')} / "
            f"{execution.get('max_materialized_days_observed')}"
        ),
        (
            "- Daily extraction / compute / shard write / commit: "
            f"{_format_duration(day_timing.get('daily_extraction'))} / "
            f"{_format_duration(day_timing.get('daily_compute'))} / "
            f"{_format_duration(day_timing.get('shard_write'))} / "
            f"{_format_duration(day_timing.get('day_commit'))}"
        ),
        (
            "- Derived scratch peak / orphan files: "
            f"{_format_bytes(derived_scratch.get('peak_bytes'))} in "
            f"{int(derived_scratch.get('peak_files', 0)):,} files / "
            f"{int(derived_scratch.get('orphan_files', 0)):,}"
        ),
        (
            "- L2 upper bound / table parallelism: "
            f"`{l2_query.get('data_time_upper_bound')}` / "
            f"{l2_query.get('table_parallelism')}"
        ),
        (
            "- L2 rows / bytes / query critical path: "
            f"{int(l2_query.get('total_rows', 0)):,} / "
            f"{_format_bytes(l2_query.get('total_bytes_read'))} / "
            f"{_format_duration(l2_query.get('critical_path_seconds'))}"
        ),
        (
            "- Specifications pending calibration / computed / skipped: "
            f"{int(specification_counts.get('pending_calibration', 0)):,} / "
            f"{int(specification_counts.get('computed', 0)):,} / "
            f"{int(specification_counts.get('skipped', 0)):,}"
        ),
        "",
        "### Pair sink telemetry",
        "",
        "| Sink | Instances | Consume calls | Consume rows | Consume seconds | Finish seconds | Retained bytes |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        *(
            [
                f"| `{name}` | {int(dict(values).get('instance_count', 0)):,} | "
                f"{int(dict(values).get('consume_calls', 0)):,} | "
                f"{int(dict(values).get('consume_rows', 0)):,} | "
                f"{float(dict(values).get('consume_seconds', 0.0)):.3f} | "
                f"{float(dict(values).get('finish_seconds', 0.0)):.3f} | "
                f"{int(dict(values).get('retained_bytes', 0)):,} |"
                for name, values in sorted(pair_sink_telemetry.items())
            ]
            if pair_sink_telemetry
            else ["| _none_ | 0 | 0 | 0 | 0.000 | 0.000 | 0 |"]
        ),
        "",
        "### Stock-day phase distributions (seconds)",
        "",
        "| Phase | Sum | Mean | p50 | p90 | p95 | Max |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for phase, values in sorted(stock_phases.items()):
        distribution = dict(values)
        lines.append(
            f"| `{phase}` | {float(distribution.get('sum', 0)):.3f} | "
            f"{float(distribution.get('mean', 0)):.3f} | "
            f"{float(distribution.get('p50', 0)):.3f} | "
            f"{float(distribution.get('p90', 0)):.3f} | "
            f"{float(distribution.get('p95', 0)):.3f} | "
            f"{float(distribution.get('max', 0)):.3f} |"
        )
    lines.extend(
        [
            "",
            "### Scheduler phase distributions (seconds)",
            "",
            "| Phase | Sum | Mean | p50 | p90 | p95 | Max |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for phase, values in sorted(scheduler_phases.items()):
        distribution = dict(values)
        lines.append(
            f"| `{phase}` | {float(distribution.get('sum', 0)):.3f} | "
            f"{float(distribution.get('mean', 0)):.3f} | "
            f"{float(distribution.get('p50', 0)):.3f} | "
            f"{float(distribution.get('p90', 0)):.3f} | "
            f"{float(distribution.get('p95', 0)):.3f} | "
            f"{float(distribution.get('max', 0)):.3f} |"
        )
    lines.extend(["", "### Scorer phase totals (seconds)", ""])
    if scorer_phases:
        for name, value in sorted(scorer_phases.items()):
            lines.append(f"- `{name}`: {float(value):.3f}")
    else:
        lines.append("- No scorer phase totals were recorded.")
    lines.extend(["", "### Cache reuse", ""])
    if cache_counts:
        for name, value in sorted(cache_counts.items()):
            lines.append(f"- `{name}`: {int(value):,}")
    else:
        lines.append("- No cache counters were recorded.")
    lines.extend(["", "### Cache retained bytes", ""])
    if cache_retained_bytes:
        lines.extend(
            [
                "| Cache | Retained bytes |",
                "| --- | ---: |",
                *[
                    f"| `{name}` | {int(value):,} |"
                    for name, value in sorted(cache_retained_bytes.items())
                ],
            ]
        )
    else:
        lines.append("- No retained-byte diagnostics were recorded.")
    if pair_reduction_counts:
        lines.extend(["", "### Pair reduction plan", ""])
        for name, value in sorted(pair_reduction_counts.items()):
            lines.append(f"- `{name}`: {int(value):,}")
    if top_cache_retained_stocks:
        lines.extend(["", "### Highest cache-retained stocks", ""])
        for value in top_cache_retained_stocks:
            row = dict(value)
            lines.append(
                f"- `{row.get('code', '')}`: "
                f"{_format_bytes(row.get('total_bytes'))}"
            )
    lines.extend(["", "### Slowest stocks", ""])
    if top_slow_stocks:
        for value in top_slow_stocks:
            row = dict(value)
            lines.append(
                f"- `{row.get('code', '')}`: total="
                f"{float(row.get('worker_total', 0)):.3f}s, shared="
                f"{float(row.get('shared_artifact_build_total', 0)):.3f}s, "
                f"scorer={float(row.get('scorer_total', 0)):.3f}s, "
                f"aggregation={float(row.get('aggregation_total', 0)):.3f}s"
            )
    else:
        lines.append("- No stock-level phase rows were recorded.")
    lines.extend(
        [
            "",
            "## Validation",
            "",
        ]
    )
    for name, passed in sorted(validations.items()):
        lines.append(f"- `{name}`: {'PASS' if passed else 'FAIL'}")
    lines.extend(
        [
            "",
            "## Naive linear projection",
            "",
            (
                "- Four comparable days: "
                f"{_format_duration(projections.get('four_days_wall_seconds'))}, "
                f"{_format_bytes(projections.get('four_days_output_bytes'))}"
            ),
            (
                "- 728 comparable training days: "
                f"{_format_duration(projections.get('training_728_wall_seconds'))}, "
                f"{_format_bytes(projections.get('training_728_output_bytes'))}"
            ),
            "",
            "These are arithmetic projections from one date, not forecasts. "
            "They do not account for date-to-date universe/activity changes, "
            "cache effects, failures, resume, or later pipeline stages.",
            "",
            "The memory headroom is relative to this job's guard limit. It is "
            "not a statement about free server memory. Cgroup I/O may omit "
            "logical traffic handled by FUSE/s3fs.",
            "",
            "## Evidence",
            "",
            f"- Result JSON: `{report.get('result_path')}`",
            f"- Raw samples: `{report.get('samples_path')}`",
            f"- Output root: `{report.get('output_root')}`",
            f"- Run directory: `{report.get('run_dir')}`",
            "",
        ]
    )
    _atomic_write_text(path, "\n".join(lines))


def _monitor(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        raise ValueError("a command is required after --")
    if args.metrics_json.exists() or args.samples_jsonl.exists():
        raise FileExistsError("monitor output paths must not already exist")
    args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
    args.samples_jsonl.parent.mkdir(parents=True, exist_ok=True)

    cgroup = discover_current_cgroup()
    started_at = _utc_now()
    started_monotonic = time.monotonic()
    start_snapshot = snapshot_cgroup(cgroup)
    sampled_peak = int(
        dict(start_snapshot.get("memory", {})).get("current_bytes") or 0
    )
    process = subprocess.Popen(command)

    previous_handlers: dict[int, Any] = {}

    def forward_signal(signum: int, _frame: Any) -> None:
        if process.poll() is None:
            try:
                process.send_signal(signum)
            except OSError:
                pass

    for signum in (
        signal.SIGINT,
        signal.SIGTERM,
        getattr(signal, "SIGHUP", None),
    ):
        if signum is None:
            continue
        previous_handlers[signum] = signal.getsignal(signum)
        signal.signal(signum, forward_signal)

    sample_count = 0
    returncode: int | None = None
    try:
        with args.samples_jsonl.open("x", encoding="utf-8") as samples:
            while True:
                now = time.monotonic()
                snapshot = snapshot_cgroup(cgroup)
                sampled_peak = max(
                    sampled_peak,
                    int(
                        dict(snapshot.get("memory", {})).get(
                            "current_bytes"
                        )
                        or 0
                    ),
                )
                samples.write(
                    json.dumps(
                        {
                            "utc": _utc_now(),
                            "elapsed_seconds": now - started_monotonic,
                            "snapshot": snapshot,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )
                samples.flush()
                sample_count += 1
                try:
                    returncode = process.wait(timeout=args.sample_interval)
                    break
                except subprocess.TimeoutExpired:
                    continue
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)

    ended_monotonic = time.monotonic()
    end_snapshot = snapshot_cgroup(cgroup)
    sampled_peak = max(
        sampled_peak,
        int(dict(end_snapshot.get("memory", {})).get("current_bytes") or 0),
    )
    wall_seconds = ended_monotonic - started_monotonic
    normalized = _normalise_returncode(
        int(returncode if returncode is not None else process.wait())
    )
    payload = {
        "schema_version": 1,
        "started_at_utc": started_at,
        "ended_at_utc": _utc_now(),
        "wall_seconds": wall_seconds,
        "command": command,
        "exit_code": normalized,
        "sample_interval_seconds": args.sample_interval,
        "sample_count": sample_count,
        "samples_path": str(args.samples_jsonl.resolve()),
        "cgroup": {
            "available": bool(start_snapshot.get("available")),
            "path": start_snapshot.get("path"),
        },
        "resource_usage": summarize_resource_usage(
            start_snapshot,
            end_snapshot,
            sampled_memory_current_peak_bytes=sampled_peak,
            wall_seconds=wall_seconds,
        ),
    }
    _atomic_write_json(args.metrics_json, payload)
    _emit(f"SINGLE_DAY_MONITOR_RESULT={args.metrics_json.resolve()}")
    return normalized


def _summarize(args: argparse.Namespace) -> int:
    metrics = _load_json(args.metrics_json)
    guard_manifest_path: Path | None = None
    pointer_text = _read_optional_text(args.guard_pointer)
    if pointer_text:
        guard_manifest_path = Path(pointer_text)
    guard = (
        _load_json(guard_manifest_path)
        if guard_manifest_path is not None
        else None
    )
    scheduler = _load_first_jsonl(args.scheduler_manifest)
    day_telemetry_path = (
        args.output_root
        / "panel_win0930_1030"
        / "shards"
        / f"date={args.date}.telemetry.json"
    )
    day_shard_path = day_telemetry_path.with_suffix("").with_suffix(".parquet")
    day_telemetry = _load_json(day_telemetry_path)
    day_values = dict(day_telemetry or {})
    query_telemetry_path = (
        args.output_root / "performance" / "query_telemetry.jsonl"
    )
    query_rows = [
        row
        for row in _load_jsonl_rows(query_telemetry_path)
        if str(row.get("date", "")) == args.date
    ]
    query_by_table = {
        str(row.get("table", "")): row for row in query_rows
    }
    query_parallelism = int(
        day_values.get("l2_table_parallelism", 0) or 0
    )
    query_observability = {
        "data_time_upper_bound": day_values.get(
            "l2_data_time_upper_bound"
        ),
        "table_parallelism": query_parallelism,
        "query_count": len(query_rows),
        "total_rows": sum(int(row.get("rows", 0)) for row in query_rows),
        "total_bytes_read": sum(
            int(row.get("bytes_read", 0)) for row in query_rows
        ),
        "critical_path_seconds": (
            max(
                (float(row.get("elapsed_seconds", 0.0)) for row in query_rows),
                default=0.0,
            )
            if query_parallelism > 1
            else sum(
                float(row.get("elapsed_seconds", 0.0)) for row in query_rows
            )
        ),
        "tables": {
            table: {
                key: row.get(key)
                for key in (
                    "rows",
                    "bytes_read",
                    "first_row_seconds",
                    "elapsed_seconds",
                    "peak_rss_bytes",
                )
            }
            for table, row in sorted(query_by_table.items())
        },
    }
    formal_log = _read_optional_text(args.formal_log) or ""

    guard_ok = _guard_passed(guard, args.guard_returncode)
    monitor_ok = metrics is not None and metrics.get("exit_code") == 0
    scheduler_ok = _scheduler_passed(scheduler)
    day_ok = (
        day_telemetry is not None
        and day_telemetry.get("status") == "success"
        and day_telemetry.get("date") == args.date
        and day_shard_path.is_file()
        and day_shard_path.stat().st_size > 0
    )
    formal_summary_ok = FORMAL_SUMMARY_PATTERN.search(formal_log) is not None
    pair_heavy = (
        list(day_telemetry.get("pair_candidate_top_20_heavy_stocks", ()))
        if day_telemetry is not None
        else []
    )
    pair_batch_bound_ok = bool(
        day_telemetry is not None
        and day_telemetry.get("pair_candidate_batch_bound_respected") is True
    )
    stock_day_phases = (
        dict(day_telemetry.get("stock_day_phase_timing_seconds", {}))
        if day_telemetry is not None
        else {}
    )
    daily_phases = (
        dict(day_telemetry.get("timing_seconds", {}))
        if day_telemetry is not None
        else {}
    )
    telemetry_phase_contract_ok = (
        set((*FORMAL_WRITE_SUBPHASES, *FORMAL_PAIR_TELEMETRY_PHASES)).issubset(
            stock_day_phases
        )
        and set(FORMAL_DAY_PHASES).issubset(daily_phases)
        and all(
            float(dict(stock_day_phases[phase]).get("sum", -1.0)) >= 0.0
            for phase in (*FORMAL_WRITE_SUBPHASES, *FORMAL_PAIR_TELEMETRY_PHASES)
        )
        and all(float(daily_phases[phase]) >= 0.0 for phase in FORMAL_DAY_PHASES)
    )
    artifact_mode_contract_ok = bool(
        day_telemetry is not None
        and day_telemetry.get("train_artifact_mode")
        in {"full", "shadow", "sufficient"}
        and day_telemetry.get("pair_scoring_mode")
        in {"store", "shadow", "stream"}
        and day_telemetry.get("train_artifact_schema")
        in {
            "pair_candidates_v2",
            "calibration_pair_sufficient_v1",
            "pair_candidates_v2+calibration_pair_sufficient_v1",
        }
    )
    pair_candidate_root = args.output_root / "pair_candidates"
    pair_candidate_staging_root = (
        args.output_root / ".pair-candidate-staging"
    )
    durable_pair_stats = tree_stats(pair_candidate_root)
    staging_pair_stats = tree_stats(pair_candidate_staging_root)
    durable_pair_file_count = int(durable_pair_stats["files"])
    pair_staging_file_count = int(staging_pair_stats["files"])
    parquet_sink_instance_count = int(
        day_values.get(
            "parquet_sink_instance_count",
            sum(
                1
                for candidate in pair_candidate_root.rglob(
                    "components.parquet"
                )
                if candidate.is_file()
            ),
        )
        if day_telemetry is not None
        else 0
    )
    zero_pair_persistence_contract_ok = bool(
        day_telemetry is not None
        and (
            not (
                day_telemetry.get("train_artifact_mode") == "sufficient"
                and day_telemetry.get("pair_scoring_mode") == "stream"
            )
            or (
                parquet_sink_instance_count == 0
                and durable_pair_file_count == 0
                and pair_staging_file_count == 0
                and int(
                    day_telemetry.get(
                        "pair_candidate_materialized_stock_count", 0
                    )
                )
                == 0
                and day_telemetry.get("pair_candidate_store_mode")
                == "summary"
            )
        )
    )
    monitored_command = (
        [str(value) for value in metrics.get("command", ())]
        if metrics is not None
        else []
    )
    isolated_no_resume_ok = (
        bool(monitored_command)
        and "--resume" not in monitored_command
        and _command_option(monitored_command, "--start") == args.date
        and _command_option(monitored_command, "--end") == args.date
        and _command_option(monitored_command, "--phase") == "train"
        and Path(
            _command_option(monitored_command, "--output-root") or ""
        ).resolve()
        == args.output_root.resolve()
    )
    requested_phase = _command_option(monitored_command, "--phase")
    requested_phase_contract_ok = bool(
        requested_phase
        and day_telemetry is not None
        and str(day_telemetry.get("phase", "")) == requested_phase
    )
    l2_query_plan_contract_ok = bool(
        set(query_by_table) == {"order", "trade", "cancel"}
        and len(query_rows) == 3
        and day_values.get("l2_data_time_upper_bound")
        == f"{args.date} 10:30:00"
        and query_parallelism == 3
        and all(
            row.get("data_time_upper_bound")
            == day_values.get("l2_data_time_upper_bound")
            and int(row.get("table_parallelism", 0)) == query_parallelism
            for row in query_rows
        )
    )
    validations = {
        "guard": guard_ok,
        "monitor": monitor_ok,
        "scheduler": scheduler_ok,
        "day_artifacts": day_ok,
        "formal_summary": formal_summary_ok,
        "isolated_no_resume": isolated_no_resume_ok,
        "pair_candidate_batch_bound": pair_batch_bound_ok,
        "telemetry_phase_contract": telemetry_phase_contract_ok,
        "artifact_mode_contract": artifact_mode_contract_ok,
        "zero_pair_persistence_contract": (
            zero_pair_persistence_contract_ok
        ),
        "requested_phase_contract": requested_phase_contract_ok,
        "l2_query_plan_contract": l2_query_plan_contract_ok,
    }
    execution_pass = all(
        validations[name]
        for name in (
            "guard",
            "monitor",
            "scheduler",
            "formal_summary",
            "isolated_no_resume",
        )
    )
    correctness_gate_pass = all(
        validations[name]
        for name in (
            "day_artifacts",
            "pair_candidate_batch_bound",
            "telemetry_phase_contract",
            "artifact_mode_contract",
            "zero_pair_persistence_contract",
            "requested_phase_contract",
            "l2_query_plan_contract",
        )
    )
    status = "PASS" if execution_pass and correctness_gate_pass else "FAIL"

    metrics_usage = (
        dict(metrics.get("resource_usage", {})) if metrics is not None else {}
    )
    guard_peak = int(guard.get("scope_memory_peak_bytes", 0)) if guard else 0
    monitor_peak = int(metrics_usage.get("memory_peak_bytes", 0))
    memory_peak = max(guard_peak, monitor_peak)
    memory_limit = _parse_size(args.memory_max)
    wall_seconds = (
        float(metrics["wall_seconds"])
        if metrics is not None and metrics.get("wall_seconds") is not None
        else (_duration_from_guard(guard or {}) or 0.0)
    )

    output_categories = {
        name: tree_stats(args.output_root / relative)
        for name, relative in {
            "panel": "panel_win0930_1030",
            "pair_candidates": "pair_candidates",
            "placebo_sufficient": "placebo_sufficient",
            "performance": "performance",
            "stage2": "stage2",
        }.items()
    }
    output_categories["total"] = tree_stats(args.output_root)
    output_categories["measurement_evidence_at_summary"] = tree_stats(
        args.run_dir
    )
    output_categories["pair_candidate_staging"] = staging_pair_stats
    total_output_bytes = int(output_categories["total"]["bytes"])

    resource_usage = dict(metrics_usage)
    resource_usage.update(
        {
            "memory_peak_bytes": memory_peak,
            "memory_limit_bytes": memory_limit,
            "memory_limit_utilization": (
                memory_peak / memory_limit if memory_limit > 0 else None
            ),
            "memory_guard_headroom_bytes": max(0, memory_limit - memory_peak),
            "guard_peak_bytes": guard_peak,
            "monitor_peak_bytes": monitor_peak,
        }
    )
    pair_candidates = {
        "store_mode": str(
            day_telemetry.get("pair_candidate_store_mode", "")
            if day_telemetry is not None
            else ""
        ),
        "enumerated_stock_count": int(
            day_telemetry.get("pair_candidate_enumerated_stock_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "materialized_stock_count": int(
            day_telemetry.get("pair_candidate_materialized_stock_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "logical_fingerprints": dict(
            day_telemetry.get("pair_candidate_logical_fingerprints", {})
            if day_telemetry is not None
            else {}
        ),
        "logical_fingerprints_hash": str(
            day_telemetry.get(
                "pair_candidate_logical_fingerprints_hash", ""
            )
            if day_telemetry is not None
            else ""
        ),
        "replacement_order_ids": dict(
            day_telemetry.get("pair_candidate_replacement_order_ids", {})
            if day_telemetry is not None
            else {}
        ),
        "replacement_order_ids_hash": str(
            day_telemetry.get(
                "pair_candidate_replacement_order_ids_hash", ""
            )
            if day_telemetry is not None
            else ""
        ),
        "raw_pair_count": int(
            day_telemetry.get("pair_candidate_raw_pair_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "basic_rejected_count": int(
            day_telemetry.get("pair_candidate_basic_rejected_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "overlap_checked_count": int(
            day_telemetry.get("pair_candidate_overlap_checked_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "accepted_pair_count": int(
            day_telemetry.get("pair_candidate_accepted_pair_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "rows": int(
            day_telemetry.get("pair_candidate_rows", 0)
            if day_telemetry is not None
            else 0
        ),
        "batches": int(
            day_telemetry.get("pair_candidate_batches", 0)
            if day_telemetry is not None
            else 0
        ),
        "arrow_bytes": int(
            day_telemetry.get("pair_candidate_arrow_bytes", 0)
            if day_telemetry is not None
            else 0
        ),
        "schema_version": (
            day_telemetry.get("pair_candidate_schema_version")
            if day_telemetry is not None
            else None
        ),
        "persisted_column_count": int(
            day_telemetry.get("pair_candidate_persisted_column_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "derived_column_count": int(
            day_telemetry.get("pair_candidate_derived_column_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "largest_stock": dict(pair_heavy[0]) if pair_heavy else {},
        "max_stock_rows": int(
            day_telemetry.get("pair_candidate_max_stock_rows", 0)
            if day_telemetry is not None
            else 0
        ),
        "max_stock_arrow_bytes": int(
            day_telemetry.get("pair_candidate_max_stock_arrow_bytes", 0)
            if day_telemetry is not None
            else 0
        ),
        "max_output_batch_rows": int(
            day_telemetry.get("pair_candidate_max_output_batch_rows", 0)
            if day_telemetry is not None
            else 0
        ),
        "batch_bound_respected": pair_batch_bound_ok,
        "segment_rejected_count": int(
            day_telemetry.get("pair_candidate_segment_rejected_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "missing_segment_rejected_count": int(
            day_telemetry.get(
                "pair_candidate_missing_segment_rejected_count", 0
            )
            if day_telemetry is not None
            else 0
        ),
        "replace_first_live_count": int(
            day_telemetry.get("pair_candidate_replace_first_live_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "replace_first_traded_count": int(
            day_telemetry.get("pair_candidate_replace_first_traded_count", 0)
            if day_telemetry is not None
            else 0
        ),
        "top_20_heavy_stocks": pair_heavy,
    }
    scheduler_values = dict(scheduler or {})
    resource_configuration = dict(
        day_values.get("resource_configuration", {})
    )
    resource_configuration.setdefault(
        "cpu_quota",
        dict(scheduler_values.get("resource_quota", {})).get("cpu_cores"),
    )
    for name in (
        "extract_workers",
        "compute_workers",
        "compute_queue_depth",
        "parser_threads_per_stream",
        "materialized_day_limit",
        "worker_internal_threads",
    ):
        resource_configuration.setdefault(name, scheduler_values.get(name))
    execution_observability = {
        "resource_configuration": resource_configuration,
        "l2_query": query_observability,
        "max_materialized_days_observed": scheduler_values.get(
            "max_materialized_days_observed"
        ),
        "max_compute_tasks_in_flight_observed": day_values.get(
            "max_compute_tasks_in_flight_observed",
            scheduler_values.get("max_compute_tasks_in_flight_observed"),
        ),
        "max_busy_workers_observed": day_values.get(
            "max_busy_workers_observed",
            scheduler_values.get("max_busy_workers_observed"),
        ),
        "stock_day_phase_timing_seconds": dict(
            day_values.get("stock_day_phase_timing_seconds", {})
        ),
        "scheduler_phase_timing_seconds": dict(
            day_values.get("scheduler_phase_timing_seconds", {})
        ),
        "scorer_phase_seconds": dict(
            day_values.get("scorer_phase_seconds", {})
        ),
        "cache_counts": dict(day_values.get("cache_counts", {})),
        "cache_retained_bytes": dict(
            day_values.get("cache_retained_bytes", {})
        ),
        "top_cache_retained_stocks": list(
            day_values.get("top_cache_retained_stocks", ())
        ),
        "pair_reduction_counts": dict(
            day_values.get("pair_reduction_counts", {})
        ),
        "pair_sink_telemetry": dict(
            day_values.get("pair_sink_telemetry", {})
        ),
        "top_slow_stocks": list(day_values.get("top_slow_stocks", ())),
        "daily_timing_seconds": dict(day_values.get("timing_seconds", {})),
        "derived_scratch": {
            "peak_bytes": int(
                day_values.get("derived_scratch_peak_bytes", 0)
            ),
            "peak_files": int(
                day_values.get("derived_scratch_peak_files", 0)
            ),
            "orphan_files": int(
                day_values.get("derived_scratch_orphan_files", 0)
            ),
        },
        "specification_counts": {
            "pending_calibration": int(
                day_values.get(
                    "pending_calibration_specification_count", 0
                )
            ),
            "computed": int(
                day_values.get("computed_specification_count", 0)
            ),
            "skipped": int(
                day_values.get("skipped_specification_count", 0)
            ),
        },
    }
    stock_phase_distributions = dict(
        execution_observability["stock_day_phase_timing_seconds"]
    )

    def stock_phase_sum(name: str) -> float:
        return float(dict(stock_phase_distributions.get(name, {})).get("sum", 0.0))

    placebo_subphase_names = (
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_manifest_write",
        "placebo_data_finalize",
    )
    current_generation_phases = {
        name: stock_phase_sum(name)
        for name in (
            "pair_writer_open",
            "pair_batch_write",
            "pair_writer_close",
            "pair_internal_finalize",
            "pair_external_finalize",
            *placebo_subphase_names[:-1],
        )
    }
    current_generation_phases["placebo_write"] = (
        stock_phase_sum("placebo_write")
        if "placebo_write" in stock_phase_distributions
        else sum(stock_phase_sum(name) for name in placebo_subphase_names)
    )
    current_original_phases = {
        "pair_parquet_write": (
            stock_phase_sum("pair_parquet_write")
            if "pair_parquet_write" in stock_phase_distributions
            else sum(
                stock_phase_sum(name)
                for name in (
                    "pair_writer_open",
                    "pair_batch_encode",
                    "pair_batch_write",
                    "pair_writer_close",
                )
            )
        ),
        "pair_finalize_write": (
            stock_phase_sum("pair_finalize_write")
            if "pair_finalize_write" in stock_phase_distributions
            else stock_phase_sum("pair_internal_finalize")
            + stock_phase_sum("pair_external_finalize")
        ),
        "placebo_write": current_generation_phases["placebo_write"],
        "worker_total": stock_phase_sum("worker_total"),
    }
    current_performance = {
        "revision": args.revision,
        "wall_seconds": wall_seconds,
        "peak_memory_gib": float(memory_peak) / 1024**3,
        "average_cores": float(resource_usage.get("average_cpu_cores", 0.0)),
        "output_gib": float(total_output_bytes) / 1024**3,
        "output_files": int(output_categories["total"]["files"]),
        "accepted_pair_rows": int(pair_candidates["accepted_pair_count"]),
    }
    original_baseline = _load_json(ORIGINAL_PERFORMANCE_BASELINE)
    failed_generation_baseline = _load_json(
        FAILED_GENERATION_PERFORMANCE_BASELINE
    )
    reverted_full_baseline = _load_json(REVERTED_FULL_PERFORMANCE_BASELINE)
    if original_baseline is None:
        raise ValueError(
            f"missing performance baseline: {ORIGINAL_PERFORMANCE_BASELINE}"
        )
    if failed_generation_baseline is None:
        raise ValueError(
            "missing failed-generation baseline: "
            f"{FAILED_GENERATION_PERFORMANCE_BASELINE}"
        )
    if reverted_full_baseline is None:
        raise ValueError(
            "missing reverted-full baseline: "
            f"{REVERTED_FULL_PERFORMANCE_BASELINE}"
        )
    reverted_phase_names = dict(
        reverted_full_baseline.get("phase_worker_seconds", {})
    )
    reverted_comparison_phases = dict(reverted_phase_names)
    reverted_comparison_phases["pair_parquet_write"] = sum(
        float(reverted_phase_names.get(name, 0.0))
        for name in (
            "pair_writer_open",
            "pair_batch_encode",
            "pair_batch_write",
            "pair_writer_close",
        )
    )
    reverted_comparison_phases["pair_finalize_write"] = sum(
        float(reverted_phase_names.get(name, 0.0))
        for name in (
            "pair_internal_finalize",
            "pair_external_finalize",
        )
    )
    reverted_comparison_baseline = {
        **reverted_full_baseline,
        "phase_worker_seconds": reverted_comparison_phases,
    }
    current_reverted_phases = {
        **current_original_phases,
        **{
            name: stock_phase_sum(name)
            for name in reverted_comparison_phases
        },
        "pair_parquet_write": current_original_phases[
            "pair_parquet_write"
        ],
        "pair_finalize_write": current_original_phases[
            "pair_finalize_write"
        ],
    }
    performance_comparisons = {
        "original_baseline": compare_to_baseline(
            {
                **current_performance,
                "phase_worker_seconds": current_original_phases,
            },
            original_baseline,
        ),
        "failed_generation_baseline": compare_generation_baseline(
            {
                **current_performance,
                "phase_worker_seconds": current_generation_phases,
            },
            failed_generation_baseline,
        ),
        "reverted_full_baseline": compare_to_baseline(
            {
                **current_performance,
                "phase_worker_seconds": current_reverted_phases,
            },
            reverted_comparison_baseline,
        ),
    }
    baseline_revision = str(
        getattr(
            args,
            "baseline_revision",
            FORMAL_BASELINE_REVISION,
        )
    )
    failed_generation_revision = str(
        getattr(
            args,
            "failed_generation_revision",
            FORMAL_FAILED_GENERATION_REVISION,
        )
    )
    baseline_identity = {
        "baseline_revision": baseline_revision,
        "benchmark_date": args.date,
        "phase": str(day_values.get("phase", "")),
        "universe_hash": str(
            day_values.get(
                "universe_fingerprint",
                dict(day_values.get("universe", {})).get("fingerprint", ""),
            )
        ),
        "config_hash": str(day_values.get("engine_config_hash", "")),
        "registry_hash": str(day_values.get("registry_hash", "")),
        "scorer_registry_hash": str(
            day_values.get("scorer_registry_hash", "")
        ),
        "train_artifact_mode": str(
            day_values.get("train_artifact_mode", "")
        ),
        "train_artifact_schema": str(
            day_values.get("train_artifact_schema", "")
        ),
        "train_artifact_approval_status": str(
            day_values.get("train_artifact_approval_status", "")
        ),
        "pair_scoring_mode": str(day_values.get("pair_scoring_mode", "")),
        "event_replay_mode": str(day_values.get("event_replay_mode", "")),
        "pair_storage_schema": str(
            day_values.get("pair_candidate_schema_version", "pair_candidates_v2")
        ),
        "artifact_commit_schema": str(
            day_values.get("artifact_commit_schema", "")
        ),
    }
    artifact_comparison_summary = {
        "panel": _parquet_artifact_summary(day_shard_path),
        "pair_candidates": {
            **_tree_structure_fingerprint(
                args.output_root / "pair_candidates"
            ),
            "schema_version": pair_candidates["schema_version"],
            "rows": pair_candidates["rows"],
            "persisted_column_count": pair_candidates[
                "persisted_column_count"
            ],
            "derived_column_count": pair_candidates[
                "derived_column_count"
            ],
        },
        "placebo_sufficient": _tree_structure_fingerprint(
            args.output_root / "placebo_sufficient"
        ),
        "run_fingerprint": day_values.get("fingerprint"),
    }
    report: dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "execution_pass": execution_pass,
        "correctness_gate_pass": correctness_gate_pass,
        "date": args.date,
        "revision": args.revision,
        "current_revision": args.revision,
        "failed_generation_revision": failed_generation_revision,
        **baseline_identity,
        "baseline_identity": baseline_identity,
        "performance_samples": {
            "full_market_date": args.date,
            "heavy_stock_codes": list(FORMAL_HEAVY_STOCK_CODES),
            "random_reference": (
                "因子/algobench/tests/_formal_pairing_reference.py"
            ),
        },
        "memory_max": args.memory_max,
        "workers": {
            "cpu_quota": resource_configuration.get("cpu_quota"),
            "extract": resource_configuration.get("extract_workers"),
            "compute": resource_configuration.get("compute_workers"),
            "compute_queue_depth": resource_configuration.get(
                "compute_queue_depth"
            ),
            "parser_threads_per_stream": resource_configuration.get(
                "parser_threads_per_stream"
            ),
            "materialized_day_limit": resource_configuration.get(
                "materialized_day_limit"
            ),
            "worker_internal_threads": resource_configuration.get(
                "worker_internal_threads"
            ),
        },
        "resume": False,
        "started_at_utc": (
            metrics.get("started_at_utc") if metrics is not None else None
        ),
        "ended_at_utc": (
            metrics.get("ended_at_utc") if metrics is not None else None
        ),
        "wall_seconds": wall_seconds,
        "resource_usage": resource_usage,
        "pair_candidates": pair_candidates,
        "parquet_sink_instance_count": parquet_sink_instance_count,
        "durable_pair_file_count": durable_pair_file_count,
        "pair_staging_file_count": pair_staging_file_count,
        "artifact_comparison_summary": artifact_comparison_summary,
        "execution_observability": execution_observability,
        "performance_comparisons": performance_comparisons,
        "outputs": output_categories,
        "naive_linear_projection": {
            "four_days_wall_seconds": wall_seconds * 4,
            "four_days_output_bytes": total_output_bytes * 4,
            "training_728_wall_seconds": wall_seconds * 728,
            "training_728_output_bytes": total_output_bytes * 728,
        },
        "validations": validations,
        "guard": guard,
        "scheduler_run": scheduler,
        "day_telemetry": day_telemetry,
        "guard_returncode": args.guard_returncode,
        "paths": {
            "guard_manifest": (
                str(guard_manifest_path) if guard_manifest_path else None
            ),
            "scheduler_manifest": str(args.scheduler_manifest),
            "day_shard": str(day_shard_path),
            "day_telemetry": str(day_telemetry_path),
            "query_telemetry": str(query_telemetry_path),
            "formal_log": str(args.formal_log),
            "metrics": str(args.metrics_json),
        },
        "hashes": {
            "guard_manifest_sha256": (
                _sha256(guard_manifest_path)
                if guard_manifest_path is not None
                else None
            ),
            "scheduler_manifest_sha256": _sha256(args.scheduler_manifest),
            "day_telemetry_sha256": _sha256(day_telemetry_path),
            "query_telemetry_sha256": _sha256(query_telemetry_path),
            "formal_log_sha256": _sha256(args.formal_log),
            "metrics_sha256": _sha256(args.metrics_json),
        },
        "notes": [
            (
                "Memory utilization and headroom are relative to the job's "
                "guard limit, not free server memory."
            ),
            (
                "Cgroup io.stat can undercount logical FUSE/s3fs traffic; "
                "generated file sizes are reported separately."
            ),
            (
                "Linear projections are arithmetic only and exclude date "
                "variation, cache/resume behavior, failures, and later stages."
            ),
            (
                "This phase=train benchmark intentionally has no historical "
                "baseline inputs. Those baselines are built later from "
                "training observations; dependent factors remain blocked or "
                "skipped exactly as they do during STEP7A."
            ),
            (
                "PASS/FAIL covers correctness, resource-profile, guard, and "
                "artifact validations only; no performance threshold is "
                "applied."
            ),
        ],
        "output_root": str(args.output_root),
        "run_dir": str(args.run_dir),
        "samples_path": str(args.samples_jsonl),
        "result_path": str(args.result_json),
    }
    _atomic_write_json(args.result_json, report)
    _write_summary_markdown(args.summary_md, report)
    _emit(f"SINGLE_DAY_BENCHMARK_STATUS={status}")
    _emit(f"SINGLE_DAY_BENCHMARK_RESULT={args.result_json.resolve()}")
    _emit(f"SINGLE_DAY_BENCHMARK_SUMMARY={args.summary_md.resolve()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    monitor = subparsers.add_parser(
        "monitor",
        help="run a command while sampling its current cgroup",
    )
    monitor.add_argument("--metrics-json", type=Path, required=True)
    monitor.add_argument("--samples-jsonl", type=Path, required=True)
    monitor.add_argument("--sample-interval", type=float, default=5.0)
    monitor.add_argument("command", nargs=argparse.REMAINDER)
    monitor.set_defaults(handler=_monitor)

    summarize = subparsers.add_parser(
        "summarize",
        help="merge guard, scheduler, metrics, and output evidence",
    )
    summarize.add_argument("--date", required=True)
    summarize.add_argument("--revision", required=True)
    summarize.add_argument(
        "--baseline-revision",
        default=FORMAL_BASELINE_REVISION,
    )
    summarize.add_argument(
        "--failed-generation-revision",
        default=FORMAL_FAILED_GENERATION_REVISION,
    )
    summarize.add_argument("--memory-max", required=True)
    summarize.add_argument("--output-root", type=Path, required=True)
    summarize.add_argument("--run-dir", type=Path, required=True)
    summarize.add_argument("--guard-returncode", type=int, required=True)
    summarize.add_argument("--metrics-json", type=Path, required=True)
    summarize.add_argument("--samples-jsonl", type=Path, required=True)
    summarize.add_argument("--guard-pointer", type=Path, required=True)
    summarize.add_argument("--formal-log", type=Path, required=True)
    summarize.add_argument("--scheduler-manifest", type=Path, required=True)
    summarize.add_argument("--result-json", type=Path, required=True)
    summarize.add_argument("--summary-md", type=Path, required=True)
    summarize.set_defaults(handler=_summarize)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "sample_interval", 1.0) <= 0:
        parser.error("--sample-interval must be positive")
    try:
        return int(args.handler(args))
    except (OSError, ValueError) as exc:
        _emit(f"single-day benchmark error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
