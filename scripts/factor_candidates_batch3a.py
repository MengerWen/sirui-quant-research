"""Causal, bounded daily reductions for the frozen batch 3a registry."""
from __future__ import annotations

import numpy as np
import pandas as pd

NUMERIC = ('open_price', 'last_price', 'high_price', 'low_price', 'total_volume', 'num_trades',
           *(f'{s}_{k}_{i}' for s in ('bid', 'ask') for k in ('price', 'qty') for i in range(1, 6)))
COLUMNS = ('code', 'source_event_time', 'source_time_basis', 'run_id', *NUMERIC)


def canonical(frame, day, start, end):
    """Reject conflicting simultaneous states instead of choosing ingestion order."""
    f = frame.copy()
    f['source_event_time'] = pd.to_datetime(f.source_event_time, errors='raise')
    f = f.loc[f.source_event_time.ge(pd.Timestamp(day+' '+start)) &
              f.source_event_time.lt(pd.Timestamp(day+' '+end))].copy()
    for c in NUMERIC:
        f[c] = pd.to_numeric(f[c], errors='coerce').astype(float)
    f = f[['source_event_time', *NUMERIC]].drop_duplicates()
    # Cumulative progress distinguishes states emitted at a source's coarse timestamp.
    f = f.sort_values(['source_event_time', 'num_trades', 'total_volume'], kind='stable', na_position='first')
    terminal = f.groupby('source_event_time', sort=False).tail(1)
    tied = f.merge(terminal[['source_event_time', 'num_trades', 'total_volume']],
                   on=['source_event_time', 'num_trades', 'total_volume'])
    if tied.groupby('source_event_time')[list(NUMERIC)].nunique(dropna=False).gt(1).any().any():
        raise ValueError('conflicting simultaneous snapshot states')
    return terminal.sort_values('source_event_time').reset_index(drop=True)


def grid(frame, day, start, seconds, count, freshness, *, strict):
    targets = pd.date_range(day+' '+start, periods=count, freq=str(seconds)+'s')
    stamps = frame.source_event_time.to_numpy(dtype='datetime64[ns]')
    ix = np.searchsorted(stamps, targets.to_numpy(), side='left' if strict else 'right')-1
    valid = ix >= 0
    ages = np.full(count, np.inf)
    ages[valid] = (targets.to_numpy()[valid]-stamps[ix[valid]]) / np.timedelta64(1, 's')
    valid &= ages <= freshness
    out = frame.iloc[np.maximum(ix, 0)].reset_index(drop=True) if len(frame) else pd.DataFrame(index=range(count), columns=frame.columns)
    out.loc[~valid, list(NUMERIC)] = np.nan
    return out, valid


def auction_valid(f):
    cols = ['bid_price_1', 'ask_price_1', 'bid_qty_1', 'ask_qty_1', 'bid_qty_2', 'ask_qty_2']
    return (f[cols].notna().all(axis=1) & f.bid_price_1.gt(0) & f.bid_price_1.eq(f.ask_price_1) &
            f.bid_qty_1.eq(f.ask_qty_1) & f[cols[2:]].ge(0).all(axis=1))


def bbo(f):
    b, a, bq, aq = (f[c].to_numpy(float) for c in ('bid_price_1', 'ask_price_1', 'bid_qty_1', 'ask_qty_1'))
    bp, ap = (b > 0) & (bq > 0), (a > 0) & (aq > 0)
    be, ae = (b == 0) & (bq == 0), (a == 0) & (aq == 0)
    finite = np.isfinite(b) & np.isfinite(a) & np.isfinite(bq) & np.isfinite(aq)
    valid = finite & (bp | be) & (ap | ae) & (bp | ap) & (~(bp & ap) | (b <= a))
    return valid, bp, ap, be, ae


