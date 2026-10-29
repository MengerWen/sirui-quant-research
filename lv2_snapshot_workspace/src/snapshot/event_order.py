"""Stable channel/sequence ordering with an explicitly scoped provider."""
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np

_ACTIVE=ContextVar('event_order_provider',default=None)


@contextmanager
def event_order_execution(provider):
    token=_ACTIVE.set(provider)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def stable_event_sort(frame):
    provider=_ACTIVE.get()
    if provider is None or any(frame[name].dtype!=np.dtype('int64') for name in ('channel_no','seq')):
        return frame.sort_values(['channel_no','seq'],kind='mergesort').reset_index(drop=True)
    positions=provider.order(frame.channel_no.to_numpy(copy=False),frame.seq.to_numpy(copy=False))
    return frame.iloc[positions].reset_index(drop=True)
