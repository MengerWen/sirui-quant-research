"""在单股作用域内按正式配对工作量选择单流后端。"""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from dataclasses import fields, replace

from .formal_pair_native import current_pair_native_execution, pair_native_execution

_STOCK = ContextVar('pair_native_stock_workload_route', default=None)


@contextmanager
def pair_stock_native_scope():
    requested = current_pair_native_execution()
    if not (requested.enabled and requested.production_algorithms and requested.minimum_stock_workload):
        yield
        return
    with ExitStack() as stack:
        state = dict(requested=requested, stack=stack, route=None, prepared=None)
        token = _STOCK.set(state)
        stack.enter_context(pair_native_execution(replace(requested, enabled=False)))
        try:
            yield
        finally:
            _STOCK.reset(token)


def slice_prepared_cancels(prepared, start, stop):
    """Keep the global order and child axes and select a consecutive range of cancel anchors."""
    cancels = replace(prepared.cancels, **{
        field.name: getattr(prepared.cancels, field.name)[start:stop] for field in fields(prepared.cancels)
    })
    return replace(prepared, cancels=cancels)


def route_stock_pairs(lifecycle, prepared, horizon_seconds):
    state = _STOCK.get()
    if state is None:
        return prepared, None
    if state['route'] is not None:
        return state['prepared'], state['route']
    from . import formal_pairing as pairing
    from .formal_pair_stream import PreparedPairCandidateInputs
    from .formal_parallel_production_pairs import candidate_pair_workload
    if prepared is None:
        orders = pairing._prepare_order_columns(lifecycle)
        prepared = PreparedPairCandidateInputs(orders,pairing._flatten_cancel_columns(orders),
            pairing._build_child_event_csr(orders))
    workload = int(candidate_pair_workload(prepared,horizon_seconds).sum())
    requested = state['requested']
    selected = workload >= requested.minimum_stock_workload
    state['stack'].enter_context(pair_native_execution(replace(requested,enabled=selected)))
    state['prepared'] = prepared
    state['route'] = dict(workload=workload,minimum_workload=requested.minimum_stock_workload,native_selected=selected)
    return prepared, state['route']


def current_stock_pair_route():
    state = _STOCK.get()
    return None if state is None else state['route']
