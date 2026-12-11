"""Minute opportunity-surface contract. All stock-level arrays remain in the run scope."""
from __future__ import annotations

import numpy as np
from scipy.stats import rankdata

START, END = "2024-01-02", "2026-06-30"
CLOCK = tuple(f"{m // 60:02}:{m % 60:02}" for a, b in ((571, 690), (781, 900)) for m in range(a, b + 1))
T = ("09:31", "09:32", "09:33", "09:35", "09:40", "09:45", "10:00", "10:30",
     "11:00", "13:01", "13:05", "13:15", "14:00", "14:30")
H = ("3m", "5m", "10m", "15m", "30m", "60m", "11:25", "14:55", "N09:31", "N09:35", "N10:00")
GROUPS = ("all", "sse", "szse", "adv_low", "adv_mid", "adv_high")
SIGNALS = ("reversal_5m", "vwap_deviation", "volume_anomaly", "overnight_gap", "previous_tail")
METRICS = ("pool", "valid", "halt", "unknown_halt", "entry_no_trade", "exit_no_trade",
           "entry_lock", "exit_lock", "entry_touch", "exit_touch", "entry_unknown_limit",
           "exit_unknown_limit", "adjust_unknown", "coverage", "std_bp", "p90_p10_bp",
           "median_abs_bp", "entry_amount_median", "entry_amount_p25", "entry_observed", "exit_observed")
COLS = METRICS + tuple(f"{s}_{k}" for s in SIGNALS for k in ("ic", "spread_bp", "n"))

def require_day(day):
    if not START <= day <= END:
        raise ValueError("date outside frozen research interval")
    return day

def alignment(t, h):
    """(feature last, entry, exit day offset, exit). Labels are zero-based event-clock slots.

    Exact t has no proved R-clock delivery, so the bar ending at t is excluded.
    Holding minutes are measured between the entry and exit bar ends, on the
    exchange's trading clock. Next-day labels are explicit execution proxies.
    """
    decision = CLOCK.index(t)
    entry = decision + 1
    if h.endswith("m"):
        offset, end = 0, entry + int(h[:-1])
    elif h.startswith("N"):
        offset, end = 1, CLOCK.index(h[1:])
    else:
        offset, end = 0, CLOCK.index(h)
    if end >= len(CLOCK) or (offset == 0 and end <= entry):
        return decision - 1, entry, None, None
    return decision - 1, entry, offset, end

ENDPOINTS = tuple(sorted({x for t in T for h in H for x in (alignment(t,h)[1], alignment(t,h)[3]) if x is not None}))
def trading_slots(stamps, day):
    require_day(day)
    stamps = np.asarray(stamps, dtype="datetime64[ns]")
    if np.any(stamps.astype("datetime64[D]") != np.datetime64(day)) or np.any(stamps != stamps.astype("datetime64[m]")):
        raise ValueError("minute timestamps outside exact requested day/minute")
    mins = (stamps.astype("datetime64[m]") - np.datetime64(day, "m")).astype(int)
    valid = ((571 <= mins) & (mins <= 690)) | ((781 <= mins) & (mins <= 900))
    if not valid.all():
        raise ValueError("unexpected minute label")
    return np.where(mins <= 690, mins - 571, mins - 661)

def finite_positive(x):
    return np.isfinite(x) & (x > 0)

def ratio(a, b):
    result = np.full(np.broadcast_shapes(np.shape(a), np.shape(b)), np.nan)
    np.divide(a, b, where=finite_positive(a) & finite_positive(b), out=result)
    return result

def endpoints(bars, up, down):
    """Bar planes are [stock, minute], order: open,high,low,close,volume,amount."""
    op, high, low, close, volume, amount = bars
    active = finite_positive(volume) & finite_positive(amount) & finite_positive(close)
    price = np.where(active, close, np.nan)  # executed-close proxy, not bid/ask
    # Ticks are exact cents for stock prices; zero/nonfinite limits aren't presumed unlocked.
    u, d = np.rint(up[:, None] * 100), np.rint(down[:, None] * 100)
    known = finite_positive(u) & finite_positive(d) & (u > d)
    hi, lo = np.rint(high * 100), np.rint(low * 100)
    lock = known & active & (((hi == u) & (lo == u)) | ((hi == d) & (lo == d)))
    touch = known & active & ((hi >= u) | (lo <= d))
    return price, lock, touch, np.broadcast_to(known, price.shape)

def features(bars, prev_close):
    op, high, low, close, volume, amount = bars
    traded = finite_positive(volume) & finite_positive(amount) & finite_positive(close)
    signals = np.full((len(prev_close), len(T), 3), np.nan)
    short = np.full((len(prev_close), len(T)), np.nan)
    tail = ratio(np.where(traded[:, CLOCK.index("14:55")], close[:, CLOCK.index("14:55")], np.nan),
                 np.where(traded[:, CLOCK.index("14:40")], close[:, CLOCK.index("14:40")], np.nan)) - 1
    for j,t in enumerate(T):
        last = CLOCK.index(t) - 1
        if last < 0:
            continue
        first = max(0, last - 4)
        p = np.where(traded[:, last], close[:, last], np.nan)
        p0 = np.where(traded[:, first], op[:, first], np.nan)
        signals[:, j, 0] = 1 - ratio(p, p0)
        cum_qty = np.nansum(np.where(traded[:, :last+1], volume[:, :last+1], np.nan), axis=1)
        cum_amt = np.nansum(np.where(traded[:, :last+1], amount[:, :last+1], np.nan), axis=1)
        signals[:, j, 1] = 1 - ratio(p, ratio(cum_amt, cum_qty))
        signals[:, j, 2] = ratio(np.where(traded[:, 0], op[:, 0], np.nan), prev_close) - 1
        v = volume[:, first:last+1]
        # Genuine zero volume remains a count, missing source minute remains unknown.
        short[:, j] = np.where(np.isfinite(v).all(axis=1), v.sum(axis=1)/(last-first+1), np.nan)
    return signals, short, tail

