#!/usr/bin/env python3
"""Measure real-largest-fold aggregate CPU throughput and SMT discount."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import resource
import sys
import time

import numpy as np
from threadpoolctl import threadpool_limits
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.model_adapters import fit_checkpoint_group_result
from algobench.ml.splits import inner_walk_forward


WORKER_COUNTS = (1, 2, 4, 6, 8, 10, 12)


def _one_real_tree(dataset_root_text: str, candidate_table_text: str) -> dict[str, object]:
    dataset_root = Path(dataset_root_text)
    manifest_path = dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        dataset_root / "dataset/features_same_day_robust_z_clip10",
        dataset_root / "dataset/labels_development",
        shared_weight_cache_root=dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=dataset_root / ".performance_cache/fits",
    )
    table = yaml.safe_load(Path(candidate_table_text).read_text(encoding="utf-8"))
    candidates = render_predictive_candidates(
        table, ("regression_tree",),
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    candidate = max(
        candidates,
        key=lambda item: (
            int(item.hyperparameters["max_depth"]),
            -float(item.hyperparameters["min_weight_fraction_leaf"]),
        ),
    )
    started = time.perf_counter()
    x, y, weight, row_dates = dataset.fit_data(fold["train_dates"], 20)
    with threadpool_limits(limits=1):
        result = fit_checkpoint_group_result(
            (candidate,), x, y, weight, row_dates=row_dates, seed=20260804,
            frozen_base_row=_base_row(table, candidate),
            fit_context_id=f"real-concurrency:{fold['fold_id']}",
            ae_device="cpu", booster_device="cpu",
            ae_representation_cache={}, pca_representation_cache={},
            pspline_design_cache={}, sparse_precompute_cache={},
            pspline_gram_row_block_size=50_000,
        )
    if result.failures:
        raise RuntimeError(result.failures[0].error)
    predictor = result.predictors[candidate.candidate_id]
    digest = hashlib.sha256()
    rankics = []
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        score = np.asarray(predictor.predict(day.features), dtype=np.float64)
        digest.update(memoryview(np.ascontiguousarray(score)).cast("B"))
        if day.data_valid:
            rankics.append(daily_rankic(
                score[day.evaluation_mask], day.raw_return[day.evaluation_mask],
            ))
    return {
        "wall_seconds": time.perf_counter() - started,
        "prediction_sha256": digest.hexdigest(),
        "mean_daily_rankic": float(np.mean(rankics)),
        "training_rows": int(x.shape[0]), "feature_count": int(x.shape[1]),
        "candidate_id": candidate.candidate_id,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
    }


def _topology() -> dict[str, object]:
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []
    siblings = {}
    for cpu in affinity:
        path = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        siblings[str(cpu)] = path.read_text(encoding="ascii").strip() if path.is_file() else None
    return {"affinity": affinity, "thread_siblings_list": siblings}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--worker-counts", default=",".join(str(value) for value in WORKER_COUNTS),
        help="strictly increasing comma-separated real-task worker grid",
    )
    args = parser.parse_args()
    worker_counts = tuple(int(value) for value in args.worker_counts.split(","))
    if (
        not worker_counts or worker_counts[0] != 1
        or worker_counts != tuple(sorted(set(worker_counts)))
        or worker_counts[-1] > 64
    ):
        raise RuntimeError("worker grid must be unique, increasing, start at 1, and end at <=64")
    rows = []
    single_task_seconds = None
    reference_hash = None
    for workers in worker_counts:
        started = time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers) as executor:
            results = tuple(executor.map(
                _one_real_tree,
                [str(args.dataset_root)] * workers,
                [str(args.candidate_table)] * workers,
            ))
        wall = time.perf_counter() - started
        hashes = {str(item["prediction_sha256"]) for item in results}
        if len(hashes) != 1:
            raise RuntimeError("parallel real-task predictions are not identical")
        if workers == 1:
            single_task_seconds = float(results[0]["wall_seconds"])
            reference_hash = next(iter(hashes))
        assert single_task_seconds is not None and reference_hash is not None
        rows.append({
            "workers": workers, "wall_seconds": wall,
            "sum_task_wall_seconds": sum(float(item["wall_seconds"]) for item in results),
            "aggregate_throughput_tasks_per_second": workers / wall,
            "effective_concurrency": single_task_seconds * workers / wall,
            "prediction_sha256": reference_hash,
            "max_worker_peak_rss_bytes": max(int(item["peak_rss_bytes"]) for item in results),
        })
    selected = max(
        rows, key=lambda item: (
            float(item["aggregate_throughput_tasks_per_second"]),
            -int(item["workers"]),
        ),
    )
    payload = {
        "schema_version": "intraday_ml_real_cpu_concurrency_v2",
        "status": "pass", "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(
            args.dataset_root / "dataset/MANIFEST.json"
        ),
        "family": "regression_tree", "fold": "largest_inner_fold",
        "training_rows": 777_192, "feature_count": 127,
        "worker_counts": list(worker_counts), "grid": rows,
        "selected_dispatch_slots": int(selected["workers"]),
        "selected_effective_concurrency": float(selected["effective_concurrency"]),
        "cpu_topology": _topology(),
        "thread_contract": {
            key: os.environ.get(key) for key in (
                "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
            )
        },
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        "status": payload["status"],
        "selected_dispatch_slots": payload["selected_dispatch_slots"],
        "selected_effective_concurrency": payload["selected_effective_concurrency"],
        "grid": rows,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
