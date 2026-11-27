"""沪市公开订单深度投影，复用已认证的归约合同。"""
import numpy as np
import pandas as pd


def score_public_depth(replay, *, collect_diagnostics=True, depth_mode='strict'):
    """直接用原生盘口检查点构造公开深度因子所需列。"""
    from .depth_match_factors import aggregate_depth_match, validate_depth_mode
    from .sse_public_adapter import public_order_facts
    from .sse_reconstruction import depth_projection

    validate_depth_mode(depth_mode)
    if replay.orders is not None or not replay.book_state_captured:
        return public_depth_projection(depth_projection(replay, depth_mode=depth_mode),
            replay.events, public_order_facts(replay), public_excess_cancel=replay.public_excess_cancel,
            collect_diagnostics=collect_diagnostics, depth_mode=depth_mode)

    from .formal_sse_order_ledger_native import PUBLIC_DEPTH_COLUMNS, public_depth_rows

    _, sides, data = replay._numeric_order_projection
    timestamps = replay.events.ts.to_numpy(dtype='datetime64[ns]').view(np.int64)
    start = replay.window_spec.evidence_start
    evidence_start = replay.day + pd.Timedelta(hours=start.hour, minutes=start.minute, seconds=start.second)
    args = (timestamps, data, sides, replay.checkpoints, replay.public_excess_cancel.to_numpy(np.int8),
            evidence_start.value, replay.cutoff.value)
    if depth_mode == 'public_qv':
        from .formal_sse_order_ledger_native import public_qv_depth_rows
        rows, counts = public_qv_depth_rows(*args)
    else:
        rows = public_depth_rows(*args)
    frame = pd.DataFrame(rows, columns=PUBLIC_DEPTH_COLUMNS)
    frame['channel_no'] = replay.channel_no
    if collect_diagnostics:
        frame['state_reason'] = 'observed'
        frame.attrs['sse_reconstruction'] = replay.diagnostics()
    frame.attrs.update(population_observable=bool(frame.origin_observable.all()),
                       requires_identified_aggregate=True)
    if depth_mode == 'public_qv':
        frame.attrs['pure_t_counts'] = counts
        return aggregate_depth_match(frame, collect_diagnostics=collect_diagnostics, depth_mode=depth_mode)
    return aggregate_depth_match(frame, collect_diagnostics=collect_diagnostics)


def public_depth_projection(original, events, facts, *, public_excess_cancel=None,
                            collect_diagnostics=True, depth_mode='strict'):
    """固定原生盘口证据，重新构造公开 DM 订单投影并归约。"""
    from algobench.depth_match_factors import aggregate_depth_match
    visible = original.copy()
    if len(visible):
        ids = visible.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        known = ids.isin(facts.index)
        visible = visible.loc[known].copy()
        selected = facts.reindex(ids.loc[known])
        visible['Q'] = selected.quantity.to_numpy(np.int64)
        visible['submit_ns'] = pd.to_datetime(selected.first_time).to_numpy(dtype='datetime64[ns]').view('int64')
        valid = visible.A.ge(0).to_numpy()
        initial = selected.initial_quantity.to_numpy(np.int64)
        visible.loc[valid, 'A'] = (initial[valid] > 0).astype(np.int8)
        visible['R2'] = np.where(valid, (initial == visible.D1.to_numpy()+visible.D2.to_numpy())
                                & (visible.D1.to_numpy() > 0) & (visible.D2.to_numpy() > 0)
                                & ~selected.has_add.to_numpy(bool) & selected.complete.to_numpy(bool), -1).astype(np.int8)
        visible['B1'] = (selected.has_add.to_numpy(bool) & (initial == visible.D1.to_numpy())
                         & (visible.D1.to_numpy() > 0)).astype(np.int8)
        visible['E'] = ((initial == visible.D1.to_numpy()) & (initial > 0)
                         & (selected.execution_price.to_numpy() == visible.p1.to_numpy())).astype(np.int8)
        eligible = selected.has_add.to_numpy(bool) & (initial == visible.D1.to_numpy())
        excess = np.zeros(len(visible), np.int8)
        if eligible.any():
            if public_excess_cancel is not None and selected.removed_cancel_seq.isna().all():
                native = public_excess_cancel.reindex(selected.index[eligible])
                if native.isna().any():
                    raise ValueError('native depth cancellation flags do not cover the selected orders')
                excess[eligible] = native.to_numpy(np.int8)
            else:
                excess = _excess_cancel_reference(events, selected, eligible)
        visible['excess_cancel'] = excess
    if depth_mode != 'strict':
        return aggregate_depth_match(visible, collect_diagnostics=collect_diagnostics, depth_mode=depth_mode)
    return aggregate_depth_match(visible, collect_diagnostics=collect_diagnostics)


def _excess_cancel_reference(events, selected, eligible):
    excess = np.zeros(len(selected), np.int8)
    trades = events.loc[events.etype.eq('trade'), ['bid_id', 'ask_id', 'seq']]
    last_trade = pd.concat([trades.groupby(side, sort=False).seq.max()
        for side in ('bid_id', 'ask_id')]).groupby(level=0, sort=False).max().to_dict()
    cancellation = events.loc[events.etype.eq('cancel')]
    cancel_positions = cancellation.groupby('order_id', sort=False).indices
    for position in np.flatnonzero(eligible):
        oid, row = selected.index[position], selected.iloc[position]
        if oid in last_trade and pd.notna(row.initial_end_seq) and last_trade[oid] > row.initial_end_seq:
            continue
        positions = cancel_positions.get(oid)
        if positions is None:
            continue
        cancels = cancellation.iloc[positions]
        cancels = cancels.loc[cancels.seq.ne(row.removed_cancel_seq)]
        if int(cancels.qty.sum()) != int(row.quantity-row.initial_quantity) or cancels.empty:
            continue
        delay = pd.Timestamp(cancels.ts.max())-row.last_initial_time
        excess[position] = int(pd.Timedelta(0) <= delay <= pd.Timedelta(milliseconds=100))
    return excess
