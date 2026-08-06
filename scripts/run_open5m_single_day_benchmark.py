#!/usr/bin/env python3
"""Run and measure the non-Notebook open5m single-day command plan."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Mapping, Sequence

import psutil


PLAN_SCHEMA_VERSION = "open5m-single-day-command-plan-v1"
RUNNER_SCHEMA_VERSION = "open5m-single-day-runner-v1"
BENCHMARK_DATE = "2026-04-01"
REQUIRED_STAGE_IDS = (
    "data_completeness",
    "quote_tick_audit",
    "panel_readiness",
    "runtime_binding_validation",
    "panel_labels",
    "factor_evaluation",
    "output_validation",
    "interval_report_hash",
)


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return dict(value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_command_plan(
    plan: Mapping[str, object],
    *,
    output_root: str | Path,
) -> None:
    root = Path(output_root).expanduser().resolve()
    if root.exists():
        raise FileExistsError(f"benchmark requires a fresh output root: {root}")
    if (
        plan.get("schema_version") != PLAN_SCHEMA_VERSION
        or plan.get("benchmark_date") != BENCHMARK_DATE
        or plan.get("immutable_tree_scan_count") != 0
    ):
        raise ValueError("single-day command plan identity mismatch")
    stages = plan.get("stages")
    if not isinstance(stages, list):
        raise ValueError("single-day command plan stages must be a list")
    stage_ids = tuple(
        str(stage.get("stage_id", ""))
        for stage in stages
        if isinstance(stage, Mapping)
    )
    if stage_ids != REQUIRED_STAGE_IDS or len(stages) != len(REQUIRED_STAGE_IDS):
        raise ValueError("single-day command plan stage inventory mismatch")
    for stage in stages:
        if not isinstance(stage, Mapping):
            raise ValueError("single-day command stage must be a mapping")
        argv = stage.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(value, str) or not value for value in argv)
        ):
            raise ValueError("single-day command argv must be a non-empty string list")
        lowered = [value.casefold() for value in argv]
        if any("notebook" in value for value in lowered):
            raise ValueError("Notebook commands are excluded from this benchmark")
        if any(value == "--resume" or value.startswith("--resume=") for value in lowered):
            raise ValueError("resume is forbidden in a cold benchmark")
        if any(value in {"|", "||", "&&", ";"} for value in argv):
            raise ValueError("benchmark commands must not use a shell")
    artifacts = plan.get("canonical_artifacts")
    if not isinstance(artifacts, Mapping):
        raise ValueError("canonical_artifacts must be a mapping")


def _expand(value: str, *, output_root: Path, benchmark_root: Path) -> str:
    return value.format(
        output_root=str(output_root),
        benchmark_root=str(benchmark_root),
        benchmark_date=BENCHMARK_DATE,
    )


def _process_metrics(process: psutil.Process) -> tuple[int, float, int, int]:
    rss = 0
    cpu = 0.0
    read_bytes = 0
    write_bytes = 0
    processes = [process]
    try:
        processes.extend(process.children(recursive=True))
    except (psutil.Error, OSError):
        pass
    for item in processes:
        try:
            memory = item.memory_info()
            times = item.cpu_times()
            io = item.io_counters()
        except (psutil.Error, OSError):
            continue
        rss += int(memory.rss)
        cpu += float(times.user + times.system)
        read_bytes += int(io.read_bytes)
        write_bytes += int(io.write_bytes)
    return rss, cpu, read_bytes, write_bytes


def _run_stage(
    stage: Mapping[str, object],
    *,
    output_root: Path,
    benchmark_root: Path,
    log_root: Path,
    base_env: Mapping[str, str],
) -> dict[str, object]:
    stage_id = str(stage["stage_id"])
    argv = [
        _expand(str(value), output_root=output_root, benchmark_root=benchmark_root)
        for value in stage["argv"]
    ]
    cwd = Path(
        _expand(
            str(stage.get("cwd", benchmark_root)),
            output_root=output_root,
            benchmark_root=benchmark_root,
        )
    ).expanduser().resolve()
    env = dict(base_env)
    overrides = stage.get("env", {})
    if not isinstance(overrides, Mapping):
        raise ValueError(f"stage {stage_id} env must be a mapping")
    env.update(
        {
            str(key): _expand(
                str(value),
                output_root=output_root,
                benchmark_root=benchmark_root,
            )
            for key, value in overrides.items()
        }
    )
    log_path = log_root / f"{stage_id}.log"
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    peak_rss = 0
    peak_cpu = 0.0
    peak_read = 0
    peak_write = 0
    with log_path.open("wb") as log:
        child = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            shell=False,
        )
        process = psutil.Process(child.pid)
        while child.poll() is None:
            rss, cpu, read_bytes, write_bytes = _process_metrics(process)
            peak_rss = max(peak_rss, rss)
            peak_cpu = max(peak_cpu, cpu)
            peak_read = max(peak_read, read_bytes)
            peak_write = max(peak_write, write_bytes)
            time.sleep(0.2)
        return_code = child.wait()
    wall = time.monotonic() - started
    return {
        "stage_id": stage_id,
        "status": "success" if return_code == 0 else "failed",
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": wall,
        "cpu_seconds": peak_cpu,
        "peak_rss_bytes": peak_rss,
        "read_bytes": peak_read,
        "write_bytes": peak_write,
        "return_code": return_code,
        "argv": argv,
        "cwd": str(cwd),
        "log": str(log_path),
        "log_sha256": _sha256(log_path),
    }


def run_benchmark(
    *,
    command_plan: str | Path,
    output_root: str | Path,
    json_output: str | Path,
) -> dict[str, object]:
    plan_path = Path(command_plan).expanduser().resolve()
    plan = _mapping(
        json.loads(plan_path.read_text(encoding="utf-8")),
        name="command plan",
    )
    root = Path(output_root).expanduser().resolve()
    validate_command_plan(plan, output_root=root)
    benchmark_root = plan_path.parent
    root.mkdir(parents=True)
    log_root = root / "performance_logs"
    log_root.mkdir()
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    stage_results: list[dict[str, object]] = []
    for stage in plan["stages"]:
        result = _run_stage(
            stage,
            output_root=root,
            benchmark_root=benchmark_root,
            log_root=log_root,
            base_env=os.environ,
        )
        stage_results.append(result)
        if result["status"] != "success":
            break
    canonical: dict[str, str] = {}
    if len(stage_results) == len(REQUIRED_STAGE_IDS) and all(
        value["status"] == "success" for value in stage_results
    ):
        for name, value in plan["canonical_artifacts"].items():
            path = Path(
                _expand(
                    str(value),
                    output_root=root,
                    benchmark_root=benchmark_root,
                )
            ).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"canonical benchmark artifact is missing: {path}")
            canonical[str(name)] = _sha256(path)
    payload = {
        "schema_version": RUNNER_SCHEMA_VERSION,
        "status": (
            "complete"
            if len(stage_results) == len(REQUIRED_STAGE_IDS)
            and all(value["status"] == "success" for value in stage_results)
            else "failed"
        ),
        "benchmark_date": BENCHMARK_DATE,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "total_wall_seconds": time.monotonic() - started,
        "peak_rss_bytes": max(
            (int(value["peak_rss_bytes"]) for value in stage_results),
            default=0,
        ),
        "output_root": str(root),
        "fresh_output_root": True,
        "notebook_stages": [],
        "immutable_tree_scan_count": int(plan["immutable_tree_scan_count"]),
        "command_plan": str(plan_path),
        "command_plan_sha256": _sha256(plan_path),
        "stages": stage_results,
        "canonical_artifacts": canonical,
    }
    target = Path(json_output).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--command-plan", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    args = parser.parse_args(argv)
    payload = run_benchmark(
        command_plan=args.command_plan,
        output_root=args.output_root,
        json_output=args.json_output,
    )
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
