"""Compare CPU topologies on one identical representative task bundle.

Every topology runs the same candidates, the same folds, the same inputs and
the same rounds, so the comparison is an observational resource choice rather
than a causal claim about the models.  The winner is the topology with the
highest bundle throughput that also finished with identical results, no OOM and
safe memory and /tmp headroom.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    candidate_subset,
    load_study,
    write_json,
)
from algobench.ml.contracts import ContractError, logical_hash  # noqa: E402
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    build_runtime_config,
    cpu_snapshot,
    directory_bytes,
    load_day_block,
    mechanical_projection,
    oom_kill_count,
    process_tree_rss_bytes,
    resource_snapshot,
    run_development_fold,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--bundle-candidate", action="append", default=None)
    parser.add_argument("--bundle-size", type=int, default=8)
    parser.add_argument("--benchmark-rounds", type=int, default=200)
    parser.add_argument("--peak-task-gib", type=float, default=28.0)
    parser.add_argument("--fold-id", default=None)
    parser.add_argument("--cache-budget-gib-list", default=None)
    args = parser.parse_args(argv)

    args.run_root.mkdir(parents=True, exist_ok=True)
    study = load_study(args)
    contract = study["contract"]
    available = cpu_snapshot()["effective_cpus"] or 1

    bundle = _representative_bundle(
        study["manifest"], args.bundle_candidate, args.bundle_size,
    )
    fold = next(
        (item for item in study["folds"] if item.fold_id == args.fold_id),
        study["folds"][0],
    )
    import subprocess
    import psutil
    import tempfile
    comparisons: list[dict] = []
    for topology in contract.execution.resource_topologies:
        run = Path(tempfile.mkdtemp(prefix=topology.topology_id + "-", dir=args.run_root))
        command = [sys.executable, str(Path(__file__).with_name("run_intraday_ml_open5m_330_development.py")),
            "--config", str(args.config), "--inputs", str(args.inputs), "--hot-root", str(args.hot_root),
            "--labels-root", str(args.labels_root), "--run-root", str(run), "--output", str(run / "development"),
            "--topology", topology.topology_id, "--cache-budget-gib", str(args.cache_budget_gib),
            "--canary", "--benchmark-rounds", str(args.benchmark_rounds),
            "--peak-task-gib", str(args.peak_task_gib)]
        if args.fold_id:
            command += ["--fold-id", fold.fold_id]
        for candidate in bundle:
            command += ["--candidate-id", candidate["candidate_id"]]
        oom_before = oom_kill_count()
        started = time.perf_counter()
        peak_rss = 0
        cpu_seconds = 0.0
        seen_cpu = {}
        with (run / "process.log").open("w", encoding="utf-8") as log:
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            while child.poll() is None:
                try:
                    processes = [psutil.Process(child.pid)]
                    processes += processes[0].children(recursive=True)
                    rss = 0
                    for process in processes:
                        try:
                            rss += process.memory_info().rss
                            cpu = process.cpu_times()
                            key = (process.pid, process.create_time())
                            seen_cpu[key] = max(seen_cpu.get(key, 0.), cpu.user + cpu.system)
                        except psutil.Error:
                            pass
                    peak_rss = max(peak_rss, rss)
                except psutil.Error:
                    pass
                time.sleep(.1)
        wall = time.perf_counter() - started
        cpu_seconds = sum(seen_cpu.values())
        result_path = run / "development/development_result.json"
        result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else {}
        failures = result.get("failures", [])
        if child.returncode or not result:
            failures = [*failures, {"exit_code": child.returncode, "log": str(run / "process.log")}]
        digests = []
        if not failures:
            metrics = pd.read_parquet(run / "development/metrics/per_round_metrics.parquet")
            columns = [c for c in metrics if c.endswith(("_n", "_sum", "_sum_sq"))]
            ordered = metrics.sort_values(["method_id", "tree_id", "fold_id", "iteration"])
            digests = ordered[["method_id", "tree_id", "fold_id", "iteration", *columns]].round(10).fillna(0).to_dict("records")
        comparisons.append(dict(topology_id=topology.topology_id,
            concurrent_tasks=result.get("actual_concurrent_cohorts"), threads_per_task=result.get("runtime_config", {}).get("threads_per_task"),
            bundle_size=len(bundle), business_wall_seconds=wall, cpu_seconds=cpu_seconds, effective_cores=cpu_seconds/wall,
            train_seconds=sum(c.get("timing", {}).get("train_seconds", 0.) for c in result.get("cohorts", [])),
            evaluation_seconds=sum(c.get("timing", {}).get("evaluation_seconds", 0.) for c in result.get("cohorts", [])),
            peak_process_tree_rss_bytes=peak_rss, hot_root_peak_bytes=directory_bytes(args.hot_root),
            oom_kill_delta=oom_kill_count()-oom_before, result_digest=logical_hash(digests), failures=failures,
            throughput_tasks_per_hour=result.get("completed_task_count", 0)/wall*3600,
            measured_fold_tasks=result.get("completed_task_count", 0), output=str(run)))
    digests = {row["result_digest"] for row in comparisons if not row["failures"]}
    consistent = len(digests) <= 1
    eligible = [
        row for row in comparisons
        if not row["failures"] and row["oom_kill_delta"] == 0
    ]
    selected = max(
        eligible, key=lambda row: row["throughput_tasks_per_hour"], default=None,
    )
    if selected is None:
        raise SystemExit("no topology completed the bundle safely")
    if not consistent:
        raise SystemExit(
            "topologies disagreed on the bundle's metrics; results are not comparable"
        )

    runtime = build_runtime_config(
        contract, selected["topology_id"], available_cpus=available,
        cache_budget_bytes=args.cache_budget_gib * 1024 ** 3,
    )
    counts = study["manifest"]["counts"]
    projection = mechanical_projection(
        measured_bundle_wall_seconds=selected["business_wall_seconds"],
        bundle_equivalent_work=float(selected["measured_fold_tasks"]),
        total_equivalent_work=float(counts["development_task_count"]),
    )
    comparison = {
        "schema_version": "open5m_330_resource_comparison_v1",
        "comparison_is_observational": True,
        "round_budget": args.benchmark_rounds,
        "projection_caveat": "fixed-budget bundle only; formal stopping lengths are unmeasured",
        **study["identities"],
        "fold_id": fold.fold_id,
        "bundle": [row["candidate_id"] for row in bundle],
        "bundle_composition": _bundle_composition(bundle),
        "available_cpus": available,
        "topologies": comparisons,
        "results_consistent_across_topologies": consistent,
        "selected_topology": selected["topology_id"],
        "fixed_budget_mechanical_projection": projection,
        "formal_completion_time_estimated": False,
    }
    args.output.mkdir(parents=True, exist_ok=True)
    write_json(args.output / "resource_comparison.json", comparison)
    write_json(args.output / "runtime_config.json", runtime.payload())
    write_json(args.output / "resource_snapshot.json", resource_snapshot(
        hot_root=args.hot_root, run_root=args.run_root, output_root=args.output,
    ))
    write_json(args.output / "execution_candidates.json", {
        "topologies": [
            {"topology_id": item.topology_id, "tasks": item.tasks,
             "threads_per_task": item.threads_per_task}
            for item in contract.execution.resource_topologies
        ],
        "available_cpus": available,
    })
    print(json.dumps({
        "selected_topology": selected["topology_id"],
        "throughput_tasks_per_hour": selected["throughput_tasks_per_hour"],
        "results_consistent_across_topologies": consistent,
        "fixed_budget_projection_hours": projection["projected_hours"],
        "is_commitment": False,
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))
    return 0


def _representative_bundle(manifest, requested, size: int) -> list[dict]:
    """A bundle that spans every objective family and both round extremes."""

    rows = list(manifest["formal_candidates"])
    if requested:
        wanted = set(requested)
        bundle = [row for row in rows if row["candidate_id"] in wanted]
        if len(bundle) != len(wanted):
            raise ContractError("a requested bundle candidate is not in the manifest")
        return bundle
    bundle: list[dict] = []
    seen: set[tuple] = set()
    for row in rows:
        key = (row["target_id"], row["max_bin"], row["max_boost_round"])
        if key in seen:
            continue
        seen.add(key)
        bundle.append(row)
        if len(bundle) >= size:
            break
    targets = {row["target_id"] for row in bundle}
    required = {"R1", "R2", "LONG20", "SHORT20"}
    for target in sorted(required - targets):
        match = next((row for row in rows if row["target_id"] == target), None)
        if match is not None:
            bundle.append(match)
    return bundle


def _bundle_composition(bundle) -> dict:
    return {
        "target_ids": sorted({row["target_id"] for row in bundle}),
        "max_bins": sorted({row["max_bin"] for row in bundle}),
        "max_boost_rounds": sorted({row["max_boost_round"] for row in bundle}),
        "families": sorted({row["family"] for row in bundle}),
    }


if __name__ == "__main__":
    raise SystemExit(main())
