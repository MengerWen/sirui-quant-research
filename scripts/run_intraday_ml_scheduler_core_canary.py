#!/usr/bin/env python3
"""Run the guarded, study-free Development scheduler-core canary.

This canary deliberately does not fit a formal model or open any label role.
It exercises the production process scheduler with twelve family-shaped CPU
tasks, immutable TaskSpecs, retry, atomic shards, deterministic reduction,
cost progress and real heartbeats in serial and resource-aware modes.
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.deterministic_reducer import (
    DeterministicReducer, load_task_shard, write_json_task_shard,
)
from algobench.ml.execution_contracts import TaskSpec, family_resource_policy
from algobench.ml.resource_scheduler import ResourceScheduler, ScheduledTask
from algobench.ml.stage_runtime import Progress, THREAD_ENVIRONMENT_VARIABLES
from algobench.ml.task_graph import TaskGraph


CANARY_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "pcr_ridge", "weighted_pls",
    "regression_tree", "random_forest", "adaboost", "hist_gbrt", "pspline_gam",
    "lightgbm", "xgboost",
)
CANARY_SEEDS = tuple(20260804 + 13 * index for index in range(len(CANARY_FAMILIES)))
CANARY_HALF_LIVES = (120, 60, 40, 20)
NUMERICAL_CONTRACT = {
    "algorithm": "sha256_cpu_chain_v1",
    "result_hash": "canonical_workload_identity_sha256",
    "native_threads_per_worker": 1,
    "formal_model_fitting": False,
    "restricted_label_roles_opened": [],
}
MODES = (("serial", 1), ("resource_aware", 12))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
    ).strip()


def _verify_checkout(expected_revision: str) -> None:
    if _revision() != expected_revision:
        raise ContractError("canary checkout differs from BUSINESS_RUN_REVISION")
    if subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip():
        raise ContractError("canary checkout is not clean")


def _cgroup_record() -> dict[str, Any]:
    cgroup_path = Path("/proc/self/cgroup")
    if not cgroup_path.is_file():
        return {"platform": sys.platform, "cgroup": None}
    text = cgroup_path.read_text(encoding="ascii")
    relative = next((line.split("::", 1)[1] for line in text.splitlines() if "::" in line), "")
    root = Path("/sys/fs/cgroup") / relative.lstrip("/")
    values = {}
    for name in ("memory.current", "memory.high", "memory.max", "memory.swap.max", "cpu.max"):
        path = root / name
        values[name] = path.read_text(encoding="ascii").strip() if path.is_file() else None
    return {
        "platform": sys.platform,
        "cgroup": relative,
        "cgroup_sha256": hashlib.sha256(text.encode("ascii")).hexdigest(),
        "values": values,
    }


def _workload_identity(index: int, family: str, base_cpu_seconds: float) -> dict[str, Any]:
    return {
        "workload_id": f"development-cpu-{index:02d}",
        "family": family,
        "fold": f"development_canary_outer_{index % 3:02d}",
        "candidate": f"{family}__scheduler_canary_{index:02d}",
        "seed": CANARY_SEEDS[index],
        "H": CANARY_HALF_LIVES[index % len(CANARY_HALF_LIVES)],
        "cost_rank": index + 1,
        # Fixed work, not a time-based loop: serial/resource-aware must hash the
        # exact same computation even when CPU contention differs.
        "work_units": max(1, int(round(base_cpu_seconds * 250.0))) * (index + 1),
    }


def _build_graph(
    mode: str,
    *,
    revision: str,
    base_cpu_seconds: float,
) -> TaskGraph:
    contract_hash = logical_hash({
        "numerical_contract": NUMERICAL_CONTRACT,
        "base_cpu_seconds": base_cpu_seconds,
        "family_order": CANARY_FAMILIES,
    })
    tasks = []
    for index, family in enumerate(CANARY_FAMILIES):
        identity = _workload_identity(index, family, base_cpu_seconds)
        policy = family_resource_policy(family)
        tasks.append(TaskSpec(
            task_id=f"{mode}:{identity['workload_id']}",
            stage="scheduler_core_canary",
            family=family,
            selection_context={
                "kind": "development_sized_scheduler_canary",
                "workload_id": identity["workload_id"],
            },
            outer_fold=str(identity["fold"]), inner_fold=None,
            H=int(identity["H"]),
            base_config={
                "workload_id": identity["workload_id"],
                "work_units": identity["work_units"],
                "cost_rank": identity["cost_rank"],
            },
            base_config_path="scripts/run_intraday_ml_scheduler_core_canary.py",
            seed=int(identity["seed"]), checkpoint_group="cpu_chain",
            input_hashes={"canary_contract": contract_hash}, dependencies=(),
            resource_request=policy.request,
            estimated_cost=float(identity["cost_rank"]),
            producer_revision=revision, candidate=str(identity["candidate"]),
            order=index, max_concurrency=policy.max_concurrency,
        ))
    return TaskGraph(tuple(tasks))


def _cpu_worker(
    task: TaskSpec,
    shard_root: str,
    retry_marker: str,
    inject_failure: bool,
) -> dict[str, Any]:
    if inject_failure:
        marker = Path(retry_marker)
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("x", encoding="ascii") as handle:
                handle.write(f"task_id={task.task_id}\n")
                handle.flush()
                os.fsync(handle.fileno())
            raise RuntimeError("injected recoverable scheduler canary failure")
        except FileExistsError:
            pass
    work_units = int(task.base_config["work_units"])
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    seed_bytes = int(task.seed).to_bytes(8, "little", signed=False)
    digest = hashlib.sha256(seed_bytes + task.candidate.encode("utf-8")).digest()
    iterations = 0
    for _ in range(work_units):
        for offset in range(4096):
            digest = hashlib.sha256(
                digest + seed_bytes + offset.to_bytes(4, "little", signed=False)
            ).digest()
        iterations += 4096
    payload = {
        "schema_version": "intraday_ml_scheduler_core_task_v1",
        "status": "complete", "task_id": task.task_id,
        "workload_id": task.selection_context["workload_id"],
        "family": task.family, "fold": task.outer_fold,
        "candidate": task.candidate, "seed": task.seed, "H": task.H,
        "cost_rank": int(task.base_config["cost_rank"]),
        "work_units": work_units,
        "cpu_seconds": time.process_time() - started_cpu,
        "wall_seconds": time.perf_counter() - started_wall,
        "iterations": iterations,
        "work_digest": digest.hex(),
        "result_hash": logical_hash({
            "selection_context": dict(task.selection_context),
            "family": task.family, "fold": task.outer_fold,
            "candidate": task.candidate, "seed": task.seed, "H": task.H,
            "base_config": dict(task.base_config),
            "input_hashes": dict(task.input_hashes),
            "producer_revision": task.producer_revision,
            "work_digest": digest.hex(),
        }),
        "pid": os.getpid(),
    }
    shard = write_json_task_shard(Path(shard_root), task, payload)
    return {**payload, "shard_manifest_sha256": shard.manifest_sha256}


def _token_audit(
    events: Sequence[Mapping[str, Any]],
    graph: TaskGraph,
    scheduler: ResourceScheduler,
) -> dict[str, Any]:
    active: dict[str, TaskSpec] = {}
    maxima = {"cpu_tokens": 0, "memory_bytes": 0, "gpu_tokens": 0}
    violation = None
    for event in events:
        task_id = str(event.get("task_id", ""))
        if event.get("event") == "dispatch":
            if task_id in active:
                violation = f"duplicate dispatch: {task_id}"
                break
            active[task_id] = graph.task(task_id)
        elif event.get("event") == "complete":
            active.pop(task_id, None)
        cpu = sum(task.resource_request.cpu_tokens for task in active.values())
        memory = sum(task.resource_request.memory_bytes for task in active.values())
        gpu = sum(task.resource_request.gpu_tokens for task in active.values())
        maxima["cpu_tokens"] = max(maxima["cpu_tokens"], cpu)
        maxima["memory_bytes"] = max(maxima["memory_bytes"], memory)
        maxima["gpu_tokens"] = max(maxima["gpu_tokens"], gpu)
        if cpu > scheduler.cpu_limit or memory > scheduler.memory_limit or gpu > scheduler.gpu_limit:
            violation = f"token limit exceeded after {event.get('event')}: {task_id}"
            break
    if active and violation is None:
        violation = f"active tasks remain after scheduler completion: {sorted(active)}"
    dispatches = [str(item["task_id"]) for item in events if item.get("event") == "dispatch"]
    lpt_first = bool(dispatches) and graph.task(dispatches[0]).estimated_cost == max(
        task.estimated_cost for task in graph.tasks
    )
    return {
        "passed": violation is None,
        "violation": violation,
        "max_observed": maxima,
        "limits": {
            "cpu_tokens": scheduler.cpu_limit,
            "memory_bytes": scheduler.memory_limit,
            "gpu_tokens": scheduler.gpu_limit,
        },
        "lpt_highest_cost_dispatched_first": lpt_first,
    }


def _heartbeat_audit(
    wall_seconds: float,
    heartbeat_seconds: float,
    heartbeat_events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Require a heartbeat exactly when a mode runs for a full cadence."""

    due = wall_seconds >= heartbeat_seconds
    observed = len(heartbeat_events)
    return {
        "due": due,
        "observed_count": observed,
        "verified": observed > 0 if due else True,
        "disposition": "observed" if observed else ("missing" if due else "not_due"),
    }


