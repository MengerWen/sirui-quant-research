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
from .formal_pair_native import PairNativeExecution,pair_native_execution

_ACTIVE=ContextVar('sse_pair_dispatch',default=None)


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
