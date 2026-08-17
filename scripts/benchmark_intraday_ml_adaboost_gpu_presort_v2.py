#!/usr/bin/env python3
"""Benchmark a deterministic CUDA presorted Ada weak tree on the real max fold."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import resource
import sys
import time
from typing import Any

import numpy as np
from sklearn.base import clone
from sklearn.ensemble._base import _set_random_states
from sklearn.tree import DecisionTreeRegressor
from sklearn.utils import check_random_state
import torch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward


FEATURE_THRESHOLD = 1.0e-7


def _predict_nodes(
    features: np.ndarray, nodes: list[dict[str, float | int | None]],
) -> np.ndarray:
    prediction = np.empty(features.shape[0], dtype=np.float64)
    stack = [(0, np.arange(features.shape[0], dtype=np.int64))]
    while stack:
        node_id, indices = stack.pop()
        node = nodes[node_id]
        if node["feature"] is None:
            prediction[indices] = float(node["value"])
            continue
        feature = int(node["feature"])
        threshold = float(node["threshold"])
        left = features[indices, feature] <= threshold
        stack.append((int(node["left"]), indices[left]))
        stack.append((int(node["right"]), indices[~left]))
    return prediction


class CudaPresortedTreeBuilder:
    def __init__(self, features: np.ndarray, target: np.ndarray) -> None:
        self.x = torch.as_tensor(features, dtype=torch.float32, device="cuda")
        self.y = torch.as_tensor(target, dtype=torch.float64, device="cuda")
        self.order = torch.argsort(self.x, dim=0, stable=True)
        self.sorted_x = torch.gather(self.x, 0, self.order)
        self.sorted_y = self.y[self.order]
        self.sorted_y2 = torch.square(self.sorted_y)

    def _best_split(
        self, counts: torch.Tensor, member: torch.Tensor,
        minimum_leaf_weight: float,
    ) -> tuple[int, float] | None:
        node_weight = counts * member
        total_weight = torch.sum(node_weight)
        if float(total_weight.item()) < 2.0 * minimum_leaf_weight:
            return None
        total_y = torch.dot(node_weight, self.y)
        total_y2 = torch.dot(node_weight, torch.square(self.y))
        parent_sse = total_y2 - total_y * total_y / total_weight
        sorted_weight = node_weight[self.order]
        cumulative_weight = torch.cumsum(sorted_weight, dim=0)[:-1]
        cumulative_y = torch.cumsum(
            sorted_weight * self.sorted_y, dim=0,
        )[:-1]
        cumulative_y2 = torch.cumsum(
            sorted_weight * self.sorted_y2, dim=0,
        )[:-1]
        right_weight = total_weight - cumulative_weight
        valid = (
            (cumulative_weight >= minimum_leaf_weight)
            & (right_weight >= minimum_leaf_weight)
            & (self.sorted_x[:-1] + FEATURE_THRESHOLD < self.sorted_x[1:])
        )
        loss = (
            cumulative_y2
            - torch.square(cumulative_y) / cumulative_weight
            + (total_y2 - cumulative_y2)
            - torch.square(total_y - cumulative_y) / right_weight
        )
        loss = torch.where(valid, loss, torch.inf)
        flat_position = int(torch.argmin(loss).item())
        position, feature = divmod(flat_position, int(loss.shape[1]))
        best_loss = loss[position, feature]
        if not bool(torch.isfinite(best_loss)) or not bool(best_loss < parent_sse):
            return None
        left_value = self.sorted_x[position, feature]
        right_value = self.sorted_x[position + 1, feature]
        threshold = left_value / 2.0 + right_value / 2.0
        if not bool(torch.isfinite(threshold)) or bool(threshold == right_value):
            threshold = left_value
        return feature, float(threshold.item())

    def fit(
        self, counts_value: np.ndarray,
    ) -> list[dict[str, float | int | None]]:
        counts = torch.as_tensor(
            counts_value, dtype=torch.float64, device="cuda",
        )
        minimum_leaf_weight = 0.001 * float(torch.sum(counts).item())
        nodes: list[dict[str, float | int | None]] = []

        def build(member: torch.Tensor, depth: int) -> int:
            node_weight = counts * member
            value = float((
                torch.dot(node_weight, self.y) / torch.sum(node_weight)
            ).item())
            node_id = len(nodes)
            nodes.append({
                "feature": None, "threshold": None,
                "left": None, "right": None, "value": value,
            })
            split = None if depth == 2 else self._best_split(
                counts, member, minimum_leaf_weight,
            )
            if split is None:
                return node_id
            feature, threshold = split
            left = member & (self.x[:, feature] <= threshold)
            right = member & ~left
            left_id = build(left, depth + 1)
            right_id = build(right, depth + 1)
            nodes[node_id].update({
                "feature": feature, "threshold": threshold,
                "left": left_id, "right": right_id,
            })
            return node_id

        build(torch.ones(self.x.shape[0], dtype=torch.bool, device="cuda"), 0)
        return nodes


def _digest(value: np.ndarray) -> str:
    return hashlib.sha256(
        memoryview(np.ascontiguousarray(value)).cast("B")
    ).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable for the Ada presort benchmark")
    torch.use_deterministic_algorithms(True)
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )), key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    x, y, initial_weight, _ = dataset.fit_data(fold["train_dates"], 120)
    features = np.ascontiguousarray(x, dtype=np.float32)
    random_state = check_random_state(20260804)
    base = DecisionTreeRegressor(
        max_depth=2, min_weight_fraction_leaf=0.001, max_features=1.0,
        random_state=20260804,
    )
    reference = clone(base)
    _set_random_states(reference, random_state)
    bootstrap_idx = random_state.choice(
        np.arange(features.shape[0]), size=features.shape[0], replace=True,
        p=initial_weight / initial_weight.sum(),
    )
    reference_started = time.perf_counter()
    reference.fit(features[bootstrap_idx], y[bootstrap_idx])
    reference_seconds = time.perf_counter() - reference_started
    reference_prediction = np.asarray(reference.predict(features), dtype=np.float64)
    counts = np.bincount(bootstrap_idx, minlength=features.shape[0]).astype(
        np.float64, copy=False
    )
    torch.cuda.reset_peak_memory_stats()
    prepare_started = time.perf_counter()
    builder = CudaPresortedTreeBuilder(features, y)
    torch.cuda.synchronize()
    prepare_seconds = time.perf_counter() - prepare_started
    runs: list[dict[str, Any]] = []
    predictions = []
    for repeat in range(2):
        fit_started = time.perf_counter()
        nodes = builder.fit(counts)
        torch.cuda.synchronize()
        fit_seconds = time.perf_counter() - fit_started
        prediction = _predict_nodes(features, nodes)
        predictions.append(prediction)
        runs.append({
            "repeat": repeat, "fit_seconds": fit_seconds,
            "nodes": nodes, "prediction_sha256": _digest(prediction),
        })
    daily_difference = 0.0
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        day_features = np.ascontiguousarray(day.features, dtype=np.float32)
        reference_day = np.asarray(reference.predict(day_features), dtype=np.float64)
        optimized_day = _predict_nodes(day_features, runs[0]["nodes"])
        mask = day.evaluation_mask
        daily_difference = max(daily_difference, abs(
            daily_rankic(reference_day[mask], day.raw_return[mask])
            - daily_rankic(optimized_day[mask], day.raw_return[mask])
        ))
    repeat_bitwise = (
        runs[0]["nodes"] == runs[1]["nodes"]
        and np.array_equal(predictions[0], predictions[1])
    )
    payload = {
        "schema_version": "intraday_ml_adaboost_cuda_presort_real_v1",
        "status": "measurement_complete",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "training_rows": int(features.shape[0]), "feature_count": 127,
        "gpu": torch.cuda.get_device_name(0),
        "reference_fit_seconds": reference_seconds,
        "cuda_prepare_once_seconds": prepare_seconds,
        "cuda_runs": runs,
        "steady_state_speedup": reference_seconds / max(
            item["fit_seconds"] for item in runs
        ),
        "same_gpu_repeatability_bitwise": repeat_bitwise,
        "reference_prediction_sha256": _digest(reference_prediction),
        "prediction_max_abs_difference": float(np.max(np.abs(
            reference_prediction - predictions[0]
        ))),
        "prediction_allclose_1e_10_1e_8": bool(np.allclose(
            reference_prediction, predictions[0], atol=1e-10, rtol=1e-8,
        )),
        "daily_rankic_max_abs_difference": float(daily_difference),
        "cuda_peak_memory_bytes": int(torch.cuda.max_memory_allocated()),
        "host_peak_rss_bytes": int(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        ),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        key: payload[key] for key in (
            "status", "reference_fit_seconds", "cuda_prepare_once_seconds",
            "steady_state_speedup", "same_gpu_repeatability_bitwise",
            "prediction_max_abs_difference", "daily_rankic_max_abs_difference",
            "cuda_peak_memory_bytes",
        )
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
