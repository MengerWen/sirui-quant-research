"""完整日内存输入的频道闭合证据及逐股紧凑传递。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json

import numpy as np
import pandas as pd

from .szse import ChannelClosureEvidence, ReplayPlan

_EARLY_CHANNEL_BATCH = 64


def _remember_channel_tail(item, native, lower):
    from ..events import datetime_series
    for kind, frame in enumerate((item.order, item.trade, item.cancel)):
        if not len(frame):
            continue
        sequence = frame.seq.to_numpy(np.int64)
        positions = (np.argpartition(sequence, -16)[-16:]
            if len(sequence) > 16 else np.arange(len(sequence)))
        positions = positions[datetime_series(frame.data_time).iloc[positions].ge(lower).to_numpy()]
        channel = frame.channel_no.to_numpy(np.int64)
        bid = frame.bid_id.to_numpy(np.int64) if kind == 1 else None
        ask = frame.ask_id.to_numpy(np.int64) if kind == 1 else None
        for position in positions:
            native[(int(channel[position]), int(sequence[position]))] = (
                (int(bid[position]), int(ask[position])) if kind == 1 else (0, 0))


def _contiguous_channel_evidence(channel, last_seq, order_ids, native, diagnostics):
    """A gap-free native prefix fixes the first non-order witness exactly."""
    witnesses = set()
    for oid in order_ids:
        seq = last_seq + 1
        for _ in range(128):
            payload = native.get((channel, seq))
            if payload is None:
                return None
            if oid not in payload:
                witnesses.add(seq)
                break
            seq += 1
        else:
            return None
    values = np.asarray([(seq, *native[(channel, seq)]) for seq in sorted(witnesses)], dtype=np.int64)
    values.setflags(write=False)
    return ChannelClosureEvidence({channel: values}, dict(diagnostics))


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
    items, early, pending, native = [], {}, [], {}
    provisional = None
    lower = plan.date+' 09:30:00'
    for item in iter_raw_day_by_code(plan, **kwargs):
        items.append(item)
        frames = (item.order, item.trade, item.cancel)
        rows = sum(len(frame) for frame in frames)
        if not overlap_preparation:
            continue
        _remember_channel_tail(item, native, lower)
        if rows and provisional is None:
            from .szse import _closure_time_bounds
            _, _, diagnostics = _closure_time_bounds(frames,
                cutoff=plan.data_time_upper_bound, start=lower)
            provisional = ChannelClosureEvidence({}, diagnostics)
        if 0 < rows < early_row_limit:
            position = len(items)-1
            last_seq = max(int(frame.seq.max()) for frame in frames if len(frame))
            terminal = item.trade.loc[item.trade.seq.eq(last_seq)]
            if len(terminal):
                row = terminal.iloc[0]
                pending.append((position, int(row.channel_no), last_seq, (int(row.bid_id), int(row.ask_id))))
            else:
                early[position] = provisional
                yield replace(item, channel_closure_evidence=provisional)
        if len(items) % _EARLY_CHANNEL_BATCH == 0 and provisional is not None:
            waiting = []
            for position, channel, last_seq, oids in pending:
                proof = _contiguous_channel_evidence(channel, last_seq, oids, native, provisional.source_diagnostics)
                if proof is None:
                    waiting.append((position, channel, last_seq, oids))
                else:
                    early[position] = proof
                    yield replace(items[position], channel_closure_evidence=proof)
            pending = waiting
    groups = [tuple(getattr(item, name) for item in items) for name in ('order', 'trade', 'cancel')]
    if not any(len(frame) for group in groups for frame in group):
        yield from items
        return
    evidence = ChannelClosureEvidence.from_frame_groups(*groups, cutoff=plan.data_time_upper_bound,
        start=plan.date+' 09:30:00', **({'workers': min(4, kwargs.get('arrow_threads') or 4)}
            if overlap_preparation else {}))
    if provisional is not None and evidence.source_diagnostics != provisional.source_diagnostics:
        raise ValueError('overlapping channel inputs require unique native identities for the complete date')
    del groups, pending, native
    for position in range(len(items)):
        item = items[position]
        items[position] = None
        if position in early:
            if closure_evidence_identity(early[position]) != closure_evidence_identity(_stock_evidence(item, evidence)):
                raise ValueError('early channel evidence differs from the complete date')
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
