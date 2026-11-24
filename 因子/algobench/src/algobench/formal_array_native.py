"""列数组原生准备内核及其冻结构建身份。"""
import ctypes as ct
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np

from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/factor_arrays.cpp'
SCORER_MATRIX_SOURCE = SOURCE.with_name('scorer_matrix.cpp')
ACTIVE_REVISION_SOURCE = SOURCE.with_name('active_revision_ring.cpp')
OPENING_MATH_SOURCE = SOURCE.parent.parent / 'experiments/szse344_cpp/opening_math.hpp'
_ACTIVE = ContextVar('factor_array_native_execution', default=None)


@dataclass(frozen=True)
class ArrayNativeExecution:
    enabled: bool = False
    build_manifest: str | None = None
    cancel_price: bool = False
    cancel_price_minimum_rows: int = 0
    object_hash_manifest: str | None = None
    object_numeric_sequence_minimum_rows: int = 0
    event_identity_manifest: str | None = None
    event_identity_minimum_groups: int = 0
    trade_payload_manifest: str | None = None
    trade_execution_minimum_events: int = 0
    trade_aggressive_minimum_orders: int = 0
    lifecycle_children_manifest: str | None = None
    directional_reduction_manifest: str | None = None
    directional_minimum_c_cells: int = 0
    directional_minimum_f_rows: int = 0
    directional_f_columns: int = 0
    public_level_manifest: str | None = None
    replay_pair_children: bool = False

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.cancel_price) is not bool
                or type(self.replay_pair_children) is not bool
                or self.enabled and not self.build_manifest):
            raise ValueError('native factor arrays require a boolean switch and a frozen build')
        if type(self.cancel_price_minimum_rows) is not int or self.cancel_price_minimum_rows < 0:
            raise ValueError('native cancel-price row threshold must be a nonnegative integer')
        if any(type(value) is not int or value < 0 for value in (self.object_numeric_sequence_minimum_rows,self.event_identity_minimum_groups,self.trade_execution_minimum_events,self.trade_aggressive_minimum_orders,self.directional_minimum_c_cells,
                self.directional_minimum_f_rows,self.directional_f_columns)):
            raise ValueError('native shape and count limits must be nonnegative integers')


def current_array_native_execution():
    return _ACTIVE.get() or ArrayNativeExecution()


@contextmanager
def array_native_execution(settings):
    if not isinstance(settings, ArrayNativeExecution):
        raise TypeError('native array settings must be ArrayNativeExecution')
    token = _ACTIVE.set(settings)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def array_native_settings(resources):
    return ArrayNativeExecution(**resources.get('native_array_engine', {}))


def array_native_identity(resources):
    settings = array_native_settings(resources)
    if not settings.enabled:
        return None
    execution = asdict(settings)
    if settings.public_level_manifest is None:
        execution.pop('public_level_manifest')
    if not settings.replay_pair_children:
        execution.pop('replay_pair_children')
    result = dict(execution=execution, build=load_array_library(settings.build_manifest).identity)
    if settings.object_hash_manifest:
        from .formal_exactness_native import load_exact_object_library
        result['object_build'] = load_exact_object_library(settings.object_hash_manifest).identity
    if settings.lifecycle_children_manifest:
        from .formal_lifecycle_children_native import load_lifecycle_children_library
        result['lifecycle_children_build'] = load_lifecycle_children_library(settings.lifecycle_children_manifest).identity
    if settings.directional_reduction_manifest:
        from .formal_directional_native import load_directional_library
        result['directional_reduction_build'] = load_directional_library(settings.directional_reduction_manifest).identity
    if settings.public_level_manifest:
        from .sse_public_levels_native import load_public_levels
        result['public_level_build'] = load_public_levels(settings.public_level_manifest).identity
    if settings.trade_payload_manifest:
        from .formal_trade_payload_native import load_trade_payload_library
        result['trade_payload_build'] = load_trade_payload_library(settings.trade_payload_manifest).identity
    if settings.event_identity_manifest:
        from .formal_event_identity_native import load_event_identity_library
        result['event_identity_build'] = load_event_identity_library(settings.event_identity_manifest).identity
    return result


