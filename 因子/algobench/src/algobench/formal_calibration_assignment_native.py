"""Typed native LAPJVsp for already validated calibration CSR graphs."""
from __future__ import annotations
import ctypes as ct
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import numpy as np
from .formal_pair_native import FROZEN_FLAGS

SOURCE=Path(__file__).resolve().parents[2]/'native/calibration_assignment.cpp'
_ACTIVE=ContextVar('calibration_assignment_native',default=None)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


class CalibrationAssignmentLibrary:
    def __init__(self,path):
        path=Path(path).resolve(strict=True)
        manifest=json.loads(path.read_text(encoding='utf-8'))
        if (manifest.get('schema_version')!='calibration-assignment-native-build-v1'
                or manifest.get('abi')!=1 or manifest.get('flags')!=list(FROZEN_FLAGS)
                or not manifest.get('compiler_version') or manifest['source_sha256']!=sha(SOURCE)):
            raise ValueError('calibration assignment build identity differs')
        library=path.parent/manifest['library']
        if (library.parent!=path.parent or library.name!='libalgobench_calibration_assignment.so'
                or sha(library)!=manifest['library_sha256']):
            raise ValueError('calibration assignment library identity differs')
        notices=manifest.get('third_party_notices',{})
        if not notices:
            raise ValueError('calibration assignment license notice is missing')
        for name,digest in notices.items():
            notice=path.parent/name
            if notice.parent!=path.parent or sha(notice)!=digest:
                raise ValueError('calibration assignment license identity differs')
        self.identity={**manifest,'build_manifest_sha256':sha(path)}
        self.library=ct.CDLL(str(library))
        self.library.calibration_assignment_abi.restype=ct.c_int
        self.library.calibration_assignment_error.restype=ct.c_char_p
        if self.library.calibration_assignment_abi()!=1:
            raise ValueError('calibration assignment ABI differs')
        for suffix in ('32','64'):
            function=getattr(self.library,'calibration_assignment'+suffix)
            function.argtypes=[ct.c_int64]*3+[ct.c_void_p]*4
            function.restype=ct.c_int
            padded=getattr(self.library,'calibration_f40_assignment'+suffix)
            padded.argtypes=function.argtypes+[ct.c_int64,ct.c_double]
            padded.restype=ct.c_int

    def solve(self,first,columns,costs,nr,nc):
        """Borrow int32 CSR storage; preserve the reference solver's float operations."""
        return self._solve('calibration_assignment', first, columns, costs, nr, nc)

    def solve_f40(self, graph, penalty, column_offset, right_count):
        if (not graph.has_canonical_format or not np.isfinite(penalty) or column_offset < 0
                or right_count <= 0 or column_offset + right_count > graph.shape[1]):
            raise ValueError('invalid F40 component bounds or penalty')
        rows = graph.shape[0]
        return self._solve('calibration_f40_assignment', graph.indptr, graph.indices,
                           graph.data, rows, rows + right_count, column_offset, penalty)

    def _solve(self, function_name, first, columns, costs, nr, nc, *options):
        dtype=np.int32 if first.dtype==columns.dtype==np.dtype('int32') else np.int64
        first,columns=np.ascontiguousarray(first,dtype=dtype),np.ascontiguousarray(columns,dtype=dtype)
        costs=np.ascontiguousarray(costs,dtype=np.float64)
        if (first.ndim!=1 or columns.ndim!=1 or costs.ndim!=1 or len(first)!=nr+1
                or len(columns)!=len(costs) or nr<0 or nc<=nr):
            raise ValueError('calibration assignment columns are not aligned')
        result=np.empty(nr,np.int64)
        function=getattr(self.library,function_name+('32' if dtype==np.int32 else '64'))
        code=function(nr,nc,len(costs),*(ct.c_void_p(a.ctypes.data) for a in (first,columns,costs,result)),*options)
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode('utf-8'))
        return result


@lru_cache(maxsize=2)
def load_calibration_assignment(path):
    return CalibrationAssignmentLibrary(path)


def preferred_assignment_build(explicit=None):
    mode = os.environ.get('SIRUI_F40_ASSIGNMENT_ENGINE', 'auto')
    if mode not in ('auto','native','python') or (mode == 'python' and explicit is not None):
        raise ValueError('F40 assignment requires auto, native, or python with no explicit native build')
    if explicit is not None:
        return Path(explicit)
    installed = SOURCE.parents[3]/'.local-output/native/calibration-assignment/BUILD.json'
    if mode != 'python' and installed.is_file():
        return installed
    if mode == 'native':
        raise ValueError('F40 native assignment requires its registered build manifest')
    return None


def current_calibration_assignment():
    return _ACTIVE.get()


@contextmanager
def calibration_assignment_execution(path):
    token=_ACTIVE.set(load_calibration_assignment(str(path)) if path is not None else None)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
