"""任务内显式启用的配对原生内核、构建身份与共享资源准入。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
import ctypes as ct
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import weakref

import numpy as np


FROZEN_FLAGS = (
    '-O3', '-std=c++20', '-fPIC', '-shared', '-Wall', '-Wextra', '-Werror',
    '-fno-fast-math', '-ffp-contract=off', '-march=x86-64', '-mtune=generic', '-pthread',
)
NATIVE_SOURCE = Path(__file__).resolve().parents[2] / 'native/pair_engine.cpp'
_FLOAT_INPUTS = ('abs_delta_t_seconds', 'abs_delta_event_count',
    'abs_log_qty_ratio_cancelled', 'abs_log_qty_ratio_residual', 'qty_log_distance_best',
    'price_gate_distance_ticks', 'replacement_marketability', 'special_marketability_tick_gap')
_COMPONENTS = ('time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score')
_ACTIVE = ContextVar('pair_native_execution', default=None)


@dataclass(frozen=True)
class PairNativeExecution:
    enabled: bool = False
    build_manifest: str | None = None
    threads: int = 1
    minimum_parallel_rows: int = 250_000
    maximum_workspace_bytes: int = 256 * 1024**2
    ledger: object = None
    fused_stock: bool = False
    maximum_state_bytes: int = 8 * 1024**3
    partition_state_bytes: int = 0
    finalization_state_bytes: int = 0
    root_state_bytes: int = 0
    partition_graph_bytes: int = 0
    logical_partitions: int = 0
    profile_components: bool = False
    production_algorithms: bool = False
    minimum_stock_workload: int = 0
    direct_stock: bool = False

    def __post_init__(self):
        if type(self.minimum_stock_workload) is not int or self.minimum_stock_workload < 0:
            raise ValueError('native stock workload must be a nonnegative integer')
        if self.minimum_stock_workload and not self.production_algorithms:
            raise ValueError('stock workload routing requires the production algorithms')
        if type(self.production_algorithms) is not bool:
            raise ValueError('production algorithms requires a boolean switch')
        if self.production_algorithms and (self.fused_stock or self.threads != 1 or self.logical_partitions not in (0, 1)):
            raise ValueError('production algorithms requires one unpartitioned production stream')
        if type(self.logical_partitions) is not int or self.logical_partitions not in (0, 1, 16):
            raise ValueError('native logical partitions must be automatic, one or sixteen')
        if type(self.profile_components) is not bool:
            raise ValueError('native component profiling requires a boolean switch')
        if type(self.fused_stock) is not bool or type(self.enabled) is not bool or type(self.threads) is not int or not 1 <= self.threads <= 16:
            raise ValueError('native pair execution requires a boolean switch and one to sixteen threads')
        if type(self.direct_stock) is not bool or (self.direct_stock and (
                not self.fused_stock or self.threads != 1 or self.logical_partitions not in (0, 1)
                or self.profile_components or self.partition_graph_bytes)):
            raise ValueError('direct native stock requires one unprofiled fused plan without graph partitions')
        if (type(self.minimum_parallel_rows) is not int or self.minimum_parallel_rows < 1
            or type(self.maximum_workspace_bytes) is not int or self.maximum_workspace_bytes < 1
            or type(self.maximum_state_bytes) is not int or self.maximum_state_bytes < 1):
            raise ValueError('native pair execution limits must be positive integers')
        if self.enabled and not self.build_manifest:
            raise ValueError('enabled native pair execution requires a frozen build manifest')
        if (type(self.root_state_bytes) is not int or not 0 <= self.root_state_bytes < self.maximum_state_bytes
                or type(self.partition_state_bytes) is not int or not 0 <= self.partition_state_bytes <=
                    self.maximum_state_bytes-(self.root_state_bytes or self.maximum_state_bytes//4)
                or type(self.finalization_state_bytes) is not int or not 0 <= self.finalization_state_bytes <= self.maximum_state_bytes):
            raise ValueError('native partition and finalization limits must fit the stock state budget')
        if type(self.partition_graph_bytes) is not int or not 0 <= self.partition_graph_bytes < self.maximum_state_bytes:
            raise ValueError('native partition graph continuation limit must fit the stock state budget')


def current_pair_native_execution():
    return _ACTIVE.get() or PairNativeExecution()


def submit_pair_task(executor, function, *args, **kwargs):
    """每次提交复制任务上下文，线程中的执行开关与资源账本保持一致。"""
    return executor.submit(copy_context().run, function, *args, **kwargs)


def score_workspace_bytes(rows, signature_count, *, production_algorithms=False):
    scratch = 40 if production_algorithms else 0
    return rows * (signature_count * 4 * 8 + len(_FLOAT_INPUTS) * 8 + 2 + scratch) + signature_count*24


@contextmanager
def pair_native_execution(settings):
    if not isinstance(settings, PairNativeExecution):
        raise TypeError('pair native settings must be PairNativeExecution')
    token = _ACTIVE.set(settings)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def _sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


class _Signature(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ('wall', 'events', 'quantity', 'price', 'power',
        'wt', 'wq', 'wp', 'quantity_gate', 'marketability')] + [
        (name, ct.c_int64) for name in ('sequence', 'quantity_source', 'include_price')]


_I = ct.c_int64
_P = ct.c_void_p


class _Amplitude(ct.Structure):
    _fields_ = [(name, _P) for name in ('values', 'offsets', 'maximum', 'minimum')] + [('value_count', _I)]


class _BboVariant(ct.Structure):
    _fields_ = [('aggressive', _Amplitude), ('retreat', _Amplitude), ('best', _P)]


class _StrengthColumn(ct.Structure):
    _fields_ = [(name, _P) for name in ('dense', 'positions', 'values')] + [
        (name, _I) for name in ('count', 'index_width')]


class _ResponseIndexConfig(ct.Structure):
    _fields_ = [(name, _I) for name in ('events', 'rules', 'blocks', 'levels', 'block_size',
        'index_width', 'boundary_start', 'boundary_end', 'evidence_start', 'lookback', 'cache_budget')] + [
        (name, ct.c_double) for name in ('wall_scale', 'event_scale', 'power')] + [
        (name, _P) for name in ('timestamps', 'sequences', 'trigger_offsets', 'trigger_ids',
            'sparse_levels', 'weighted_values', 'strengths')]


class NativePairLibrary:
    def __init__(self, manifest):
        manifest = Path(manifest).resolve(strict=True)
        payload = json.loads(manifest.read_text(encoding='utf-8'))
        if (payload.get('schema_version') != 'formal-pair-native-build-v1' or payload.get('abi') != 1
                or payload.get('flags') != list(FROZEN_FLAGS) or not payload.get('compiler_version')):
            raise ValueError('native pair build contract differs from the frozen configuration')
        library = manifest.parent / payload['library']
        if (library.parent != manifest.parent or library.name != 'libalgobench_pair.so'
                or _sha256(library) != payload['library_sha256']
                or _sha256(NATIVE_SOURCE) != payload['source_sha256']):
            raise ValueError('native pair library or source identity mismatch')
        notices = payload.get('third_party_notices', {})
        if not notices:
            raise ValueError('native pair build is missing third-party license notices')
        for filename, expected in notices.items():
            notice = manifest.parent / filename
            if notice.parent != manifest.parent or _sha256(notice) != expected:
                raise ValueError('native pair third-party notice identity mismatch')
        frozen_math = payload.get('frozen_math')
        headers = payload.get('source_headers', {})
        expected_headers = {'pair_frozen_loop.hpp'}
        if frozen_math:
            expected_headers.add('pair_svml_math.hpp')
            if (frozen_math.get('backend') != 'numpy_svml_avx512' or 'SVML-LICENSE.txt' not in notices
                    or _sha256(NATIVE_SOURCE.with_name('pair_svml_math.cpp')) !=
                    payload.get('additional_sources', {}).get('pair_svml_math.cpp')):
                raise ValueError('native pair frozen math sources or license identity mismatch')
        if (headers or frozen_math) and headers != {
                name: _sha256(NATIVE_SOURCE.with_name(name)) for name in expected_headers}:
            raise ValueError('native pair source header identity mismatch')
        self.identity = dict(schema_version=payload['schema_version'], abi=1,
            source_sha256=payload['source_sha256'], library_sha256=payload['library_sha256'],
            build_manifest_sha256=_sha256(manifest), compiler_version=payload['compiler_version'],
            flags=payload['flags'], third_party_notices=notices)
        self.library = ct.CDLL(str(library))
        price_counts_source = payload.get('additional_sources', {}).get('bbo_price_window_counts.cpp')
        if price_counts_source is not None:
            if price_counts_source != _sha256(NATIVE_SOURCE.with_name('bbo_price_window_counts.cpp')):
                raise ValueError('native BBO price window source identity mismatch')
            self.identity['bbo_price_window_source_sha256'] = price_counts_source
            self.library.pair_bbo_price_window_create.argtypes = [_P, _I]
            self.library.pair_bbo_price_window_create.restype = _P
            self.library.pair_bbo_price_window_query.argtypes = [_P, _I, _P, _P, _P, ct.c_int, _P]
            self.library.pair_bbo_price_window_query.restype = ct.c_int
            self.library.pair_bbo_price_window_destroy.argtypes = [_P]
            self.library.pair_bbo_price_window_destroy.restype = None
        self.bbo_linear_windows = None
        linear_windows_source = payload.get('additional_sources', {}).get('bbo_linear_windows.cpp')
        if linear_windows_source is not None:
            if linear_windows_source != _sha256(NATIVE_SOURCE.with_name('bbo_linear_windows.cpp')):
                raise ValueError('native BBO linear window source identity mismatch')
            self.identity['bbo_linear_windows_source_sha256'] = linear_windows_source
            self.bbo_linear_windows = self.library.pair_bbo_linear_windows
            self.bbo_linear_windows.argtypes = [_I, _I, _I, _P, _P, _P, ct.c_double, ct.c_double,
                                               _P, _P, _P, _P]
            self.bbo_linear_windows.restype = _I
        self.frozen_math_loops = None
        if frozen_math:
            self.identity['frozen_math'] = frozen_math
            loops = self.library.pair_frozen_svml_loops
            loops.argtypes = []
            loops.restype = ct.POINTER(_P)
            self.frozen_math_loops = loops()
            if not self.frozen_math_loops:
                raise RuntimeError('native pair frozen math requires AVX512_SKX and FMA')
        if headers:
            self.identity['source_headers'] = headers
        self.library.pair_engine_abi.restype = _I
        self.library.pair_signature_size.restype = _I
        if self.library.pair_engine_abi() != 1 or self.library.pair_signature_size() != ct.sizeof(_Signature):
            raise ValueError('native pair ABI mismatch')
        self.library.pair_engine_error.restype = ct.c_char_p
        self.library.pair_score_many.argtypes = [_I, _I, ct.POINTER(_Signature), ct.POINTER(_P), _P, _P, _P, _I]
        self.library.pair_score_many_production.argtypes = [_I, _I, ct.POINTER(_Signature), ct.POINTER(_P), _P, _P, _P, _P]
        self.library.pair_local_best.argtypes = [_I, _I, _P, _P, _P, _P, _P, _P, _I]
        self.library.pair_time_window_workload.argtypes = [_I, _P, _I, _P, _I, _P]
        self.library.pair_filter_window.argtypes = [_I] + [_P]*11 + [_I, _I, ct.c_double, _I, _P, _P, _P]
        self.library.pair_bbo_support.argtypes = [_I]*4 + [_P]*8 + [_I] + [ct.c_double]*3 + [_P]*3
        self.library.pair_gate_many.argtypes = [_I, _P, _P, _P, _P, ct.c_double, ct.c_double, _P, _P]
        self.library.pair_gate_many_production.argtypes = self.library.pair_gate_many.argtypes + [_P]
        self.library.pair_f40_candidates.argtypes = [_I]*5 + [_P]*3 + [_I]*2 + [_P]*4
        self.library.pair_range_top_two.argtypes = [_I]*2+[_P]*3+[_I]+[_P]*2
        self.library.pair_sparse_assignment.argtypes = [_I]*3 + [_P]*4
        self.library.pair_group_update.argtypes = [_I]*5 + [_P]*5
        self.library.pair_burst_union.argtypes = [_I]*2 + [_P]*7
        self.library.pair_response_features.argtypes = [_I] + [_P]*6
        self.library.pair_response_time.argtypes = [_I, _P] + [ct.c_double]*3 + [_I]*2 + [_P]
        self.library.pair_response_profiles.argtypes = [_I]*2 + [_P]*3
        self.library.pair_response_group.argtypes = [_I]*5 + [_P]*6
        self.library.pair_response_range.argtypes = [_I]*7 + [_P]*6
        self.library.pair_response_excluding.argtypes = [_I]*4 + [_P]*9
        self.library.pair_bbo_weighted_support.argtypes = [_I]*2 + [_P]*7
        self.library.pair_bbo_range_query.argtypes = [_I]*4 + [ct.c_double] + [_P]*6
        product_ranges = getattr(self.library, 'pair_bbo_product_ranges', None)
        if product_ranges is not None:
            product_ranges.argtypes = [_I] * 3 + [ct.c_double] + [_P] * 7
        components = getattr(self.library, 'pair_bbo_connected_components', None)
        if components is not None:
            components.argtypes = [_I] * 3 + [_P] * 4
        positive_axes = getattr(self.library, 'pair_bbo_positive_axes', None)
        if positive_axes is not None:
            positive_axes.argtypes = [_I] * 3 + [ct.c_double] + [_P] * 9
        self.library.pair_bbo_component_csr.argtypes = [_I] * 3 + [_P] * 8
        self.library.pair_bbo_component_csr.restype = ct.c_int
        single_side_nodes = getattr(self.library, 'pair_bbo_single_side_nodes', None)
        if single_side_nodes is not None:
            single_side_nodes.argtypes = [_I] * 3 + [_P] * 6
        self.library.pair_f40_linear_features.argtypes = [_I]*3 + [_P]*3 + [_I] + [_P]*5
        self.library.pair_bbo_graph_size.restype = _I
        if self.library.pair_bbo_graph_size() != 56:
            raise ValueError('native BBO graph ABI mismatch')
        self.library.pair_bbo_graph_rehash.argtypes = [_P]
        self.library.pair_bbo_graph_edges.argtypes = [_P, _I, _I, _P, _P, _P]
        self.library.pair_bbo_graph_ranges.argtypes = [_P]+[_I]*4+[_P]*7
        covered_ranges = getattr(self.library, 'pair_bbo_graph_covered_ranges_v3', None)
        if covered_ranges is not None:
            covered_ranges.argtypes = [_P]+[_I]*4+[_P]*9
            covered_ranges.restype = ct.c_int
        self.library.pair_bbo_graph_flush.argtypes = [_P]+[_I]*2+[_P]*5
        self.library.pair_bbo_graph_indexed.argtypes = [_P]+[_I]*2+[_P]*5
        self.library.pair_bbo_graph_side_intervals.argtypes = [_P]*8+[_I]*4+[_P]*3
        striped_intervals = getattr(self.library, 'pair_bbo_graph_striped_side_intervals', None)
        if striped_intervals is not None:
            striped_intervals.argtypes = [_P] * 8 + [_I] * 4 + [_P]
            striped_intervals.restype = ct.c_int
        self.library.pair_candidate_stock_size.restype = _I
        if self.library.pair_candidate_stock_size() != 112:
            raise ValueError('native candidate stock ABI mismatch')
        self.library.pair_candidate_create.argtypes = [_P, _P]
        self.library.pair_candidate_destroy.argtypes = [_P]
        self.library.pair_candidate_destroy.restype = None
        self.library.pair_candidate_finished.argtypes = [_P]
        self.library.pair_candidate_finished.restype = _I
        prefix_skips = getattr(self.library, 'pair_candidate_identity_prefix_skips', None)
        if prefix_skips is not None:
            prefix_skips.argtypes = [_P]
            prefix_skips.restype = _I
        self.library.pair_candidate_next.argtypes = [_P, _I]+[_P]*6
        self.library.pair_audit_create.argtypes = [_P, _I, _P, _I, _P, _I, _I, _P]
        self.library.pair_audit_destroy.argtypes = [_P, _P]
        self.library.pair_audit_destroy.restype = None
        self.library.pair_audit_hash_output.argtypes = [_P, _P]
        self.library.pair_audit_hash_output.restype = None
        self.library.pair_audit_retained.argtypes = [_P]
        self.library.pair_audit_retained.restype = _I
        self.library.pair_audit_special_positive.argtypes = [_P]
        self.library.pair_audit_special_positive.restype = _I
        self.library.pair_audit_export.argtypes = [_P]*6
        self.library.pair_audit_histogram_count.argtypes = [_P, _I]
        self.library.pair_audit_histogram_count.restype = _I
        self.library.pair_audit_histogram_export.argtypes = [_P, _I, _P, _P, _P]

        self.library.pair_local_plan_create.argtypes = [_P, _I, _P, _P, _P, _I, _P]
        self.library.pair_local_plan_destroy.argtypes = [_P]
        self.library.pair_local_plan_destroy.restype = None
        for name in ('pair_local_plan_count', 'pair_local_plan_retained'):
            getattr(self.library, name).argtypes = [_P]
            getattr(self.library, name).restype = _I
        self.library.pair_local_plan_advance.argtypes = [_P, _I, _P, _P]
        self.library.pair_local_plan_export.argtypes = [_P]*5
        self.library.pair_plan_create.argtypes = [_P, _I, _P, _P, _P, _I, _P, _I, _P, _I, _P, _I, _P]
        self.library.pair_plan_destroy.argtypes = [_P]
        self.library.pair_plan_destroy.restype = None
        for name in ('pair_plan_count', 'pair_plan_retained'):
            getattr(self.library, name).argtypes = [_P]
            getattr(self.library, name).restype = _I
        self.library.pair_plan_advance.argtypes = [_P, _I, _P, _P]
        self.library.pair_plan_export.argtypes = [_P]*5
        self.library.pair_partition_create.argtypes = [_P, _I, _I, _I, _I, _P]
        self.library.pair_partition_run.argtypes = [_P]
        self.library.pair_partition_stream.argtypes = [_P, _P, _I]
        self.library.pair_partition_advance.argtypes = [_P, _I, _P]
        self.library.pair_partition_flush_bbo.argtypes = [_P, _P]
        for name in ('pair_partition_stream','pair_partition_advance','pair_partition_flush_bbo'):
            getattr(self.library,name).restype = ct.c_int
        self.library.pair_partition_merge.argtypes = [_P, _P, _P, _P]
        self.library.pair_partition_hashes.argtypes = [_P]
        self.library.pair_partition_hashes.restype = _P
        self.library.pair_partition_destroy.argtypes = [_P]
        self.library.pair_partition_destroy.restype = None
        self.library.pair_partition_profile.argtypes = [_P, _P, _P]
        self.library.pair_plan_profile.argtypes = [_P, _I]

        self.library.pair_plan_group_count.argtypes = [_P, _I, _I]
        self.library.pair_plan_group_count.restype = _I
        self.library.pair_plan_group_export.argtypes = [_P, _I, _I, _P, _P]
        self.library.pair_plan_burst_export.argtypes = [_P, _I, _P, _P, _P]
        self.library.pair_plan_transform_count.argtypes = [_P]
        self.library.pair_plan_transform_count.restype = _I
        self.library.pair_plan_transform_export.argtypes = [_P, _P, _P]
        self.library.pair_plan_bind_response.argtypes = [_P, _P, _I]
        self.library.pair_plan_response_count.argtypes = [_P]
        self.library.pair_plan_response_count.restype = _I
        self.library.pair_plan_response_export.argtypes = [_P, _P, _P, _P]
        self.library.pair_plan_bind_bbo.argtypes = [_P, _P, _I]
        exact_bbo = getattr(self.library, 'pair_plan_bind_bbo_frozen_math', None)
        if exact_bbo is not None:
            exact_bbo.argtypes = [_P, _P, _I, _P, _P, _P]
            exact_bbo.restype = ct.c_int
        exact_scoring = getattr(self.library, 'pair_plan_bind_exact_score_math', None)
        if exact_scoring is not None:
            exact_scoring.argtypes = [_P, _P]
            exact_scoring.restype = ct.c_int
        self.library.pair_plan_bbo_info.argtypes = [_P, _I, _P]
        self.library.pair_plan_bbo_work.argtypes = [_P, _I, _P]
        self.library.pair_plan_bbo_best.argtypes = [_P, _I, _P]
        self.library.pair_plan_bbo_graph.argtypes = [_P, _I, _I, _I, _P, _P]
        self.library.pair_plan_bbo_graph_into.argtypes = [_P, _I, _I, _I, _I, _P, _P]
        for name, arguments in (('pair_plan_seal_bbo_graphs', [_P]),
                                ('pair_plan_release_bbo_graph', [_P, _I])):
            function = getattr(self.library, name, None)
            if function is not None:
                function.argtypes = arguments
                function.restype = ct.c_int
        for name, structure in (('pair_response_index_config_size', _ResponseIndexConfig),
                                ('pair_response_strength_size', _StrengthColumn)):
            getattr(self.library, name).restype = _I
            if getattr(self.library, name)() != ct.sizeof(structure):
                raise ValueError('native response index ABI mismatch')
        self.library.pair_response_index_create.argtypes = [ct.POINTER(_ResponseIndexConfig), ct.POINTER(_P)]
        self.library.pair_response_index_destroy.argtypes = [_P]
        self.library.pair_response_index_destroy.restype = None
        self.library.pair_response_index_retained.argtypes = [_P]
        self.library.pair_response_index_retained.restype = _I
        self.library.pair_response_index_query.argtypes = [_P, _I, _I] + [_P]*9
        for name in ('pair_score_many', 'pair_score_many_production', 'pair_gate_many_production',
                     'pair_local_best', 'pair_filter_window', 'pair_bbo_support', 'pair_gate_many',
                     'pair_f40_candidates', 'pair_range_top_two', 'pair_sparse_assignment', 'pair_group_update', 'pair_burst_union',
                     'pair_response_features', 'pair_response_time', 'pair_response_profiles',
                     'pair_response_index_create', 'pair_response_index_query', 'pair_response_group',
                     'pair_bbo_graph_rehash', 'pair_bbo_graph_edges', 'pair_bbo_graph_ranges',
                     'pair_bbo_graph_flush', 'pair_bbo_graph_indexed', 'pair_bbo_graph_side_intervals',
                     'pair_candidate_create', 'pair_candidate_next',
                     'pair_local_plan_create', 'pair_local_plan_advance', 'pair_local_plan_export',
                     'pair_plan_create', 'pair_plan_advance', 'pair_plan_export', 'pair_plan_group_export',
                     'pair_plan_burst_export', 'pair_plan_transform_export', 'pair_plan_bind_response',
                     'pair_plan_response_export', 'pair_plan_bind_bbo', 'pair_plan_bbo_info',
                     'pair_plan_bbo_best', 'pair_plan_bbo_graph', 'pair_plan_bbo_graph_into','pair_plan_bbo_work'):
            getattr(self.library, name).restype = ct.c_int

    def check(self, code):
        if code:
            raise RuntimeError(self.library.pair_engine_error().decode('utf-8'))


@lru_cache(maxsize=4)
def _load_library(path):
    return NativePairLibrary(path)


def current_native_library():
    settings = current_pair_native_execution()
    if not settings.enabled:
        raise RuntimeError('native pair execution is disabled')
    return _load_library(str(Path(settings.build_manifest).resolve(strict=True)))


def _array(values, dtype, rows=None):
    result = np.ascontiguousarray(values, dtype=dtype)
    if result.ndim != 1 or rows is not None and len(result) != rows:
        raise ValueError('native pair columns must be aligned one-dimensional arrays')
    return result


def _pointer(array):
    return _P(array.ctypes.data)


@contextmanager
def _thread_slots(settings, rows, workspace):
    lease = None
    if settings.threads > 1 and rows >= settings.minimum_parallel_rows and settings.ledger is not None:
        # 额外线程借用同一账本；每个槽保守预约一个批工作区。
        lease = settings.ledger.acquire(settings.threads-1, workspace, label='pair-native', allow_fewer=True)
    try:
        yield 1 if lease is None else 1 + lease.slots
    finally:
        if lease is not None:
            lease.release()


def time_window_workload(submitted, cancelled, radius):
    lib = current_native_library()
    submitted = _array(submitted, np.int64)
    cancelled = _array(cancelled, np.int64)
    result = np.empty(len(cancelled), dtype=np.int64)
    lib.check(lib.library.pair_time_window_workload(len(submitted), _pointer(submitted),
        len(cancelled), _pointer(cancelled), radius, _pointer(result)))
    return result


def _signature_parameter(signature):
    sequence = {'both':0, 'cancel_first':1, 'replace_first':2}.get(signature.sequence.removeprefix('seq_'))
    quantity = {'cancelled':0, 'residual':1, 'best_of_cancelled_or_residual':2}.get(signature.quantity_component)
    if sequence is None or quantity is None:
        raise ValueError('native pair signature has an invalid sequence or quantity component')
    if not all(math.isfinite(v) and v > 0 for v in (
            signature.theta_wall_seconds, signature.theta_events, signature.theta_qty, signature.p)):
        raise ValueError('native pair scales and power must be positive and finite')
    if not all(math.isfinite(v) and v >= 0 for v in (signature.w_t, signature.w_q, signature.w_p)):
        raise ValueError('native pair weights must be nonnegative and finite')
    if signature.include_price and (not math.isfinite(signature.theta_price) or signature.theta_price <= 0):
        raise ValueError('native pair price scale must be positive and finite')
    return _Signature(signature.theta_wall_seconds, signature.theta_events, signature.theta_qty,
        signature.theta_price, signature.p, signature.w_t, signature.w_q, signature.w_p,
        signature.quantity_gate_fraction, signature.theta_marketability_ticks or math.nan,
        sequence, quantity, int(signature.include_price))


def score_many(columns, signatures, *, _producer_codes=None):
    """一次读取全部候选，返回 signature × 4 × row 的有界分量数组。"""
    settings, native = current_pair_native_execution(), current_native_library()
    signatures = tuple(signatures)
    rows = len(columns['abs_delta_t_seconds'])
    workspace = score_workspace_bytes(rows, len(signatures), production_algorithms=settings.production_algorithms)
    if workspace > settings.maximum_workspace_bytes:
        raise MemoryError('native pair score workspace exceeds the configured bound')
    arrays = [_array(columns[name], np.float64, rows) for name in _FLOAT_INPUTS]
    if _producer_codes is None:
        sequence_names = np.asarray(columns['sequence_mode'])
        if len(sequence_names) != rows or np.any(~np.isin(sequence_names, ('cancel_first', 'replace_first'))):
            raise ValueError('native pair score has an invalid sequence lane')
        sequence = _array(np.where(sequence_names == 'cancel_first', 1, 2), np.int8, rows)
        lane_names = np.asarray(columns['price_gate_lane'])
        if len(lane_names) != rows or np.any(~np.isin(lane_names, ('limit_tick', 'special_or_marketable'))):
            raise ValueError('native pair score has an invalid price lane')
        lane = _array(np.where(lane_names == 'limit_tick', 1, 2), np.int8, rows)
    else:
        if not settings.production_algorithms or len(_producer_codes) != 2:
            raise ValueError('producer score codes require a production sequence and price lane')
        sequence, lane = (np.asarray(value) for value in _producer_codes)
        if any(value.dtype != np.int8 or value.shape != (rows,) or not value.flags.c_contiguous
                or value.flags.writeable or np.any((value < 1) | (value > 2)) for value in (sequence, lane)):
            raise ValueError('producer score codes must be read-only int8 lanes on the batch row axis')
    parameters = []
    for signature in signatures:
        parameter = _signature_parameter(signature)
        selected = np.ones(rows, dtype=bool) if parameter.sequence == 0 else sequence == parameter.sequence
        if signature.include_price:
            limit, special = selected & (lane == 1), selected & (lane == 2)
            if np.any(limit & (~np.isfinite(arrays[5]) | (arrays[5] < 0))):
                raise ValueError('native pair limit distance must be finite and nonnegative')
            if np.any(special & (~np.isfinite(arrays[6]) | (arrays[6] <= 0) | (arrays[6] > 1)
                                | ~np.isfinite(arrays[7]) | (arrays[7] < 0))):
                raise ValueError('native pair special lane must have observable marketability and gap')
            if special.any() and (signature.theta_marketability_ticks is None
                or not math.isfinite(signature.theta_marketability_ticks) or signature.theta_marketability_ticks <= 0):
                raise ValueError('native pair special lane requires a positive marketability scale')
        parameters.append(parameter)
    output = np.empty((len(signatures), 4, rows), dtype=np.float64)
    pointers = (_P * len(arrays))(*[_pointer(array) for array in arrays])
    parameter_array = (_Signature * len(parameters))(*parameters)
    with _thread_slots(settings, rows, workspace) as threads:
        arguments = (rows, len(parameters), parameter_array, pointers,
            _pointer(lane), _pointer(sequence), _pointer(output))
        if settings.production_algorithms:
            from .formal_pair_native_batch import numpy_math_loops
            loops, capsules = numpy_math_loops()
            native.check(native.library.pair_score_many_production(*arguments, loops))
        else:
            native.check(native.library.pair_score_many(*arguments, threads))
    output.flags.writeable = False
    return {signature: dict(zip(_COMPONENTS, output[i])) for i, signature in enumerate(signatures)}


def local_best_offsets(anchors, scores, times, sequences, ids, *, prefer_last_exact_tie=False):
    native = current_native_library()
    anchor = _array(anchors, np.int64)
    rows = len(anchor)
    arrays = [_array(value, dtype, rows) for value, dtype in
              ((scores, np.float64), (times, np.float64), (sequences, np.int64), (ids, np.int64))]
    # 紧凑编码避免稀疏的大锚号造成巨额分配。
    if not rows or np.all(anchor[1:] >= anchor[:-1]):
        dense = np.cumsum(np.r_[0, anchor[1:] != anchor[:-1]], dtype=np.int64) if rows else np.empty(0, np.int64)
    else:
        _, dense = np.unique(anchor, return_inverse=True)
        dense = _array(dense, np.int64)
    count = 0 if not rows else int(dense.max()) + 1
    if (rows + count) * 8 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native pair local best workspace exceeds the configured bound')
    output = np.empty(count, dtype=np.int64)
    native.check(native.library.pair_local_best(rows, count, _pointer(dense),
        *[_pointer(a) for a in arrays], _pointer(output), int(prefer_last_exact_tie)))
    return output[output >= 0]


def filter_window(starts, stops, axis, positions, old_positions, ids, sequences,
                  timestamps, quantity, cancelled, residual, cursor, offset, limit, bound):
    native = current_native_library()
    starts = _array(starts, np.int64)
    integers = [starts, _array(stops, np.int64, len(starts)), _array(axis, np.int64),
        _array(positions, np.int64, len(starts)), _array(old_positions, np.int64),
        _array(ids, np.int64), _array(sequences, np.int64), _array(timestamps, np.int64)]
    order_count, cancel_count = len(integers[5]), len(integers[4])
    if (len(integers[6]) != order_count or len(integers[7]) != order_count
        or np.any(starts < 0) or np.any(integers[1] < starts) or np.any(integers[1] > len(integers[2]))
        or np.any(integers[2] < 0) or np.any(integers[2] >= order_count)
        or np.any(integers[3] < 0) or np.any(integers[3] >= cancel_count)
        or np.any(integers[4] < 0) or np.any(integers[4] >= order_count)):
        raise ValueError('native pair window indices are outside their input axes')
    floats = [_array(quantity, np.float64, order_count), _array(cancelled, np.float64, cancel_count),
              _array(residual, np.float64, cancel_count)]
    if type(bound) is not int or bound < 1 or bound * 16 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native pair window workspace exceeds the configured bound')
    left, right = np.empty(bound, np.int64), np.empty(bound, np.int64)
    state = np.empty(6, np.int64)
    native.check(native.library.pair_filter_window(len(starts), *[_pointer(a) for a in integers],
        *[_pointer(a) for a in floats], cursor, offset, limit, bound,
        _pointer(left), _pointer(right), _pointer(state)))
    count, new_cursor, new_offset, basic, unknown, distant = map(int, state)
    return left[:count], right[:count], new_cursor, new_offset, basic, unknown, distant


def reduce_bbo_support(collectors, actions, edge, event, amplitudes):
    """一次遍历完成 BBO 资格、响应核和各变体最大值/严格正计数。"""
    native = current_native_library()
    first = collectors[0]
    edge = _array(edge, np.int64)
    event = _array(event, np.int64, len(edge))
    groups, events = len(actions['buy']), len(first.ts)
    workspace = len(edge)*16 + events*(49 + 16*len(collectors)) + groups*(57 + 48*len(collectors))
    workspace += sum(len(pair[kind][0])*8 for pair in amplitudes for kind in (0, 1))
    if workspace > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native BBO workspace exceeds the configured bound')
    keep = [edge, event]
    def pointers(values):
        keep.extend(values)
        result = (_P * len(values))(*[_pointer(a) for a in values])
        keep.append(result)
        return result
    event_i = pointers([_array(getattr(first, name), np.int64, events) for name in ('ts', 'seq')])
    event_f = pointers([_array(getattr(first, name), np.float64, events) for name in ('bid', 'ask', 'delta', 'strength')])
    changed = _array(first.bid_changed, np.uint8, events)
    action_i = pointers([_array(actions[name], np.int64, groups) for name in ('submit_ts', 'terminal_ts', 'action_seq', 'action_ts')])
    action_f = pointers([_array(actions[name], np.float64, groups) for name in ('old_price', 'submit_seq', 'terminal_seq')])
    buy = _array(actions['buy'], np.uint8, groups)
    params = first.params
    if not all(math.isfinite(x) and x > 0 for x in (params.theta_wall_seconds, params.theta_events, params.p)):
        raise ValueError('native BBO scales and power must be positive and finite')
    if len(amplitudes) != len(collectors):
        raise ValueError('native BBO variants must have one amplitude pair per collector')
    states = []
    for collector, pair in zip(collectors, amplitudes):
        if collector.own != first.own or collector.best.shape != (2, events):
            raise ValueError('native BBO variants must use the same event side and axis')
        best = collector.best
        if best.dtype != np.float64 or not best.flags.c_contiguous or not best.flags.writeable:
            raise ValueError('native BBO best state must be writable contiguous float64')
        native_amplitudes = []
        for values, offsets, maximum, minimum in pair:
            arrays = [_array(values, np.float64), _array(offsets, np.int64, groups+1),
                      _array(maximum, np.float64, groups), _array(minimum, np.float64, groups)]
            if (arrays[1][0] != 0 or np.any(arrays[1][1:] < arrays[1][:-1])
                    or len(arrays[0]) and arrays[1][-1] > len(arrays[0])):
                raise ValueError('native BBO amplitude CSR offsets are outside values')
            keep.extend(arrays)
            native_amplitudes.append(_Amplitude(*[_pointer(a) for a in arrays], len(arrays[0])))
        if len(native_amplitudes) != 2:
            raise ValueError('native BBO requires aggressive and retreat amplitude groups')
        states.append(_BboVariant(*native_amplitudes, _pointer(best)))
    state = (_BboVariant * len(states))(*states)
    positive, eligible = np.empty(len(states), np.int64), np.empty(1, np.int64)
    native.check(native.library.pair_bbo_support(len(edge), events, groups, len(states), _pointer(edge), _pointer(event),
        event_i, event_f, _pointer(changed), action_i, action_f, _pointer(buy), int(first.own),
        params.theta_wall_seconds, params.theta_events, params.p, ct.byref(state), _pointer(positive), _pointer(eligible)))
    return positive, int(eligible[0])


def gate_many(values, side, old_kind, new_kind, *, quantity_fraction, price_limit):
    native = current_native_library()
    rows = len(side)
    settings = current_pair_native_execution()
    if rows * (7*8 + 3 + 5*8 + 4 + (16 if settings.production_algorithms else 0)) > settings.maximum_workspace_bytes:
        raise MemoryError('native pair gate workspace exceeds the configured bound')
    floats = [_array(value, np.float64, rows) for value in values]
    if len(floats) != 7:
        raise ValueError('native pair gates require seven aligned numeric columns')
    side, old_kind, new_kind = [_array(value, np.int8, rows) for value in (side, old_kind, new_kind)]
    pointers = (_P * 7)(*[_pointer(a) for a in floats])
    output, flags = np.empty((5, rows), np.float64), np.empty(rows, np.uint32)
    arguments = (rows, pointers, _pointer(side), _pointer(old_kind), _pointer(new_kind),
        -1. if quantity_fraction is None else quantity_fraction, -1. if price_limit is None else price_limit,
        _pointer(output), _pointer(flags))
    if settings.production_algorithms:
        from .formal_pair_native_batch import numpy_math_loops
        loops, capsules = numpy_math_loops()
        native.check(native.library.pair_gate_many_production(*arguments, loops))
    else:
        native.check(native.library.pair_gate_many(*arguments))
    return output, flags


def sparse_assignment(first, columns, costs, nr, nc):
    native = current_native_library()
    first, columns, costs = _array(first, np.int64, nr+1), _array(columns, np.int64), _array(costs, np.float64)
    if len(costs) != len(columns):
        raise ValueError('assignment edge columns and costs have different lengths')
    # 大图增广可能维护距离堆及列在堆中的位置。
    column_bytes = 80 if nc >= 4096 else 64
    workspace = column_bytes*nc + 8*nr + first.nbytes + columns.nbytes + costs.nbytes
    if workspace > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError(f'native assignment workspace needs {workspace} bytes; '
            f'configured bound is {current_pair_native_execution().maximum_workspace_bytes} bytes')
    result = np.empty(nr, np.int64)
    code = native.library.pair_sparse_assignment(nr, nc, len(costs), _pointer(first),
        _pointer(columns), _pointer(costs), _pointer(result))
    if code:
        raise ValueError(native.library.pair_engine_error().decode('utf-8'))
    return result


def group_update(group_positions, cancel_ids, cancel_sequences, cancel_timestamps,
        replacement_ids, replacement_sequences, cancel_quantities, replacement_quantities,
        delta_times, delta_events, time_similarities, price_similarities, ordinal_start,
        counts, state_integers, state_floats, maximum, merge_mode):
    native = current_native_library()
    rows = len(group_positions)
    integers = [_array(v, np.int64, rows) for v in (group_positions, cancel_ids,
        cancel_sequences, cancel_timestamps, replacement_ids, replacement_sequences)]
    floats = [_array(v, np.float64, rows) for v in (cancel_quantities, replacement_quantities,
        delta_times, delta_events, time_similarities, price_similarities)]
    if (counts.dtype != np.int8 or counts.ndim != 1 or maximum < 1 or maximum > 127
        or state_integers.shape != (len(counts), maximum, 6)
        or state_floats.shape != state_integers.shape or state_integers.dtype != np.int64
        or state_floats.dtype != np.float64 or any(not a.flags.c_contiguous or not a.flags.writeable
            for a in (counts, state_integers, state_floats))):
        raise ValueError('native bounded group state must be aligned writable arrays')
    if rows*96 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native bounded group workspace exceeds the configured bound')
    ip = (_P*6)(*[_pointer(a) for a in integers])
    fp = (_P*6)(*[_pointer(a) for a in floats])
    native.check(native.library.pair_group_update(rows, len(counts), maximum, ordinal_start,
        int(merge_mode), ip, fp, _pointer(counts), _pointer(state_integers), _pointer(state_floats)))


def burst_union(parent, first_seen, time_count, time_log_sum, time_zero, time_invalid,
        price_count, price_log_sum, price_zero, price_invalid, cancel_nodes,
        replacement_nodes, time_similarity, price_similarity):
    native = current_native_library()
    capacity, rows = len(parent), len(cancel_nodes)
    integers = [parent, first_seen, time_count, price_count]
    floats = [time_log_sum, price_log_sum]
    flags = [time_zero, time_invalid, price_zero, price_invalid]
    for arrays, dtype in ((integers, np.int64), (floats, np.float64), (flags, np.bool_)):
        if any(a.shape != (capacity,) or a.dtype != dtype or not a.flags.c_contiguous
                or not a.flags.writeable for a in arrays):
            raise ValueError('native burst state must be aligned writable arrays')
    if rows*32 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native burst workspace exceeds the configured bound')
    edges = [_array(a, dtype, rows) for a, dtype in ((cancel_nodes, np.int64),
        (replacement_nodes, np.int64), (time_similarity, np.float64), (price_similarity, np.float64))]
    ip = (_P*4)(*[_pointer(a) for a in integers])
    fp = (_P*2)(*[_pointer(a) for a in floats])
    bp = (_P*4)(*[_pointer(a) for a in flags])
    native.check(native.library.pair_burst_union(rows, capacity, ip, fp, bp, *[_pointer(a) for a in edges]))


def response_features(wall, events, quantity, remaining, directed, old_price, new_price,
        bbo, buy, market, theta_wall, theta_events, theta_qty, theta_price, theta_market):
    native = current_native_library()
    rows = len(wall)
    if rows*109 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native response feature workspace exceeds the configured bound')
    arrays = [_array(a, np.float64, rows) for a in (wall, events, quantity, remaining,
        directed, old_price, new_price, bbo)]
    buy, market = _array(buy, np.uint8, rows), _array(market, np.uint8, rows)
    p = np.array((theta_wall, theta_events, theta_qty, theta_price, theta_market), np.float64)
    values, reasons = np.empty((5, rows)), np.empty((3, rows), np.uint8)
    pointers = (_P*8)(*[_pointer(a) for a in arrays])
    native.check(native.library.pair_response_features(rows, pointers, _pointer(buy),
        _pointer(market), _pointer(p), _pointer(values), _pointer(reasons)))
    return values, reasons


def response_time(shocks_ns, actions_ns, shocks_seq, actions_seq,
        wall_scale, event_scale, power, boundary_start, boundary_end):
    native = current_native_library()
    rows = len(shocks_ns)
    if rows*40 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native response time workspace exceeds the configured bound')
    arrays = [_array(a, np.int64, rows) for a in (shocks_ns, actions_ns, shocks_seq, actions_seq)]
    pointers = (_P*4)(*[_pointer(a) for a in arrays])
    result = np.empty(rows)
    native.check(native.library.pair_response_time(rows, pointers, wall_scale, event_scale,
        power, boundary_start, boundary_end, _pointer(result)))
    return result


def response_profiles(directed, old_quantity, new_quantity, old_ahead, new_ahead, signatures):
    native = current_native_library()
    signatures = tuple(signatures)
    keys = tuple(dict.fromkeys((s.c_price, s.c_quantity_reduction, s.c_queue_improvement) for s in signatures))
    rows = len(directed)
    if rows*(40+len(keys)*24) > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native response profile workspace exceeds the configured bound')
    arrays = [_array(a, np.float64, rows) for a in (directed, old_quantity, new_quantity, old_ahead, new_ahead)]
    parameters = np.asarray(keys, np.float64)
    pointers = (_P*5)(*[_pointer(a) for a in arrays])
    result = np.empty((len(keys), 3, rows))
    native.check(native.library.pair_response_profiles(rows, len(keys), pointers,
        _pointer(parameters), _pointer(result)))
    by_key = {key:tuple(result[i]) for i, key in enumerate(keys)}
    return {s:by_key[(s.c_price, s.c_quantity_reduction, s.c_queue_improvement)] for s in signatures}


def response_group_scores(raw0, seq0, winner0, consistency0, kind0,
        raw1, seq1, winner1, consistency1, kind1, rules, no_shock):
    native = current_native_library()
    rows = len(raw0)
    if rows*93 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native response group workspace exceeds the configured bound')
    floating = [_array(a, np.float64, rows) for a in (raw0, raw1, consistency0, consistency1)]
    integer = [_array(a, np.int64, rows) for a in (seq0, seq1, winner0, winner1)]
    output = np.empty((2, rows))
    sequences, kinds, zero = np.empty(rows, np.int64), np.empty(rows, np.int32), np.empty(rows, bool)
    fp = (_P*4)(*[_pointer(a) for a in floating])
    ip = (_P*4)(*[_pointer(a) for a in integer])
    op = (_P*2)(*[_pointer(a) for a in output])
    native.check(native.library.pair_response_group(rows, rules, kind0, kind1, no_shock,
        fp, ip, op, _pointer(sequences), _pointer(kinds), _pointer(zero)))
    return zero, output[0], output[1], sequences, kinds


def range_top_two_edges(starts, stops, priorities, point_count):
    if type(point_count) is not int or point_count < 0:
        raise ValueError('native F42 point count must be a nonnegative integer')
    starts = _array(starts, np.int64)
    stops, priorities = _array(stops, np.int64, len(starts)), _array(priorities, np.float64, len(starts))
    if np.any(starts < 0) or np.any(starts > point_count) or np.any(stops < 0) or np.any(stops > point_count):
        raise ValueError('native F42 intervals are outside the point axis')
    size = 1 << (max(point_count, 1)-1).bit_length()
    budget = current_pair_native_execution().maximum_workspace_bytes
    if size*64+point_count*16+len(starts)*24 > budget:
        raise MemoryError('native F42 interval tree exceeds workspace budget')
    first, second = np.empty(point_count, np.int64), np.empty(point_count, np.int64)
    native = current_native_library()
    native.check(native.library.pair_range_top_two(len(starts), point_count, _pointer(starts), _pointer(stops),
        _pointer(priorities), budget, _pointer(first), _pointer(second)))
    return first, second


class NativeResponseIndex:
    """借用现有逐股 RMQ buffer，缓存有固定容量且不保存被排除的赢家。"""

    def __init__(self, response, kernel, weighted_values, sparse_levels, *, cache_budget):
        self.native = current_native_library()
        settings = current_pair_native_execution()
        if type(cache_budget) is not int or not 0 <= cache_budget <= settings.maximum_workspace_bytes//4:
            raise MemoryError('native response cache exceeds the configured bound')
        self._keep = []

        def borrow(values, dtype, shape):
            array = np.asarray(values)
            if array.dtype != np.dtype(dtype) or array.shape != shape or not array.flags.c_contiguous:
                raise ValueError('native response index requires typed contiguous immutable input axes')
            self._keep.append(array)
            return _pointer(array)

        events = int(response.event_count)
        rules = len(response.block_index.rule_columns)
        blocks = (events+response.block_index.block_size-1)//response.block_index.block_size
        count = max(blocks.bit_length(), 1) if blocks else 0
        if (weighted_values is None) != (sparse_levels is None):
            raise ValueError('native weighted response index requires both value and sparse axes')
        weighted = weighted_values is not None
        if weighted:
            levels = np.asarray(sparse_levels)
            if levels.dtype not in (np.dtype('int32'), np.dtype('int64')) or levels.ndim != 4:
                raise ValueError('native response sparse index has invalid storage')
            if levels.shape != (count, 2, rules, blocks):
                raise ValueError('native response sparse index has invalid shape')
            if np.any(levels < -1) or np.any(levels >= events):
                raise ValueError('native response sparse winners are outside event axis')
        descriptors = []
        for column in response.block_index.rule_columns:
            strength = response.strengths[column]
            if strength.logical_length != 2*events:
                raise ValueError('native response strength length differs from event axis')
            if strength.dense is not None:
                descriptors.append(_StrengthColumn(borrow(strength.dense, np.float64, (2*events,)), None, None, 0, 8))
            else:
                positions, values = strength.sparse_positions, strength.sparse_values
                if positions.dtype not in (np.dtype('int32'), np.dtype('int64')):
                    raise ValueError('native response sparse strength index has invalid dtype')
                if (np.any(positions < 0) or np.any(positions >= 2*events)
                    or np.any(positions[1:] <= positions[:-1])):
                    raise ValueError('native response sparse strength positions are outside ordered axis')
                descriptors.append(_StrengthColumn(None, borrow(positions, positions.dtype, (len(positions),)),
                    borrow(values, np.float64, (len(positions),)), len(positions), positions.dtype.itemsize))
        descriptor_array = (_StrengthColumn*rules)(*descriptors)
        self._keep.append(descriptor_array)
        timestamps = response.shock_timestamps.view(np.int64)
        sequences = response.shock_sequences
        offsets = response.trigger_offsets
        if weighted and (kernel.p != 1 or np.any(timestamps%1000 != 0)):
            raise ValueError('native weighted response index requires p=1 and microsecond shock timestamps')
        if (len(offsets) != events+1 or offsets[0] != 0 or np.any(offsets[1:] < offsets[:-1])
            or offsets[-1] != len(response.trigger_order_ids)
            or np.any(timestamps[1:] < timestamps[:-1]) or np.any(sequences[1:] < sequences[:-1])):
            raise ValueError('native response index axes or trigger CSR are invalid')
        config = _ResponseIndexConfig(events, rules, blocks, count, response.block_index.block_size,
            levels.dtype.itemsize if weighted else 8, response.kernel_boundary_start_ts_ns, response.kernel_boundary_end_ts_ns,
            response.evidence_start_ts_ns, round(response.response_lookback_seconds*1_000_000_000), cache_budget,
            kernel.theta_wall_seconds, kernel.theta_events, kernel.p,
            borrow(timestamps, np.int64, (events,)), borrow(sequences, np.int64, (events,)),
            borrow(offsets, np.int64, (events+1,)),
            borrow(response.trigger_order_ids, np.int64, (len(response.trigger_order_ids),)),
            borrow(levels, levels.dtype, (count, 2, rules, blocks)) if weighted else None,
            borrow(weighted_values, np.float64, (2, rules, events)) if weighted else None, ct.cast(descriptor_array, _P))
        self._handle = _P()
        self._borrowers = 0
        self.native.check(self.native.library.pair_response_index_create(ct.byref(config), ct.byref(self._handle)))
        self._release = weakref.finalize(self, self.native.library.pair_response_index_destroy, self._handle)

    def close(self):
        if self._borrowers:
            raise RuntimeError('native response index is leased to a reducer')
        self._release()
        self._keep.clear()

    def retained_bytes(self):
        return self.native.library.pair_response_index_retained(self._handle) if self._release.alive else 0

    def query(self, timestamps, sequences, sides, cancel_ids, replacement_ids, rules, active=None):
        if not self._release.alive:
            raise RuntimeError('native response index is closed')
        rows = len(timestamps)
        rules = _array(rules, np.int64)
        if rows*(50+24*len(rules))+rules.nbytes > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native response query workspace exceeds the configured bound')
        arrays = [_array(a, np.int64, rows) for a in (timestamps, sequences, cancel_ids, replacement_ids)]
        side = _array(sides, np.int8, rows)
        if np.any((side < 0) | (side > 1)):
            raise ValueError('native response query has invalid side')
        mask = np.ones(rows, np.uint8) if active is None else _array(active, np.uint8, rows)
        pointers = (_P*4)(*[_pointer(a) for a in arrays])
        bounds = np.empty((2, rows), np.int64)
        raw = np.empty((len(rules), rows))
        winners = np.empty((len(rules), rows), np.int64)
        shock_sequences = np.empty_like(winners)
        counters = np.empty(3, np.int64)
        self.native.check(self.native.library.pair_response_index_query(self._handle, rows, len(rules), pointers,
            _pointer(side), _pointer(mask), _pointer(rules), _pointer(bounds), _pointer(raw),
            _pointer(winners), _pointer(shock_sequences), _pointer(counters)))
        return bounds[0], bounds[1], raw, shock_sequences, winners, counters