def adjustment_ratio(previous, current_event):
    """Sparse cumulative factors: only an action date changes the ratio.

    NaN event is no recorded corporate action; an event with no known
    predecessor cannot be adjusted from a guessed unit cumulative factor.
    """
    return np.where(np.isnan(current_event), 1., ratio(current_event, previous))

def cross_return(entry, exit, adjust, valid):
    return np.where(valid, (ratio(exit, entry) * adjust - 1) * 1e4, np.nan)

def groups(codes, adv):
    sse = np.char.endswith(codes.astype(str), ".XSHG")
    szse = np.char.endswith(codes.astype(str), ".XSHE")
    finite = finite_positive(adv)
    low = middle = high = np.zeros(len(codes), bool)
    if finite.any():
        q1,q2 = np.quantile(adv[finite], [1/3,2/3])
        low, middle, high = finite & (adv <= q1), finite & (adv > q1) & (adv <= q2), finite & (adv > q2)
    return np.array([sse|szse, sse, szse, low, middle, high])

def ic_spread(x, y):
    use = np.isfinite(x) & np.isfinite(y)
    n = int(use.sum())
    if n < 20:
        return np.nan,np.nan,n
    x,y = x[use],y[use]
    rx,ry = rankdata(x),rankdata(y)
    rx -= rx.mean(); ry -= ry.mean()
    den = np.sqrt((rx@rx)*(ry@ry))
    ic = float((rx@ry)/den) if den > 0 else np.nan
    # Same-value signals remain tied: no code-order sorting of a tie into extremes.
    g1, g10 = rx <= -.4*n, rx >= .4*n
    spread = y[g10].mean()-y[g1].mean() if g1.any() and g10.any() else np.nan
    return ic,spread,n

def evaluate_cell(group_masks, entry, exit, adjust, state, signals, entry_amount):
    ep, el, et, ek = entry
    xp, xl, xt, xk = exit
    halt, halt_known, exit_halt, exit_halt_known = state
    ev, xv = finite_positive(ep), finite_positive(xp)
    valid = ev & xv & ek & xk & ~el & ~xl & halt_known & exit_halt_known & ~halt & ~exit_halt & finite_positive(adjust)
    r = cross_return(ep,xp,adjust,valid)
    # Remove the same eligible market equal-weight denominator for every stratum.
    residual = r - np.nanmean(r) if np.isfinite(r).any() else r
    out = np.full((len(GROUPS),len(COLS)), np.nan)
    for j,g in enumerate(group_masks):
        pool = int(g.sum())
        if not pool: continue
        v = residual[g & valid]
        a = entry_amount[g & ev & ek & ~el & halt_known & ~halt]
        a = a[finite_positive(a)]
        counts=[pool, len(v), (g&halt).sum(),(g&~halt_known).sum(),
                (g&~ev).sum(),(g&~xv).sum(),(g&el).sum(),(g&xl).sum(),(g&et).sum(),(g&xt).sum(),
                (g&~ek).sum(),(g&~xk).sum(),(g&~finite_positive(adjust)).sum()]
        extra=[len(v)/pool, v.std(ddof=1) if len(v)>1 else np.nan,
               np.diff(np.quantile(v,[.1,.9]))[0] if len(v) else np.nan,
               np.median(abs(v)) if len(v) else np.nan,
               np.median(a) if len(a) else np.nan,np.quantile(a,.25) if len(a) else np.nan,
               (g&ev).sum(),(g&xv).sum()]
        out[j,:len(METRICS)] = counts+extra
        for k in range(len(SIGNALS)):
            out[j,len(METRICS)+3*k:len(METRICS)+3*k+3] = ic_spread(signals[g,k],residual[g])
    return out

def st_name_counts(st, name):
    """Compare known historical names and status; unknowns do not become conflicts."""
    x = np.asarray(st, dtype=float)
    name_known = name.notna().to_numpy() & name.astype(str).str.strip().ne("").to_numpy()
    name_st = name.fillna("").astype(str).str.contains(r"\*?ST", case=False, regex=True).to_numpy()
    known = np.isin(x, [0,1]) & name_known
    return dict(pool=len(x), comparable=int(known.sum()), missing_name=int((~name_known).sum()),
                missing_status=int((~np.isin(x,[0,1])).sum()),
                name_st_status_not_st=int((known & name_st & (x==0)).sum()),
                status_st_name_not_st=int((known & ~name_st & (x==1)).sum()))
