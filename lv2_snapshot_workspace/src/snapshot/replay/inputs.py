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


def _remember_channel_latest(item, latest, lower, upper):
    from ..events import datetime_series
    for kind, frame in enumerate((item.order, item.trade, item.cancel)):
        if frame.empty:
            continue
        channels = frame.channel_no.to_numpy(np.int64)
        seq = frame.seq.to_numpy(np.int64)
        for channel in np.unique(channels):
            positions = np.flatnonzero(channels == channel)
            position = int(positions[np.argmax(seq[positions])])
            stamp = datetime_series(frame.data_time).iloc[position]
            if not pd.Timestamp(lower) <= stamp < pd.Timestamp(upper):
                continue
            row = (int(seq[position]), int(frame.bid_id.iloc[position]), int(frame.ask_id.iloc[position])) if kind == 1 else (int(seq[position]), 0, 0)
            key = int(channel), kind
            if key not in latest or row[0] > latest[key][0]:
                latest[key] = row


def _observed_channel_evidence(channel, last_seq, order_ids, latest, diagnostics):
    candidates = sorted(row for (key, _), row in latest.items() if key == channel and row[0] > last_seq)
    witnesses = {}
    for oid in order_ids:
        witness = next((row for row in candidates if oid not in row[1:]), None)
        if witness is None:
            return None
        witnesses[witness[0]] = witness
    values = np.asarray([witnesses[key] for key in sorted(witnesses)], dtype=np.int64)
    values.setflags(write=False)
    return ChannelClosureEvidence({channel: values}, dict(diagnostics))


def _terminal_witness_orders(item, last_trade):
    """已完全执行的主动订单无待发布余量；完整数量账仍由回放计划验收。"""
    references = int(last_trade.bid_id), int(last_trade.ask_id)
    if references[0] == references[1]:
        return references
    ids = item.order.order_id.to_numpy(np.int64)
    positions = [np.flatnonzero(ids == oid) for oid in references]
    if any(len(found) != 1 for found in positions):
        return references
    positions = [int(found[0]) for found in positions]
    seq = item.order.seq.to_numpy(np.int64)
    if any(seq[pos] >= int(last_trade.seq) for pos in positions):
        return references
    active = positions[int(seq[positions[1]] > seq[positions[0]])]
    identity = int(ids[active])
    original = int(item.order.qty.iloc[active])
    selected = item.trade.bid_id.eq(identity) | item.trade.ask_id.eq(identity)
    quantities = item.trade.qty.loc[selected].to_numpy(np.int64)
    if original > 0 and np.all(quantities > 0) and sum(map(int, quantities)) == original:
        return ()
    return references


def _validate_observed_evidence(early, complete, item):
    for channel, rows in early.channels.items():
        full = complete.channels.get(channel)
        if full is None or not len(full):
            raise ValueError('early channel witness differs from complete native input')
        positions = np.searchsorted(full[:, 0], rows[:, 0])
        if np.any(positions >= len(full)) or not np.array_equal(full[positions], rows):
            raise ValueError('early channel witness differs from complete native input')
    if len(item.trade):
        last_seq = max(int(frame.seq.max()) for frame in (item.order, item.trade, item.cancel) if len(frame))
        terminal = item.trade.loc[item.trade.seq.eq(last_seq)]
        if len(terminal):
            row = terminal.iloc[0]
            if any(early.successor(int(row.channel_no), last_seq, oid) is None
                    for oid in _terminal_witness_orders(item, row)):
                raise ValueError('early stock closure qualification differs from complete input')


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


