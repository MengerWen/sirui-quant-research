"""完整日内存输入的频道闭合证据及逐股紧凑传递。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json

import numpy as np
import pandas as pd

from .szse import ChannelClosureEvidence, ReplayPlan


def closure_evidence_identity(evidence):
    if evidence is None:
        return None
    digest = hashlib.sha256(json.dumps(evidence.source_diagnostics, sort_keys=True).encode())
    for channel, rows in sorted(evidence.channels.items()):
        digest.update(str(channel).encode()+b'\0')
        digest.update(np.asarray(rows, dtype='<i8').tobytes())
    return digest.hexdigest()


def _stock_evidence(item, evidence):
    """终端块只能结束于本股末笔成交，最多需两条非本单证明。"""
    nonempty = [frame for frame in (item.order, item.trade, item.cancel) if len(frame)]
    channels = {}
    if nonempty and len(item.trade):
        last_seq = max(int(frame.seq.max()) for frame in nonempty)
        terminal = item.trade.loc[item.trade.seq.eq(last_seq)]
        if len(terminal):
            row = terminal.iloc[0]
            channel = int(row.channel_no)
            witnesses = {evidence.successor(channel, last_seq, int(oid)) for oid in (row.bid_id, row.ask_id)}
            witnesses.discard(None)
            values = evidence.channels.get(channel)
            if witnesses:
                positions = np.searchsorted(values[:, 0], sorted(witnesses))
                selected = values[positions].copy()
                selected.setflags(write=False)
                channels[channel] = selected
    return ChannelClosureEvidence(channels, dict(evidence.source_diagnostics))


def iter_channel_closed_inputs(plan, *, overlap_preparation=False, early_row_limit=0, **kwargs):
    """复用范围页取数；整日原始行仅驻内存，证据不跨排他截止。"""
    from ..query_plan import iter_raw_day_by_code
    if plan.data_time_upper_bound is None or set(plan.tables) != {'order', 'trade', 'cancel'}:
        raise ValueError('频道闭合输入必须提供三表和排他截止 cutoff')
    if overlap_preparation and (type(early_row_limit) is not int or early_row_limit <= 0):
        raise ValueError('overlapping channel inputs require a positive early stock-row limit')
    items, early = [], []
    provisional = None
    for item in iter_raw_day_by_code(plan, **kwargs):
        items.append(item)
        early.append(False)
        frames = (item.order, item.trade, item.cancel)
        rows = sum(len(frame) for frame in frames)
        if not overlap_preparation or rows == 0 or rows >= early_row_limit:
            continue
        last_seq = max(int(frame.seq.max()) for frame in frames if len(frame))
        if len(item.trade) and item.trade.seq.eq(last_seq).any():
            continue
        if provisional is None:
            from .szse import _closure_time_bounds
            _, _, diagnostics = _closure_time_bounds(frames,
                cutoff=plan.data_time_upper_bound, start=plan.date+' 09:30:00')
            provisional = ChannelClosureEvidence({}, diagnostics)
        early[-1] = True
        yield replace(item, channel_closure_evidence=provisional)
    groups = [tuple(getattr(item, name) for item in items) for name in ('order', 'trade', 'cancel')]
    if not any(len(frame) for group in groups for frame in group):
        yield from items
        return
    evidence = ChannelClosureEvidence.from_frame_groups(*groups, cutoff=plan.data_time_upper_bound,
        start=plan.date+' 09:30:00', **({'workers': min(4, kwargs.get('arrow_threads') or 4)}
            if overlap_preparation else {}))
    if provisional is not None and evidence.source_diagnostics != provisional.source_diagnostics:
        raise ValueError('overlapping channel inputs require unique native identities for the complete date')
    del groups
    for position in range(len(items)):
        item = items[position]
        items[position] = None
        if early[position]:
            continue
        yield replace(item, channel_closure_evidence=_stock_evidence(item, evidence))


def replay_plan_for_input(events, item, *, replay_options=None):
    evidence = getattr(item, 'channel_closure_evidence', None)
    if evidence is None:
        return None
    frame = events.frame if hasattr(events, 'frame') else events
    from .options import DEFAULT_REPLAY_OPTIONS
    options = replay_options or DEFAULT_REPLAY_OPTIONS
    plan = ReplayPlan.from_events(frame,
        cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure
    ).with_channel_closures(evidence)
    lower = evidence.source_diagnostics.get('evidence_start_inclusive')
    if lower is None or pd.Timestamp(lower) < pd.Timestamp(item.date+' 09:30:00'):
        raise ValueError('定参闭合证明必须显式绑定09:30及之后的窗口起点')
    return replace(plan, closure_diagnostics={**plan.closure_diagnostics,
        'evidence_sha256': closure_evidence_identity(evidence),
        'evidence_start_inclusive': lower,
        'cutoff_exclusive': evidence.source_diagnostics['cutoff_exclusive']})
