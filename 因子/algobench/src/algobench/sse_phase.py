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
    return phase_statuses(frame, [str(code)])[str(code)]


def phase_statuses(frame, codes):
    """整日阶段码只解析和分组一次，返回各股票的回放准入状态。"""
    codes = tuple(dict.fromkeys(map(str,codes)))
    if frame.empty:
        return {c:PhaseStatus() for c in codes}
    identity = frame['nescsecurityid'] if 'nescsecurityid' in frame else frame.get('code', pd.Series(dtype='string'))
    clock = pd.to_numeric(frame.mdtime, errors='raise')
    phase = pd.to_numeric(frame.tradingphasecode, errors='coerce')
    identity = identity.astype('string').str.slice(0,6)
    excluded = phase.ne(3)
    if len(identity) == len(clock):
        from .sse_phase_native import native_phase_flags
        native = native_phase_flags(identity, clock, excluded, codes)
        if native is not None:
            return {code:PhaseStatus(bool(flag & 1), bool(flag & 2)) for code,flag in zip(codes,native,strict=True)}
    selected = pd.DataFrame(dict(code=identity, excluded=excluded))
    selected = selected.loc[clock.ge(93000000) & clock.lt(93500000) & selected.code.isin(codes)]
    flags = selected.groupby('code',sort=False).excluded.any().to_dict()
    return {c:PhaseStatus(c in flags,bool(flags.get(c,False))) for c in codes}


def reconstruct_eligible(events, *, window_spec, status=PhaseStatus(), capture_book_state=True,accelerated=True,
        materialize_orders=True, compact_public_depth=False, capture_prestate_order_slots=False):
    from .sse_reconstruction import reconstruct_sse_orders
    if status.excluded:
        raise SSEDayExcluded('停牌（阶段码）')
    try:
        replay = reconstruct_sse_orders(events, window_spec=window_spec,
            capture_book_state=capture_book_state or not status.present,accelerated=accelerated,
            materialize_orders=materialize_orders, compact_public_depth=compact_public_depth,
            capture_prestate_order_slots=capture_prestate_order_slots)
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