def iter_channel_closed_inputs(plan, *, overlap_preparation=False, early_row_limit=0,
                               early_witness_policy='contiguous', on_source_complete=None, **kwargs):
    """复用范围页取数；整日原始行仅驻内存，证据不跨排他截止。"""
    from ..query_plan import iter_raw_day_by_code
    if plan.data_time_upper_bound is None or set(plan.tables) != {'order', 'trade', 'cancel'}:
        raise ValueError('频道闭合输入必须提供三表和排他截止 cutoff')
    if overlap_preparation and (type(early_row_limit) is not int or early_row_limit <= 0):
        raise ValueError('overlapping channel inputs require a positive early stock-row limit')
    if early_witness_policy not in ('contiguous', 'observed') or (early_witness_policy == 'observed' and not overlap_preparation):
        raise ValueError('early channel witness policy requires an explicit overlapping input contract')
    items, early, pending, native = [], {}, [], {}
    latest = {}
    provisional = None
    lower = plan.date+' 09:30:00'
    for item in iter_raw_day_by_code(plan, **kwargs):
        items.append(item)
        frames = (item.order, item.trade, item.cancel)
        rows = sum(len(frame) for frame in frames)
        if not overlap_preparation:
            continue
        if early_witness_policy == 'observed':
            _remember_channel_latest(item, latest, lower, plan.data_time_upper_bound)
        else:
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
                oids = (_terminal_witness_orders(item, row) if early_witness_policy == 'observed'
                    else (int(row.bid_id), int(row.ask_id)))
                if oids:
                    pending.append((position, int(row.channel_no), last_seq, oids))
                else:
                    early[position] = provisional
                    yield replace(item, channel_closure_evidence=provisional)
            else:
                early[position] = provisional
                yield replace(item, channel_closure_evidence=provisional)
        if len(items) % _EARLY_CHANNEL_BATCH == 0 and provisional is not None:
            waiting = []
            for position, channel, last_seq, oids in pending:
                proof = (_observed_channel_evidence(channel, last_seq, oids, latest, provisional.source_diagnostics)
                    if early_witness_policy == 'observed' else
                    _contiguous_channel_evidence(channel, last_seq, oids, native, provisional.source_diagnostics))
                if proof is None:
                    waiting.append((position, channel, last_seq, oids))
                else:
                    early[position] = proof
                    yield replace(items[position], channel_closure_evidence=proof)
            pending = waiting
    groups = [tuple(getattr(item, name) for item in items) for name in ('order', 'trade', 'cancel')]
    if not any(len(frame) for group in groups for frame in group):
        if on_source_complete is not None:
            on_source_complete(plan.date)
        yield from items
        return
    evidence = ChannelClosureEvidence.from_frame_groups(*groups, cutoff=plan.data_time_upper_bound,
        start=plan.date+' 09:30:00', **({'workers': min(4, kwargs.get('arrow_threads') or 4)}
            if overlap_preparation else {}))
    if provisional is not None and evidence.source_diagnostics != provisional.source_diagnostics:
        raise ValueError('overlapping channel inputs require unique native identities for the complete date')
    del groups, pending, native, latest
    if on_source_complete is not None:
        on_source_complete(plan.date)
    for position in range(len(items)):
        item = items[position]
        items[position] = None
        if position in early:
            if early_witness_policy == 'observed':
                _validate_observed_evidence(early[position], evidence, item)
            elif closure_evidence_identity(early[position]) != closure_evidence_identity(_stock_evidence(item, evidence)):
                raise ValueError('early channel evidence differs from the complete date')
            continue
        yield replace(item, channel_closure_evidence=_stock_evidence(item, evidence))


def replay_plan_for_input(events, item, *, replay_options=None, project_source_tables=False):
    evidence = getattr(item, 'channel_closure_evidence', None)
    if evidence is None:
        return None
    frame = events.frame if hasattr(events, 'frame') else events
    from .options import DEFAULT_REPLAY_OPTIONS
    options = replay_options or DEFAULT_REPLAY_OPTIONS
    plan = ReplayPlan.from_events(frame,
        cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure, project_source_tables=project_source_tables
    ).with_channel_closures(evidence)
    lower = evidence.source_diagnostics.get('evidence_start_inclusive')
    if lower is None or pd.Timestamp(lower) < pd.Timestamp(item.date+' 09:30:00'):
        raise ValueError('定参闭合证明必须显式绑定09:30及之后的窗口起点')
    return replace(plan, closure_diagnostics={**plan.closure_diagnostics,
        'evidence_sha256': closure_evidence_identity(evidence),
        'evidence_start_inclusive': lower,
        'cutoff_exclusive': evidence.source_diagnostics['cutoff_exclusive']})
