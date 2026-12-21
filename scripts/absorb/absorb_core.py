"""Pure-NumPy intraday price-recovery factor ('absorb') diagnostic engine.

Preregistered specification (sirui-factor-1221 [absorb] v5):
- Pure 1-minute bar quote proxy on signed SZSE ordinary A-share rq1m-full cache
  (adjust_type="none", raw unadjusted CNY, tick = 0.01 CNY).
- Continuous-auction-only bars: AM 09:32..11:30 (indices 1..119; 09:31 excluded
  to avoid 09:25 opening call auction), PM 13:01..14:57 (indices 120..236;
  14:58..15:00 excluded to avoid SZSE closing call auction).
- Valid decision bars (b5): 194 minutes/day (AM 09:36..11:13, PM 13:05..14:40),
  guaranteeing b1..b5, skip b6, entry b7, and exit b22=b7+15 all stay strictly
  inside a single continuous-auction half-session.
- Baseline event on (b1, b2, b3):
    ret_3bar = close(b3) / open(b1) - 1 < 0
    turn_3bar = sum(total_turnover[b1..b3]) > 2.0 * median_20d_T_minus_1 (min 10 valid)
- Observation on (b4, b5):
    absorb = (close(b5) - min(low[b1..b3])) / max(max(high[b1..b3]) - min(low[b1..b3]), 0.01)
    bounce = (close(b5) - close(b3)) / close(b3)
- First qualifying event per stock per day (strictly causal).
- Entry = VWAP(b7) + 0.01, Exit = VWAP(b22) - 0.01, Net = (exit/entry - 1) - 6.8bp.
- Retains unbought, unclosed, and missing events in all denominators; never uses
  future buyability/sellability to enter the pool or select triggers.
"""
from __future__ import annotations

import math
import re
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

DEV_START = "2024-07-01"
DEV_END = "2025-09-30"
WARMUP_START = "2024-05-31"
WARMUP_END = "2024-06-28"

# Minute-end timestamps in minutes since midnight: 09:31..11:30 (571..690), 13:01..15:00 (781..900)
CLOCK = np.r_[571:691, 781:901].astype(np.int32)

# Decision bar b5 indices in 0..239:
# AM: b1 >= 1 (09:32) -> b5 >= 5 (09:36); b22 = b5 + 17 <= 119 (11:30) -> b5 <= 102 (11:13)
AM_DECISION_IDX = np.arange(5, 103, dtype=np.int32)
# PM: b1 >= 120 (13:01) -> b5 >= 124 (13:05); b22 = b5 + 17 <= 236 (14:57) -> b5 <= 219 (14:40)
PM_DECISION_IDX = np.arange(124, 220, dtype=np.int32)
DECISION_IDX = np.concatenate([AM_DECISION_IDX, PM_DECISION_IDX])
DECISION_MINUTES = CLOCK[DECISION_IDX]
N_DECISIONS = int(len(DECISION_IDX))  # 98 + 96 = 194

TICK_CNY = 0.01
FEE_TAX_DEC = 0.00068  # 6.8 bp
FEE_TAX_BP = 6.8
TURN_MULT_MIN = 2.0
HIST_WINDOW = 20
HIST_MIN_VALID = 10
MIN_CS_STOCKS = 20
TOP_BUDGET = 50

ORDINARY_SZSE_RE = re.compile(r"^[03]\d{5}\.XSHE$")

HALF_HOUR_SPECS: Tuple[Tuple[str, int, int], ...] = (
    ("09:30-10:00", 571, 600),
    ("10:00-10:30", 601, 630),
    ("10:30-11:00", 631, 660),
    ("11:00-11:30", 661, 690),
    ("13:00-13:30", 781, 810),
    ("13:30-14:00", 811, 840),
    ("14:00-14:30", 841, 870),
    ("14:30-15:00", 871, 900),
)
HALF_HOUR_LABELS: Tuple[str, ...] = tuple(spec[0] for spec in HALF_HOUR_SPECS)


def _build_half_hour_map() -> np.ndarray:
    out = np.full(N_DECISIONS, -1, dtype=np.int32)
    for b_idx, (_, lo, hi) in enumerate(HALF_HOUR_SPECS):
        mask = (DECISION_MINUTES >= lo) & (DECISION_MINUTES <= hi)
        out[mask] = b_idx
    if np.any(out < 0):
        raise RuntimeError("unmapped decision minute in half-hour buckets")
    return out


DECISION_HH_BUCKET = _build_half_hour_map()


def minute_label(minute_of_day: int) -> str:
    return f"{int(minute_of_day) // 60:02d}:{int(minute_of_day) % 60:02d}"


def check_dev_date(day: str, *, allow_warmup: bool = False) -> None:
    if not isinstance(day, str) or len(day) != 10:
        raise ValueError(f"invalid date format: {day!r}")
    if day > DEV_END:
        raise ValueError(f"holdout date forbidden (> {DEV_END}): {day}")
    lo = WARMUP_START if allow_warmup else DEV_START
    if day < lo:
        raise ValueError(f"date precedes allowed start ({lo}): {day}")


def rankdata_average(values: np.ndarray) -> np.ndarray:
    """Exact average-tie 1-based ranks matching scipy.stats.rankdata(method='average')."""
    a = np.asarray(values, dtype=np.float64)
    n = a.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    if not np.all(np.isfinite(a)):
        raise ValueError("rankdata_average requires finite values")
    order = np.argsort(a, kind="mergesort")
    sorted_a = a[order]
    # Find boundaries where consecutive sorted values differ
    diff = np.empty(n, dtype=bool)
    diff[0] = True
    diff[1:] = sorted_a[1:] != sorted_a[:-1]
    starts = np.flatnonzero(diff)
    ends = np.empty_like(starts)
    ends[:-1] = starts[1:]
    ends[-1] = n
    # Average 1-based rank for tie block [s, e) is (s + 1 + e) / 2.0
    avg_ranks = 0.5 * (starts + ends + 1.0)
    counts = ends - starts
    ranked_sorted = np.repeat(avg_ranks, counts)
    ranks = np.empty(n, dtype=np.float64)
    ranks[order] = ranked_sorted
    return ranks


