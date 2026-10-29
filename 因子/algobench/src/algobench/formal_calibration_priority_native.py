"""Native preparation of numeric F16 priority arrays, with Python fallback domains."""
import ctypes as ct
from functools import lru_cache
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import numpy as np
import pandas as pd
from .formal_pair_native import FROZEN_FLAGS
from .formal_calibration_assignment_native import sha

SOURCE=Path(__file__).resolve().parents[2]/'native/calibration_priority.cpp'
_ACTIVE=ContextVar('calibration_priority_native',default=None)


class CalibrationPriorityLibrary:
    def __init__(self,path):
        path=Path(path).resolve(strict=True)
        payload=json.loads(path.read_text(encoding='utf-8'))
        library=path.parent/payload['library']
        if (payload.get('schema_version')!='calibration-priority-native-build-v1'
                or payload.get('abi')!=1 or payload.get('flags')!=list(FROZEN_FLAGS)
                or not payload.get('compiler_version') or payload.get('source_sha256')!=sha(SOURCE)
                or library.parent!=path.parent or library.name!='libalgobench_calibration_priority.so'
                or payload.get('library_sha256')!=sha(library)):
            raise ValueError('calibration priority build identity differs')
        self.identity={**payload,'build_manifest_sha256':sha(path)}
        self.library=ct.CDLL(str(library))
        self.library.calibration_priority_abi.restype=ct.c_int
        if self.library.calibration_priority_abi()!=1:raise ValueError('priority ABI differs')
        self.library.calibration_priority_error.restype=ct.c_char_p
        self.library.calibration_priority.argtypes=[ct.c_int64]*3+[ct.POINTER(ct.c_void_p)]+[ct.c_void_p]*5
        self.library.calibration_priority.restype=ct.c_int

    def primitives(self,edges,cancel_prestate,order_prestate):
        from .formal_structural_calibration import F16PriorityPrimitives
        if edges.empty:return None
        keys=((cancel_prestate,('action_order_id','seq')),
              (order_prestate,('action_order_id',)),
              (edges,('cancel_order_id','cancel_seq','replacement_order_id')))
        for frame,names in keys:
            for name in names:
                if frame[name].dtype.kind not in 'iuf':return None
                values=frame[name].to_numpy(dtype=float,na_value=np.nan)
                if np.any(np.isfinite(values) & (np.abs(values)>2**53-1)):return None
        orders=order_prestate.drop_duplicates('action_order_id',keep='first')
        arrays=[]
        for frame,names in ((cancel_prestate,('action_order_id','seq','qty_ahead_pre')),
                (orders,('action_order_id','qty_ahead_pre')),
                (edges,('cancel_order_id','cancel_seq','replacement_order_id','directed_price_change_ticks'))):
            arrays.extend(np.ascontiguousarray(pd.to_numeric(frame[name],errors='coerce').to_numpy(
                dtype=float,na_value=np.nan)) for name in names)
        rows=len(edges)
        old,new,queue,price=[np.empty(rows,np.float64) for _ in range(4)]
        observable=np.empty(rows,np.bool_)
        pointers=(ct.c_void_p*len(arrays))(*(ct.c_void_p(a.ctypes.data) for a in arrays))
        code=self.library.calibration_priority(len(cancel_prestate),len(orders),rows,pointers,
            *(ct.c_void_p(a.ctypes.data) for a in (old,new,queue,price,observable)))
        if code:raise ValueError(self.library.calibration_priority_error().decode('utf-8'))
        return F16PriorityPrimitives(old,new,arrays[-1],observable,queue,price)


@lru_cache(maxsize=2)
def load_calibration_priority(path):
    return CalibrationPriorityLibrary(path)


def current_calibration_priority():
    return _ACTIVE.get()


@contextmanager
def calibration_priority_execution(path):
    token=_ACTIVE.set(load_calibration_priority(str(path)) if path is not None else None)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