def opening(frame, day, lower=np.nan, upper=np.nan):
    f = canonical(frame, day, '09:15:00', '09:35:00')
    before = f.loc[f.source_event_time.lt(pd.Timestamp(day+' 09:25:00'))]
    valid = before.loc[auction_valid(before)]
    row = dict(U=np.nan, M=np.nan, reference=np.nan, auction_open=np.nan, auction_volume=np.nan,
               wiggle=np.nan, variation=np.nan, flips=np.nan, tail_std=np.nan, revision=np.nan,
               efficiency=np.nan, tail_revision=np.nan, spread=np.nan, depth=np.nan, depth_qty=np.nan,
               upper_touch=np.nan, lower_touch=np.nan, upper_unlocked=np.nan, lower_unlocked=np.nan,
               book_valid=0, auction_valid=0)
    if len(valid):
        last = valid.iloc[-1]
        row.update(U=last.bid_qty_2-last.ask_qty_2, M=last.bid_qty_1, reference=last.bid_price_1)
    actual = f.loc[f.source_event_time.ge(pd.Timestamp(day+' 09:25:00')) &
                   f.source_event_time.lt(pd.Timestamp(day+' 09:30:00')) & f.total_volume.gt(0)]
    if len(actual):
        if actual.open_price.nunique(dropna=False) != 1 or actual.total_volume.nunique(dropna=False) != 1:
            raise ValueError('inconsistent pre-continuous opening match state')
        last = actual.iloc[-1]
        if last.open_price > 0 and np.isfinite(last.total_volume):
            row.update(auction_open=last.open_price, auction_volume=last.total_volume)
    path, ok = grid(valid, day, '09:20:00', 5, 60, 15, strict=True)
    p = path.bid_price_1.to_numpy(float)
    good = np.flatnonzero(ok)
    path_ok = len(good) >= 48 and (len(good) < 2 or np.diff(good).max()*5 <= 15)
    row['auction_valid'] = int(ok.sum())
    if path_ok:
        values = p[ok]
        changes = np.diff(values)
        total = np.abs(changes).sum()
        net = values[-1]-values[0]
        nz = changes[changes != 0]
        row.update(wiggle=(total-abs(net))/values[0]*10000,
                   variation=total/values[0]*10000,
                   flips=float(np.sum(np.sign(nz[1:]) != np.sign(nz[:-1]))),
                   efficiency=net/total if total > 0 else 0.)
    tail = p[-12:][ok[-12:]]
    if len(tail) >= 10:
        row['tail_std'] = float(np.std(np.log(tail), ddof=1)*10000)
        if row['auction_open'] > 0:
            row['tail_revision'] = float(np.log(row['auction_open']/np.median(tail))*10000)
    first = valid.loc[valid.source_event_time.ge(pd.Timestamp(day+' 09:20:00')) &
                      valid.source_event_time.le(pd.Timestamp(day+' 09:20:30'))]
    if len(first) and row['auction_open'] > 0:
        row['revision'] = (row['auction_open']/first.iloc[0].bid_price_1-1)*10000
    cont = f.loc[f.source_event_time.ge(pd.Timestamp(day+' 09:30:00'))]
    q, fresh = grid(cont, day, '09:30:00', 3, 100, 6, strict=False)
    visible, bp, ap, be, ae = bbo(q)
    visible &= fresh
    lower_ok, upper_ok = np.isfinite(lower) and lower > 0, np.isfinite(upper) and upper > 0
    low_lock = visible & ap & be & (q.ask_price_1.to_numpy(float) == lower) if lower_ok else np.zeros(100, bool)
    high_lock = visible & bp & ae & (q.bid_price_1.to_numpy(float) == upper) if upper_ok else np.zeros(100, bool)
    bilateral = visible & bp & ap
    depth_valid = bilateral.copy()
    depth = np.zeros(100)
    qty = np.zeros(100)
    for s in ('bid', 'ask'):
        for i in range(1, 6):
            price, size = q[f'{s}_price_{i}'].to_numpy(float), q[f'{s}_qty_{i}'].to_numpy(float)
            depth_valid &= np.isfinite(price) & np.isfinite(size) & (size >= 0) & (((size > 0) & (price > 0)) | ((size == 0) & (price == 0)))
            depth += price*size
            qty += size
    row['book_valid'] = int(depth_valid.sum())
    if depth_valid.sum() >= 90:
        spread = (q.ask_price_1-q.bid_price_1)/((q.ask_price_1+q.bid_price_1)/2)*10000
        row.update(spread=float(np.median(spread[depth_valid])), depth=float(np.median(depth[depth_valid])),
                   depth_qty=float(np.median(qty[depth_valid])))
    if len(cont) and visible[-1]:
        last = cont.iloc[-1]
        if np.isfinite(last.total_volume) and last.total_volume >= 0:
            if last.total_volume == 0:
                ht, lt = 0., 0.
            else:
                ht = float(last.high_price >= upper) if upper_ok and last.high_price > 0 else np.nan
                lt = float(last.low_price <= lower) if lower_ok and last.low_price > 0 else np.nan
            row.update(upper_touch=ht, lower_touch=lt,
                       upper_unlocked=ht*(not high_lock[-1]), lower_unlocked=lt*(not low_lock[-1]))
    # Only aggregate counts are persisted; no stock-by-grid panel is stored.
    arrays = dict(visible=visible[-20:].astype(int), lower=low_lock[-20:].astype(int),
                  upper=high_lock[-20:].astype(int), lower_eligible=int(lower_ok), upper_eligible=int(upper_ok))
    return row, arrays


