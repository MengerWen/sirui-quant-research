#!/usr/bin/env python3
"""Benchmark the native exact-count presorted Ada weak tree on the real max fold."""

from __future__ import annotations

import argparse
import ctypes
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
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.metrics import daily_rankic
from algobench.ml.splits import inner_walk_forward


def _digest(value: np.ndarray) -> str:
    return hashlib.sha256(memoryview(np.ascontiguousarray(value)).cast("B")).hexdigest()


def _load_native(path: Path):
    library = ctypes.CDLL(str(path))
    function = library.algobench_fit_adaboost_tree
    function.argtypes = [
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_int64),
        ctypes.c_int64, ctypes.c_int32, ctypes.c_int32, ctypes.c_double,
        ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_char), ctypes.c_int32,
    ]
    function.restype = ctypes.c_int
    return function


def _fit_native(function, x, y, counts, order, depth: int) -> list[dict]:
    node_count = ctypes.c_int32()
    feature = np.full(7, -1, dtype=np.int32)
    threshold = np.full(7, -2.0, dtype=np.float64)
    value = np.zeros(7, dtype=np.float64)
    sse = np.zeros(7, dtype=np.float64)
    left = np.full(7, -1, dtype=np.int32)
    right = np.full(7, -1, dtype=np.int32)
    error = ctypes.create_string_buffer(512)
    status = function(
        x.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        y.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        counts.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        order.ctypes.data_as(ctypes.POINTER(ctypes.c_int64)),
        x.shape[0], x.shape[1], depth, 0.001, ctypes.byref(node_count),
        feature.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        threshold.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        value.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        sse.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        left.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        right.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        error, len(error),
    )
    if status != 0:
        raise RuntimeError(error.value.decode("utf-8", errors="replace"))
    return [{
        "feature": None if feature[i] < 0 else int(feature[i]),
        "threshold": None if feature[i] < 0 else float(threshold[i]),
        "value": float(value[i]), "sse": float(sse[i]),
        "left": None if left[i] < 0 else int(left[i]),
        "right": None if right[i] < 0 else int(right[i]),
    } for i in range(node_count.value)]


def _predict(x: np.ndarray, nodes: list[dict]) -> np.ndarray:
    output = np.empty(x.shape[0], dtype=np.float64)
    stack = [(0, np.arange(x.shape[0], dtype=np.int64))]
    while stack:
        node_id, indices = stack.pop()
        node = nodes[node_id]
        if node["feature"] is None:
            output[indices] = node["value"]
            continue
        mask = x[indices, node["feature"]] <= node["threshold"]
        stack.append((node["left"], indices[mask]))
        stack.append((node["right"], indices[~mask]))
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--compiler", required=True)
    parser.add_argument("--compiler-flags", required=True)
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
    x, y_value, weight, _ = dataset.fit_data(fold["train_dates"], 120)
    features = np.ascontiguousarray(x, dtype=np.float32)
    target = np.ascontiguousarray(y_value, dtype=np.float64)
    random_state = check_random_state(20260804)
    reference = clone(DecisionTreeRegressor(
        max_depth=2, min_weight_fraction_leaf=0.001, max_features=1.0,
        random_state=20260804,
    ))
    _set_random_states(reference, random_state)
    bootstrap = random_state.choice(
        np.arange(features.shape[0]), size=features.shape[0], replace=True,
        p=weight / weight.sum(),
    )
    started = time.perf_counter()
    reference.fit(features[bootstrap], target[bootstrap])
    reference_seconds = time.perf_counter() - started
    reference_prediction = np.asarray(reference.predict(features), dtype=np.float64)
    counts = np.ascontiguousarray(
        np.bincount(bootstrap, minlength=features.shape[0]), dtype=np.float64,
    )
    started = time.perf_counter()
    order = np.asfortranarray(np.argsort(features, axis=0, kind="stable"), dtype=np.int64)
    sort_seconds = time.perf_counter() - started
    function = _load_native(args.library)
    started = time.perf_counter()
    nodes = _fit_native(function, features, target, counts, order, 2)
    fit_seconds = time.perf_counter() - started
    native_prediction = _predict(features, nodes)
    repeat_nodes = _fit_native(function, features, target, counts, order, 2)
    repeat_prediction = _predict(features, repeat_nodes)
    daily_pairs = []
    for date in fold["validation_dates"]:
        day = dataset.day(date)
        day_x = np.ascontiguousarray(day.features, dtype=np.float32)
        mask = day.evaluation_mask
        daily_pairs.append({
            "date": date,
            "reference": daily_rankic(reference.predict(day_x)[mask], day.raw_return[mask]),
            "native": daily_rankic(_predict(day_x, nodes)[mask], day.raw_return[mask]),
        })
    difference = np.abs(reference_prediction - native_prediction)
    payload = {
        "schema_version": "intraday_ml_adaboost_native_presort_real_v1",
        "status": "pass" if np.array_equal(native_prediction, repeat_prediction) else "fail",
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "training_rows": int(features.shape[0]), "feature_count": int(features.shape[1]),
        "base_id": "AB03", "weak_tree_index": 0, "max_depth": 2,
        "reference_fit_seconds": reference_seconds,
        "presort_once_seconds": sort_seconds,
        "native_fit_seconds": fit_seconds,
        "steady_state_speedup_excluding_reusable_presort": reference_seconds / fit_seconds,
        "same_native_repeat_bitwise": bool(np.array_equal(native_prediction, repeat_prediction)),
        "reference_prediction_sha256": _digest(reference_prediction),
        "native_prediction_sha256": _digest(native_prediction),
        "prediction_max_abs_difference": float(difference.max()),
        "prediction_mean_abs_difference": float(difference.mean()),
        "prediction_allclose_1e_10_1e_8": bool(np.allclose(
            reference_prediction, native_prediction, atol=1e-10, rtol=1e-8,
        )),
        "daily_rankic_max_abs_difference": float(max(
            abs(item["reference"] - item["native"]) for item in daily_pairs
        )),
        "reference_tree": {"feature": reference.tree_.feature.tolist(),
                           "threshold": reference.tree_.threshold.tolist()},
        "native_tree": nodes, "daily_rankic": daily_pairs,
        "native_source_sha256": sha256_file(args.source),
        "native_library_sha256": sha256_file(args.library),
        "compiler": args.compiler, "compiler_flags": args.compiler_flags,
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps({key: payload[key] for key in (
        "status", "reference_fit_seconds", "presort_once_seconds",
        "native_fit_seconds", "steady_state_speedup_excluding_reusable_presort",
        "same_native_repeat_bitwise", "prediction_max_abs_difference",
        "daily_rankic_max_abs_difference",
    )}, sort_keys=True))
    return 0 if payload["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
