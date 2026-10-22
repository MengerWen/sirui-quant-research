"""沪市股票日的回放前停牌排除与缺阶段码时的事件兜底。"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd


class SSEDayExcluded(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class PhaseStatus:
    present: bool = False
    excluded: bool = False


def phase_status(frame, code):
    identity = frame['nescsecurityid'] if 'nescsecurityid' in frame else frame.get('code', pd.Series(dtype='string'))
    selected = frame.loc[identity.astype('string').str.slice(0, 6).eq(str(code))]
    if selected.empty:
        return PhaseStatus()
    clock = pd.to_numeric(selected.mdtime, errors='raise')
    selected = selected.loc[clock.ge(93000000) & clock.lt(93500000)]
    if selected.empty:
        return PhaseStatus()
    phase = pd.to_numeric(selected.tradingphasecode, errors='coerce')
    return PhaseStatus(True, bool(phase.ne(3).any()))


def reconstruct_eligible(events, *, window_spec, status=PhaseStatus()):
    from .sse_reconstruction import reconstruct_sse_orders
    if status.excluded:
        raise SSEDayExcluded('停牌（阶段码）')
    try:
        replay = reconstruct_sse_orders(events, window_spec=window_spec)
    except ValueError as error:
        if not status.present and 'residual follows a non-exhausting execution' in str(error):
            raise SSEDayExcluded('疑似停牌（事件推断）') from error
        raise
    if not status.present:
        times = pd.to_datetime(replay.events.ts)
        seconds = times.dt.hour*3600+times.dt.minute*60+times.dt.second
        continuous = ((seconds.ge(34200) & seconds.le(41400)) | (seconds.ge(46800) & seconds.lt(53820))).to_numpy()
        cp = replay.checkpoints
        crossed = (cp[:, 0] > 0) & (cp[:, 4] > 0) & (cp[:, 0] >= cp[:, 4])
        if np.any(continuous & crossed):
            raise SSEDayExcluded('疑似停牌（事件推断）')
    return replay
