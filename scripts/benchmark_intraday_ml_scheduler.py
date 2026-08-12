#!/usr/bin/env python3
"""Study-free process-concurrency grid over fixed representative ML tasks."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "scripts/benchmark_intraday_ml_compute.py"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_new(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable scheduler canary artifact exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _materialize_tasks(subset_root: Path, output_root: Path) -> Path:
    scripts_root = str(ROOT / "scripts")
    if scripts_root not in sys.path:
        sys.path.insert(0, scripts_root)
    import benchmark_intraday_ml_compute as compute
    from algobench.ml.contracts import load_contract_bundle

    subset_manifest = json.loads((subset_root / "BENCHMARK_SUBSET_MANIFEST.json").read_text(encoding="utf-8"))
    bundle = load_contract_bundle(ROOT / "因子/algobench/configs")
    tasks, _ = compute._task_inventory(subset_manifest, bundle.candidates)
    tasks_root = output_root / "materialized_tasks"
    entries = []
    for task in tasks:
        path = tasks_root / f"{task['task_id']}.json"
        _write_new(path, task)
        entries.append({"path": str(path), "task_id": task["task_id"]})
    manifest_path = output_root / "MATERIALIZED_TASKS.json"
    _write_new(manifest_path, {"schema_version": "intraday_ml_scheduler_materialized_tasks_v1", "tasks": entries})
    return manifest_path


def _task_paths(
    manifest_path: Path, families: set[str], minimum_tasks: int,
    context_contains: str | None,
) -> list[Path]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected: list[Path] = []
    for item in manifest["tasks"]:
        path = Path(item["path"])
        task = json.loads(path.read_text(encoding="utf-8"))
        if task["family"] in families and (
            context_contains is None or context_contains in str(task["context_id"])
        ):
            selected.append(path)
    if not selected:
        raise RuntimeError("scheduler canary family selection is empty")
    return [selected[index % len(selected)] for index in range(max(minimum_tasks, len(selected)))]


def _run_task(item: tuple[Path, Path, bool]) -> dict[str, Any]:
    task, output, inject_failure = item
    attempts = 0
    injected = False
    while attempts < 2:
        attempts += 1
        error = "worker returned nonzero"
        if inject_failure and not injected:
            injected = True
            continue
        try:
            scripts_root = str(ROOT / "scripts")
            if scripts_root not in sys.path:
                sys.path.insert(0, scripts_root)
            import benchmark_intraday_ml_compute as compute

            returncode = compute.worker(argparse.Namespace(task=task, output=output))
        except Exception as exc:
            returncode = 1
            error = f"{type(exc).__name__}: {exc}"
        if returncode == 0:
            payload = json.loads(output.read_text(encoding="utf-8"))
            payload["canary_attempts"] = attempts
            payload["injected_failure_recovered"] = injected
            return payload
        if attempts == 2:
            raise RuntimeError(
                f"scheduler task failed twice: {task}: {returncode}: {error}"
            )
    raise AssertionError("unreachable retry state")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--task-manifest", type=Path)
    source.add_argument("--subset-root", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--families", nargs="+", required=True)
    parser.add_argument("--workers", nargs="+", type=int, required=True)
    parser.add_argument("--minimum-tasks", type=int, default=24)
    parser.add_argument("--task-memory-gib", type=float, default=2.0)
    parser.add_argument("--context-contains")
    parser.add_argument("--inject-one-recoverable-failure", action="store_true")
    args = parser.parse_args()
    if any(value not in {1, 2, 4, 8, 12} for value in args.workers):
        parser.error("workers must use the frozen canary grid 1/2/4/8/12")
    manifest_path = (
        args.task_manifest if args.task_manifest is not None
        else _materialize_tasks(args.subset_root, args.output_root)
    )
    task_paths = _task_paths(
        manifest_path, set(args.families), args.minimum_tasks, args.context_contains,
    )
    from algobench.ml.contracts import load_contract_bundle
    from algobench.ml.resource_scheduler import ResourceRequest, ResourceScheduler, ScheduledTask

    base_runtime = load_contract_bundle(ROOT / "因子/algobench/configs").stages["runtime_compute"]
    grids: list[dict[str, Any]] = []
    serial_hashes: list[str] | None = None
    for workers in args.workers:
        run_root = args.output_root / f"workers_{workers}"
        results_root = run_root / "results"
        results_root.mkdir(parents=True, exist_ok=False)
        started = time.perf_counter()
        work = [
            (task, results_root / f"task_{index:03d}.json", index == 0 and args.inject_one_recoverable_failure)
            for index, task in enumerate(task_paths)
        ]
        runtime = copy.deepcopy(base_runtime)
        runtime["cpu"]["dispatch_slots"] = workers
        scheduler = ResourceScheduler({"runtime_compute": runtime})
        scheduled = tuple(
            ScheduledTask(
                f"canary-{index:03d}", args.families[0],
                ResourceRequest(1, int(args.task_memory_gib * 1024**3)),
                _run_task, (item,),
            )
            for index, item in enumerate(work)
        )
        scheduled_results = scheduler.run(scheduled)
        results = [item.value for item in scheduled_results]
        wall = time.perf_counter() - started
        hashes = [str(item["result_logical_sha256"]) for item in results]
        if serial_hashes is None:
            serial_hashes = hashes
        grids.append({
            "workers": workers, "task_count": len(results), "wall_seconds": wall,
            "cpu_seconds_sum": sum(float(item["cpu_seconds"]) for item in results),
            "average_effective_cores": sum(float(item["cpu_seconds"]) for item in results) / wall,
            "per_task_peak_rss_bytes_max": max(int(item["peak_rss_bytes"]) for item in results),
            "result_hashes": hashes, "matches_serial": hashes == serial_hashes,
            "recovered_task_count": sum(bool(item["injected_failure_recovered"]) for item in results),
            "scheduler_contract": scheduler.contract_record(),
        })
    fastest = min(float(item["wall_seconds"]) for item in grids)
    eligible = [item for item in grids if float(item["wall_seconds"]) <= 1.05 * fastest]
    selected = min(eligible, key=lambda item: (int(item["workers"]), float(item["wall_seconds"])))
    payload = {
        "schema_version": "intraday_ml_scheduler_canary_v1", "study_id": None,
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "task_manifest_path": str(manifest_path.resolve()),
        "task_manifest_sha256": _sha256(manifest_path), "families": args.families,
        "context_contains": args.context_contains,
        "deliberate_replication_for_saturation": len(task_paths), "grid": grids,
        "all_parallel_results_match_serial": all(bool(item["matches_serial"]) for item in grids),
        "selected_workers_fastest_within_5_percent_lowest_resources": int(selected["workers"]),
        "selected_wall_seconds": float(selected["wall_seconds"]),
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    _write_new(args.output_root / "SCHEDULER_CANARY.json", payload)
    print(json.dumps({
        "families": args.families, "selected_workers": payload["selected_workers_fastest_within_5_percent_lowest_resources"],
        "all_hashes_match": payload["all_parallel_results_match_serial"],
        "grid": [{"workers": item["workers"], "wall": item["wall_seconds"], "cores": item["average_effective_cores"]} for item in grids],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
