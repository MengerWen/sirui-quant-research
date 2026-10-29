"""SSE execution workload measured on public orders and cancel clocks."""
from dataclasses import dataclass
from types import SimpleNamespace
import numpy as np

from .formal_parallel_production_pairs import estimate_candidate_pairs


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
