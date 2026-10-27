"""Prepare existing numeric kernels once inside the business forkserver."""

import os
import json
import gc
from .formal_worker_memory import freeze_shared_runtime
from time import perf_counter
import numpy as np

from .event_prestate_accel import prepare_event_prestate_kernel
from .formal_lifecycle_accel import prepare_lifecycle_kernel
from .formal_f40_candidates import prepare_f40_candidate_kernel
from .formal_response_templates import prewarm_response_factor_bank_kernel
from .formal_response_actions import prepare_response_action_kernel
from .formal_bbo_response_features import prepare_bbo_response_kernel
from .formal_pair_counts import prepare_pair_count_kernel
from .formal_numeric_cell_hash import prepare_numeric_cell_hash_kernel
from .formal_lifecycle_identity import prepare_lifecycle_identity_kernel
from .formal_response_batch_arrays import prepare_response_batch_array_kernel
from .formal_primitives import exponential_array_exact
from .formal_bbo_matching import (
    _edge_winner_positions, _packed_edge_winner_positions, _product_ranges,
    _eligible_response_pairs, _update_response_best,
    BboEdgeAccumulator,
    prepare_bbo_node_kernel,
)
from .formal_response_audit import _any_triggered
from .formal_bbo_range_index import BboRangeIndex
from .formal_bbo_interval import BboIntervalAccumulator
from .formal_numeric_hash import ConstantObjectArray, combined_array_hashes, hash_array
from .formal_sparse_assignment import _rectangular_assignment
from .formal_structural_calibration import _f40_eligible_pairs
from .formal_f40_streaming import (
    candidate_margin_arrays, _top_two_edges, _count_edges, _roots, _fill_edges, _objective_data,
)

started = perf_counter()
prepare_event_prestate_kernel()
prepare_lifecycle_kernel()
prepare_f40_candidate_kernel()
prepare_response_action_kernel()
prepare_bbo_node_kernel()
prepare_bbo_response_kernel()
prepare_pair_count_kernel()
prepare_numeric_cell_hash_kernel()
prepare_lifecycle_identity_kernel()
prepare_response_batch_array_kernel()
book_seconds = perf_counter() - started
prewarm_response_factor_bank_kernel()
exponential_array_exact(np.zeros(1, dtype=np.float64))
integer = np.zeros(1, dtype=np.int64)
boolean = np.zeros(1, dtype=np.bool_)
floating = np.zeros(1, dtype=np.float64)
_f40_eligible_pairs(integer, integer, floating, floating, floating, floating,
    integer, floating, floating, 1., 1., 1., np.inf, np.inf, 0.)
accumulator = BboEdgeAccumulator()
interval_accumulator = BboIntervalAccumulator(integer.copy(), integer.copy(),
    np.ones(1, dtype=np.int64), np.ones(1, dtype=np.int8))
edge_keys = np.zeros(17, dtype=np.int64)
accumulator.append(edge_keys, edge_keys, edge_keys, np.ones(17), edge_keys, edge_keys, edge_keys, edge_keys, edge_keys)
range_inputs = dict(positions=integer, buy=boolean, new_id=integer, action_ts=integer,
    action_seq=integer, old_id=integer, new_ts=integer, new_seq=integer)
range_index = BboRangeIndex.build(np.ones(1), np.array([0, 1], dtype=np.int64), integer,
    np.ones(1, dtype=np.int64), integer)
for readonly in (False, True):
    order_ids = integer.copy()
    order_ids.setflags(write=not readonly)
    range_inputs.update(old_id=order_ids, new_id=order_ids)
    accumulator.append_ranges(integer, np.ones(1, dtype=np.int64), integer,
        np.ones(1), np.ones(1), integer, range_inputs)
    accumulator.append_event_ranges(integer, np.ones(1, dtype=np.int64), integer,
        np.ones(1), np.ones(1), integer, range_inputs)
    accumulator.append_indexed_event_ranges(integer, np.ones(1, dtype=np.int64), integer,
        np.ones(1), integer, range_index, range_inputs, 0.)
    interval_accumulator.append_ranges(integer, np.ones(1, dtype=np.int64), integer,
        np.ones(1), np.ones(1), integer, range_inputs)
del range_inputs, order_ids, range_index
del accumulator, interval_accumulator, edge_keys
_eligible_response_pairs(integer, integer, boolean, floating, floating, integer, integer, True,
    boolean, floating, floating, integer, integer, floating, integer)
_update_response_best(np.zeros((2, 1)), boolean, integer, integer, floating)
_edge_winner_positions(np.zeros(1, dtype=np.int8), integer, integer,
    np.ones(1, dtype=np.float64), integer, integer, integer, integer, integer)
_product_ranges(np.ones(1), np.array([0, 1], dtype=np.int64), integer, np.ones(1), 0.)
_packed_edge_winner_positions(integer, np.ones(1), integer, integer, integer, integer, integer)
_packed_edge_winner_positions(integer, np.ones(1), integer, integer, integer, integer, integer,
    positions=(integer, integer, integer))
readonly_order_ids = integer.copy()
readonly_order_ids.setflags(write=False)
_packed_edge_winner_positions(integer, np.ones(1), integer, integer, integer, integer, readonly_order_ids,
    positions=(integer, integer, integer))