def _run_mode(
    mode: str,
    slots: int,
    graph: TaskGraph,
    *,
    output_root: Path,
    scratch_root: Path,
    progress: Progress,
    heartbeat_seconds: float,
) -> dict[str, Any]:
    runtime = copy.deepcopy(
        load_contract_bundle(ROOT / "因子/algobench/configs").stages["runtime_compute"]
    )
    runtime["cpu"]["dispatch_slots"] = slots
    scheduler = ResourceScheduler(
        {"runtime_compute": runtime}, heartbeat_seconds=heartbeat_seconds,
    )
    active: set[str] = set()
    heartbeat_events: list[dict[str, Any]] = []

    def callback(event: str, scheduled: ScheduledTask, detail: Mapping[str, Any]) -> None:
        task = graph.task(scheduled.task_id)
        if event == "start":
            progress.start_unit({
                "task_id": task.task_id, "family": task.family,
                "fold": task.outer_fold, "candidate": task.candidate,
                "seed": task.seed, "pid": int(detail["pid"]),
            })
            active.add(task.task_id)
        elif event == "retry":
            if task.task_id in active:
                progress.retry_unit(task.task_id)
                active.remove(task.task_id)
        elif event == "heartbeat":
            progress.heartbeat()
            heartbeat_events.append({
                "at_utc": _utc_now(), "task_id": task.task_id,
                "pid": int(detail["pid"]),
            })
        elif event == "complete":
            if task.task_id in active:
                progress.finish_unit(task.task_id)
                active.remove(task.task_id)

    scheduled = tuple(
        ScheduledTask(
            task.task_id, task.family, task.resource_request, _cpu_worker,
            (
                task,
                str(output_root / mode / "shards" / str(task.selection_context["workload_id"])),
                str(scratch_root / mode / f"{task.selection_context['workload_id']}.retry"),
                task.order == 0,
            ),
            estimated_cost=task.estimated_cost,
            dependencies=task.dependencies,
            max_concurrency=task.max_concurrency,
            task_spec=task,
        )
        for task in graph.tasks
    )
    started_wall = time.perf_counter()
    results = scheduler.run(scheduled, event_callback=callback)
    wall_seconds = time.perf_counter() - started_wall
    reducer: DeterministicReducer[dict[str, Any]] = DeterministicReducer(graph)
    attempts = {}
    for scheduled_result in results:
        task = graph.task(scheduled_result.task_id)
        root = output_root / mode / "shards" / str(task.selection_context["workload_id"])
        shard = load_task_shard(root, task)
        reducer.add(
            task.task_id, dict(scheduled_result.value),
            shard_sha256=shard.manifest_sha256,
        )
        attempts[str(task.selection_context["workload_id"])] = scheduled_result.attempts
    ordered = [value for _, value in reducer.ordered_items()]
    token_audit = _token_audit(scheduler.events, graph, scheduler)
    heartbeat_audit = _heartbeat_audit(
        wall_seconds, heartbeat_seconds, heartbeat_events,
    )
    return {
        "mode": mode, "dispatch_slots": slots, "wall_seconds": wall_seconds,
        "cpu_seconds_sum": sum(float(item["cpu_seconds"]) for item in ordered),
        "result_order": [str(item["workload_id"]) for item in ordered],
        "result_hashes": {str(item["workload_id"]): str(item["result_hash"]) for item in ordered},
        "shard_hashes": {
            str(item["workload_id"]): str(item["shard_manifest_sha256"]) for item in ordered
        },
        "attempts": attempts,
        "retry_verified": attempts["development-cpu-00"] == 2
        and all(value == 1 for key, value in attempts.items() if key != "development-cpu-00"),
        "heartbeat_seconds": heartbeat_seconds,
        "heartbeat_events": heartbeat_events,
        "heartbeat_due": heartbeat_audit["due"],
        "heartbeat_disposition": heartbeat_audit["disposition"],
        "heartbeat_verified": heartbeat_audit["verified"],
        "token_audit": token_audit,
        "lpt_verified": token_audit["lpt_highest_cost_dispatched_first"],
        "scheduler_contract": scheduler.contract_record(),
        "deterministic_reduction": reducer.provenance_record(),
    }


