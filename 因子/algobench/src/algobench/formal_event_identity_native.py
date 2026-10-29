"""在同一事件分组内保留首次出现的精确 Python 整数身份。"""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/event_identity.cpp'


class NativeEventIdentityLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (platform.python_implementation() != 'CPython'
                or payload.get('schema_version') != 'formal-event-identity-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native event identity build differs')
        self.library = ct.PyDLL(str(library))
        self.library.event_identity_abi.restype = ct.c_int64
        if self.library.event_identity_abi() != 1:
            raise ValueError('native event identity ABI differs')
        self.library.event_group_order_ids.argtypes = [ct.c_int64]+[ct.c_void_p]*4
        self.library.event_group_order_ids.restype = ct.c_int
        self.identity = dict(manifest=str(path),manifest_sha256=_sha(path),**payload)

    def grouped_order_ids(self, ids, starts, stops):
        ids, starts, stops = (np.asarray(value) for value in (ids,starts,stops))
        if (any(value.ndim != 1 or value.dtype != np.dtype('int64') for value in (ids,starts,stops))
                or starts.shape != stops.shape or np.any(starts<0) or np.any(stops<starts)
                or np.any(stops>len(ids))):
            raise ValueError('event identity groups require valid int64 boundaries')
        arrays = [np.require(value,requirements=['C','ALIGNED']) for value in (ids,starts,stops)]
        # object 缓冲初始拥有 None 引用；C++ 将每个槽位的所有权移交给新 tuple。
        result = np.full(len(starts),None,dtype=object)
        status = self.library.event_group_order_ids(len(starts),
            *(ct.c_void_p(value.ctypes.data) for value in (*arrays,result)))
        if status:
            raise MemoryError('native event identity allocation failed')
        return result


@lru_cache(maxsize=4)
def load_event_identity_library(manifest):
    return NativeEventIdentityLibrary(manifest)
