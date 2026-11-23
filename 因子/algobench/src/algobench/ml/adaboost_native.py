"""Deterministic native CPU presorted shallow CART backend for AdaBoost.R2."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path

import numpy as np

from .adaboost_cuda import (
    CudaPresortedAdaBoostRegressor,
    PresortedRegressionTree,
)
from .contracts import ContractError


_MAX_NODES = 7


def _native_library_path() -> Path:
    value = os.environ.get("ALGOBENCH_ADABOOST_NATIVE_LIBRARY")
    expected_hash = os.environ.get(
        "ALGOBENCH_ADABOOST_NATIVE_LIBRARY_SHA256", "",
    )
    freeze_value = os.environ.get("ALGOBENCH_ML_BACKEND_FREEZE", "")
    freeze_hash = os.environ.get("ALGOBENCH_ML_BACKEND_FREEZE_SHA256", "")
    if freeze_value or freeze_hash:
        if not freeze_value or not freeze_hash:
            raise ContractError(
                "native Ada backend freeze environment is incomplete"
            )
        freeze_path = Path(freeze_value).expanduser().resolve()
        if not freeze_path.is_file() or _sha256(freeze_path) != freeze_hash:
            raise ContractError("native Ada backend freeze identity differs")
        try:
            row = json.loads(freeze_path.read_text(encoding="utf-8"))[
                "families"
            ]["adaboost"]["native_library"]
            frozen_value = str(row["path"])
            frozen_hash = str(row["sha256"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ContractError(
                "native Ada library is absent from the backend freeze"
            ) from exc
        if expected_hash and expected_hash != frozen_hash:
            raise ContractError("native Ada library hash differs from backend freeze")
        expected_hash = frozen_hash
        if not value:
            value = frozen_value
    if not value:
        raise ContractError(
            "native Ada library is absent from environment and backend freeze"
        )
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ContractError(f"native Ada library does not exist: {path}")
    if expected_hash and _sha256(path) != expected_hash:
        raise ContractError("native Ada library hash differs from backend freeze")
    return path


from ..artifact_io import sha256 as _sha256


def _load_native_functions():
    library = ctypes.CDLL(str(_native_library_path()))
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
    predict = getattr(library, "algobench_predict_adaboost_tree", None)
    if predict is not None:
        predict.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.c_int32, ctypes.c_int32,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        predict.restype = ctypes.c_int
    return function, predict


class NativePresortedShallowTreeBuilder:
    """Own one immutable CPU presort and fit exact bootstrap-count trees."""

    def __init__(self, features: np.ndarray, target: np.ndarray) -> None:
        self.features = np.ascontiguousarray(features, dtype=np.float32)
        self.target = np.ascontiguousarray(target, dtype=np.float64)
        self.order = np.asfortranarray(
            np.argsort(self.features, axis=0, kind="stable"), dtype=np.int64,
        )
        self.function, self.predict_function = _load_native_functions()

    def predict(self, tree: PresortedRegressionTree) -> np.ndarray:
        if self.predict_function is None:
            return tree.predict(self.features)
        feature, threshold, value, left, right = (
            np.array(
                [node[key] if node[key] is not None else -1 for node in tree.nodes],
                dtype=dtype,
            )
            for key, dtype in (
                ("feature", np.int32), ("threshold", np.float32),
                ("value", np.float64), ("left", np.int32), ("right", np.int32),
            )
        )
        # The reference compares a float32 feature array with a Python scalar.
        output = np.empty(self.features.shape[0], dtype=np.float64)
        status = self.predict_function(
            self.features.ctypes.data, *self.features.shape, len(tree.nodes),
            feature.ctypes.data, threshold.ctypes.data, value.ctypes.data,
            left.ctypes.data, right.ctypes.data, output.ctypes.data,
        )
        if status != 0:
            raise ContractError("native Ada tree prediction has invalid inputs")
        return output

    def fit(
        self, counts_value: np.ndarray, *, max_depth: int,
        min_weight_fraction_leaf: float = 0.001,
    ) -> PresortedRegressionTree:
        if max_depth not in {1, 2}:
            raise ContractError("native Ada weak tree depth is outside 1/2")
        counts = np.ascontiguousarray(counts_value, dtype=np.float64)
        node_count = ctypes.c_int32()
        feature = np.full(_MAX_NODES, -1, dtype=np.int32)
        threshold = np.full(_MAX_NODES, -2.0, dtype=np.float64)
        value = np.zeros(_MAX_NODES, dtype=np.float64)
        sse = np.zeros(_MAX_NODES, dtype=np.float64)
        left = np.full(_MAX_NODES, -1, dtype=np.int32)
        right = np.full(_MAX_NODES, -1, dtype=np.int32)
        error = ctypes.create_string_buffer(512)
        status = self.function(
            self.features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            self.target.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            counts.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            self.order.ctypes.data_as(ctypes.POINTER(ctypes.c_int64)),
            self.features.shape[0], self.features.shape[1], max_depth,
            min_weight_fraction_leaf, ctypes.byref(node_count),
            feature.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
            threshold.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            value.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            sse.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            left.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
            right.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
            error, len(error),
        )
        if status != 0:
            raise ContractError(error.value.decode("utf-8", errors="replace"))
        nodes = tuple({
            "feature": None if feature[index] < 0 else int(feature[index]),
            "threshold": (
                None if feature[index] < 0 else float(threshold[index])
            ),
            "left": None if left[index] < 0 else int(left[index]),
            "right": None if right[index] < 0 else int(right[index]),
            "value": float(value[index]), "sse": float(sse[index]),
        } for index in range(node_count.value))
        return PresortedRegressionTree(nodes, int(self.features.shape[1]))


class NativePresortedAdaBoostRegressor(CudaPresortedAdaBoostRegressor):
    """AdaBoost.R2 with exact bootstrap-count native CPU presorted splits."""

    backend_label = "native CPU"

    def _make_builder(
        self, features: np.ndarray, target: np.ndarray,
    ) -> NativePresortedShallowTreeBuilder:
        return NativePresortedShallowTreeBuilder(features, target)

    @staticmethod
    def _cleanup_builder(builder: NativePresortedShallowTreeBuilder) -> None:
        del builder

    def _predict_training_tree(self, builder, tree, features) -> np.ndarray:
        return builder.predict(tree)
