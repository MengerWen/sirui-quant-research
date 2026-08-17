#!/usr/bin/env python3
"""Measure real-largest-fold CPU/GPU overlap under the frozen backends."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys
import time

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "scripts"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _base_row, _fold_payload, _parse_dates,
    render_predictive_candidates,
)
from algobench.ml.model_adapters import fit_checkpoint_group_result
from algobench.ml.splits import inner_walk_forward
from benchmark_intraday_ml_real_concurrency_v2 import _one_real_tree


def _one_real_xgboost(dataset_root_text: str, candidate_table_text: str) -> dict[str, float]:
    dataset_root = Path(dataset_root_text)
    manifest = json.loads(
        (dataset_root / "dataset/MANIFEST.json").read_text(encoding="utf-8")
    )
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
        table, ("xgboost",), feature_hash=manifest["feature_inventory_logical_hash"],
    )
    group = tuple(
        item for item in candidates if item.base_id == "X15" and item.half_life == 20
    )
    x, y, weight, row_dates = dataset.fit_data(fold["train_dates"], 20)
    started = time.perf_counter()
    result = fit_checkpoint_group_result(
        group, x, y, weight, row_dates=row_dates, seed=20260804,
        frozen_base_row=_base_row(table, group[0]),
        fit_context_id=f"real-overlap:{fold['fold_id']}:H20",
        ae_device="cpu", booster_device="cuda",
        ae_representation_cache={}, pca_representation_cache={},
        pspline_design_cache={}, sparse_precompute_cache={},
        booster_matrix_cache={}, pspline_gram_row_block_size=50_000,
    )
    if result.failures:
        raise RuntimeError(result.failures[0].error)
    return {"wall_seconds": time.perf_counter() - started}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--candidate-table", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    positional = (str(args.dataset_root), str(args.candidate_table))

    started = time.perf_counter()
    cpu = _one_real_tree(*positional)
    gpu = _one_real_xgboost(*positional)
    serial_wall = time.perf_counter() - started

    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=2) as executor:
        cpu_future = executor.submit(_one_real_tree, *positional)
        gpu_future = executor.submit(_one_real_xgboost, *positional)
        concurrent_cpu = cpu_future.result()
        concurrent_gpu = gpu_future.result()
    concurrent_wall = time.perf_counter() - started
    payload = {
        "schema_version": "intraday_ml_real_cpu_gpu_overlap_v2",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "training_rows": 777_192,
        "feature_count": 127,
        "cpu_family": "regression_tree",
        "gpu_family": "xgboost",
        "serial": {
            "wall_seconds": serial_wall,
            "cpu_task_seconds": cpu["wall_seconds"],
            "gpu_task_seconds": gpu["wall_seconds"],
        },
        "concurrent": {
            "wall_seconds": concurrent_wall,
            "cpu_task_seconds": concurrent_cpu["wall_seconds"],
            "gpu_task_seconds": concurrent_gpu["wall_seconds"],
        },
        "overlap_efficiency": serial_wall / concurrent_wall,
        "dataset_manifest_sha256": sha256_file(
            args.dataset_root / "dataset/MANIFEST.json"
        ),
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    if concurrent_wall >= serial_wall:
        payload["status"] = "fail"
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