def _comparison(
    serial: Mapping[str, Any],
    resource_aware: Mapping[str, Any],
    *,
    revision: str,
    cgroup: Mapping[str, Any],
    graphs: Mapping[str, TaskGraph],
) -> dict[str, Any]:
    serial_identities = [task.identity_payload() for task in graphs["serial"].tasks]
    resource_identities = [task.identity_payload() for task in graphs["resource_aware"].tasks]
    identity_equal = serial_identities == resource_identities
    hashes_equal = serial["result_hashes"] == resource_aware["result_hashes"]
    order_equal = serial["result_order"] == resource_aware["result_order"]
    passed = all((
        identity_equal, hashes_equal, order_equal,
        bool(serial["retry_verified"]), bool(resource_aware["retry_verified"]),
        bool(serial["heartbeat_verified"]), bool(resource_aware["heartbeat_verified"]),
        bool(serial["token_audit"]["passed"]), bool(resource_aware["token_audit"]["passed"]),
        bool(serial["lpt_verified"]), bool(resource_aware["lpt_verified"]),
    ))
    return {
        "schema_version": "intraday_ml_core_scheduler_comparison_v1",
        "status": "pass" if passed else "fail",
        "business_run_revision": revision,
        "observational_comparison_only": True,
        "controlled_fields": {
            "revision": revision,
            "workload_identities_equal": identity_equal,
            "candidate_fold_seed_H_equal": identity_equal,
            "numerical_contract": NUMERICAL_CONTRACT,
            "cgroup": dict(cgroup),
        },
        "only_intended_mode_difference": {
            "serial": {"implementation_mode": "serial", "dispatch_slots": 1},
            "resource_aware": {"implementation_mode": "resource_aware", "dispatch_slots": 12},
        },
        "task_count": len(serial_identities),
        "different_positive_cost_count": len({
            task.estimated_cost for task in graphs["serial"].tasks
        }),
        "result_order_equal": order_equal,
        "result_hashes_equal": hashes_equal,
        "serial_wall_seconds": float(serial["wall_seconds"]),
        "resource_aware_wall_seconds": float(resource_aware["wall_seconds"]),
        "observed_wall_speedup": float(serial["wall_seconds"]) / float(resource_aware["wall_seconds"]),
        "serial": dict(serial), "resource_aware": dict(resource_aware),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--base-cpu-seconds", type=float, default=2.0)
    parser.add_argument("--heartbeat-seconds", type=float, default=30.0)
    args = parser.parse_args()
    if args.base_cpu_seconds <= 0 or args.heartbeat_seconds <= 0:
        parser.error("CPU and heartbeat seconds must be positive")
    _verify_checkout(args.expected_revision)
    for name in THREAD_ENVIRONMENT_VARIABLES:
        os.environ[name] = "1"
    args.output_root.mkdir(parents=True, exist_ok=False)
    args.scratch_root.mkdir(parents=True, exist_ok=False)
    if args.progress_path.exists():
        raise ContractError("canary progress path must be absent")
    graphs = {
        mode: _build_graph(
            mode, revision=args.expected_revision,
            base_cpu_seconds=args.base_cpu_seconds,
        )
        for mode, _ in MODES
    }
    costs = {
        task.task_id: task.estimated_cost
        for graph in graphs.values() for task in graph.tasks
    }
    inventory = {
        "schema_version": "intraday_ml_core_scheduler_inventory_v1",
        "static": True, "total_units": len(costs),
        "different_positive_cost_count": len(set(costs.values())),
        "modes": {mode: graph.inventory_record() for mode, graph in graphs.items()},
    }
    inventory_path = args.output_root / "CORE_SCHEDULER_TASK_INVENTORY.json"
    atomic_write_json(inventory_path, inventory)
    progress = Progress(
        {"run_id": args.output_root.parent.name, "stage": "scheduler_core_canary"},
        total_units=len(costs), unit_costs=costs,
        path=args.progress_path, output_root=args.output_root,
    )
    cgroup = _cgroup_record()
    try:
        summaries = {
            mode: _run_mode(
                mode, slots, graphs[mode], output_root=args.output_root,
                scratch_root=args.scratch_root, progress=progress,
                heartbeat_seconds=args.heartbeat_seconds,
            )
            for mode, slots in MODES
        }
        comparison = _comparison(
            summaries["serial"], summaries["resource_aware"],
            revision=args.expected_revision, cgroup=cgroup, graphs=graphs,
        )
        comparison_path = args.output_root / "CORE_SCHEDULER_COMPARISON.json"
        comparison_sha256 = atomic_write_json(comparison_path, comparison)
        if comparison["status"] != "pass":
            raise ContractError("scheduler core canary comparison failed")
        result = {
            "schema_version": "intraday_ml_core_scheduler_canary_result_v1",
            "status": "complete", "business_run_revision": args.expected_revision,
            "formal_research_run_started": False,
            "restricted_label_roles_opened": [],
            "task_count_per_mode": len(CANARY_FAMILIES),
            "different_positive_cost_count": inventory["different_positive_cost_count"],
            "inventory_path": str(inventory_path.resolve()),
            "inventory_sha256": sha256_file(inventory_path),
            "comparison_path": str(comparison_path.resolve()),
            "comparison_sha256": comparison_sha256,
            "progress_path": str(args.progress_path.resolve()),
            "cgroup": cgroup,
            "thread_environment": {
                name: os.environ.get(name) for name in THREAD_ENVIRONMENT_VARIABLES
            },
            "validation": {
                "result_order_equal": comparison["result_order_equal"],
                "result_hashes_equal": comparison["result_hashes_equal"],
                "serial_token_audit": summaries["serial"]["token_audit"],
                "resource_aware_token_audit": summaries["resource_aware"]["token_audit"],
                "serial_heartbeat_verified": summaries["serial"]["heartbeat_verified"],
                "resource_aware_heartbeat_verified": summaries["resource_aware"]["heartbeat_verified"],
                "serial_retry_verified": summaries["serial"]["retry_verified"],
                "resource_aware_retry_verified": summaries["resource_aware"]["retry_verified"],
            },
        }
        result_path = args.output_root / "CORE_SCHEDULER_CANARY_RESULT.json"
        atomic_write_json(result_path, result)
        progress.update(
            status="complete", completed_units=progress.completed_units,
            last_completed_artifact=str(result_path),
        )
        print(json.dumps({
            "status": result["status"], "revision": args.expected_revision,
            "comparison": str(comparison_path), "result": str(result_path),
            "observed_wall_speedup": comparison["observed_wall_speedup"],
        }, sort_keys=True))
        return 0
    except Exception as exc:
        progress.update(
            status="failed", completed_units=progress.completed_units,
            active_units=list(progress.active.values()), error_code=type(exc).__name__,
        )
        raise


if __name__ == "__main__":
    raise SystemExit(main())