def pearson_corr(x: np.ndarray, y: np.ndarray) -> float:
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    good = np.isfinite(x) & np.isfinite(y)
    if int(good.sum()) < 2:
        return float("nan")
    xv = x[good]
    yv = y[good]
    xm = xv - xv.mean()
    ym = yv - yv.mean()
    nx = float(np.dot(xm, xm))
    ny = float(np.dot(ym, ym))
    if nx <= 0.0 or ny <= 0.0:
        return float("nan")
    val = float(np.dot(xm, ym) / math.sqrt(nx * ny))
    return max(-1.0, min(1.0, val))


def spearman_corr(x: np.ndarray, y: np.ndarray) -> float:
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    good = np.isfinite(x) & np.isfinite(y)
    if int(good.sum()) < 2:
        return float("nan")
    return pearson_corr(rankdata_average(x[good]), rankdata_average(y[good]))


def _fwl_residual_corr(rx: np.ndarray, ry: np.ndarray, design: np.ndarray, *,
                       extra_df_lost: int = 0) -> float:
    """Frisch-Waugh-Lovell residual Pearson correlation on finite arrays."""
    n = rx.size
    if n < 3:
        return float("nan")
    xy = np.column_stack((rx, ry))
    coef, _, rank, _ = np.linalg.lstsq(design, xy, rcond=None)
    if n - int(rank) - extra_df_lost < 2:
        return float("nan")
    res = xy - design @ coef
    orig_norm = np.linalg.norm(xy, axis=0)
    res_norm = np.linalg.norm(res, axis=0)
    if np.any(orig_norm <= 0.0) or np.any(res_norm <= 1e-12 * orig_norm):
        return float("nan")
    return pearson_corr(res[:, 0], res[:, 1])