offsets = np.array([0, 0], dtype=np.int32)
triggers = np.empty(0, dtype=np.int64)
offsets.setflags(write=False)
triggers.setflags(write=False)
_any_triggered(integer, integer, offsets, triggers)
_top_two_edges(integer, integer, np.ones(1), *candidate_margin_arrays(1, 1))
parent = np.arange(2, dtype=np.int64)
_count_edges(integer, integer, np.zeros(1, dtype=np.int64), np.zeros(1, dtype=np.int64), parent, 1)
_roots(parent)
for dtype in (np.int32, np.int64):
    endpoint = np.zeros(1, dtype=dtype)
    _count_edges(endpoint, endpoint, integer.copy(), integer.copy(), np.arange(2, dtype=np.int64), 1)
    _top_two_edges(endpoint, endpoint, np.ones(1), *candidate_margin_arrays(1, 1))
    _fill_edges(endpoint, endpoint, np.ones(1), integer, integer, integer.copy(),
        np.ones(1, dtype=dtype), np.empty(1, dtype=dtype), np.empty(1))
    endpoint.setflags(write=False)
    read_weights = np.ones(1)
    read_weights.setflags(write=False)
    _count_edges(endpoint, endpoint, integer.copy(), integer.copy(), np.arange(2, dtype=np.int64), 1)
    _top_two_edges(endpoint, endpoint, read_weights, *candidate_margin_arrays(1, 1))
    _fill_edges(endpoint, endpoint, read_weights, integer, integer, integer.copy(),
        np.ones(1, dtype=dtype), np.empty(1, dtype=dtype), np.empty(1))
    indptr = np.array([0, 1], dtype=dtype)
    indices = np.zeros(1, dtype=dtype)
    weights = np.ones(1)
    _fill_edges(integer, integer, weights, integer, integer, indptr[:1].copy(), indptr[1:], indices, weights.copy())
    _objective_data(indptr, indices, weights, 1, .1, np.array([0, 2], dtype=dtype),
        np.empty(2, dtype=dtype), np.empty(2))
    _rectangular_assignment(np.array([0, 2], dtype=dtype), np.array([0, 1], dtype=dtype),
        np.array([-1., -np.nextafter(0., 1.)]), 1, 2)
hash_started = perf_counter()
for width in (1, 2, 4, 8):
    for readonly in (False, True):
        hash_values = np.arange(2, dtype="u" + str(width))
        hash_values.setflags(write=not readonly)
        hash_array(hash_values)
        combined_array_hashes(iter((hash_values, ConstantObjectArray("B", 2),
            np.array(["B", "S"], dtype=object))), 3)
del hash_values
numeric_hash_seconds = perf_counter() - hash_started
parameter_started = perf_counter()
parameter_preload = None
if os.environ.get('SIRUI_RAW_BANK_PARAMETER_PRELOAD'):
    import hashlib
    from pathlib import Path
    from .formal_engine import load_yaml_document
    from .formal_runtime_corrected344 import RUNTIME_SCHEMAS, validate_runtime_parameters_corrected344
    from .formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    from .formal_evaluation_specs import default_factor_window_spec
    parameter_preload = json.loads(os.environ['SIRUI_RAW_BANK_PARAMETER_PRELOAD'])
    parameter_path = Path(parameter_preload['path'])
    if hashlib.sha256(parameter_path.read_bytes()).hexdigest() != parameter_preload['file_sha256']:
        raise ValueError('forkserver frozen parameter SHA-256 differs')
    parameter_document = load_yaml_document(parameter_path)
    if parameter_document.get('schema_version') in RUNTIME_SCHEMAS:
        validate_runtime_parameters_corrected344(parameter_document)
        validate_runtime_parameters_corrected344(parameter_document, window_spec=default_factor_window_spec())
        manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
        from .formal_model328_manifest import load_feature_registry
        load_feature_registry(CURRENT_METHOD_SCOPE)
        from .formal_stock_score_matrix import cluster_score_matrix, switching_scores
        cluster_fixture = np.ones((2, 7), dtype=np.float64)
        for order in ('C', 'F'):
            cluster_score_matrix(np.array(cluster_fixture, order=order), 1.)
        switching_scores(np.array([0, 1], dtype=np.int64), np.ones(1), np.ones(1),
            np.ones(1), np.ones(1), 1., 1.)
    if hashlib.sha256(parameter_path.read_bytes()).hexdigest() != parameter_preload['file_sha256']:
        raise ValueError('forkserver frozen parameter changed during preparation')
    del parameter_document
parameter_seconds = perf_counter() - parameter_started
freeze_started = perf_counter()
# 此模块只由业务 forkserver 预载，此时尚无股票任务数据。
# 冻结常驻模块和已编译内核，子进程仍正常回收之后创建的业务对象。
freeze_profile = freeze_shared_runtime()
startup_profile = dict(prepared_pid=os.getpid(), book_seconds=book_seconds,
    numeric_hash_seconds=numeric_hash_seconds,
    parameter_preload=parameter_preload, parameter_seconds=parameter_seconds,
    **freeze_profile,
    preparation_seconds=perf_counter()-started, started_monotonic=started,
    finished_monotonic=perf_counter())
print("[raw-bank][kernel-startup] " + json.dumps(startup_profile), flush=True)
