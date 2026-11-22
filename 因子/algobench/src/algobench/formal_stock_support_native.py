"""Load the source-verified stock-day support kernel for calibration callers."""
import ctypes as ct
from functools import lru_cache
import json
import os
from pathlib import Path

import numpy as np

from .formal_calibration_assignment_native import sha
from .formal_pair_native import FROZEN_FLAGS


SOURCE = Path(__file__).resolve().parents[2] / "native/calibration_stock_support.cpp"
DEFAULT_MANIFEST = SOURCE.parents[3] / ".local-output/native/calibration-stock-support/BUILD.json"
LIBRARY = "libalgobench_calibration_stock_support.so"


@lru_cache(maxsize=1)
def stock_support_function():
    configured = os.environ.get("SIRUI_STOCK_SUPPORT_BUILD")
    path = Path(configured) if configured else DEFAULT_MANIFEST
    if configured is None and not path.exists():
        return None
    manifest = json.loads(path.read_bytes())
    library = path.parent / LIBRARY
    if (manifest.get("schema_version") != "calibration-stock-support-native-v1"
            or manifest.get("abi") != 1 or manifest.get("flags") != list(FROZEN_FLAGS)
            or not manifest.get("compiler_version") or manifest.get("source_sha256") != sha(SOURCE)
            or manifest.get("library") != LIBRARY or manifest.get("library_sha256") != sha(library)):
        raise ValueError("calibration stock support build identity differs")
    return bind_stock_support(library)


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