def partial_spearman_fwl(x: np.ndarray, y: np.ndarray, controls: np.ndarray) -> float:
    """Partial Spearman rank correlation of x and y controlling for columns of controls."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    c = np.asarray(controls, dtype=np.float64)
    if c.ndim == 1:
        c = c[:, None]
    good = np.isfinite(x) & np.isfinite(y) & np.all(np.isfinite(c), axis=1)
    n = int(good.sum())
    if n < c.shape[1] + 3:
        return float("nan")
    rx = rankdata_average(x[good])
    ry = rankdata_average(y[good])
    rc = np.column_stack([rankdata_average(c[good, j]) for j in range(c.shape[1])])
    design = np.column_stack([np.ones(n, dtype=np.float64), rc])
    return _fwl_residual_corr(rx, ry, design)


def cross_section_metrics(
    absorb: np.ndarray,
    bounce: np.ndarray,
    net_ret: np.ndarray,
    controls5: np.ndarray,
) -> Dict[str, float]:
    """Compute direct and partial Spearman correlations on a single minute cross-section.

    controls5 columns order:
      0: ret_3bar, 1: turn_mult_3bar, 2: hist_turn_med, 3: price_b5, 4: bounce
    """
    n = absorb.size
    if n < MIN_CS_STOCKS:
        return {
            "partial_absorb_ctrl5": float("nan"),
            "direct_absorb": float("nan"),
            "direct_bounce": float("nan"),
            "partial_absorb_ctrl4": float("nan"),
            "partial_bounce_ctrl4": float("nan"),
        }
    ra = rankdata_average(absorb)
    ry = rankdata_average(net_ret)
    rc = np.column_stack([rankdata_average(controls5[:, j]) for j in range(5)])
    rb = rc[:, 4]  # controls5[:, 4] is bounce
    ones = np.ones(n, dtype=np.float64)
    design5 = np.column_stack([ones, rc])
    design4 = np.column_stack([ones, rc[:, :4]])
    return {
        "partial_absorb_ctrl5": _fwl_residual_corr(ra, ry, design5),
        "direct_absorb": pearson_corr(ra, ry),
        "direct_bounce": pearson_corr(rb, ry),
        "partial_absorb_ctrl4": _fwl_residual_corr(ra, ry, design4),
        "partial_bounce_ctrl4": _fwl_residual_corr(rb, ry, design4),
    }


def half_hour_demeaned_metrics(
    absorb: np.ndarray,
    bounce: np.ndarray,
    net_ret: np.ndarray,
    controls5: np.ndarray,
    minute_ids: np.ndarray,
) -> Dict[str, float]:
    """Within-half-hour minute-demeaned rank correlations (minute fixed effects)."""
    n = absorb.size
    if n < MIN_CS_STOCKS:
        return {
            "hh_partial_absorb_ctrl5": float("nan"),
            "hh_direct_absorb": float("nan"),
            "hh_direct_bounce": float("nan"),
            "hh_partial_absorb_ctrl4": float("nan"),
            "hh_partial_bounce_ctrl4": float("nan"),
            "hh_n_minutes": 0,
            "hh_effective_n": 0,
        }
    uniq_m, inv, counts = np.unique(minute_ids, return_inverse=True, return_counts=True)
    n_minutes = int(uniq_m.size)
    effective_n = int(counts[counts >= 2].sum())
    if n - n_minutes - 5 < 2 or effective_n < 7:
        return {
            "hh_partial_absorb_ctrl5": float("nan"),
            "hh_direct_absorb": float("nan"),
            "hh_direct_bounce": float("nan"),
            "hh_partial_absorb_ctrl4": float("nan"),
            "hh_partial_bounce_ctrl4": float("nan"),
            "hh_n_minutes": n_minutes,
            "hh_effective_n": effective_n,
        }
    ra = rankdata_average(absorb)
    ry = rankdata_average(net_ret)
    rc = np.column_stack([rankdata_average(controls5[:, j]) for j in range(5)])

    # Demean every ranked column by exact minute (Frisch-Waugh minute fixed effects)
    mat = np.column_stack([ra, ry, rc])  # shape (n, 7)
    sums = np.zeros((n_minutes, 7), dtype=np.float64)
    np.add.at(sums, inv, mat)
    means = sums / counts[:, None]
    dm = mat - means[inv]

    ra_dm = dm[:, 0]
    ry_dm = dm[:, 1]
    rc_dm = dm[:, 2:7]
    rb_dm = rc_dm[:, 4]

    return {
        "hh_partial_absorb_ctrl5": _fwl_residual_corr(ra_dm, ry_dm, rc_dm, extra_df_lost=n_minutes),
        "hh_direct_absorb": pearson_corr(ra_dm, ry_dm),
        "hh_direct_bounce": pearson_corr(rb_dm, ry_dm),
        "hh_partial_absorb_ctrl4": _fwl_residual_corr(ra_dm, ry_dm, rc_dm[:, :4], extra_df_lost=n_minutes),
        "hh_partial_bounce_ctrl4": _fwl_residual_corr(rb_dm, ry_dm, rc_dm[:, :4], extra_df_lost=n_minutes),
        "hh_n_minutes": n_minutes,
        "hh_effective_n": effective_n,
    }


def newey_west_hac(values: Sequence[float], *, hac_lag: int = 5) -> Dict[str, Optional[float]]:
    """Gap-preserving Bartlett Newey-West HAC(5) matching research.eval_os.evaluate.statistics."""
    a = np.asarray(values, dtype=np.float64)
    if a.ndim != 1:
        raise ValueError("newey_west_hac requires 1D array")
    valid = np.isfinite(a)
    n = int(valid.sum())
    n_total = int(a.size)
    if n == 0:
        return {
            "n": 0,
            "n_total": n_total,
            "mean": None,
            "std": None,
            "hac_se": None,
            "hac_t": None,
            "ci95_low": None,
            "ci95_high": None,
            "win_rate": None,
            "hac_lag": 0,
        }
    lag = min(hac_lag, max(0, n_total - 1))
    observed = a[valid]
    mean = float(observed.mean())
    degenerate = n > 1 and bool(np.all(observed == observed[0]))
    sd = 0.0 if degenerate else (float(observed.std(ddof=1)) if n > 1 else float("nan"))
    z = np.zeros_like(a) if degenerate else np.where(valid, a - mean, 0.0)
    lrvar_num = float(z @ z) + sum(
        2.0 * (1.0 - k / (lag + 1.0)) * float(z[k:] @ z[:-k]) for k in range(1, lag + 1)
    )
    lrvar = max(0.0, lrvar_num) / (n - 1) if n > 1 else float("nan")
    se = math.sqrt(lrvar / n) if (n > 1 and np.isfinite(lrvar)) else float("nan")
    tstat = mean / se if (np.isfinite(se) and se > 0.0) else float("nan")
    ci_lo = mean - 1.96 * se if np.isfinite(se) else float("nan")
    ci_hi = mean + 1.96 * se if np.isfinite(se) else float("nan")
    win_rate = float((observed > 0.0).mean())

    def _clean(v: float) -> Optional[float]:
        return None if not np.isfinite(v) else float(v)

    return {
        "n": n,
        "n_total": n_total,
        "mean": _clean(mean),
        "std": _clean(sd),
        "hac_se": _clean(se),
        "hac_t": _clean(tstat),
        "ci95_low": _clean(ci_lo),
        "ci95_high": _clean(ci_hi),
        "win_rate": _clean(win_rate),
        "hac_lag": int(lag),
    }


class Rolling3BarTurnoverHistory:
    """Strictly causal T-1 20-day rolling median of per-stock 3-bar turnover."""

    def __init__(self, *, window: int = HIST_WINDOW, min_valid: int = HIST_MIN_VALID,
                 initial_capacity: int = 3200):
        self.window = int(window)
        self.min_valid = int(min_valid)
        self.n_decisions = N_DECISIONS
        self.capacity = int(initial_capacity)
        self.code_to_id: Dict[str, int] = {}
        self.buf = np.full((self.window, self.capacity, self.n_decisions), np.nan, dtype=np.float64)
        self.pos = 0
        self.days_seen = 0

    def _ensure_capacity(self, needed: int) -> None:
        if needed <= self.capacity:
            return
        new_cap = max(needed + 256, int(self.capacity * 1.5))
        new_buf = np.full((self.window, new_cap, self.n_decisions), np.nan, dtype=np.float64)
        new_buf[:, :self.capacity, :] = self.buf
        self.buf = new_buf
        self.capacity = new_cap

    def map_codes(self, codes: Sequence[str]) -> np.ndarray:
        ids = np.empty(len(codes), dtype=np.int32)
        for i, c in enumerate(codes):
            idx = self.code_to_id.get(c)
            if idx is None:
                idx = len(self.code_to_id)
                self.code_to_id[c] = idx
            ids[i] = idx
        self._ensure_capacity(len(self.code_to_id))
        return ids

    def query_median(self, stock_ids: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Return (median, valid_count) of shape (len(stock_ids), N_DECISIONS) using T-1 history only."""
        n = int(stock_ids.size)
        if self.days_seen == 0 or n == 0:
            return (
                np.full((n, self.n_decisions), np.nan, dtype=np.float64),
                np.zeros((n, self.n_decisions), dtype=np.int16),
            )
        active_w = min(self.days_seen, self.window)
        # Extract slice (active_w, n, N_DECISIONS)
        sub = self.buf[:active_w, stock_ids, :]
        valid_mask = np.isfinite(sub)
        counts = valid_mask.sum(axis=0).astype(np.int16)
        if self.days_seen < self.min_valid:
            return np.full((n, self.n_decisions), np.nan, dtype=np.float64), counts
        # Vectorized exact median via sort along axis 0 (NaNs sort to the end)
        sorted_sub = np.sort(sub, axis=0)
        lo_idx = np.maximum((counts - 1) // 2, 0)
        hi_idx = np.maximum(counts // 2, 0)
        rows = np.arange(n)[:, None]
        cols = np.arange(self.n_decisions)[None, :]
        med = 0.5 * (sorted_sub[lo_idx, rows, cols] + sorted_sub[hi_idx, rows, cols])
        med = np.where(counts >= self.min_valid, med, np.nan)
        return med, counts

    def update(self, stock_ids: np.ndarray, turn_3bar: np.ndarray) -> None:
        """Record day t's 3-bar turnover AFTER day t evaluation (strictly causal)."""
        self._ensure_capacity(len(self.code_to_id))
        slot = self.buf[self.pos]
        slot[:, :] = np.nan
        clean = np.where(np.isfinite(turn_3bar) & (turn_3bar >= 0.0), turn_3bar, np.nan)
        slot[stock_ids, :] = clean
        self.pos = (self.pos + 1) % self.window
        self.days_seen += 1


def compute_3bar_features(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    turnover: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized 3-bar and 5-bar signal ingredients across all 194 decision minutes.

    Input shape: (N_stocks, 240).
    Returns arrays of shape (N_stocks, 194):
      turn_3bar, ret_3bar, high3, low3, close3, close5
    """
    b1 = DECISION_IDX - 4
    b2 = DECISION_IDX - 3
    b3 = DECISION_IDX - 2
    b5 = DECISION_IDX

    t1 = turnover[:, b1]
    t2 = turnover[:, b2]
    t3 = turnover[:, b3]
    turn_ok = (
        np.isfinite(t1) & np.isfinite(t2) & np.isfinite(t3)
        & (t1 >= 0.0) & (t2 >= 0.0) & (t3 >= 0.0)
    )
    turn_3bar = np.where(turn_ok, t1 + t2 + t3, np.nan)

    o1 = open_[:, b1]
    c3 = close[:, b3]
    c5 = close[:, b5]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret_ok = np.isfinite(o1) & np.isfinite(c3) & (o1 > 0.0) & (c3 > 0.0)
        ret_3bar = np.where(ret_ok, c3 / o1 - 1.0, np.nan)

    high3 = np.maximum(np.maximum(high[:, b1], high[:, b2]), high[:, b3])
    low3 = np.minimum(np.minimum(low[:, b1], low[:, b2]), low[:, b3])
    return turn_3bar, ret_3bar, high3, low3, c3, c5


def _top50_arm_eval(
    order_idx: np.ndarray,
    status: np.ndarray,
    net_bp_priced: np.ndarray,
    gross_bp_priced: np.ndarray,
    net_bp_mark: np.ndarray,
    budget: int = TOP_BUDGET,
) -> Tuple[np.ndarray, Dict[str, object]]:
    chosen = order_idx[:budget]
    intents = int(chosen.size)
    cash_slots = int(budget - intents)
    st = status[chosen]
    is_priced = st == 0
    is_unbought = st == 1
    is_unclosed = st == 2
    is_missing = st == 3

    slot_closed_bp = np.where(is_priced, net_bp_priced[chosen], 0.0)
    slot_gross_bp = np.where(is_priced, gross_bp_priced[chosen], 0.0)
    slot_unclosed_mark_bp = np.where(is_unclosed & np.isfinite(net_bp_mark[chosen]), net_bp_mark[chosen], 0.0)
    slot_mark_bp = slot_closed_bp + slot_unclosed_mark_bp

    return chosen, {
        "intents": intents,
        "cash_slots": cash_slots,
        "priced": int(is_priced.sum()),
        "unbought": int(is_unbought.sum()),
        "unclosed": int(is_unclosed.sum()),
        "missing": int(is_missing.sum()),
        "gross_closed_bp": float(slot_gross_bp.sum() / budget),
        "net_bp_closed_only": float(slot_closed_bp.sum() / budget),
        "unclosed_mark_contrib_bp": float(slot_unclosed_mark_bp.sum() / budget),
        "net_bp_mark_close": float(slot_mark_bp.sum() / budget),
        "slot_mark_bp": slot_mark_bp,
        "slot_closed_bp": slot_closed_bp,
    }


def evaluate_day(
    day: str,
    codes: Sequence[str],
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    turnover: np.ndarray,
    history: Rolling3BarTurnoverHistory,
    *,
    is_warmup: bool = False,
) -> Tuple[Optional[Dict[str, object]], np.ndarray]:
    """Evaluate one trading day strictly causally, then update T-1 history.

    Returns (anonymous_day_record_or_None_if_warmup, triggered_global_stock_ids).
    """
    check_dev_date(day, allow_warmup=is_warmup)
    n_stocks = len(codes)
    if open_.shape != (n_stocks, 240):
        raise ValueError(f"unexpected minute matrix shape {open_.shape} for {n_stocks} stocks")
    if len(set(codes)) != n_stocks:
        raise ValueError(f"duplicate stock codes on {day}")
    for c in codes:
        if not ORDINARY_SZSE_RE.match(c):
            raise ValueError(f"non-ordinary SZSE code in pool on {day}: {c}")

    stock_ids = history.map_codes(codes)
    turn_3bar, ret_3bar, high3, low3, close3, close5 = compute_3bar_features(
        open_, high, low, close, turnover
    )

    if is_warmup:
        history.update(stock_ids, turn_3bar)
        return None, np.empty(0, dtype=np.int32)

    # Strictly T-1 rolling 20-day median query BEFORE updating history with day t
    hist_med, hist_cnt = history.query_median(stock_ids)
    history.update(stock_ids, turn_3bar)

    with np.errstate(invalid="ignore", divide="ignore"):
        turn_mult = turn_3bar / np.where(hist_med > 0.0, hist_med, np.nan)
        range3 = high3 - low3
        denom = np.maximum(range3, TICK_CNY)
        absorb_mat = (close5 - low3) / denom
        bounce_mat = (close5 - close3) / close3

    # Baseline event + valid observation bars (strictly known at b5 close)
    qual = (
        np.isfinite(ret_3bar) & (ret_3bar < 0.0)
        & (hist_cnt >= history.min_valid)
        & np.isfinite(hist_med) & (hist_med > 0.0)
        & np.isfinite(turn_3bar) & (turn_3bar > TURN_MULT_MIN * hist_med)
        & np.isfinite(high3) & np.isfinite(low3) & (low3 > 0.0) & (high3 >= low3)
        & np.isfinite(close3) & (close3 > 0.0)
        & np.isfinite(close5) & (close5 > 0.0)
        & np.isfinite(absorb_mat) & np.isfinite(bounce_mat)
        & np.isfinite(turn_mult)
    )

    # First qualifying decision minute per stock per day (chronological order)
    has_trigger = qual.any(axis=1)
    trig_rows = np.flatnonzero(has_trigger)
    trig_dec_pos = np.argmax(qual[trig_rows], axis=1).astype(np.int32)
    n_triggered = int(trig_rows.size)
    trig_global_ids = stock_ids[trig_rows]

    # Extract decision-time factor & 5 controls for triggered events
    t_b5_idx = DECISION_IDX[trig_dec_pos]
    t_minute = DECISION_MINUTES[trig_dec_pos]
    t_hh = DECISION_HH_BUCKET[trig_dec_pos]
    t_absorb = absorb_mat[trig_rows, trig_dec_pos]
    t_bounce = bounce_mat[trig_rows, trig_dec_pos]
    t_ret3 = ret_3bar[trig_rows, trig_dec_pos]
    t_tmult = turn_mult[trig_rows, trig_dec_pos]
    t_hmed = hist_med[trig_rows, trig_dec_pos]
    t_px5 = close5[trig_rows, trig_dec_pos]
    t_controls5 = np.column_stack([t_ret3, t_tmult, t_hmed, t_px5, t_bounce])

    # Execution proxy on b7 = b5 + 2 and b22 = b5 + 17 (pure minute-bar VWAP)
    entry_bar = t_b5_idx + 2
    exit_bar = t_b5_idx + 17
    e_vol = volume[trig_rows, entry_bar]
    e_amt = turnover[trig_rows, entry_bar]
    x_vol = volume[trig_rows, exit_bar]
    x_amt = turnover[trig_rows, exit_bar]
    x_close = close[trig_rows, exit_bar]

    # Mutually exclusive classification:
    # 0 = priced (bought & closed), 1 = unbought, 2 = unclosed, 3 = missing_bar
    entry_finite = np.isfinite(e_vol) & np.isfinite(e_amt) & (e_vol >= 0.0) & (e_amt >= 0.0)
    exit_finite = np.isfinite(x_vol) & np.isfinite(x_amt) & (x_vol >= 0.0) & (x_amt >= 0.0)
    is_missing = (~entry_finite) | (~exit_finite)
    with np.errstate(invalid="ignore", divide="ignore"):
        entry_vwap = np.where((~is_missing) & (e_vol > 0.0) & (e_amt > 0.0), e_amt / e_vol, np.nan)
        exit_vwap = np.where((~is_missing) & (x_vol > 0.0) & (x_amt > 0.0), x_amt / x_vol, np.nan)
    bought = (~is_missing) & np.isfinite(entry_vwap) & (entry_vwap > 0.0)
    closed = bought & np.isfinite(exit_vwap) & (exit_vwap > TICK_CNY)
    is_unbought = (~is_missing) & (~bought)
    is_unclosed = bought & (~closed)

    status = np.full(n_triggered, 3, dtype=np.int8)
    status[is_unbought] = 1
    status[is_unclosed] = 2
    status[closed] = 0

    with np.errstate(invalid="ignore", divide="ignore"):
        buy_exec = entry_vwap + TICK_CNY
        sell_exec = exit_vwap - TICK_CNY
        gross_ret = np.where(closed, exit_vwap / entry_vwap - 1.0, np.nan)
        net_ret = np.where(closed, (sell_exec / buy_exec - 1.0) - FEE_TAX_DEC, np.nan)
        # Non-leaking mark-to-b22-close for unclosed positions (diagnostic transparency)
        mark_ok = is_unclosed & np.isfinite(x_close) & (x_close > TICK_CNY)
        net_ret_mark = np.where(
            mark_ok, ((x_close - TICK_CNY) / buy_exec - 1.0) - FEE_TAX_DEC, np.nan
        )

    net_bp_priced = net_ret * 1e4
    gross_bp_priced = gross_ret * 1e4
    net_bp_mark = net_ret_mark * 1e4

    n_priced = int((status == 0).sum())
    n_unbought = int((status == 1).sum())
    n_unclosed = int((status == 2).sum())
    n_missing = int((status == 3).sum())
    if n_priced + n_unbought + n_unclosed + n_missing != n_triggered:
        raise RuntimeError(f"trigger status conservation failed on {day}")

    # Track minute-level coverage and cross-sections (gate: N_priced >= 20)
    minute_trig_counts = np.bincount(trig_dec_pos, minlength=N_DECISIONS)
    priced_mask = status == 0
    minute_priced_counts = np.bincount(trig_dec_pos[priced_mask], minlength=N_DECISIONS)
    active_minutes = int((minute_trig_counts > 0).sum())
    minutes_ge20_trig = int((minute_trig_counts >= MIN_CS_STOCKS).sum())
    valid_min_positions = np.flatnonzero(minute_priced_counts >= MIN_CS_STOCKS)
    valid_minute_cells = int(valid_min_positions.size)

    cs_metric_names = (
        "partial_absorb_ctrl5",
        "direct_absorb",
        "direct_bounce",
        "partial_absorb_ctrl4",
        "partial_bounce_ctrl4",
    )
    min_vals: Dict[str, List[float]] = {k: [] for k in cs_metric_names}
    min_weights: List[int] = []
    for m_pos in valid_min_positions:
        idx = np.flatnonzero((trig_dec_pos == m_pos) & priced_mask)
        res = cross_section_metrics(t_absorb[idx], t_bounce[idx], net_ret[idx], t_controls5[idx])
        for k in cs_metric_names:
            min_vals[k].append(res[k])
        min_weights.append(int(idx.size))

    def _agg_weighted(vals: List[float], weights: List[int]) -> Tuple[Optional[float], Optional[float]]:
        if not vals:
            return None, None
        arr = np.asarray(vals, dtype=np.float64)
        w = np.asarray(weights, dtype=np.float64)
        ok = np.isfinite(arr)
        if not ok.any():
            return None, None
        ew = float(arr[ok].mean())
        ww = float(np.sum(arr[ok] * w[ok]) / np.sum(w[ok]))
        return ew, ww

    min_daily: Dict[str, Optional[float]] = {}
    for k in cs_metric_names:
        ew, ww = _agg_weighted(min_vals[k], min_weights)
        min_daily[f"min_{k}_ew"] = ew
        min_daily[f"min_{k}_nw"] = ww

    # Half-hour pooled within-minute demeaned supplement (8 buckets)
    hh_metric_names = (
        "hh_partial_absorb_ctrl5",
        "hh_direct_absorb",
        "hh_direct_bounce",
        "hh_partial_absorb_ctrl4",
        "hh_partial_bounce_ctrl4",
    )
    hh_bucket_records: Dict[str, Dict[str, object]] = {}
    hh_vals: Dict[str, List[float]] = {k: [] for k in hh_metric_names}
    hh_weights: List[int] = []
    valid_hh_buckets = 0
    for b_idx, label in enumerate(HALF_HOUR_LABELS):
        b_all = np.flatnonzero(t_hh == b_idx)
        b_priced = b_all[status[b_all] == 0]
        b_res = half_hour_demeaned_metrics(
            t_absorb[b_priced],
            t_bounce[b_priced],
            net_ret[b_priced],
            t_controls5[b_priced],
            t_minute[b_priced],
        )
        is_valid_bucket = np.isfinite(b_res["hh_partial_absorb_ctrl5"])
        if is_valid_bucket:
            valid_hh_buckets += 1
            hh_weights.append(int(b_priced.size))
            for k in hh_metric_names:
                hh_vals[k].append(b_res[k])
        hh_bucket_records[label] = {
            "triggered": int(b_all.size),
            "priced": int(b_priced.size),
            "unbought": int((status[b_all] == 1).sum()),
            "unclosed": int((status[b_all] == 2).sum()),
            "missing": int((status[b_all] == 3).sum()),
            "n_minutes": int(b_res["hh_n_minutes"]),
            "effective_n": int(b_res["hh_effective_n"]),
            "valid": bool(is_valid_bucket),
            "partial_absorb_ctrl5": None if not np.isfinite(b_res["hh_partial_absorb_ctrl5"]) else float(b_res["hh_partial_absorb_ctrl5"]),
            "direct_absorb": None if not np.isfinite(b_res["hh_direct_absorb"]) else float(b_res["hh_direct_absorb"]),
            "direct_bounce": None if not np.isfinite(b_res["hh_direct_bounce"]) else float(b_res["hh_direct_bounce"]),
        }

    hh_daily: Dict[str, Optional[float]] = {}
    for k in hh_metric_names:
        ew, ww = _agg_weighted(hh_vals[k], hh_weights)
        hh_daily[f"{k}_ew"] = ew
        hh_daily[f"{k}_nw"] = ww

    # Auxiliary chronological top-50 equal-budget contrast (NO future buyability filter!)
    # Deterministic tie-break: (decision_minute ASC, -factor ASC, stock_code ASC)
    trig_code_rank = np.argsort(np.argsort([codes[r] for r in trig_rows])) if n_triggered else np.empty(0, dtype=np.int32)
    order_absorb = np.lexsort((trig_code_rank, -t_absorb, t_minute)) if n_triggered else np.empty(0, dtype=np.int32)
    order_bounce = np.lexsort((trig_code_rank, -t_bounce, t_minute)) if n_triggered else np.empty(0, dtype=np.int32)

    chosen_a, arm_a = _top50_arm_eval(order_absorb, status, net_bp_priced, gross_bp_priced, net_bp_mark)
    chosen_b, arm_b = _top50_arm_eval(order_bounce, status, net_bp_priced, gross_bp_priced, net_bp_mark)

    set_a = set(int(i) for i in chosen_a)
    set_b = set(int(i) for i in chosen_b)
    common_set = set_a & set_b
    a_only_set = set_a - set_b
    b_only_set = set_b - set_a

    def _subset_bp(chosen: np.ndarray, slot_bp: np.ndarray, subset: set) -> float:
        if not subset or chosen.size == 0:
            return 0.0
        mask = np.array([int(i) in subset for i in chosen], dtype=bool)
        return float(slot_bp[mask].sum() / TOP_BUDGET)

    a_only_mark_bp = _subset_bp(chosen_a, arm_a["slot_mark_bp"], a_only_set)
    b_only_mark_bp = _subset_bp(chosen_b, arm_b["slot_mark_bp"], b_only_set)
    a_only_closed_bp = _subset_bp(chosen_a, arm_a["slot_closed_bp"], a_only_set)
    b_only_closed_bp = _subset_bp(chosen_b, arm_b["slot_closed_bp"], b_only_set)

    diff_mark_bp = float(arm_a["net_bp_mark_close"] - arm_b["net_bp_mark_close"])
    diff_closed_bp = float(arm_a["net_bp_closed_only"] - arm_b["net_bp_closed_only"])
    if abs(diff_mark_bp - (a_only_mark_bp - b_only_mark_bp)) > 1e-9:
        raise RuntimeError(f"top50 mark diff reconciliation failed on {day}")
    if abs(diff_closed_bp - (a_only_closed_bp - b_only_closed_bp)) > 1e-9:
        raise RuntimeError(f"top50 closed diff reconciliation failed on {day}")

    cutoff_min_a = minute_label(int(t_minute[chosen_a[-1]])) if chosen_a.size else None
    cutoff_min_b = minute_label(int(t_minute[chosen_b[-1]])) if chosen_b.size else None

    # Clean non-security daily record (ZERO stock codes!)
    record: Dict[str, object] = {
        "date": day,
        "pool_stocks": int(n_stocks),
        "hist_ready_stock_windows": int((hist_cnt >= history.min_valid).sum()),
        "total_stock_windows": int(n_stocks * N_DECISIONS),
        "n_triggered": n_triggered,
        "n_priced": n_priced,
        "n_unbought": n_unbought,
        "n_unclosed": n_unclosed,
        "n_missing": n_missing,
        "priced_rate": float(n_priced / n_triggered) if n_triggered else None,
        "mean_priced_net_bp": float(net_bp_priced[priced_mask].mean()) if n_priced else None,
        "mean_priced_gross_bp": float(gross_bp_priced[priced_mask].mean()) if n_priced else None,
        "active_minutes": active_minutes,
        "minutes_ge20_trig": minutes_ge20_trig,
        "valid_minute_cells": valid_minute_cells,
        "covered_minute_day": int(valid_minute_cells > 0),
        "mean_valid_minute_cs_n": float(np.mean(min_weights)) if min_weights else None,
        "valid_hh_buckets": valid_hh_buckets,
        "covered_hh_day": int(valid_hh_buckets > 0),
        "mean_valid_hh_n": float(np.mean(hh_weights)) if hh_weights else None,
        **min_daily,
        **hh_daily,
        "top50_absorb_intents": int(arm_a["intents"]),
        "top50_absorb_cash_slots": int(arm_a["cash_slots"]),
        "top50_absorb_priced": int(arm_a["priced"]),
        "top50_absorb_unbought": int(arm_a["unbought"]),
        "top50_absorb_unclosed": int(arm_a["unclosed"]),
        "top50_absorb_missing": int(arm_a["missing"]),
        "top50_absorb_gross_closed_bp": float(arm_a["gross_closed_bp"]),
        "top50_absorb_net_bp_closed_only": float(arm_a["net_bp_closed_only"]),
        "top50_absorb_unclosed_mark_bp": float(arm_a["unclosed_mark_contrib_bp"]),
        "top50_absorb_net_bp_mark_close": float(arm_a["net_bp_mark_close"]),
        "top50_absorb_cutoff_minute": cutoff_min_a,
        "top50_bounce_intents": int(arm_b["intents"]),
        "top50_bounce_cash_slots": int(arm_b["cash_slots"]),
        "top50_bounce_priced": int(arm_b["priced"]),
        "top50_bounce_unbought": int(arm_b["unbought"]),
        "top50_bounce_unclosed": int(arm_b["unclosed"]),
        "top50_bounce_missing": int(arm_b["missing"]),
        "top50_bounce_gross_closed_bp": float(arm_b["gross_closed_bp"]),
        "top50_bounce_net_bp_closed_only": float(arm_b["net_bp_closed_only"]),
        "top50_bounce_unclosed_mark_bp": float(arm_b["unclosed_mark_contrib_bp"]),
        "top50_bounce_net_bp_mark_close": float(arm_b["net_bp_mark_close"]),
        "top50_bounce_cutoff_minute": cutoff_min_b,
        "top50_common_count": int(len(common_set)),
        "top50_absorb_only_count": int(len(a_only_set)),
        "top50_bounce_only_count": int(len(b_only_set)),
        "top50_diff_net_bp_mark_close": diff_mark_bp,
        "top50_diff_net_bp_closed_only": diff_closed_bp,
        "top50_absorb_only_mark_bp": a_only_mark_bp,
        "top50_bounce_only_mark_bp": b_only_mark_bp,
        "top50_absorb_only_closed_bp": a_only_closed_bp,
        "top50_bounce_only_closed_bp": b_only_closed_bp,
        "half_hours": hh_bucket_records,
    }
    return record, trig_global_ids


def _series_from_records(records: Sequence[Mapping[str, object]], key: str) -> np.ndarray:
    return np.array(
        [np.nan if r.get(key) is None else float(r[key]) for r in records],
        dtype=np.float64,
    )


def summarize_slice(
    records: Sequence[Mapping[str, object]],
    *,
    unique_triggered_stocks: Optional[int] = None,
    unique_pool_stocks: Optional[int] = None,
) -> Dict[str, object]:
    """Compute HAC(5) summary, denominators, coverage, and half-hour breakdown for a day slice."""
    n_days = len(records)
    metrics_keys = [
        "min_partial_absorb_ctrl5_ew",
        "min_direct_absorb_ew",
        "min_direct_bounce_ew",
        "min_partial_absorb_ctrl4_ew",
        "min_partial_bounce_ctrl4_ew",
        "min_partial_absorb_ctrl5_nw",
        "min_direct_absorb_nw",
        "min_direct_bounce_nw",
        "hh_partial_absorb_ctrl5_ew",
        "hh_direct_absorb_ew",
        "hh_direct_bounce_ew",
        "hh_partial_absorb_ctrl4_ew",
        "hh_partial_bounce_ctrl4_ew",
        "hh_partial_absorb_ctrl5_nw",
        "hh_direct_absorb_nw",
        "hh_direct_bounce_nw",
        "top50_absorb_net_bp_mark_close",
        "top50_bounce_net_bp_mark_close",
        "top50_diff_net_bp_mark_close",
        "top50_absorb_net_bp_closed_only",
        "top50_bounce_net_bp_closed_only",
        "top50_diff_net_bp_closed_only",
        "top50_absorb_gross_closed_bp",
        "top50_bounce_gross_closed_bp",
        "mean_priced_net_bp",
        "mean_priced_gross_bp",
    ]
    hac_stats = {k: newey_west_hac(_series_from_records(records, k), hac_lag=5) for k in metrics_keys}

    tot_pool = int(sum(int(r["pool_stocks"]) for r in records))
    tot_trig = int(sum(int(r["n_triggered"]) for r in records))
    tot_priced = int(sum(int(r["n_priced"]) for r in records))
    tot_unbought = int(sum(int(r["n_unbought"]) for r in records))
    tot_unclosed = int(sum(int(r["n_unclosed"]) for r in records))
    tot_missing = int(sum(int(r["n_missing"]) for r in records))

    # Per half-hour bucket HAC(5) across days
    hh_summary: Dict[str, Dict[str, object]] = {}
    for label in HALF_HOUR_LABELS:
        b_trig = int(sum(int(r["half_hours"][label]["triggered"]) for r in records))
        b_priced = int(sum(int(r["half_hours"][label]["priced"]) for r in records))
        b_unbought = int(sum(int(r["half_hours"][label]["unbought"]) for r in records))
        b_unclosed = int(sum(int(r["half_hours"][label]["unclosed"]) for r in records))
        b_missing = int(sum(int(r["half_hours"][label]["missing"]) for r in records))
        b_valid_days = int(sum(1 for r in records if r["half_hours"][label]["valid"]))
        p_arr = np.array(
            [np.nan if r["half_hours"][label]["partial_absorb_ctrl5"] is None
             else float(r["half_hours"][label]["partial_absorb_ctrl5"]) for r in records],
            dtype=np.float64,
        )
        da_arr = np.array(
            [np.nan if r["half_hours"][label]["direct_absorb"] is None
             else float(r["half_hours"][label]["direct_absorb"]) for r in records],
            dtype=np.float64,
        )
        db_arr = np.array(
            [np.nan if r["half_hours"][label]["direct_bounce"] is None
             else float(r["half_hours"][label]["direct_bounce"]) for r in records],
            dtype=np.float64,
        )
        hh_summary[label] = {
            "triggered": b_trig,
            "priced": b_priced,
            "unbought": b_unbought,
            "unclosed": b_unclosed,
            "missing": b_missing,
            "valid_days": b_valid_days,
            "total_days": n_days,
            "partial_absorb_ctrl5": newey_west_hac(p_arr, hac_lag=5),
            "direct_absorb": newey_west_hac(da_arr, hac_lag=5),
            "direct_bounce": newey_west_hac(db_arr, hac_lag=5),
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "denominators": {
            "pool_stock_days": tot_pool,
            "unique_pool_stocks": unique_pool_stocks,
            "triggered_stock_days": tot_trig,
            "unique_triggered_stocks": unique_triggered_stocks,
            "priced_stock_days": tot_priced,
            "unbought_stock_days": tot_unbought,
            "unclosed_stock_days": tot_unclosed,
            "missing_stock_days": tot_missing,
            "conservation_ok": bool(tot_trig == tot_priced + tot_unbought + tot_unclosed + tot_missing),
            "priced_share": float(tot_priced / tot_trig) if tot_trig else None,
            "unbought_share": float(tot_unbought / tot_trig) if tot_trig else None,
            "unclosed_share": float(tot_unclosed / tot_trig) if tot_trig else None,
            "missing_share": float(tot_missing / tot_trig) if tot_trig else None,
            "covered_minute_days": int(sum(int(r["covered_minute_day"]) for r in records)),
            "uncovered_minute_days": int(n_days - sum(int(r["covered_minute_day"]) for r in records)),
            "total_valid_minute_cells": int(sum(int(r["valid_minute_cells"]) for r in records)),
            "total_possible_minute_cells": int(n_days * N_DECISIONS),
            "total_active_minutes": int(sum(int(r["active_minutes"]) for r in records)),
            "total_minutes_ge20_trig": int(sum(int(r["minutes_ge20_trig"]) for r in records)),
            "covered_hh_days": int(sum(int(r["covered_hh_day"]) for r in records)),
            "uncovered_hh_days": int(n_days - sum(int(r["covered_hh_day"]) for r in records)),
            "total_valid_hh_buckets": int(sum(int(r["valid_hh_buckets"]) for r in records)),
            "total_possible_hh_buckets": int(n_days * len(HALF_HOUR_LABELS)),
            "top50_total_budget_slots": int(n_days * TOP_BUDGET),
            "top50_absorb_intents": int(sum(int(r["top50_absorb_intents"]) for r in records)),
            "top50_absorb_cash_slots": int(sum(int(r["top50_absorb_cash_slots"]) for r in records)),
            "top50_absorb_priced": int(sum(int(r["top50_absorb_priced"]) for r in records)),
            "top50_absorb_unbought": int(sum(int(r["top50_absorb_unbought"]) for r in records)),
            "top50_absorb_unclosed": int(sum(int(r["top50_absorb_unclosed"]) for r in records)),
            "top50_absorb_missing": int(sum(int(r["top50_absorb_missing"]) for r in records)),
            "top50_bounce_intents": int(sum(int(r["top50_bounce_intents"]) for r in records)),
            "top50_bounce_cash_slots": int(sum(int(r["top50_bounce_cash_slots"]) for r in records)),
            "top50_bounce_priced": int(sum(int(r["top50_bounce_priced"]) for r in records)),
            "top50_bounce_unbought": int(sum(int(r["top50_bounce_unbought"]) for r in records)),
            "top50_bounce_unclosed": int(sum(int(r["top50_bounce_unclosed"]) for r in records)),
            "top50_bounce_missing": int(sum(int(r["top50_bounce_missing"]) for r in records)),
            "top50_common_slots_total": int(sum(int(r["top50_common_count"]) for r in records)),
            "top50_diff_slots_total": int(sum(int(r["top50_absorb_only_count"]) for r in records)),
            "top50_days_with_tiebreak_diff": int(sum(1 for r in records if int(r["top50_absorb_only_count"]) > 0)),
        },
        "hac5": hac_stats,
        "half_hour_buckets": hh_summary,
    }