def _sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@lru_cache(maxsize=1)
def _python_scalar_math():
    # F51 uses CPython's compensated float sum and the same scalar exp/log as Python.
    if sys.implementation.name != 'cpython' or sys.version_info[:2] not in ((3, 12), (3, 13), (3, 14)):
        return None
    try:
        runtime = ct.CDLL('ucrtbase.dll' if sys.platform == 'win32' else math.__file__)
        return ct.cast(runtime.exp, ct.c_void_p), ct.cast(runtime.log, ct.c_void_p)
    except (AttributeError, OSError):
        return None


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
        self.score_matrix_kernel = getattr(self.library, 'factor_finalize_score_matrix', None)
        self.score_family_kernel = getattr(self.library, 'factor_score_family_maxima', None)
        matrix_source_sha256 = payload.get('additional_sources', {}).get(SCORER_MATRIX_SOURCE.name)
        if matrix_source_sha256 is not None or self.score_matrix_kernel is not None or self.score_family_kernel is not None:
            if self.score_matrix_kernel is None or matrix_source_sha256 != _sha(SCORER_MATRIX_SOURCE):
                raise ValueError('native scorer matrix source identity differs')
            self.score_matrix_kernel.argtypes = [ct.c_int64]*2 + [ct.c_void_p]*7
            self.score_matrix_kernel.restype = ct.c_int
        if self.score_family_kernel is not None:
            self.score_family_kernel.argtypes = [ct.c_int64]*3 + [ct.c_void_p]*8
            self.score_family_kernel.restype = ct.c_int
        self.active_revision_kernel = getattr(self.library, 'factor_active_revision_ring', None)
        revision_source = payload.get('additional_sources', {}).get(ACTIVE_REVISION_SOURCE.name)
        if revision_source is not None or self.active_revision_kernel is not None:
            if (self.active_revision_kernel is None or revision_source != _sha(ACTIVE_REVISION_SOURCE)
                    or payload.get('source_headers', {}).get(OPENING_MATH_SOURCE.name) != _sha(OPENING_MATH_SOURCE)):
                raise ValueError('native active revision math source identity differs')
            self.active_revision_kernel.argtypes = [ct.c_int64] + [ct.c_void_p]*4 + [ct.c_double]*3 + [ct.c_void_p]
            self.active_revision_kernel.restype = None
        self.identity = dict(manifest=str(path), manifest_sha256=_sha(path), **payload)

    def finalize_score_matrix(self, raw, quality, horizons):
        if self.score_matrix_kernel is None:
            return None
        raw = np.require(raw, dtype=np.float64, requirements=['C', 'ALIGNED'])
        quality = np.require(quality, dtype=bool, requirements=['C', 'ALIGNED'])
        horizons = np.require(horizons, dtype=bool, requirements=['C', 'ALIGNED'])
        if raw.ndim != 2 or horizons.shape != raw.shape or quality.shape != (raw.shape[0],):
            raise ValueError('native scorer matrix masks differ from the order axis')
        contributions = np.empty(raw.shape, dtype=np.float64)
        available = np.empty(raw.shape, dtype=bool)
        missing = np.zeros(raw.shape[1], dtype=np.int64)
        censored = np.zeros_like(missing)
        arrays = (raw, quality, horizons, contributions, available, missing, censored)
        status = self.score_matrix_kernel(*raw.shape, *(ct.c_void_p(a.ctypes.data) for a in arrays))
        if status:
            raise ValueError('scorer outputs must be inside [0, 1]')
        return contributions, available, missing, censored

    def active_revision_ring(self, columns, available, params):
        if self.active_revision_kernel is None:
            return None
        math_functions = _python_scalar_math()
        if math_functions is None:
            return None
        mask = np.require(available, dtype=np.bool_, requirements=['C', 'ALIGNED'])
        arrays = tuple(np.require(array, dtype=np.float64, requirements=['C', 'ALIGNED']) for array in columns)
        if len(arrays) != 9 or mask.ndim != 1 or any(array.shape != mask.shape for array in arrays):
            raise ValueError('native active revision columns differ from their candidate mask')
        pointer = ct.c_void_p
        pointers = (pointer*len(arrays))(*(array.ctypes.data for array in arrays))
        output = np.empty(len(mask), dtype=np.float64)
        self.active_revision_kernel(len(mask), pointers, pointer(mask.ctypes.data), *math_functions,
            params.theta_bbo_ticks, params.c_queue_improvement, params.c_price, pointer(output.ctypes.data))
        return output

    def score_family_maxima(self, values, positions, offsets, masks):
        if self.score_family_kernel is None or not values.flags.c_contiguous:
            return None
        values = np.require(values, dtype=np.float64, requirements=['C', 'ALIGNED'])
        positions = np.require(positions, dtype=np.int64, requirements=['C', 'ALIGNED'])
        offsets = np.require(offsets, dtype=np.int64, requirements=['C', 'ALIGNED'])
        if (values.ndim != 2 or positions.ndim != 1 or offsets.ndim != 1
                or len(masks) != len(positions) or len(offsets) < 2 or offsets[0] != 0
                or offsets[-1] != len(positions) or np.any(np.diff(offsets) < 1)
                or np.any(positions < 0) or np.any(positions >= values.shape[1])
                or any(mask is not None and (mask.dtype != bool or mask.shape != (len(values),)) for mask in masks)):
            raise ValueError('native scorer groups differ from the contribution matrix')
        pointers = np.array([0 if mask is None else mask.ctypes.data for mask in masks], dtype=np.uintp)
        strides = np.array([0 if mask is None else mask.strides[0] for mask in masks], dtype=np.int64)
        shape = (len(values), len(offsets) - 1)
        maxima = np.empty(shape)
        observed = np.empty(shape, dtype=bool)
        wins = np.zeros(len(positions), dtype=np.int64)
        arrays = (values, offsets, positions, pointers, strides, maxima, observed, wins)
        if self.score_family_kernel(*values.shape, shape[1], *(ct.c_void_p(a.ctypes.data) for a in arrays)):
            return None
        return maxima, observed, wins

    def maximum_primitives(self, columns, observables, members, count):
        raw, valid = [], []
        for name in members:
            values = np.asarray(columns[name], dtype=np.float64)
            if not values.flags.aligned:
                values = np.require(values, requirements=['ALIGNED'])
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

    def cancel_price(self, time_ns, micro, endpoint_micro, spread, eligible_positions,
            cancel_ns, endpoint_ns, tick_size, exact=None):
        function = self.library.factor_cancel_price
        function.argtypes = [ct.c_int64]*3 + [ct.c_bool] + [ct.c_void_p]*12 + [ct.c_double] + [ct.c_void_p]*2
        function.restype = ct.c_int
        rows = len(cancel_ns)
        integer = lambda values: np.require(values, dtype=np.int64, requirements=['C', 'ALIGNED'])
        floating = lambda values: np.require(values, dtype=np.float64, requirements=['C', 'ALIGNED'])
        empty = np.empty(0, dtype=np.int64)
        ids, sequences, positions, orders, keys = (empty, empty, empty, empty, empty) if exact is None else exact
        arrays = (integer(time_ns), floating(micro), floating(endpoint_micro), floating(spread),
            integer(eligible_positions), integer(cancel_ns), integer(endpoint_ns), integer(ids),
            floating(sequences), integer(positions), integer(orders), integer(keys))
        result, coverage = np.zeros(rows, dtype=np.float64), np.zeros(rows, dtype=bool)
        status = function(len(time_ns), len(eligible_positions), len(positions), exact is not None,
            *(ct.c_void_p(array.ctypes.data) for array in arrays), tick_size,
            ct.c_void_p(result.ctypes.data), ct.c_void_p(coverage.ctypes.data))
        if status:
            raise MemoryError('native cancel-price workspace allocation failed')
        return result, coverage


@lru_cache(maxsize=4)
def load_array_library(manifest):
    return NativeArrayLibrary(manifest)
