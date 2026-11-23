"""Bind the shared opening-cancel Fourier reducer to an ordered lag table."""

import ctypes as ct
from functools import lru_cache
import hashlib
from pathlib import Path

import numpy as np


_AUDIT_FIELDS = (
    "cancel_events", "eligible_orders", "cancel_orders", "event_pair_weight", "cross_order_pair_weight",
    "nonempty_phase_bins_500ms", "nonempty_cycles_500ms", "cross_cycle_pair_weight_500ms",
    "nonempty_phase_bins_1000ms", "nonempty_cycles_1000ms", "cross_cycle_pair_weight_1000ms",
)


@lru_cache(maxsize=4)
def load_cancel_phase_reducer(path, binary_sha256):
    library_path = Path(path).resolve(strict=True)
    if hashlib.sha256(library_path.read_bytes()).hexdigest() != binary_sha256:
        raise ValueError("opening cancel phase library differs from its recorded build")
    library = ct.CDLL(str(library_path))
    reduce = library.opening_cancel_phase_reduce_v1
    pointer = ct.c_void_p
    reduce.argtypes = (ct.c_size_t, pointer, pointer, ct.c_int64, pointer, pointer)
    reduce.restype = ct.c_int

    def reduce_table(table):
        values = np.empty(25, dtype=np.float64)
        counts = np.empty(len(_AUDIT_FIELDS), dtype=np.int64)
        status = reduce(len(table.lag_ns), table.lag_ns.ctypes.data, table.order_index.ctypes.data,
                        table.all_order_count, values.ctypes.data, counts.ctypes.data)
        if status == 1:
            raise ValueError("opening cancel phase table violates the lag or owner contract")
        if status:
            raise RuntimeError("opening cancel phase native reduction failed")
        audit = dict(zip(_AUDIT_FIELDS, map(int, counts), strict=True), n_eff=float(values[-1]))
        return values[:-1], audit

    return reduce_table
