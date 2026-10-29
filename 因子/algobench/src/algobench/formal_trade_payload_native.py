"""读取规范成交子事件；不满足原生整数合同的输入交回参照。"""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np
import pandas as pd

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/trade_payload.cpp'
KEYS = ('qty','seq','ts','formal_aggressor_determined','formal_aggressor_order_id','value','tzinfo')


class NativeTradePayloadLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (platform.python_implementation() != 'CPython'
                or payload.get('schema_version') != 'formal-trade-payload-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native trade payload build identity differs')
        self.library = ct.PyDLL(str(library))
        self.library.trade_payload_abi.restype = ct.c_int64
        if self.library.trade_payload_abi() != 1:
            raise ValueError('native trade payload ABI differs')
        for name, pointers in (('trade_execution_arrays', 7), ('trade_aggressive_summaries', 10)):
            function = getattr(self.library,name)
            function.argtypes = [ct.c_int64] + [ct.c_void_p]*pointers
            function.restype = ct.c_int
        self.types = np.asarray([id(value) for value in (int,list,dict,pd.Timestamp)],dtype=np.uintp)
        self.keys = np.asarray(KEYS,dtype=object)
        self.identity = dict(manifest=str(path),manifest_sha256=_sha(path),**payload)

    def execution_arrays(self, events):
        if len(events) < 128:
            return None
        values = np.require(events,dtype=object,requirements=['C','ALIGNED'])
        if values.shape != (len(events),):
            return None
        qty, times, seq = (np.empty(len(events),dtype=kind) for kind in (np.float64,np.int64,np.float64))
        status = self.library.trade_execution_arrays(len(events),
            *(ct.c_void_p(array.ctypes.data) for array in (values,self.types,self.keys)),
            ct.c_void_p(id(None)),*(ct.c_void_p(array.ctypes.data) for array in (qty,times,seq)))
        return None if status else (qty,times,seq)

    def aggressive_summaries(self, frame):
        ids = frame.order_id.to_numpy(copy=False)
        if ids.dtype != np.dtype('int64'):
            return None
        ids = np.require(ids,requirements=['C','ALIGNED'])
        lists = np.require(frame.trade_events.to_numpy(dtype=object,copy=False),requirements=['C','ALIGNED'])
        qty, first, last = (np.empty(len(frame),dtype=kind) for kind in (np.float64,np.int64,np.int64))
        status = self.library.trade_aggressive_summaries(len(frame),
            *(ct.c_void_p(array.ctypes.data) for array in (ids,lists,self.types,self.keys)),
            *(ct.c_void_p(id(value)) for value in (None,True,False)),
            *(ct.c_void_p(array.ctypes.data) for array in (qty,first,last)))
        if status:
            return None
        positions = np.flatnonzero(first >= 0)
        return (positions,qty[positions],[lists[row][first[row]] for row in positions],
            [lists[row][last[row]] for row in positions])


@lru_cache(maxsize=4)
def load_trade_payload_library(manifest):
    return NativeTradePayloadLibrary(manifest)
