"""Frozen provider for stable normalized event ordering."""
import ctypes as ct
from contextlib import contextmanager
from functools import lru_cache
import json
from pathlib import Path

import numpy as np

from .formal_calibration_assignment_native import sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE=Path(__file__).resolve().parents[2]/'native/sse_event_order.cpp'


class SSEEventOrderLibrary:
    def __init__(self,path):
        path=Path(path).resolve(strict=True)
        payload=json.loads(path.read_text(encoding='utf-8'))
        library=path.parent/payload['library']
        if (payload.get('schema_version')!='sse-event-order-native-build-v1'
                or payload.get('abi')!=1 or payload.get('flags')!=list(FROZEN_FLAGS)
                or not payload.get('compiler_version') or payload.get('source_sha256')!=sha(SOURCE)
                or library.parent!=path.parent or library.name!='libalgobench_sse_event_order.so'
                or payload.get('library_sha256')!=sha(library)):
            raise ValueError('SSE event order build identity differs')
        self.identity={**payload,'build_manifest_sha256':sha(path)}
        self.library=ct.CDLL(str(library))
        self.library.sse_event_order_abi.restype=ct.c_int
        if self.library.sse_event_order_abi()!=1:
            raise ValueError('SSE event order ABI differs')
        self.library.sse_event_order_error.restype=ct.c_char_p
        self.library.sse_event_order.argtypes=[ct.c_int64]+[ct.c_void_p]*3
        self.library.sse_event_order.restype=ct.c_int

    def order(self,channels,sequences):
        if len(channels)!=len(sequences):
            raise ValueError('event channel and sequence lengths differ')
        arrays=[np.require(value,dtype=np.int64,requirements=['C','ALIGNED']) for value in (channels,sequences)]
        positions=np.empty(len(channels),dtype=np.int64)
        status=self.library.sse_event_order(len(positions),*(ct.c_void_p(a.ctypes.data) for a in (*arrays,positions)))
        if status:
            raise MemoryError(self.library.sse_event_order_error().decode('utf-8'))
        return positions


@lru_cache(maxsize=2)
def load_sse_event_order(path):
    return SSEEventOrderLibrary(path)


@contextmanager
def sse_event_order_execution(path):
    from snapshot.event_order import event_order_execution
    provider=load_sse_event_order(str(path)) if path is not None else None
    with event_order_execution(provider):
        yield
