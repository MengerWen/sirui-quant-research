#!/usr/bin/env python3
"""Measure an exact presorted depth-two Ada weak tree on the largest real fold."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
from sklearn.base import clone
from sklearn.ensemble._base import _set_random_states
from sklearn.tree import DecisionTreeRegressor
from sklearn.utils import check_random_state


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.development import (
    DevelopmentDataset, _fold_payload, _parse_dates,
)
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward


FEATURE_THRESHOLD = 1.0e-7


def _best_split(
    features: np.ndarray, target: np.ndarray, counts: np.ndarray,
    order: np.ndarray, member: np.ndarray, minimum_leaf_weight: float,
) -> tuple[int, float] | None:
    node_counts = counts * member
    total_weight = float(node_counts.sum())
    if total_weight < 2.0 * minimum_leaf_weight:
        return None
    total_y = float(node_counts @ target)
    total_y2 = float(node_counts @ np.square(target))
    parent_sse = total_y2 - total_y * total_y / total_weight
    best: tuple[float, int, int] | None = None
    for feature in range(features.shape[1]):
        indices = order[:, feature]
        weight = node_counts[indices].astype(np.float64, copy=False)
        weighted_y = weight * target[indices]
        cumulative_weight = np.cumsum(weight)[:-1]
        cumulative_y = np.cumsum(weighted_y)[:-1]
        cumulative_y2 = np.cumsum(weighted_y * target[indices])[:-1]
        right_weight = total_weight - cumulative_weight
        values = features[indices, feature]
        valid = (
            (cumulative_weight >= minimum_leaf_weight)
            & (right_weight >= minimum_leaf_weight)
            & (values[:-1] + FEATURE_THRESHOLD < values[1:])
        )
        if not np.any(valid):
            continue
        loss = (
            cumulative_y2
            - np.square(cumulative_y) / cumulative_weight
            + (total_y2 - cumulative_y2)
            - np.square(total_y - cumulative_y) / right_weight
        )
        loss[~valid] = np.inf
        position = int(np.argmin(loss))
        candidate = (float(loss[position]), feature, position)
        if best is None or candidate < best:
            best = candidate
    if best is None or not best[0] < parent_sse:
        return None
    _, feature, position = best
    indices = order[:, feature]
    values = features[indices, feature]
    threshold = float(values[position] / 2.0 + values[position + 1] / 2.0)
    if not np.isfinite(threshold) or threshold == float(values[position + 1]):
        threshold = float(values[position])
    return feature, threshold


def _fit_predict_presorted(
    features: np.ndarray, target: np.ndarray, counts: np.ndarray,
    order: np.ndarray,
) -> tuple[np.ndarray, list[dict[str, float | int | None]]]:
    minimum_leaf_weight = 0.001 * float(counts.sum())
    rows, columns = features.shape
    prefix_shape = (rows - 1, columns)
    root_weight = np.empty(prefix_shape, dtype=np.float64, order="F")
    root_y = np.empty(prefix_shape, dtype=np.float64, order="F")
    root_y2 = np.empty(prefix_shape, dtype=np.float64, order="F")

    def candidate(
        total_weight: float, total_y: float, total_y2: float,
        cumulative_weight: np.ndarray, cumulative_y: np.ndarray,
        cumulative_y2: np.ndarray, values: np.ndarray, feature: int,
    ) -> tuple[float, int, int] | None:
        right_weight = total_weight - cumulative_weight
        valid = (
            (cumulative_weight >= minimum_leaf_weight)
            & (right_weight >= minimum_leaf_weight)
            & (values[:-1] + FEATURE_THRESHOLD < values[1:])
        )
        if not np.any(valid):
            return None
        with np.errstate(divide="ignore", invalid="ignore"):
            loss = (
                cumulative_y2
                - np.square(cumulative_y) / cumulative_weight
                + (total_y2 - cumulative_y2)
                - np.square(total_y - cumulative_y) / right_weight
            )
        loss[~valid] = np.inf
        position = int(np.argmin(loss))
        return float(loss[position]), feature, position

    total_weight = float(counts.sum())
    total_y = float(counts @ target)
    total_y2 = float(counts @ np.square(target))
    root_best: tuple[float, int, int] | None = None
    for feature in range(columns):
        indices = order[:, feature]
        weight = counts[indices]
        weighted_y = weight * target[indices]
        root_weight[:, feature] = np.cumsum(weight)[:-1]
        root_y[:, feature] = np.cumsum(weighted_y)[:-1]
        root_y2[:, feature] = np.cumsum(weighted_y * target[indices])[:-1]
        item = candidate(
            total_weight, total_y, total_y2,
            root_weight[:, feature], root_y[:, feature],
            root_y2[:, feature], features[indices, feature], feature,
        )
        if item is not None and (root_best is None or item < root_best):
            root_best = item
    root_parent_sse = total_y2 - total_y * total_y / total_weight
    if root_best is None or not root_best[0] < root_parent_sse:
        nodes = [{
            "feature": None, "threshold": None, "left": None, "right": None,
            "value": total_y / total_weight,
        }]
        return _predict_nodes(features, nodes), nodes
    _, root_feature, root_position = root_best
    root_values = features[order[:, root_feature], root_feature]
    root_threshold = float(
        root_values[root_position] / 2.0
        + root_values[root_position + 1] / 2.0
    )
    if (
        not np.isfinite(root_threshold)
        or root_threshold == float(root_values[root_position + 1])
    ):
        root_threshold = float(root_values[root_position])
    left_member = features[:, root_feature] <= root_threshold
    left_counts = counts * left_member
    left_total_weight = float(left_counts.sum())
    left_total_y = float(left_counts @ target)
    left_total_y2 = float(left_counts @ np.square(target))
    right_total_weight = total_weight - left_total_weight
    right_total_y = total_y - left_total_y
    right_total_y2 = total_y2 - left_total_y2
    child_parent_sse = (
        left_total_y2 - left_total_y * left_total_y / left_total_weight,
        right_total_y2 - right_total_y * right_total_y / right_total_weight,
    )
    child_best: list[tuple[float, int, int] | None] = [None, None]
    for feature in range(columns):
        indices = order[:, feature]
        weight = left_counts[indices]
        weighted_y = weight * target[indices]
        left_weight = np.cumsum(weight)[:-1]
        left_y = np.cumsum(weighted_y)[:-1]
        left_y2 = np.cumsum(weighted_y * target[indices])[:-1]
        values = features[indices, feature]
        candidates = (
            candidate(
                left_total_weight, left_total_y, left_total_y2,
                left_weight, left_y, left_y2, values, feature,
            ),
            candidate(
                right_total_weight, right_total_y, right_total_y2,
                root_weight[:, feature] - left_weight,
                root_y[:, feature] - left_y,
                root_y2[:, feature] - left_y2,
                values, feature,
            ),
        )
        for side, item in enumerate(candidates):
            if item is not None and (
                child_best[side] is None or item < child_best[side]
            ):
                child_best[side] = item

    nodes: list[dict[str, float | int | None]] = [{
        "feature": root_feature, "threshold": root_threshold,
        "left": 1, "right": None, "value": total_y / total_weight,
    }]
    for side, (member, side_weight, side_y) in enumerate((
        (left_member, left_total_weight, left_total_y),
        (~left_member, right_total_weight, right_total_y),
    )):
        child_id = len(nodes)
        if side == 1:
            nodes[0]["right"] = child_id
        item = child_best[side]
        if item is not None and not item[0] < child_parent_sse[side]:
            item = None
        if item is None:
            nodes.append({
                "feature": None, "threshold": None, "left": None,
                "right": None, "value": side_y / side_weight,
            })
            continue
        _, feature, position = item
        values = features[order[:, feature], feature]
        threshold = float(values[position] / 2.0 + values[position + 1] / 2.0)
        if not np.isfinite(threshold) or threshold == float(values[position + 1]):
            threshold = float(values[position])
        grand_left = member & (features[:, feature] <= threshold)
        grand_right = member & ~grand_left
        left_id = child_id + 1
        right_id = child_id + 2
        nodes.append({
            "feature": feature, "threshold": threshold,
            "left": left_id, "right": right_id, "value": side_y / side_weight,
        })
        for leaf_member in (grand_left, grand_right):
            leaf_counts = counts * leaf_member
            nodes.append({
                "feature": None, "threshold": None, "left": None,
                "right": None,
                "value": float(leaf_counts @ target) / float(leaf_counts.sum()),
            })
    return _predict_nodes(features, nodes), nodes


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
        left_mask = features[indices, feature] <= threshold
        stack.append((int(node["left"]), indices[left_mask]))
        stack.append((int(node["right"]), indices[~left_mask]))
    return prediction


def _digest(value: np.ndarray) -> str:
    return hashlib.sha256(memoryview(np.ascontiguousarray(value)).cast("B")).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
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
    sort_started = time.perf_counter()
    order = np.asfortranarray(np.argsort(features, axis=0, kind="stable"))
    sort_seconds = time.perf_counter() - sort_started
    optimized_started = time.perf_counter()
    optimized_prediction, nodes = _fit_predict_presorted(
        features, y, counts, order,
    )
    optimized_seconds = time.perf_counter() - optimized_started
    daily_pairs = []
    for value in fold["validation_dates"]:
        day = dataset.day(value)
        mask = day.evaluation_mask
        reference_day = np.asarray(
            reference.predict(np.ascontiguousarray(day.features, dtype=np.float32)),
            dtype=np.float64,
        )
        optimized_day = _predict_nodes(
            np.ascontiguousarray(day.features, dtype=np.float32), nodes,
        )
        daily_pairs.append({
            "date": value,
            "reference": daily_rankic(
                reference_day[mask], day.raw_return[mask],
            ),
            "optimized": daily_rankic(
                optimized_day[mask], day.raw_return[mask],
            ),
        })
    payload = {
        "schema_version": "intraday_ml_adaboost_presort_real_v1",
        "status": "measurement_complete",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "training_rows": int(features.shape[0]), "feature_count": 127,
        "base_id": "AB03", "weak_tree_index": 0, "max_depth": 2,
        "reference_fit_seconds": reference_seconds,
        "presort_once_seconds": sort_seconds,
        "presorted_fit_predict_seconds": optimized_seconds,
        "steady_state_speedup_excluding_reusable_presort": (
            reference_seconds / optimized_seconds
        ),
        "reference_prediction_sha256": _digest(reference_prediction),
        "optimized_prediction_sha256": _digest(optimized_prediction),
        "prediction_max_abs_difference": float(np.max(np.abs(
            reference_prediction - optimized_prediction
        ))),
        "prediction_allclose_1e_10_1e_8": bool(np.allclose(
            reference_prediction, optimized_prediction, atol=1e-10, rtol=1e-8,
        )),
        "daily_rankic_max_abs_difference": float(max(
            abs(item["reference"] - item["optimized"]) for item in daily_pairs
        )),
        "reference_tree": {
            "feature": reference.tree_.feature.tolist(),
            "threshold": reference.tree_.threshold.tolist(),
        },
        "optimized_tree": nodes,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({
        key: payload[key] for key in (
            "status", "reference_fit_seconds", "presort_once_seconds",
            "presorted_fit_predict_seconds",
            "steady_state_speedup_excluding_reusable_presort",
            "prediction_max_abs_difference", "daily_rankic_max_abs_difference",
        )
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
