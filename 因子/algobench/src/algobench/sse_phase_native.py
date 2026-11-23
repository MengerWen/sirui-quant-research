"""Runtime access to the source-bound SSE phase eligibility reduction."""

import ctypes as ct
from functools import lru_cache
import hashlib
import os
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def phase_status_build():
    mode = os.environ.get('SIRUI_SSE_PHASE_ENGINE', 'auto')
    if mode not in ('auto', 'native', 'python'):
        raise ValueError('SSE phase engine must be auto, native or python')
    if mode == 'python':
        return None
    workspace = Path(__file__).resolve().parents[2]
    explicit = os.environ.get('SIRUI_SSE_PHASE_LIBRARY')
    filename = 'sse_phase_status.dll' if os.name == 'nt' else 'libsse_phase_status.so'
    path = Path(explicit) if explicit else workspace.parents[1] / '.local-output/native/bin' / filename
    if mode == 'auto' and not explicit and not path.is_file():
        return None
    library = ct.CDLL(str(path.resolve(strict=True)))
    library.sse_phase_status_source.restype = ct.c_char_p
    source = workspace / 'native/sse_phase_status.cpp'
    if library.sse_phase_status_source() != hashlib.sha256(source.read_bytes()).hexdigest().encode('ascii'):
        raise ValueError('native SSE phase library differs from its source')
    library.sse_phase_statuses.argtypes = (ct.c_size_t, ct.c_void_p, ct.c_void_p, ct.c_void_p,
        ct.c_size_t, ct.c_void_p, ct.c_void_p)
    library.sse_phase_statuses.restype = ct.c_int
    return library


def native_phase_flags(code_values, clock, excluded, codes):
    library = phase_status_build()
    if library is None or clock.dtype.kind not in 'iuf' or not codes:
        return None
    if any(len(code) != 6 or not code.isascii() or not code.isdigit() for code in codes):
        return None
    if len(code_values) != len(clock) or len(excluded) != len(clock):
        raise ValueError('native SSE phase columns must have the same row count')
    try:
        identity = np.ascontiguousarray(code_values.to_numpy(dtype='S6', na_value=b''))
    except UnicodeEncodeError:
        return None
    clock = np.ascontiguousarray(clock.to_numpy(dtype=np.float64, na_value=np.nan))
    excluded = np.ascontiguousarray(excluded.to_numpy(dtype=np.uint8, na_value=0))
    requested = np.asarray(codes, dtype='S6')
    flags = np.empty(len(requested), dtype=np.uint8)
    if library.sse_phase_statuses(len(identity), identity.ctypes.data, clock.ctypes.data, excluded.ctypes.data,
            len(requested), requested.ctypes.data, flags.ctypes.data):
        raise ValueError('native SSE phase reduction rejected the input axes')
    return flags
