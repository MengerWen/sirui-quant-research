"""Compiled per-stock OFI on the stable snapshot time axis."""
import ctypes as ct
from functools import lru_cache
import os
from pathlib import Path
import numpy as np


@lru_cache(maxsize=1)
def native_kernel():
    root = Path(__file__).resolve().parents[4]
    name = "factor_lab_ofi_l1.dll" if os.name == "nt" else "libfactor_lab_ofi_l1.so"
    configured = os.environ.get("SIRUI_FACTOR_LAB_OFI_LIBRARY")
    explicit = [Path(configured)] if configured else []
    roots = (root, root / "sirui-quant-research")
    candidates = explicit or [r / ".local-output/native/bin" / name for r in roots]
    for path in candidates:
        if configured or path.is_file():
            lib = ct.CDLL(str(path.resolve(strict=True)))
            fn = lib.factor_lab_ofi_l1
            fn.argtypes = [ct.c_int64, *([ct.c_void_p] * 5), ct.c_int64, *([ct.c_void_p] * 3)]
            fn.restype = ct.c_int
            return fn
    return None


def compute_group(group, window_seconds, kernel):
    g = group.copy(deep=False) if group["dt"].is_monotonic_increasing else group.sort_values("dt", kind="mergesort")
    ts = np.ascontiguousarray(g["dt"].to_numpy(dtype="datetime64[ns]").view(np.int64))
    book = [np.ascontiguousarray(g[col].astype(float), dtype=np.float64) for col in ("b1", "b1_v", "a1", "a1_v")]
    window = int(window_seconds) * 1_000_000_000
    if not -(2**63) <= window < 2**63:
        raise ValueError("OFI window exceeds the nanosecond clock range")
    segment = np.empty(len(ts), np.int64)
    step, rolling = np.empty(len(ts)), np.empty(len(ts))
    status = kernel(len(ts), ts.ctypes.data, *(a.ctypes.data for a in book), window,
                    segment.ctypes.data, step.ctypes.data, rolling.ctypes.data)
    if status:
        raise ValueError("OFI requires sorted nonmissing snapshot timestamps")
    g["segment_id"], g["ofi_e"], g["raw_factor"] = segment, step, rolling
    return g
