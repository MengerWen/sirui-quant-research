"""SSE execution workload measured on public orders and cancel clocks."""
from dataclasses import dataclass
from dataclasses import replace
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import numpy as np

from .formal_parallel_production_pairs import estimate_candidate_pairs
from .formal_pair_native import PairNativeExecution,NativePairLibrary,pair_native_execution

_ACTIVE=ContextVar('sse_pair_dispatch',default=None)
_STOCK_STREAM=ContextVar('sse_frozen_stock_stream',default=None)
STOCK_STREAM_MAX_INPUT_ROWS=24_000
STOCK_STREAM_STATE_BYTES=1024**3
STOCK_STREAM_WORKSPACE_BYTES=256*1024**2


def stock_stream_identity(path):
    path=str(Path(path).resolve(strict=True))
    identity=NativePairLibrary(path).identity
    if identity.get('frozen_math',{}).get('backend')!='numpy_svml_avx512':
        raise ValueError('沪市原生逐股配对需要冻结的向量数学构建')
    return dict(path=path,build=identity,max_input_rows=STOCK_STREAM_MAX_INPUT_ROWS,
        memory_reservation_bytes=STOCK_STREAM_STATE_BYTES+2*STOCK_STREAM_WORKSPACE_BYTES)


def stock_stream_settings(identity, input_rows=None):
    if identity is None or input_rows is not None and input_rows>identity['max_input_rows']:
        return None
    return PairNativeExecution(enabled=True,build_manifest=identity['path'],fused_stock=True,
        direct_stock=True,logical_partitions=1,maximum_state_bytes=STOCK_STREAM_STATE_BYTES,
        maximum_workspace_bytes=STOCK_STREAM_WORKSPACE_BYTES)


def stock_probe_settings(identity, threads, ledger):
    """Borrow an admitted native graph route for a single signed stock."""
    from .formal_factor_native_execution import native_factor_settings
    if identity is None or threads not in (1, 4, 8, 16):
        raise ValueError('沪市单股配对试算要求冻结的构建和 1、4、8 或 16 核')
    if threads == 1:
        return stock_stream_settings(identity), identity['memory_reservation_bytes']
    gib = 1024**3
    execution = dict(enabled=True, build_manifest=identity['path'], fused_stock=True,
        threads=threads, logical_partitions=16, maximum_state_bytes=24*gib,
        root_state_bytes=8*gib, partition_state_bytes=gib, finalization_state_bytes=12*gib,
        partition_graph_bytes=384*1024**2)
    parent_bytes = 21*gib + 2*STOCK_STREAM_WORKSPACE_BYTES
    return native_factor_settings(dict(shared_compute_budget=True,
        native_pair_engine=dict(execution, parent_memory_bytes=parent_bytes),
        scheduler=dict(streaming_memory_budget_bytes=80*gib)), ledger=ledger)


@contextmanager
def sse_stock_stream(settings):
    token=_STOCK_STREAM.set(settings)
    try:
        yield
    finally:
        _STOCK_STREAM.reset(token)


def current_sse_stock_stream():
    return _STOCK_STREAM.get()


def load_sse_pair_policy(path):
    raw=Path(path).read_bytes()
    policy=json.loads(raw)
    if (set(policy)!={'schema_version','workload_proxy','minimum_workload','component_evidence'}
            or policy['schema_version']!='sse-pair-dispatch-v1'
            or policy['workload_proxy']!='public_order_cancel_time_window_upper_bound_3p11s'
            or set(policy['minimum_workload'])!={'kernel','structural'}
            or any(v is not None and (type(v) is not int or v<1)
                for v in policy['minimum_workload'].values())
            or not isinstance(policy['component_evidence'],str) or not policy['component_evidence']):
        raise ValueError('SSE pair dispatch policy differs from the execution contract')
    return dict(policy=policy,sha256=hashlib.sha256(raw).hexdigest())


@contextmanager
def sse_pair_dispatch_execution(configuration,*,ledger=None):
    routes=[]
    active=None
    if configuration is not None:
        active=(configuration['policy'],PairNativeExecution(**configuration['native_options'],ledger=ledger),routes)
    token=_ACTIVE.set(active)
    try:
        yield routes
    finally:
        _ACTIVE.reset(token)


@contextmanager
def sse_pair_backend(value,*,structural):
    active=_ACTIVE.get()
    if active is None:
        yield
        return
    policy,settings,routes=active
    phase='structural' if structural else 'kernel'
    minimum=policy['minimum_workload'][phase]
    workload=sse_pair_workload(value) if minimum is not None else None
    selected=minimum is not None and workload>=minimum
    routes.append(dict(phase=phase,workload=workload,minimum_workload=minimum,native_selected=selected))
    if minimum is None:
        yield
        return
    with pair_native_execution(replace(settings,enabled=selected)):
        yield


@dataclass(frozen=True)
class _ClockAxis:
    values: np.ndarray

    def __len__(self):
        return len(self.values)

    @property
    def submit_ts_ns(self):
        return self.values

    @property
    def cancel_ts_ns(self):
        return self.values


def sse_pair_workload(value):
    """Use the shared time-window upper bound; candidate gates remain unchanged."""
    submitted=value.lifecycle.submit_ts.to_numpy('datetime64[ns]')
    cancelled=value.event_prestate.loc[value.event_prestate.event_leg.eq('cancel'),'ts'].to_numpy('datetime64[ns]')
    if np.isnat(submitted).any() or np.isnat(cancelled).any():
        raise ValueError('SSE pair dispatch requires complete public order and cancel clocks')
    prepared=SimpleNamespace(orders=_ClockAxis(submitted.view(np.int64)),
        cancels=_ClockAxis(cancelled.view(np.int64)))
    return estimate_candidate_pairs(prepared,3.11)
