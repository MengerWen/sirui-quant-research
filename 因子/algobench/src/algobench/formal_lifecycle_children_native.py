"""从已验明的数值账本创建相同顺序的 Python 子事件对象。"""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/lifecycle_children.cpp'
KEYS = ('seq','ts','qty','price_tick','side_role','counterparty_order_id','remaining_before',
    'remaining_after','formal_aggressor_determined','formal_aggressor_order_id',
    'formal_aggressor_side','formal_aggressor_reason','vendor_aggressor_side_raw',
    'vendor_agrees_formal','vendor_cancel_side_raw')
CONSTANTS = (None, True, False, '', 'bid', 'ask', 'B', 'S', 'N', 'vendor_missing',
    'vendor_n', 'formal_undetermined', 'agree', 'disagree')


class NativeLifecycleChildrenLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (platform.python_implementation() != 'CPython'
                or payload.get('schema_version') != 'formal-lifecycle-children-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native lifecycle children build identity differs')
        self.library = ct.PyDLL(str(library))
        self.library.lifecycle_children_abi.restype = ct.c_int64
        if self.library.lifecycle_children_abi() != 1:
            raise ValueError('native lifecycle children ABI differs')
        self.library.lifecycle_materialize_children.argtypes = [ct.c_int64]*2 + [ct.c_void_p]*10
        self.library.lifecycle_materialize_children.restype = ct.c_int
        self.keys = np.asarray(KEYS, dtype=object)
        self.constants = np.asarray(CONSTANTS, dtype=object)
        self.identity = dict(manifest=str(path),manifest_sha256=_sha(path),**payload)

    def materialize(self, *, selected_count, target, trade_pos, cancel_pos, bid, ask, owner,
            aggressors, seq, quantities, prices, ids, before, after, reason_codes, timestamps,
            side, vendor_trade, vendor_cancel):
        from .formal_lifecycle_accel import _REASONS
        arrays = [np.require(value,dtype=np.int64,requirements=['C','ALIGNED']) for value in
            (target,trade_pos,cancel_pos,bid,ask,owner,aggressors,seq,quantities,prices,ids,before,after)]
        arrays.append(np.require(reason_codes,dtype=np.int8,requirements=['C','ALIGNED']))
        buffers = np.asarray([array.ctypes.data for array in arrays],dtype=np.uintp)
        objects = [np.require(value,dtype=object,requirements=['C','ALIGNED']) for value in
            (timestamps,side,vendor_trade,vendor_cancel,_REASONS,self.keys,self.constants)]
        trades, cancels = ([[] for _ in range(selected_count)] for _ in range(2))
        status = self.library.lifecycle_materialize_children(len(trade_pos),len(cancel_pos),
            ct.c_void_p(buffers.ctypes.data),*(ct.c_void_p(value.ctypes.data) for value in objects),
            ct.c_void_p(id(trades)),ct.c_void_p(id(cancels)))
        if status:
            raise RuntimeError('native lifecycle child materialization failed')
        return trades,cancels


@lru_cache(maxsize=4)
def load_lifecycle_children_library(manifest):
    return NativeLifecycleChildrenLibrary(manifest)
