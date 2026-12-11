"""Causal slot outcomes, fold targets and aggregate evaluation for cohort_v2_601d."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from algobench.ml.open5m_330_data import robust_scale
from research.eval_os.evaluate import statistics

START = "2024-01-02"
END = "2026-06-30"
DEV_END = "2025-09-30"
FEE = 6.8e-4
VOL_FLOOR = 0.005
COVERAGE = (.01, .025, .05, .10, .15, .20)
WINDOWS = ("entry", "m10", "morning", "close")
HORIZONS = ("morning", "close")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def date_bound(frame, *, expected=None):
    """Executed immediately after every parquet projection, before any joins."""
    d = pd.to_datetime(frame["date"], errors="raise")
    require(d.notna().all() and (d <= pd.Timestamp(END)).all(),
            "Input date exceeds the research cutoff or is unknown")
    if expected is not None:
        require((d == pd.Timestamp(expected)).all(), "Physical daily partition mismatch")
    return d.dt.strftime("%Y-%m-%d")


def code_column(s):
    s = s.astype(str).str.replace(r"\.XSHE$", "", regex=True).str.zfill(6)
    require(s.str.fullmatch(r"[03]\d{5}").all(), "Not a unique Shenzhen stock key")
    return s


def bool_true(series):
    # Nullable values must never become true through numpy's truth coercion.
    vals = series.astype("boolean")
    return vals.fillna(False).to_numpy(dtype=bool)


def event_pool(halted, start_quote_present):
    h = halted.astype("boolean")
    known = h.notna().to_numpy()
    return known, known & ~h.fillna(True).to_numpy(dtype=bool) & bool_true(start_quote_present)


def strict_quote(q, side):
    """Signed window requires full observed, uncrossed, positive real side."""
    p = q[f"{side}_mean"].to_numpy(dtype=float)
    qty = q[f"{side}_qty_mean"].to_numpy(dtype=float)
    return (
        np.isfinite(p) & (p > 0) & np.isfinite(qty) & (qty > 0)
        & q[f"no_{side}_seconds"].eq(0).fillna(False).to_numpy()
        & q["both_missing_seconds"].eq(0).fillna(False).to_numpy()
        & q["uncovered_seconds"].eq(0).fillna(False).to_numpy()
        & q["crossed_count"].eq(0).fillna(False).to_numpy()
        & bool_true(q["start_search_complete"])
        & q["missing_quote"].eq(False).fillna(False).to_numpy()
    )


def lagged_volatility(daily_return):
    """A dense session×stock grid: absent day stays absent, never compress time."""
    raw = daily_return.shift(1).rolling(20, min_periods=15).std(ddof=1)
    fallback = raw.isna()
    med = raw.median(axis=1).fillna(VOL_FLOOR)
    result = raw.T.fillna(med).T.clip(lower=VOL_FLOOR)
    return result, fallback


def lagged_cost(daily_cost):
    raw = daily_cost.shift(1).rolling(20, min_periods=5).mean()
    fallback = raw.isna()
    med = raw.median(axis=1).fillna(FEE)
    return raw.T.fillna(med).T.clip(lower=0), fallback


@dataclass
class Slots:
    """Dense daily account. Missing terminal quote is censoring, not cash."""
    entered: np.ndarray
    same_day: np.ndarray
    maturity: np.ndarray
    marked: np.ndarray
    via_proxy: np.ndarray
    gross: np.ndarray
    fee_only: np.ndarray
    actual: np.ndarray
    quote_cost: np.ndarray


def full_slots(*, eligible, entry_real, entry_px, entry_mid, exit_real,
               exit_px, exit_mid, next_px, next_mid, next_proxy, factor,
               terminal_mark, sell):
    """Resolve first observed future execution, or retain a censored mark.

    next_* describe each session's first usable signed true quote or
    declared minute proxy. Reverse calendar pass uses only strictly later
    sessions; factor converts all later prices into entry-day share units.
    """
    shape = eligible.shape
    n, m = shape
    require(all(a.shape == shape for a in (entry_real, entry_px, entry_mid,
            exit_real, exit_px, exit_mid, next_px, next_mid, next_proxy,
            factor, terminal_mark)), "Misaligned account grids")
    entered = eligible & entry_real
    same = entered & exit_real
    maturity = np.full(shape, -1, dtype=np.int32)
    marked = np.zeros(shape, bool)
    via_proxy = np.zeros(shape, bool)
    gross = np.full(shape, np.nan)
    actual = np.full(shape, np.nan)
    quote_cost = np.full(shape, np.nan)
    # A known attempted but unavailable entry is a cash slot.
    cash = eligible & ~entered
    gross[cash] = actual[cash] = 0.
    maturity[cash] = np.broadcast_to(np.arange(n)[:, None], shape)[cash]
    sign = -1 if sell else 1
    # Future stored adjusted prices are never used to form predictors.
    later = np.full(m, -1, dtype=np.int32)
    later_px, later_mid = np.full(m, np.nan), np.full(m, np.nan)
    later_proxy = np.zeros(m, bool)
    mark_px = np.full(m, np.nan)
    for t in range(n-1, -1, -1):
        valid_factor = np.isfinite(factor[t]) & (factor[t] > 0)
        new_mark = valid_factor & np.isfinite(terminal_mark[t]) & (terminal_mark[t] > 0)
        # Freeze the latest known mark as we pass earlier decisions.
        mark_px = np.where(~np.isfinite(mark_px) & new_mark, terminal_mark[t] * factor[t], mark_px)
        normal = same[t]
        delay = entered[t] & ~normal & valid_factor & (later >= 0)
        unresolved = entered[t] & ~normal & ~delay
        px = np.where(normal, exit_px[t],
                      np.divide(later_px, factor[t], out=np.full(m, np.nan), where=valid_factor))
        mid = np.where(normal, exit_mid[t],
                       np.divide(later_mid, factor[t], out=np.full(m, np.nan), where=valid_factor))
        markable = unresolved & valid_factor & np.isfinite(mark_px)
        px[unresolved] = np.nan
        mid[unresolved] = np.nan
        px[markable] = mark_px[markable] / factor[t, markable]
        mid[markable] = px[markable]
        ok = normal | delay | markable
        require((entry_px[t, entered[t]] > 0).all(), "Invalid entry price")
        actual[t, ok] = sign * (px[ok] / entry_px[t, ok] - 1)
        # Single-sided windows can have an indicative midpoint: use the
        # actually valid matched side if no genuine midpoint exists.
        m0 = np.where(np.isfinite(entry_mid[t]) & (entry_mid[t] > 0), entry_mid[t], entry_px[t])
        m1 = np.where(np.isfinite(mid) & (mid > 0), mid, px)
        gross[t, ok] = sign * (m1[ok] / m0[ok] - 1)
        quote_cost[t, normal] = gross[t, normal] - actual[t, normal] + FEE
        maturity[t, normal] = t
        maturity[t, delay] = later[delay]
        marked[t, unresolved] = True
        via_proxy[t, delay] = later_proxy[delay]
        valid_next = valid_factor & np.isfinite(next_px[t]) & (next_px[t] > 0)
        later[valid_next] = t
        later_px[valid_next] = next_px[t, valid_next] * factor[t, valid_next]
        # No fictitious spread at proxy exit: report proxy count explicitly.
        mm = np.where(np.isfinite(next_mid[t]) & (next_mid[t] > 0), next_mid[t], next_px[t])
        later_mid[valid_next] = mm[valid_next] * factor[t, valid_next]
        later_proxy[valid_next] = next_proxy[t, valid_next]
    fee = np.where(entered, FEE, 0.)
    return Slots(entered, same, maturity, marked, via_proxy, gross, gross-fee, actual-fee, quote_cost)


def target_for_fold(gross, maturity, pool, sigma, cutoff, new_target):
    """Normalize each decision day ONLY using labels matured before cutoff."""
    require(0 <= cutoff <= len(pool), "Invalid fold cutoff")
    out = np.full_like(gross, np.nan, dtype=np.float64)
    mature = pool & (maturity >= 0) & (maturity < cutoff)
    mature[cutoff:] = False
    for t in range(cutoff):
        used = mature[t] & np.isfinite(gross[t])
        if new_target:
            used &= np.isfinite(sigma[t]) & (sigma[t] > 0)
        if not used.any():
            continue
        r = gross[t, used]
        out[t, used] = (r-r.mean())/sigma[t, used] if new_target else robust_scale(r, threshold=6).values
    return out


def residual_labels(y, prior_oof, cutoff):
    """Inner OOF predictions must carry their source train cutoff."""
    values, fitted_before = prior_oof
    require(values.shape == y.shape and fitted_before.shape == (len(y),), "OOF provenance mismatch")
    t = np.arange(len(y))
    valid = (fitted_before >= 0) & (fitted_before <= t) & (t < cutoff)
    require(not np.isfinite(values[~valid & (t < cutoff)]).any(), "In-sample residual prediction")
    return np.where(valid[:, None] & np.isfinite(y), y-values, np.nan)


def rank_ic(score, label):
    good = np.isfinite(score) & np.isfinite(label)
    x, y = score[good], label[good]
    if len(x) < 2 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return float("nan")
    return float(np.corrcoef(rankdata(x), rankdata(y))[0, 1])


def evaluate_day(score, slot, t, eligible):
    """Full-book contributions use the eligible pool as fixed denominator.

    Return labels/fees include end-of-study marked slots, which remain
    explicitly censored; unknown unmarked slots make total P&L unknown.
    """
    n = int(eligible.sum())
    ranked = np.flatnonzero(eligible & np.isfinite(score))
    ranked = ranked[np.argsort(-score[ranked], kind="stable")]
    require(len(ranked) == n, "A model cannot shrink the pretrade pool")
    avg = np.nan
    benchmark_pool = eligible & np.isfinite(slot.gross[t])
    if benchmark_pool.any():
        avg = float(np.mean(slot.gross[t, benchmark_pool]))
    mature = eligible & (slot.maturity[t] >= 0)
    ic = rank_ic(score[mature], slot.actual[t, mature])
    gross_ic = rank_ic(score[mature], slot.gross[t, mature])
    rows = []
    endpoints = [0] + [math.ceil(n*q) for q in COVERAGE]
    for i, q in enumerate(COVERAGE):
        for band, start in (("cumulative", 0), ("marginal", endpoints[i])):
            ids = ranked[start:endpoints[i+1]]
            selected = len(ids)
            entered = slot.entered[t, ids]
            paired = slot.same_day[t, ids]
            day = slot.maturity[t, ids] - t
            actual = slot.actual[t, ids]
            has = np.isfinite(actual)
            censored = slot.marked[t, ids]
            complete = selected > 0 and has.all()
            tail = entered & ~paired & (day >= 1)
            # Benchmark exposure is only deployed entry notional, never cash.
            benchmark = avg * entered.astype(float)
            rec = dict(band=band, q=q, q_from=0 if band == "cumulative" else (0 if i==0 else COVERAGE[i-1]),
                       eligible=n, selected=selected, entered=int(entered.sum()),
                       paired=int(paired.sum()), cash=int((~entered).sum()),
                       t1=int((tail & (day==1)).sum()), t2=int((tail & (day==2)).sum()),
                       t3plus=int((tail & (day>=3)).sum()), censored=int(censored.sum()),
                       unpriced=int((~has).sum()), proxy=int(slot.via_proxy[t, ids].sum()),
                       win_count=int((entered & has & (actual>0)).sum()),
                       priced_entries=int((entered & has).sum()), paired_bp_sum=float(np.nansum(actual[paired])*1e4),
                       tail_bp_sum=float(np.nansum(actual[tail])*1e4),
                       tail_loss_bp_sum=float(np.nansum(np.minimum(actual[tail],0))*1e4),
                       all_loss_bp_sum=float(np.nansum(np.minimum(actual,0))*1e4),
                       censor_bp_sum=float(np.nansum(actual[censored])*1e4),
                       rank_ic=ic,gross_rank_ic=gross_ic)
            for name, val in (("gross",slot.gross[t,ids]),("fees",slot.fee_only[t,ids]),("real",actual)):
                rec[f"{name}_book_bp"] = float(np.sum(val)*1e4/n) if complete and n else float("nan")
                rec[f"{name}_known_book_bp"] = float(np.nansum(val)*1e4/n) if n else float("nan")
                rec[f"{name}_book_excess_bp"] = float(np.sum(val-benchmark)*1e4/n) if complete and n else float("nan")
                rec[f"{name}_bp_sum"] = float(np.nansum(val)*1e4)
            rows.append(rec)
    return rows


def summarize_daily(df):
    """No security keys or per-stock data in exported results."""
    output = []
    for segment, part in (("all", df),
                          ("dev", df.loc[df.date <= DEV_END]),
                          ("review", df.loc[df.date > DEV_END])):
        for keys, g in part.groupby(["horizon","side","arm","ranking","band","q","q_from"], sort=True):
            g = g.sort_values("date")
            h,side,arm,ranking,band,q,qfrom = keys
            r = dict(segment=segment, horizon=h, side=side, arm=arm, ranking=ranking,
                     band=band, q=q, q_from=qfrom, days=len(g))
            for c in ("eligible","selected","entered","paired","cash","t1","t2","t3plus","censored","unpriced","proxy","win_count","priced_entries"):
                r[c] = int(g[c].sum())
            r.update(mean_selected=float(g.selected.mean()), mean_entered=float(g.entered.mean()),
                     mean_completed=float((g.paired+g.t1+g.t2+g.t3plus).mean()),
                     completed_coverage=(r["paired"]+r["t1"]+r["t2"]+r["t3plus"])/r["eligible"],
                     actual_coverage=r["entered"]/r["eligible"],
                     entry_rate=r["entered"]/r["selected"] if r["selected"] else np.nan,
                     win_rate=r["win_count"]/r["priced_entries"] if r["priced_entries"] else np.nan,
                     paired_trade_bp=g.paired_bp_sum.sum()/r["paired"] if r["paired"] else np.nan,
                     tail_book_bp=float((g.tail_bp_sum/g.eligible).mean()),
                     tail_loss_book_bp=float((g.tail_loss_bp_sum/g.eligible).mean()),
                     tail_loss_fraction=float(g.tail_loss_bp_sum.sum()/g.all_loss_bp_sum.sum())
                       if g.all_loss_bp_sum.sum()<0 else np.nan,
                     censor_book_bp=float((g.censor_bp_sum/g.eligible).mean()),
                     tail_slot_share=(r["t1"]+r["t2"]+r["t3plus"])/r["entered"] if r["entered"] else np.nan)
            ic = statistics(g.rank_ic)
            gross_ic=statistics(g.gross_rank_ic)
            r.update(rank_ic=ic["mean"], icir=ic["ir"], rank_ic_nw_t=ic["hac_t"],
                     gross_rank_ic=gross_ic["mean"],gross_icir=gross_ic["ir"],gross_rank_ic_nw_t=gross_ic["hac_t"])
            for c in ("gross","fees","real"):
                agg = statistics(g[f"{c}_book_bp"])
                ex = statistics(g[f"{c}_book_excess_bp"])
                r[f"{c}_book_bp"] = agg["mean"] if agg["n"] == len(g) else np.nan
                r[f"{c}_known_book_bp"] = float(g[f"{c}_known_book_bp"].mean())
                r[f"{c}_book_excess_bp"] = ex["mean"] if ex["n"] == len(g) else np.nan
                r[f"{c}_nw_t"] = ex["hac_t"]
                r[f"{c}_complete_days"] = ex["n"]
                r[f"{c}_trade_bp"] = g[f"{c}_bp_sum"].sum()/r["priced_entries"] if r["priced_entries"] else np.nan
                if ex["n"] == len(g):
                    v = g[f"{c}_book_excess_bp"].to_numpy()/1e4
                    if (v>-1).all():
                        wealth = np.r_[1.,np.cumprod(1+v)]
                        r[f"{c}_cohort_max_dd_bp"] = float(np.min(wealth/np.maximum.accumulate(wealth)-1)*1e4)
                    else:
                        r[f"{c}_cohort_max_dd_bp"] = np.nan
                    r[f"{c}_worst_month_bp"] = float(g.groupby(g.date.str[:7])[f"{c}_book_excess_bp"].sum().min())
                else:
                    r[f"{c}_cohort_max_dd_bp"] = r[f"{c}_worst_month_bp"] = np.nan
            baselines = ("Anchor-344","Arm-00") if side=="buy" else ("Sell-AnchorSym","Sell-OldSym")
            for base in baselines:
                ref=part[(part.horizon==h)&(part.side==side)&(part.arm==base)&
                         (part.ranking=="direct")&(part.band==band)&(part.q==q)]
                joined=g.merge(ref[["date","real_book_excess_bp"]],on="date",suffixes=("","_base"),validate="one_to_one")
                require(len(joined)==len(g), "Missing paired comparator dates")
                diff=statistics(joined.real_book_excess_bp-joined.real_book_excess_bp_base)
                r[f"diff_{base}_bp"] = diff["mean"]
                r[f"diff_{base}_nw_t"] = diff["hac_t"]
                r[f"diff_{base}_n"] = diff["n"]
            output.append(r)
    return pd.DataFrame(output)
