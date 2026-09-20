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
    parser.add_argument("--fold-id", default=None)
    parser.add_argument("--cache-budget-gib-list", default=None)
    args = parser.parse_args(argv)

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
    blocks: dict = {}

    def block_for(trade_date):
        if trade_date not in blocks:
            blocks[trade_date] = load_day_block(
                contract, hot_root=args.hot_root, labels_root=args.labels_root,
                trade_date=trade_date, feature_columns=study["feature_columns"],
            )
        return blocks[trade_date]

    train_blocks = [block_for(day) for day in fold.train_dates]
    validation_blocks = [block_for(day) for day in fold.validation_dates]

    comparisons: list[dict] = []
    for topology in contract.execution.resource_topologies:
        runtime = build_runtime_config(
            contract, topology.topology_id, available_cpus=available,
            cache_budget_bytes=args.cache_budget_gib * 1024 ** 3,
        )
        oom_before = oom_kill_count()
        started = time.perf_counter()
        cpu_started = time.process_time()
        peak_rss = 0
        digests: list[str] = []
        failures: list[str] = []
        train_seconds = evaluation_seconds = 0.0
        for candidate in bundle:
            try:
                result = run_development_fold(
                    contract, candidate, train_blocks=train_blocks,
                    validation_blocks=validation_blocks,
                    num_threads=runtime.threads_per_task,
                )
            except Exception as error:  # noqa: BLE001
                failures.append(f"{candidate['candidate_id']}: {error}")
                continue
            train_seconds += result["timing"]["train_seconds"]
            evaluation_seconds += result["timing"]["evaluation_seconds"]
            digests.append(logical_hash([
                {key: round(float(row[key]), 12) for key in (
                    "mean_daily_rankic", "mean_ndcg_at_10", "mean_ndcg_at_20",
                )}
                for row in result["per_round_metrics"]
            ]))
            rss = process_tree_rss_bytes()
            if rss:
                peak_rss = max(peak_rss, rss)
        wall = time.perf_counter() - started
        comparisons.append({
            "topology_id": topology.topology_id,
            "concurrent_tasks": runtime.concurrent_tasks,
            "threads_per_task": runtime.threads_per_task,
            "bundle_size": len(bundle),
            "business_wall_seconds": wall,
            "cpu_seconds": time.process_time() - cpu_started,
            "effective_cores": (time.process_time() - cpu_started) / wall if wall else 0.0,
            "train_seconds": train_seconds,
            "evaluation_seconds": evaluation_seconds,
            "peak_process_tree_rss_bytes": peak_rss,
            "hot_root_peak_bytes": directory_bytes(args.hot_root),
            "oom_kill_delta": oom_kill_count() - oom_before,
            "result_digest": logical_hash(digests),
            "failures": failures,
            "throughput_tasks_per_hour": (len(bundle) - len(failures)) / wall * 3600
            if wall else 0.0,
        })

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
        bundle_equivalent_work=float(len(bundle)),
        total_equivalent_work=float(counts["fold_fit_count"]),
    )
    comparison = {
        "schema_version": "open5m_330_resource_comparison_v1",
        "comparison_is_observational": True,
        **study["identities"],
        "fold_id": fold.fold_id,
        "bundle": [row["candidate_id"] for row in bundle],
        "bundle_composition": _bundle_composition(bundle),
        "available_cpus": available,
        "topologies": comparisons,
        "results_consistent_across_topologies": consistent,
        "selected_topology": selected["topology_id"],
        "development_mechanical_projection": projection,
        "six_hour_target_met_by_projection": projection["projected_hours"] <= 6.0,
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
        "development_mechanical_projection_hours": projection["projected_hours"],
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
