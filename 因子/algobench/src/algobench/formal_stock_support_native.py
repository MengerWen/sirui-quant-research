"""Load the source-verified stock-day support kernel for calibration callers."""
import ctypes as ct
from functools import lru_cache
import json
import os
from pathlib import Path

import numpy as np

from .formal_calibration_assignment_native import sha
from .formal_pair_native import FROZEN_FLAGS


NATIVE = Path(__file__).resolve().parents[2] / "native"
COMPONENTS = {"calibration-stock-support": "SIRUI_STOCK_SUPPORT_BUILD",
              "calibration-merge-support": "SIRUI_MERGE_SUPPORT_BUILD"}


@lru_cache(maxsize=2)
def verified_build(component):
    engine = os.environ.get("SIRUI_CALIBRATION_SUPPORT_ENGINE", "auto")
    if engine not in ("auto", "python", "native"):
        raise ValueError("calibration support engine must be auto, native or python")
    if engine == "python":
        return None
    setting = COMPONENTS[component]
    source = NATIVE / (component.replace("-", "_") + ".cpp")
    library_name = "libalgobench_" + source.stem + ".so"
    configured = os.environ.get(setting)
    builds = NATIVE.parents[2] / ".local-output/native"
    source_hash = sha(source)
    pinned = builds / (component + "-" + source_hash[:16]) / "BUILD.json"
    default = pinned if pinned.is_file() else builds / component / "BUILD.json"
    path = Path(configured) if configured else default
    if engine == "auto" and configured is None and not path.exists():
        return None
    manifest = json.loads(path.read_bytes())
    library = path.parent / library_name
    if (manifest.get("schema_version") != component + "-native-v1"
            or manifest.get("abi") != 1 or manifest.get("flags") != list(FROZEN_FLAGS)
            or not manifest.get("compiler_version") or manifest.get("source_sha256") != source_hash
            or manifest.get("library") != library_name or manifest.get("library_sha256") != sha(library)):
        raise ValueError(f"{component} build identity differs")
    identity = {key: manifest[key] for key in ("schema_version", "abi", "compiler_version", "flags",
                                               "source_sha256", "library_sha256")}
    return library, identity


def support_execution_identity():
    return {name: build[1] if (build := verified_build(name)) else "python" for name in COMPONENTS}


@lru_cache(maxsize=1)
def stock_support_function():
    build = verified_build("calibration-stock-support")
    return bind_stock_support(build[0]) if build else None


def bind_stock_support(library):
    function = ct.CDLL(str(library.resolve())).calibration_stock_support_v1
    function.argtypes = [ct.c_void_p, ct.c_int64, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_int64)]
    function.restype = ct.c_int64
    return function


def stock_support_arrays(function, sample):
    sample = np.ascontiguousarray(sample, dtype=np.float64)
    values = np.empty_like(sample)
    weights = np.empty_like(sample)
    eligible = ct.c_int64()
    size = function(sample.ctypes.data, sample.size, values.ctypes.data,
                    weights.ctypes.data, ct.byref(eligible))
    if not 0 <= size <= eligible.value <= sample.size:
        raise ValueError("native stock support returned invalid counts")
    values, weights = values[:size], weights[:size]
    if 2 * size < sample.size:
        values, weights = values.copy(), weights.copy()
    return values, weights, eligible.value


def bind_merge_support(library):
    function = ct.CDLL(str(library.resolve())).calibration_merge_support_v1
    function.argtypes = [ct.c_int64, ct.c_void_p, ct.POINTER(ct.c_void_p),
                         ct.POINTER(ct.c_void_p), ct.c_void_p, ct.c_void_p, ct.c_int64]
    function.restype = ct.c_int64
    return function


@lru_cache(maxsize=1)
def merge_support_function():
    build = verified_build("calibration-merge-support")
    return bind_merge_support(build[0]) if build else None


def bind_support_quantiles(library):
    function = ct.CDLL(str(library.resolve())).calibration_support_quantiles_v1
    function.argtypes = [ct.c_int64, ct.c_void_p, ct.c_int64, ct.c_void_p, ct.c_void_p, ct.c_int]
    function.restype = ct.c_int
    return function


@lru_cache(maxsize=1)
def support_quantile_function():
    build = verified_build("calibration-merge-support")
    return bind_support_quantiles(build[0]) if build else None


def support_quantile_positions(function, weights, probabilities, *, normalize):
    probabilities = np.ascontiguousarray(probabilities, dtype=np.float64)
    positions = np.empty(len(probabilities), dtype=np.int64)
    status = function(len(weights), weights.ctypes.data, len(probabilities),
                      probabilities.ctypes.data, positions.ctypes.data, int(normalize))
    if status == -2:
        raise MemoryError("native weighted quantiles could not allocate the cumulative support")
    if status == -3:
        raise OverflowError("weighted support sum overflow")
    if status:
        raise ValueError("weighted quantiles require positive finite normalized weights")
    return positions


def merge_support_arrays(function, runs, capacity):
    lengths = np.fromiter((len(run.values) for run in runs), np.int64, count=len(runs))
    pointers = ct.c_void_p * len(runs)
    values, weights = np.empty(capacity), np.empty(capacity)
    size = function(len(runs), lengths.ctypes.data, pointers(*(r.values.ctypes.data for r in runs)),
                    pointers(*(r.weights.ctypes.data for r in runs)), values.ctypes.data, weights.ctypes.data,
                    capacity)
    if size == -2:
        raise MemoryError("native weighted support merge could not allocate workspace")
    if not 0 < size <= capacity:
        raise ValueError("invalid native weighted support merge")
    values, weights = values[:size], weights[:size]
    if 2 * size < capacity:
        values, weights = values.copy(), weights.copy()
    return values, weights, sum(run.eligible_observations for run in runs)
