"""通过不透明 CPython Stable ABI 保持对象列的 v1 单元格哈希。"""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np
import pandas as pd

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/exact_object_hash.cpp'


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


def native_object_column_hashes(series):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if not settings.enabled or not settings.object_hash_manifest:
        return None
    if settings.object_string_minimum_uniques:
        result = native_string_column_hashes(series, settings)
        if result is not None:
            return result
    if isinstance(series.dtype, (pd.StringDtype, pd.ArrowDtype)):
        return None
    for value in series.to_numpy(dtype=object, copy=False)[:16]:
        if value is None or value is pd.NA:
            continue
        if isinstance(value, (str, bytes, np.ndarray)):
            return None
        break
    return load_exact_object_library(settings.object_hash_manifest).hashes(series)


def native_string_column_hashes(series, settings):
    from .formal_exactness import (_string_hash_parts, _hashable_string_series,
        _arrow_string, _arrow_string_contract)
    from .formal_numeric_hash import hash_array
    if not isinstance(series.dtype, (pd.StringDtype, pd.ArrowDtype)):
        sample = series.to_numpy(dtype=object, copy=False)[:16]
        if not any(type(value) is str for value in sample):
            return None
    parts = _string_hash_parts(series)
    if parts is None:
        return None
    native_strings, raw, codes, values = parts
    if len(values) < settings.object_string_minimum_uniques:
        return hash_array(_hashable_string_series(series, parts)._values)
    library = load_exact_object_library(settings.object_hash_manifest)
    dictionary = library.hashes(pd.Series(values, dtype=object, copy=False))
    result = np.empty(len(series), dtype=np.uint64)
    valid = codes >= 0
    result[valid] = dictionary[codes[valid]]
    if not valid.all():
        if native_strings:
            scalar = (_arrow_string_contract(pd.options.future.infer_string)[1]
                if _arrow_string(series) else series.dtype.na_value)
            result[~valid] = library.hashes(pd.Series([scalar], dtype=object))[0]
        else:
            result[~valid] = library.hashes(pd.Series(raw[~valid], dtype=object))
    return result
