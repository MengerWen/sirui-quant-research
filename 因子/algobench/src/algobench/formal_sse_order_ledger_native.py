"""Run the strict Shanghai order ledger over the certified dense integer axes."""
import ctypes as ct
from functools import lru_cache
import hashlib
import os
from pathlib import Path

import numpy as np


SOURCE = Path(__file__).resolve().parents[2] / "native/sse_order_ledger.cpp"


@lru_cache(maxsize=1)
def order_ledger_build():
    mode = os.environ.get("SIRUI_SSE_ORDER_LEDGER_ENGINE", "auto")
    if mode not in ("auto", "native", "python"):
        raise ValueError("SSE order ledger engine must be auto, native or python")
    if mode == "python":
        return None
    explicit = os.environ.get("SIRUI_SSE_ORDER_LEDGER_LIBRARY")
    filename = "sse_order_ledger.dll" if os.name == "nt" else "libsse_order_ledger.so"
    path = Path(explicit) if explicit else SOURCE.parents[3] / ".local-output/native/bin" / filename
    if mode == "auto" and not explicit and not path.exists():
        return None
    path = path.resolve(strict=True)
    library = ct.CDLL(str(path))
    source_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    library.sse_order_ledger_source.restype = ct.c_char_p
    if library.sse_order_ledger_source() != source_hash.encode("ascii"):
        raise ValueError("SSE order ledger library differs from its registered source")
    kernel = library.sse_order_ledger_v3
    kernel.argtypes = [ct.c_int64] * 3 + [ct.c_void_p] * 5 + [ct.c_int64, ct.c_int] + [ct.c_void_p] * 6
    kernel.restype = ct.c_int
    depth_kernel = library.sse_public_depth_rows
    depth_kernel.argtypes = [ct.c_int64] * 2 + [ct.c_void_p] * 5 + [ct.c_int64] * 2 + [ct.c_void_p]
    depth_kernel.restype = ct.c_int64
    fifo_kernel = library.sse_fifo_prestate
    fifo_kernel.argtypes = [ct.c_int64] * 3 + [ct.c_void_p] * 5
    fifo_kernel.restype = ct.c_int
    qv_kernel = library.sse_public_depth_rows_v2
    qv_kernel.argtypes = depth_kernel.argtypes + [ct.c_int, ct.c_void_p]
    qv_kernel.restype = ct.c_int64
    aggressiveness_kernel = library.sse_order_ledger_aggressiveness_v1
    aggressiveness_kernel.argtypes = kernel.argtypes + [ct.c_void_p]
    aggressiveness_kernel.restype = ct.c_int
    depth_kernel.public_qv = qv_kernel
    kernel.aggressiveness = aggressiveness_kernel
    identity = {"abi": 3, "source_sha256": source_hash,
                "library_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    return kernel, identity, depth_kernel, fifo_kernel


def scan_order_ledger(kernel, kind, seq, ts, quantity, event_price, owner, bid, ask,
                      side, ids, prices, continuous, window_start, close_initial, checkpoints=None,
                      public_excess_cancel=None, aggressiveness=None):
    columns = tuple(np.ascontiguousarray(a, dtype=np.int64)
                    for a in (seq, ts, quantity, event_price, owner, bid, ask))
    ptrs = (ct.c_void_p * len(columns))(*(a.ctypes.data for a in columns))
    kind = np.ascontiguousarray(kind, dtype=np.int8)
    side = np.ascontiguousarray(side, dtype=np.int8)
    continuous = np.ascontiguousarray(continuous, dtype=np.uint8)
    prices = np.ascontiguousarray(prices, dtype=np.int64)
    rows = np.empty((len(ids), 12), dtype=np.int64)
    order_side = np.empty(len(ids), dtype=np.int8)
    initial_legs = np.empty(len(kind), dtype=np.int8)
    proof = ct.c_int64(-1)
    status = kernel(len(kind), len(ids), len(prices), kind.ctypes.data, side.ctypes.data,
        continuous.ctypes.data, ptrs, prices.ctypes.data, window_start, int(close_initial),
        rows.ctypes.data, order_side.ctypes.data, initial_legs.ctypes.data, ct.byref(proof),
        checkpoints.ctypes.data if checkpoints is not None else None,
        public_excess_cancel.ctypes.data if public_excess_cancel is not None else None,
        *((aggressiveness.ctypes.data,) if aggressiveness is not None else ()))
    if status not in (0, 1):
        raise RuntimeError(f"native SSE order ledger failed with status {status}")
    return rows, order_side, initial_legs, proof.value, status == 0


def fifo_prestate(kernel, order_count, kind, side, qty, price, owner, bid, ask, source, legs):
    columns = tuple(np.ascontiguousarray(values, dtype=np.int64)
                    for values in (qty, price, owner, bid, ask, source))
    pointers = (ct.c_void_p * len(columns))(*(values.ctypes.data for values in columns))
    kind, side, legs = (np.ascontiguousarray(values, dtype=np.int8) for values in (kind, side, legs))
    output = np.empty(len(source), dtype=np.int64)
    status = kernel(len(kind), order_count, len(source), kind.ctypes.data, side.ctypes.data,
                    pointers, legs.ctypes.data, output.ctypes.data)
    if status != 0:
        raise ValueError(f"native SSE queue prestate failed with status {status}")
    return output


PUBLIC_DEPTH_COLUMNS = ('side', 'Q', 'D1', 'D2', 'p1', 'p2', 'A', 'R2', 'B1', 'E',
                        'excess_cancel', 'submit_ns', 'lag_D1', 'lag_p1', 'lag_observable',
                        'Q_observable', 'origin_observable')


def public_depth_rows(timestamps, data, sides, checkpoints, excess, start, end):
    return _public_depth_rows(order_ledger_build()[2], timestamps, data, sides, checkpoints, excess, start, end)


def public_qv_depth_rows(timestamps, data, sides, checkpoints, excess, start, end):
    counts = np.empty(2, dtype=np.int64)
    rows = _public_depth_rows(order_ledger_build()[2].public_qv, timestamps, data, sides, checkpoints,
                              excess, start, end, 1, counts.ctypes.data)
    return rows, tuple(map(int, counts))


def _public_depth_rows(kernel, timestamps, data, sides, checkpoints, excess, start, end, *options):
    inputs = tuple(np.ascontiguousarray(values) for values in (timestamps, data, sides, checkpoints, excess))
    rows = np.empty((len(data), len(PUBLIC_DEPTH_COLUMNS)), dtype=np.int64)
    count = kernel(len(timestamps), len(data), *(values.ctypes.data for values in inputs),
                   start, end, rows.ctypes.data, *options)
    if not 0 <= count <= len(rows):
        raise ValueError('native SSE depth projection received invalid ledger coordinates')
    return rows[:count]
