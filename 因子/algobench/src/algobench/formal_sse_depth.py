"""沪市公开订单深度投影，复用已认证的归约合同。"""
import numpy as np
import pandas as pd


def public_depth_projection(original, events, facts):
    """固定原生盘口证据，重新构造公开 DM 订单投影并归约。"""
    from algobench.depth_match_factors import aggregate_depth_match
    visible = original.copy()
    if len(visible):
        ids = visible.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        visible = visible.loc[ids.isin(facts.index)].copy()
        ids = visible.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        selected = facts.reindex(ids)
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
        excess = np.zeros(len(visible), np.int8)
        eligible = selected.has_add.to_numpy(bool) & (initial == visible.D1.to_numpy())
        if eligible.any():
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
        visible['excess_cancel'] = excess
    public, public_diag = aggregate_depth_match(visible)
    return public, public_diag