def closing(frame, day, close, minute_volume, auction_volume):
    f = canonical(frame, day, '15:00:00', '15:05:00')
    result = dict(close_U=np.nan, close_auction_volume=auction_volume, close_reason='no_frame')
    if not np.isfinite(minute_volume) or not auction_volume > 0:
        result['close_reason'] = 'minute_contract_unavailable'
        return result
    if not len(f):
        return result
    visible, bp, ap, be, ae = bbo(f)
    price = f.last_price.to_numpy(float)
    good_price = np.isfinite(price) & (np.rint(price*100) == round(close*100)) if np.isfinite(close) else np.zeros(len(f), bool)
    volume = f.total_volume.to_numpy(float) == minute_volume
    good = visible & good_price & volume
    if good.any():
        last = f.loc[good].iloc[-1]
        result.update(close_U=last.bid_qty_1-last.ask_qty_1, close_reason='qualified')
    else:
        result['close_reason'] = 'price' if not good_price.any() else 'volume' if not (good_price & volume).any() else 'book'
    return result


def divide(a, b):
    return a / b.where(b.gt(0))


def temporal(f):
    """One stock on the complete public calendar; every baseline is shifted."""
    from algobench.factor_candidates_batch1a import history_z
    out = pd.DataFrame(index=f.index)
    def col(family, n, values): out[f'VAR-{family}-{n:02d}'] = values
    adv = f.total_turnover.where(f.volume.gt(0)).shift(1).rolling(20, min_periods=15).mean()
    shares = f.circulation_a.where(f.circulation_a.gt(0)).ffill().shift(1)
    imbalance = divide(f.U, f.M+f.U.abs())
    for n, v in ((1, imbalance), (2, divide(f.U*f.reference, adv)), (3, divide(f.U, shares)),
                 (4, divide(f.U, f.depth_qty)), (6, history_z(imbalance)), (7, divide(f.U, f.auction_volume))):
        col('AUCTION-IMBALANCE-001', n, v)
    # The registered instability baseline explicitly counts valid trading days.
    valid_variation = f.variation.dropna()
    baseline = valid_variation.shift(1).rolling(20, min_periods=20).median().reindex(f.index).ffill()
    instability = divide(f.wiggle, baseline)
    for n, v in ((1, instability), (3, history_z(instability)), (4, f.flips), (5, f.tail_std)):
        col('AUCTION-INSTABILITY-001', n, v)
    for n, v in ((1, f.revision), (3, history_z(f.revision)), (4, f.efficiency), (5, f.tail_revision)):
        col('AUCTION-REVISION-001', n, v)
    close_u, close_v = f.close_U.shift(1), f.close_auction_volume.shift(1)
    close_main = divide(close_u, close_v)
    for n, v in ((1, close_main), (2, divide(close_u*f.close.shift(1), adv)),
                 (3, divide(close_u, shares)), (5, history_z(close_main)),
                 (6, close_main.where((np.rint(f.close.shift(1)*100) == np.rint(f.limit_up.shift(1)*100)) |
                                      (np.rint(f.close.shift(1)*100) == np.rint(f.limit_down.shift(1)*100))))):
        col('CLOSEAUC-RESID-002', n, v)
    for name in ('spread', 'depth'):
        s = f[name].where(f[name].gt(0))
        hist = s.shift(1).rolling(20, min_periods=15)
        out[name+'_median'] = hist.median()
        out[name+'_threshold'] = hist.quantile(.9 if name == 'spread' else .1, interpolation='linear')
        out[name+'_z'] = history_z(np.log(s))
    return out
