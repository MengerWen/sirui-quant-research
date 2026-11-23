"""Reconstruct Shanghai active-order birth and residual positions from sorted rows."""
import ctypes as ct
from functools import lru_cache
import hashlib
import os
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[4]


@lru_cache(maxsize=1)
def clock_build():
    mode = os.environ.get("SIRUI_SSE_CLOCK_ENGINE", "auto")
    if mode not in ("auto", "native", "python"):
        raise ValueError("SSE clock engine must be auto, native or python")
    if mode == "python":
        return None
    name = "sse_clock_support.dll" if os.name == "nt" else "libsse_clock_support.so"
    explicit = os.environ.get("SIRUI_SSE_CLOCK_LIBRARY")
    path = Path(explicit) if explicit else ROOT / ".local-output/native/bin" / name
    if mode == "auto" and not explicit and not path.exists():
        return None
    source = ROOT / "因子/algobench/native/sse_clock_support.cpp"
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    library = ct.CDLL(str(path.resolve(strict=True)))
    library.sse_clock_source_sha256.restype = ct.c_char_p
    if library.sse_clock_source_sha256() != source_sha.encode("ascii"):
        raise ValueError("SSE clock library differs from its registered source")
    function = library.sse_clock_support_v1
    pointer = ct.c_void_p
    function.argtypes = [ct.c_size_t, ct.c_size_t, pointer, pointer, pointer,
                         ct.c_size_t, pointer, pointer, pointer, pointer, pointer]
    function.restype = ct.c_int
    stock = library.sse_stock_clock_v1
    stock.argtypes = ([ct.c_size_t, pointer, pointer, pointer] * 2 + [ct.c_size_t, pointer, pointer]
                      + [ct.c_int64] * 3 + [pointer] * 4)
    stock.restype = ct.c_int
    function.stock_clock = stock
    sequence = library.sse_clock_strict_sequence
    sequence.argtypes = (pointer, ct.c_size_t)
    sequence.restype = ct.c_int
    function.strict_sequence = sequence
    return function, {"abi": 1, "source_sha256": source_sha,
                      "library_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def has_strict_sequence(values):
    build = clock_build()
    if build is None:
        return False
    sequence = np.ascontiguousarray(values, dtype=np.int64)
    return bool(build[0].strict_sequence(sequence.ctypes.data, sequence.size))


def stock_support(function, frames, stock_code, midnight, start, end):
    from .formal_text import normalized_text
    trade, order, cancel = frames
    if any(not {"code", "data_time", "seq"}.issubset(frame) for frame in frames):
        return None
    # Historical object, nullable integer and timezone-aware columns use the full dtype conversion.
    required = ((trade, ("seq", "bid_id", "ask_id")), (order, ("seq", "order_id")), (cancel, ("seq",)))
    if any(key not in frame or frame[key].dtype != np.dtype("int64") for frame, keys in required for key in keys):
        return None
    if "side" not in trade or any(not isinstance(frame.data_time.dtype, np.dtype) or frame.data_time.dtype.kind != "M"
            or not frame.code.eq(stock_code).fillna(False).all() for frame in frames):
        return None
    side = normalized_text(trade.side.fillna("").astype(str))
    active = np.where(side.eq("B"), trade.bid_id, np.where(side.eq("S"), trade.ask_id, 0))
    buffers = []
    for frame, extra in ((trade, active), (order, order.order_id), (cancel, None)):
        timestamps = frame.data_time.to_numpy(dtype="datetime64[ns]").view(np.int64)
        columns = [frame.seq, timestamps] if extra is None else [frame.seq, timestamps, extra]
        buffers.append([np.ascontiguousarray(column, dtype=np.int64) for column in columns])
    observed, births, residuals, counts = (np.empty(n, dtype=np.int64) for n in
        (sum(map(len, frames)), len(trade), len(order), 6))
    args = []
    for arrays in buffers:
        args.extend((len(arrays[0]), *(array.ctypes.data for array in arrays)))
    status = function(*args, midnight.value, start.value, end.value,
                      *(v.ctypes.data for v in (observed, births, residuals, counts)))
    if status == 1:
        return None
    if status:
        raise ValueError(f"native stock clock failed with status {status}")
    return births[:counts[1]], residuals[:counts[2]], observed[:counts[0]], *(int(v) for v in counts[3:])


def order_support(function, trade, order, start):
    codes = pd.concat([trade.code, order.code], ignore_index=True)
    ranks, labels = pd.factorize(codes, sort=False)
    ranks = np.ascontiguousarray(ranks, dtype=np.int64)
    missing = ranks == -1
    code_count = len(labels)
    if missing.any():
        ranks[missing] = code_count
        code_count += 1
    split = len(trade)
    active = np.where(trade.side.eq("B"), trade.bid_id,
                      np.where(trade.side.eq("S"), trade.ask_id, 0))
    arrays = [np.ascontiguousarray(a, dtype=np.int64) for a in
              (trade.seq, active, order.seq, order.order_id)]
    trade_seq, active_id, order_seq, order_id = arrays
    born = np.zeros(split, dtype=np.bool_)
    residual = np.zeros(len(order), dtype=np.bool_)
    status = function(code_count, split, ranks.ctypes.data, trade_seq.ctypes.data,
                      active_id.ctypes.data, len(order), ranks[split:].ctypes.data,
                      order_seq.ctypes.data, order_id.ctypes.data,
                      born.ctypes.data, residual.ctypes.data)
    if status == 1:
        raise ValueError("duplicate published order add identity")
    if status:
        raise ValueError(f"SSE clock support failed with status {status}")
    return (trade_seq[born], order_seq[residual],
            int(np.count_nonzero(born & trade.data_time.ge(start).to_numpy())),
            int(np.count_nonzero(residual & order.data_time.ge(start).to_numpy())))
