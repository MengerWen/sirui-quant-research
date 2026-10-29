"""列数组原生准备内核及其冻结构建身份。"""
import ctypes as ct
from functools import lru_cache
import hashlib
import json
from pathlib import Path

import numpy as np

from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/factor_arrays.cpp'


def _sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class NativeArrayLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (payload.get('schema_version') != 'formal-factor-array-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native factor array build identity differs')
        self.library = ct.CDLL(str(library))
        self.library.factor_arrays_abi.restype = ct.c_int64
        if self.library.factor_arrays_abi() != 1:
            raise ValueError('native factor array ABI differs')
        self.library.factor_maximum_primitives.argtypes = [ct.c_int64]*2 + [ct.c_void_p]*8
        self.library.factor_maximum_primitives.restype = ct.c_int
        self.identity = dict(manifest=str(path), manifest_sha256=_sha(path), **payload)

    def maximum_primitives(self, columns, observables, members, count):
        raw, valid = [], []
        for name in members:
            values = np.asarray(columns[name], dtype=np.float64)
            mask = np.asarray(observables[name], dtype=bool)
            if values.shape != (count,) or mask.shape != (count,):
                raise ValueError('member evidence differs from the order axis')
            raw.append(values)
            valid.append(mask)
        pointers = np.asarray([a.ctypes.data for a in raw], dtype=np.uintp)
        strides = np.asarray([a.strides[0] for a in raw], dtype=np.int64)
        mask_pointers = np.asarray([a.ctypes.data for a in valid], dtype=np.uintp)
        mask_strides = np.asarray([a.strides[0] for a in valid], dtype=np.int64)
        maximum, second = np.empty(count, dtype=np.float64), np.empty(count, dtype=np.float64)
        ties, observed_count = np.empty(count, dtype=np.uint64), np.empty(count, dtype=np.int16)
        arrays = (pointers, strides, mask_pointers, mask_strides, maximum, second, ties, observed_count)
        status = self.library.factor_maximum_primitives(count, len(members),
            *(ct.c_void_p(a.ctypes.data) for a in arrays))
        if status:
            raise ValueError('native maximum requires a nonnegative row count and 1 to 63 members')
        return maximum, second, ties, observed_count


@lru_cache(maxsize=4)
def load_array_library(manifest):
    return NativeArrayLibrary(manifest)
