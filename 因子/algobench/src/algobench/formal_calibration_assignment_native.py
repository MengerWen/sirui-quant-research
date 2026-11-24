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
        schema = manifest.get('schema_version')
        if (schema not in ('calibration-assignment-native-build-v1','calibration-assignment-native-build-v2')
                or manifest.get('abi')!=1 or manifest.get('flags')!=list(FROZEN_FLAGS)
                or not manifest.get('compiler_version') or manifest['source_sha256']!=sha(SOURCE)):
            raise ValueError('calibration assignment build identity differs')
        self.shared_f40 = schema == 'calibration-assignment-native-build-v2'
        if self.shared_f40 and manifest.get('additional_sources') != {'pair_engine.cpp': sha(SOURCE.with_name('pair_engine.cpp'))}:
            raise ValueError('shared F40 assignment source identity differs')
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
        self.certified_reverse = self.shared_f40 and hasattr(self.library,'pair_f40_assignment_certified_reverse64_32')
        self.certified_priced = self.certified_reverse and hasattr(self.library,'pair_f40_assignment_certified_priced64_32')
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
            if self.shared_f40:
                shared = getattr(self.library, 'pair_sparse_assignment_borrowed'+suffix)
                shared.argtypes = padded.argtypes
                shared.restype = ct.c_int
        if self.shared_f40:
            self.library.pair_engine_error.restype = ct.c_char_p
            mixed = self.library.pair_sparse_assignment_borrowed64_32
            mixed.argtypes = self.library.pair_sparse_assignment_borrowed64.argtypes
            mixed.restype = ct.c_int
            if self.certified_reverse:
                certified = self.library.pair_f40_assignment_certified_reverse64_32
                certified.argtypes = mixed.argtypes + [ct.POINTER(ct.c_int)]
                certified.restype = ct.c_int
            if self.certified_priced:
                priced = self.library.pair_f40_assignment_certified_priced64_32
                priced.argtypes = mixed.argtypes + [ct.POINTER(ct.c_int), ct.c_int]
                priced.restype = ct.c_int
            for name in ('pair_f40_ordered_linear_features', 'pair_f40_finite_ordered_linear_features'):
                ordered = getattr(self.library, name)
                ordered.argtypes = [ct.c_int64] * 3 + [ct.c_void_p] * 3 + [ct.c_int64] + [ct.c_void_p] * 5
                ordered.restype = ct.c_int
            weights = self.library.pair_f40_ordered_weights
            weights.argtypes = [ct.c_int64, ct.c_void_p, ct.c_void_p, ct.c_double, ct.c_void_p, ct.c_void_p]
            weights.restype = ct.c_int

        self.library.calibration_observe_edges.argtypes = [
            ct.c_int64, ct.c_int64, ct.c_int64, ct.c_int, *([ct.c_void_p] * 10)]
        self.library.calibration_observe_edges.restype = ct.c_int
        self.library.calibration_fill_edges.argtypes = [ct.c_int64] * 5 + [ct.c_int] * 3 + [ct.c_void_p] * 9
        self.library.calibration_fill_edges.restype = ct.c_int
        self.library.calibration_f40_cost_group_open.argtypes = [ct.c_int64] + [ct.c_void_p] * 4
        self.library.calibration_f40_cost_group_open.restype = ct.c_int
        self.library.calibration_f40_cost_group_collect.argtypes = (
            [ct.c_void_p] + [ct.c_int64] * 2 + [ct.c_void_p] * 9
        )
        self.library.calibration_f40_cost_group_collect.restype = ct.c_int
        self.library.calibration_f40_cost_group_best_collect.argtypes = (
            self.library.calibration_f40_cost_group_collect.argtypes + [ct.c_double, ct.c_void_p]
        )
        self.library.calibration_f40_cost_group_best_collect.restype = ct.c_int
        self.library.calibration_f40_cost_group_close.argtypes = [ct.c_void_p]
        self.library.calibration_f40_cost_group_close.restype = None
        self.library.calibration_f40_group_observe.argtypes = (
            [ct.c_void_p] + [ct.c_int64] * 3 + [ct.c_double] + [ct.c_void_p] * 10
        )
        self.library.calibration_f40_group_observe.restype = ct.c_int
        self.library.calibration_f40_group_observe_tiled.argtypes = (
            self.library.calibration_f40_group_observe.argtypes + [ct.c_int]
        )
        self.library.calibration_f40_group_observe_tiled.restype = ct.c_int
        self.library.calibration_f40_group_fill.argtypes = (
            [ct.c_void_p] + [ct.c_int64] * 5 + [ct.c_int] * 2 + [ct.c_double] + [ct.c_void_p] * 16
        )
        self.library.calibration_f40_group_fill.restype = ct.c_int
        self.library.calibration_f40_group_fill_tiled.argtypes = (
            self.library.calibration_f40_group_fill.argtypes + [ct.c_int]
        )
        self.library.calibration_f40_group_fill_tiled.restype = ct.c_int

    def check(self, code):
        if code:
            raise RuntimeError(self.library.pair_engine_error().decode("utf-8"))

    def ordered_f40_weights(self, base, ratios, theta, loops):
        weights = np.empty_like(base)
        if self.library.pair_f40_ordered_weights(len(base), base.ctypes.data, ratios.ctypes.data,
                theta, weights.ctypes.data, loops):
            return weights
        # The normal ufunc path applies the caller's NumPy error policy.
        return None

    @contextmanager
    def f40_cost_groups(self, prices, quantities):
        handle, groups = ct.c_void_p(), ct.c_int64()
        code = self.library.calibration_f40_cost_group_open(
            len(prices), prices.ctypes.data, quantities.ctypes.data, ct.byref(handle), ct.byref(groups)
        )
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))
        try:
            yield handle, groups.value
        finally:
            self.library.calibration_f40_cost_group_close(handle)

    def observe_f40_groups(self, handle, queries, windows, columns, scales, cutoff, math,
                           left_axis, right_axis, counts, degrees, parent, workers=1):
        integers = (queries, *windows)
        pointers = lambda arrays: (ct.c_void_p * len(arrays))(*(array.ctypes.data for array in arrays))
        left_axis = np.ascontiguousarray(left_axis, dtype=np.int64)
        right_axis = np.ascontiguousarray(right_axis, dtype=np.int64)
        stats = np.empty(4, dtype=np.int64)
        arguments = (
            handle, len(queries), len(counts), len(degrees), cutoff, pointers(integers), pointers(columns),
            scales.ctypes.data, math, left_axis.ctypes.data, right_axis.ctypes.data, counts.ctypes.data,
            degrees.ctypes.data, parent.ctypes.data, stats.ctypes.data,
        )
        code = (self.library.calibration_f40_group_observe(*arguments) if workers == 1
                else self.library.calibration_f40_group_observe_tiled(*arguments, workers))
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))
        return tuple(map(int, stats))

    def fill_f40_groups(self, handle, queries, windows, columns, scales, cutoff, math,
                        left_axis, right_axis, rows, columns_in_csr, offsets, indices, weights, margins,
                        workers=1):
        integers = (queries, *windows)
        pointers = lambda arrays: (ct.c_void_p * len(arrays))(*(array.ctypes.data for array in arrays))
        left_axis = np.ascontiguousarray(left_axis, dtype=np.int64)
        right_axis = np.ascontiguousarray(right_axis, dtype=np.int64)
        stats = np.empty(4, dtype=np.int64)
        arguments = (
            handle, len(queries), len(rows), len(columns_in_csr), len(offsets)-1, len(indices),
            offsets.dtype.itemsize, indices.dtype.itemsize, cutoff, pointers(integers), pointers(columns),
            scales.ctypes.data, math, left_axis.ctypes.data, right_axis.ctypes.data,
            *(array.ctypes.data for array in (rows, columns_in_csr, offsets, indices, weights, *margins, stats)),
        )
        code = (self.library.calibration_f40_group_fill(*arguments) if workers == 1
                else self.library.calibration_f40_group_fill_tiled(*arguments, workers))
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))
        return tuple(map(int, stats))

    def f40_cost_group_heads(self, handle, queries, windows, features, scales, group_count, weight_bound=None):
        integers = (queries, *windows)
        pointers = lambda arrays: (ct.c_void_p * len(arrays))(*(array.ctypes.data for array in arrays))
        capacity = len(queries) * group_count
        episodes = np.empty(capacity, dtype=np.int64)
        orders = np.empty(capacity, dtype=np.int64)
        bases = np.empty(capacity, dtype=np.float64)
        ratios = np.empty(capacity, dtype=np.float64)
        written, full = ct.c_int64(), ct.c_int64()
        arguments = (
            handle, len(queries), capacity, pointers(integers), pointers(features), scales.ctypes.data,
            *(column.ctypes.data for column in (episodes, orders, bases, ratios)),
            ct.byref(written), ct.byref(full)
        )
        status = (self.library.calibration_f40_cost_group_collect(*arguments) if weight_bound is None
                  else self.library.calibration_f40_cost_group_best_collect(*arguments, *weight_bound))
        if status:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))
        return episodes[:written.value], orders[:written.value], bases[:written.value], ratios[:written.value], full.value

    def fill_edges(self, rows, columns, values, row_map, column_map, cursors, ends, indices, weights):
        integer_types = (np.int32, np.int64)
        if rows.dtype not in integer_types or columns.dtype not in integer_types:
            raise ValueError("F40 replay source indices must be signed int32 or int64")
        common = np.result_type(rows.dtype, columns.dtype)
        rows, columns = (np.ascontiguousarray(array, dtype=common) for array in (rows, columns))
        arrays = (rows, columns, values, row_map, column_map, cursors, ends, indices, weights)
        if (any(a.ndim != 1 or not a.flags.c_contiguous or not a.flags.aligned for a in arrays)
                or values.dtype != np.float64 or weights.dtype != np.float64
                or row_map.dtype != np.int64 or column_map.dtype != np.int64
                or cursors.dtype not in integer_types or ends.dtype != cursors.dtype or indices.dtype not in integer_types
                or any(not a.flags.writeable for a in (indices, weights, cursors))
                or rows.shape != columns.shape or values.shape != rows.shape
                or cursors.shape != ends.shape or indices.shape != weights.shape):
            raise ValueError("F40 replay requires aligned input, row capacities and CSR arrays")
        code = self.library.calibration_fill_edges(len(rows), len(row_map), len(column_map), len(cursors), len(weights),
            rows.itemsize, cursors.itemsize, indices.itemsize, *(ct.c_void_p(a.ctypes.data) for a in arrays))
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))

    def observe_edges(self, rows, columns, weights, counts, degrees, parent, margins):
        if rows.dtype not in (np.int32, np.int64) or columns.dtype not in (np.int32, np.int64):
            raise ValueError("F40 candidate axes require signed int32 or int64 indices")
        dtype = np.int32 if rows.dtype == columns.dtype == np.int32 else np.int64
        rows, columns = (np.ascontiguousarray(a, dtype=dtype) for a in (rows, columns))
        weights = np.ascontiguousarray(weights, dtype=np.float64)
        left, right = len(counts), len(degrees)
        if not (rows.ndim == 1 and rows.shape == columns.shape == weights.shape):
            raise ValueError("F40 edge arrays must be aligned")
        destinations = (counts, degrees, parent, *margins)
        sizes = (left, right, left + right, left, left, right, right)
        types = (np.int64,) * 3 + (np.float64,) * 4
        if len(destinations) != len(sizes) or any(
                a.shape != (size,) or a.dtype != kind or not a.flags.c_contiguous or not a.flags.writeable
                for a, size, kind in zip(destinations, sizes, types)):
            raise ValueError("F40 degree, component and margin arrays must be aligned and writable")
        code = self.library.calibration_observe_edges(len(rows), left, right, rows.itemsize,
            *(ct.c_void_p(a.ctypes.data) for a in (rows, columns, weights, *destinations)))
        if code:
            raise ValueError(self.library.calibration_assignment_error().decode("utf-8"))

    def solve(self,first,columns,costs,nr,nc):
        """Borrow int32 CSR storage; preserve the reference solver's float operations."""
        return self._solve('calibration_assignment', first, columns, costs, nr, nc)

    def solve_f40(self, graph, penalty, column_offset, right_count):
        rows = self._f40_rows(graph, penalty, column_offset, right_count)
        function = 'pair_sparse_assignment_borrowed' if self.shared_f40 else 'calibration_f40_assignment'
        return self._solve(function, graph.indptr, graph.indices,
                           graph.data, rows, rows + right_count, column_offset, penalty)

    def solve_f40_certified_reverse(self, graph, penalty, column_offset, right_count):
        result, strategy = self._solve_f40_certified(graph, penalty, column_offset, right_count, 0)
        return result, bool(strategy)

    def solve_f40_certified_priced(self, graph, penalty, column_offset, right_count, workers):
        if not self.certified_priced or type(workers) is not int or not 1 <= workers <= 8:
            raise ValueError('priced F40 assignment requires a native build and one to eight workers')
        result, strategy = self._solve_f40_certified(graph, penalty, column_offset, right_count, workers)
        return result, ('original', 'reverse', 'priced')[strategy]

    def _solve_f40_certified(self, graph, penalty, column_offset, right_count, workers):
        rows = self._f40_rows(graph, penalty, column_offset, right_count)
        if not self.certified_reverse or graph.indptr.dtype != np.int64 or graph.indices.dtype != np.int32:
            raise ValueError('certified F40 assignment requires the mixed-width native graph')
        proved = ct.c_int()
        function = 'pair_f40_assignment_certified_priced' if workers else 'pair_f40_assignment_certified_reverse'
        tail = (workers,) if workers else ()
        result = self._solve(function, graph.indptr, graph.indices,
            graph.data, rows, rows + right_count, column_offset, penalty, ct.byref(proved), *tail)
        return result, proved.value

    @staticmethod
    def _f40_rows(graph, penalty, column_offset, right_count):
        if (not graph.has_canonical_format or not np.isfinite(penalty) or column_offset < 0
                or right_count <= 0 or column_offset + right_count > graph.shape[1]):
            raise ValueError('invalid F40 component bounds or penalty')
        return graph.shape[0]

    def _solve(self, function_name, first, columns, costs, nr, nc, *options):
        shared = function_name in ('pair_sparse_assignment_borrowed','pair_f40_assignment_certified_reverse',
            'pair_f40_assignment_certified_priced')
        mixed = (shared and first.dtype == np.int64
                 and columns.dtype == np.int32)
        dtype = np.int32 if first.dtype == columns.dtype == np.int32 else np.int64
        suffix = '64_32' if mixed else '32' if dtype == np.int32 else '64'
        first = np.ascontiguousarray(first, dtype=dtype)
        columns = np.ascontiguousarray(columns, dtype=np.int32 if mixed else dtype)
        costs=np.ascontiguousarray(costs,dtype=np.float64)
        if (first.ndim!=1 or columns.ndim!=1 or costs.ndim!=1 or len(first)!=nr+1
                or len(columns)!=len(costs) or nr<0 or nc<=nr):
            raise ValueError('calibration assignment columns are not aligned')
        result=np.empty(nr,np.int64)
        function=getattr(self.library,function_name+suffix)
        code=function(nr,nc,len(costs),*(ct.c_void_p(a.ctypes.data) for a in (first,columns,costs,result)),*options)
        if code:
            error = self.library.pair_engine_error if shared else self.library.calibration_assignment_error
            raise ValueError(error().decode('utf-8'))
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
    if mode != 'python':
        root = SOURCE.parents[3]/'.local-output/native'
        for name in ('calibration-assignment-v2','calibration-assignment'):
            installed = root/name/'BUILD.json'
            if installed.is_file():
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
