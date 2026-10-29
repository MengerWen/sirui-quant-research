"""通过不透明 CPython Stable ABI 保持对象列的 v1 单元格哈希。"""
import ctypes as ct
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np
import pandas as pd

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/exact_object_hash.cpp'
_OBJECT_SCOPE = ContextVar('exact_object_native_scope', default=None)


class NativeExactObjectLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (platform.python_implementation() != 'CPython'
                or payload.get('schema_version') != 'formal-exact-object-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native exact object build identity differs')
        # PyDLL 在调用期间保留 GIL，借用的对象和字典在整个批次中保持有效。
        self.library = ct.PyDLL(str(library))
        self.library.exact_object_hash_abi.restype = ct.c_int64
        if self.library.exact_object_hash_abi() != 1:
            raise ValueError('native exact object ABI differs')
        self.library.exact_object_hashes.argtypes = [ct.c_int64] + [ct.c_void_p]*7
        self.library.exact_object_hashes.restype = ct.c_int
        self.types = np.asarray([id(value) for value in (int, float, str, bool, list, tuple, dict,
            pd.Timestamp, np.bool_, np.integer, np.floating)], dtype=np.uintp)
        self.identity = dict(manifest=str(path), manifest_sha256=_sha(path), **payload)

    def hashes(self, series, *, diagnostic_sink=None):
        from .formal_exactness import _canonical_cell
        from .formal_numeric_hash import hash_array
        values = np.require(series.to_numpy(dtype=object, copy=False), dtype=object,
            requirements=['C', 'ALIGNED'])
        hashes, supported = np.empty(len(values), dtype=np.uint64), np.empty(len(values), dtype=bool)
        status = self.library.exact_object_hashes(len(values), ct.c_void_p(values.ctypes.data),
            ct.c_void_p(self.types.ctypes.data), ct.c_void_p(id(None)), ct.c_void_p(id(pd.NA)),
            ct.c_void_p(id(True)), ct.c_void_p(hashes.ctypes.data), ct.c_void_p(supported.ctypes.data))
        if status:
            raise MemoryError('native exact object token workspace allocation failed')
        unsupported = np.flatnonzero(~supported)
        if diagnostic_sink is not None:
            from collections import Counter
            diagnostic_sink(dict(column=str(series.name), rows=len(values), supported=int(supported.sum()),
                fallback_types=dict(Counter(type(value).__module__+'.'+type(value).__name__
                    for value in values[unsupported]))))
        if len(unsupported):
            normalized = np.asarray([_canonical_cell(value) for value in values[unsupported]], dtype=object)
            hashes[unsupported] = hash_array(normalized)
        return hashes


@lru_cache(maxsize=4)
def load_exact_object_library(manifest):
    return NativeExactObjectLibrary(manifest)


@contextmanager
def exact_object_execution(manifest):
    """Bind the object-hash build for one execution scope."""
    native = load_exact_object_library(str(manifest)) if manifest is not None else None
    token = _OBJECT_SCOPE.set(native)
    try:
        yield native
    finally:
        _OBJECT_SCOPE.reset(token)


def native_object_column_hashes(series):
    from .formal_array_native import current_array_native_execution
    native = _OBJECT_SCOPE.get()
    manifest = None
    if native is None:
        settings = current_array_native_execution()
        if not settings.enabled or not settings.object_hash_manifest:
            return None
        manifest = settings.object_hash_manifest
    if isinstance(series.dtype, (pd.StringDtype, pd.ArrowDtype)):
        return None
    for value in series.to_numpy(dtype=object, copy=False)[:16]:
        if value is None or value is pd.NA:
            continue
        if isinstance(value, (str, bytes, np.ndarray)):
            return None
        break
    return (native or load_exact_object_library(manifest)).hashes(series)



def native_numeric_sequence_column_hashes(series):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if (not settings.enabled or not settings.object_hash_manifest
            or not settings.object_numeric_sequence_minimum_rows
            or len(series)<settings.object_numeric_sequence_minimum_rows):
        return None
    first = series.iloc[0]
    if type(first) not in (list,tuple) or not first or type(first[0]) not in (int,float):
        return None
    return load_exact_object_library(settings.object_hash_manifest).hashes(series)
