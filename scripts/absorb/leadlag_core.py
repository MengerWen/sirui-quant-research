"""Intraday market common-shock lead-lag diagnostic ('leadlag' v7).

Preregistered specification (sirui-factor-1221 [leadlag] v7):
- Pure 1-minute bar quote proxy on signed SZSE ordinary A-share rq1m-full cache
  (adjust_type="none", raw unadjusted CNY, tick = 0.01 CNY, 6.8 bp fees/tax + 1 tick each way).
- Two-stage strictly causal 40-day pre-July warmup:
    Stage 1 (20d: 2024-04-30..2024-05-30): daily full-day turnover history only.
    Stage 2 (20d: 2024-05-31..2024-06-28): each historical day tau freezes its OWN
      leader group L(tau) using ONLY tau-20..tau-1 turnover and records (r_i, R_L(tau)).
    Dev (308d: 2024-07-01..2025-09-30): zero cold-start gap, zero same-day leader leakage.
- 5 fixed clock points: 09:40, 10:10, 10:40, 13:10, 13:40 (budget = 10/clock, 50/day).
- 5-min return: close[c] / open[c-4] - 1 (5 consecutive complete 1-minute bars ending at c).
- Trigger gate: leader group equal-weighted mean 5-min return R_L(d, c) > 0.
- Candidate beta: OLS slope with intercept of r_{i, tau}(c) on R_{L, tau}(c) over preceding
  20 trading days (min 10 valid pairs, sxx > 1e-18 else missing).
- Common qualified pool: candidates (not in L(d)) with finite ret5 and finite beta.
- Independent per-arm deduplication across the 5 clocks (no reselection within arm):
    Arm A (simple reversal): lowest ret5 (tie-break ascending stock_code).
    Arm B (lead-lag catch-up): highest beta * R_L(d, c) - ret5 (tie-break ascending stock_code).
- Unfilled slots stay 0-return cash (no cross-clock rollover).
"""
from __future__ import annotations

import math
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    CLOCK,
    DEV_END,
    DEV_START,
    FEE_TAX_BP,
    FEE_TAX_DEC,
    ORDINARY_SZSE_RE,
    TICK_CNY,
    TOP_BUDGET,
    minute_label,
    newey_west_hac,
)

LEADLAG_WARMUP_START = "2024-04-30"
LEADLAG_STAGE2_START = "2024-05-31"
LEADLAG_WARMUP_END = "2024-06-28"

# 5 fixed clock points (minute-end indices in 0..239):
# 09:40=580 (idx 9), 10:10=610 (idx 39), 10:40=640 (idx 69), 13:10=790 (idx 129), 13:40=820 (idx 159)
CLOCK_END_IDX = np.array([9, 39, 69, 129, 159], dtype=np.int32)
CLOCK_MINUTES = CLOCK[CLOCK_END_IDX]
CLOCK_LABELS: Tuple[str, ...] = tuple(minute_label(int(m)) for m in CLOCK_MINUTES)
N_CLOCKS = 5
CLOCK_BUDGET = 10
assert N_CLOCKS * CLOCK_BUDGET == TOP_BUDGET
assert CLOCK_LABELS == ("09:40", "10:10", "10:40", "13:10", "13:40")

HIST_WINDOW = 20
HIST_MIN_VALID = 10
LEADER_TOP_FRAC = 0.10
SXX_EPS = 1e-18
REF_SLOT_NOTIONAL_CNY = 100000.0

ARM_NAMES: Tuple[str, ...] = ("arm_a_reversal", "arm_b_leadlag")


def check_leadlag_date(day: str, *, allow_warmup: bool = False) -> None:
    if not isinstance(day, str) or len(day) != 10:
        raise ValueError(f"invalid date format: {day!r}")
    if day > DEV_END:
        raise ValueError(f"holdout date forbidden (> {DEV_END}): {day}")
    lo = LEADLAG_WARMUP_START if allow_warmup else DEV_START
    if day < lo:
        raise ValueError(f"date precedes allowed start ({lo}): {day}")


class LeadLagHistory:
    """Strictly causal T-1 rolling 20-day state for:
      1) Full-day stock turnover (for pre-freezing each day's own top-10% leader group), and
      2) Historical (r_{i, tau}(c), R_{L, tau}(c)) pairs where R_{L, tau} used tau's OWN frozen leader group.
    """

    def __init__(self, *, window: int = HIST_WINDOW, min_valid: int = HIST_MIN_VALID,
                 initial_capacity: int = 3200):
        self.window = int(window)
        self.min_valid = int(min_valid)
        self.capacity = int(initial_capacity)
        self.code_to_id: Dict[str, int] = {}

        # Daily turnover ring buffer: (window, capacity)
        self.turn_buf = np.full((self.window, self.capacity), np.nan, dtype=np.float64)
        self.turn_pos = 0
        self.turn_days_seen = 0

        # Regression pair ring buffers:
        #   stock_ret_buf: (window, capacity, N_CLOCKS)
        #   leader_ret_buf: (window, N_CLOCKS) -- each slot stores that historical day's OWN frozen R_L!
        self.stock_ret_buf = np.full((self.window, self.capacity, N_CLOCKS), np.nan, dtype=np.float64)
        self.leader_ret_buf = np.full((self.window, N_CLOCKS), np.nan, dtype=np.float64)
        self.reg_pos = 0
        self.reg_days_seen = 0

    def _ensure_capacity(self, needed: int) -> None:
        if needed <= self.capacity:
            return
        new_cap = max(needed + 256, int(self.capacity * 1.5))
        tb = np.full((self.window, new_cap), np.nan, dtype=np.float64)
        tb[:, :self.capacity] = self.turn_buf
        self.turn_buf = tb
        rb = np.full((self.window, new_cap, N_CLOCKS), np.nan, dtype=np.float64)
        rb[:, :self.capacity, :] = self.stock_ret_buf
        self.stock_ret_buf = rb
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

    def query_daily_turnover_median(self, stock_ids: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Return (median, valid_count) of shape (len(stock_ids),) strictly from T-1 history."""
        n = int(stock_ids.size)
        if self.turn_days_seen == 0 or n == 0:
            return np.full(n, np.nan, dtype=np.float64), np.zeros(n, dtype=np.int16)
        active = min(self.turn_days_seen, self.window)
        sub = self.turn_buf[:active, stock_ids]  # (active, n)
        cnt = np.isfinite(sub).sum(axis=0).astype(np.int16)
        if self.turn_days_seen < self.min_valid:
            return np.full(n, np.nan, dtype=np.float64), cnt
        s = np.sort(sub, axis=0)
        lo = np.maximum((cnt - 1) // 2, 0)
        hi = np.maximum(cnt // 2, 0)
        cols = np.arange(n)
        med = 0.5 * (s[lo, cols] + s[hi, cols])
        med = np.where(cnt >= self.min_valid, med, np.nan)
        return med, cnt

    def update_daily_turnover(self, stock_ids: np.ndarray, daily_turn: np.ndarray) -> None:
        self._ensure_capacity(len(self.code_to_id))
        slot = self.turn_buf[self.turn_pos]
        slot[:] = np.nan
        clean = np.where(np.isfinite(daily_turn) & (daily_turn >= 0.0), daily_turn, np.nan)
        slot[stock_ids] = clean
        self.turn_pos = (self.turn_pos + 1) % self.window
        self.turn_days_seen += 1

    def query_ols_betas(self, stock_ids: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Estimate OLS slope with intercept r_i = alpha + beta * R_L across strictly T-1 pairs.

        Returns (betas, pair_counts, var_degenerate_flags) of shape (len(stock_ids), N_CLOCKS).
        """
        n = int(stock_ids.size)
        if self.reg_days_seen == 0 or n == 0:
            return (
                np.full((n, N_CLOCKS), np.nan, dtype=np.float64),
                np.zeros((n, N_CLOCKS), dtype=np.int16),
                np.zeros((n, N_CLOCKS), dtype=bool),
            )
        active = min(self.reg_days_seen, self.window)
        # y: (active, n, N_CLOCKS), x: (active, 1, N_CLOCKS)
        y = self.stock_ret_buf[:active, stock_ids, :]
        x = self.leader_ret_buf[:active, None, :]
        valid = np.isfinite(y) & np.isfinite(x)
        cnt = valid.sum(axis=0).astype(np.int16)  # (n, N_CLOCKS)
        if self.reg_days_seen < self.min_valid:
            return (
                np.full((n, N_CLOCKS), np.nan, dtype=np.float64),
                cnt,
                np.zeros((n, N_CLOCKS), dtype=bool),
            )
        xv = np.where(valid, x, 0.0)
        yv = np.where(valid, y, 0.0)
        denom_n = np.maximum(cnt, 1).astype(np.float64)
        mx = xv.sum(axis=0) / denom_n
        my = yv.sum(axis=0) / denom_n
        dx = np.where(valid, x - mx[None, :, :], 0.0)
        dy = np.where(valid, y - my[None, :, :], 0.0)
        sxx = (dx * dx).sum(axis=0)
        sxy = (dx * dy).sum(axis=0)
        enough = cnt >= self.min_valid
        var_degen = enough & (sxx <= SXX_EPS)
        with np.errstate(invalid="ignore", divide="ignore"):
            betas = np.where(enough & (sxx > SXX_EPS), sxy / sxx, np.nan)
        return betas, cnt, var_degen

    def update_regression_pairs(self, stock_ids: np.ndarray, stock_ret5: np.ndarray,
                                leader_ret5: np.ndarray) -> None:
        self._ensure_capacity(len(self.code_to_id))
        slot = self.stock_ret_buf[self.reg_pos]
        slot[:, :] = np.nan
        slot[stock_ids, :] = np.where(np.isfinite(stock_ret5), stock_ret5, np.nan)
        self.leader_ret_buf[self.reg_pos, :] = np.where(np.isfinite(leader_ret5), leader_ret5, np.nan)
        self.reg_pos = (self.reg_pos + 1) % self.window
        self.reg_days_seen += 1


def compute_5m_returns(open_: np.ndarray, close: np.ndarray) -> np.ndarray:
    """First-open to last-close 5-minute return across the 5 fixed clocks. Shape: (N_stocks, 5)."""
    o1 = open_[:, CLOCK_END_IDX - 4]
    c5 = close[:, CLOCK_END_IDX]
    ok = np.isfinite(o1) & np.isfinite(c5) & (o1 > 0.0) & (c5 > 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(ok, c5 / o1 - 1.0, np.nan)


def compute_daily_turnover(turnover: np.ndarray) -> np.ndarray:
    """Full-day turnover across all 240 minute bars; NaN if any bar is non-finite or negative."""
    ok = np.all(np.isfinite(turnover) & (turnover >= 0.0), axis=1)
    with np.errstate(invalid="ignore"):
        sums = np.where(ok, turnover.sum(axis=1), np.nan)
    return sums


def freeze_leader_group(
    codes: Sequence[str],
    med_turn: np.ndarray,
    turn_cnt: np.ndarray,
    *,
    min_valid: int = HIST_MIN_VALID,
    top_frac: float = LEADER_TOP_FRAC,
) -> Tuple[np.ndarray, int, int]:
    """Identify day d's top-10% leader group strictly from T-1 median daily turnover.

    Returns (is_leader_mask, n_ranked, n_leaders).
    """
    n = len(codes)
    is_leader = np.zeros(n, dtype=bool)
    eligible = (turn_cnt >= min_valid) & np.isfinite(med_turn)
    elig_idx = np.flatnonzero(eligible)
    n_ranked = int(elig_idx.size)
    if n_ranked == 0:
        return is_leader, 0, 0
    k_leader = max(1, int(math.ceil(top_frac * n_ranked)))
    code_rank = np.argsort(np.argsort([codes[i] for i in elig_idx]))
    order = np.lexsort((code_rank, -med_turn[elig_idx]))
    leaders = elig_idx[order[:k_leader]]
    is_leader[leaders] = True
    return is_leader, n_ranked, int(leaders.size)


def compute_execution_arrays(
    volume: np.ndarray,
    turnover: np.ndarray,
    close: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Precompute execution status and cost-decomposed bp for every (stock, clock_idx) pair."""
    n_stocks = volume.shape[0]
    e_idx = CLOCK_END_IDX + 2   # skip 1 full minute (c+1), enter at c+2
    x_idx = CLOCK_END_IDX + 17  # exit 15 trading minutes after entry (c+17)

    e_vol = volume[:, e_idx]
    e_amt = turnover[:, e_idx]
    x_vol = volume[:, x_idx]
    x_amt = turnover[:, x_idx]
    x_close = close[:, x_idx]

    e_fin = np.isfinite(e_vol) & np.isfinite(e_amt) & (e_vol >= 0.0) & (e_amt >= 0.0)
    x_fin = np.isfinite(x_vol) & np.isfinite(x_amt) & (x_vol >= 0.0) & (x_amt >= 0.0)
    is_missing = (~e_fin) | (~x_fin)

    with np.errstate(invalid="ignore", divide="ignore"):
        entry_vwap = np.where((~is_missing) & (e_vol > 0.0) & (e_amt > 0.0), e_amt / e_vol, np.nan)
        exit_vwap = np.where((~is_missing) & (x_vol > 0.0) & (x_amt > 0.0), x_amt / x_vol, np.nan)

    bought = (~is_missing) & np.isfinite(entry_vwap) & (entry_vwap > 0.0)
    closed = bought & np.isfinite(exit_vwap) & (exit_vwap > TICK_CNY)
    is_unbought = (~is_missing) & (~bought)
    is_unclosed = bought & (~closed)

    status = np.full((n_stocks, N_CLOCKS), 3, dtype=np.int8)
    status[is_unbought] = 1
    status[is_unclosed] = 2
    status[closed] = 0

    with np.errstate(invalid="ignore", divide="ignore"):
        buy_exec = entry_vwap + TICK_CNY
        gross_c = np.where(closed, (exit_vwap / entry_vwap - 1.0) * 1e4, np.nan)
        fee_c = np.where(closed, FEE_TAX_BP, np.nan)
        tick_c = np.where(
            closed,
            (TICK_CNY * (entry_vwap + exit_vwap) / (entry_vwap * buy_exec)) * 1e4,
            np.nan,
        )
        net_c = np.where(closed, (((exit_vwap - TICK_CNY) / buy_exec - 1.0) - FEE_TAX_DEC) * 1e4, np.nan)

        mark_px = np.where(
            closed, exit_vwap,
            np.where(is_unclosed & np.isfinite(x_close) & (x_close > TICK_CNY), x_close, np.nan),
        )
        ok_m = closed | (is_unclosed & np.isfinite(mark_px) & (mark_px > TICK_CNY))
        gross_m = np.where(ok_m, (mark_px / entry_vwap - 1.0) * 1e4, np.nan)
        fee_m = np.where(ok_m, FEE_TAX_BP, np.nan)
        tick_m = np.where(
            ok_m,
            (TICK_CNY * (entry_vwap + mark_px) / (entry_vwap * buy_exec)) * 1e4,
            np.nan,
        )
        net_m = np.where(ok_m, (((mark_px - TICK_CNY) / buy_exec - 1.0) - FEE_TAX_DEC) * 1e4, np.nan)

    return {
        "status": status,
        "gross_c": gross_c, "fee_c": fee_c, "tick_c": tick_c, "net_c": net_c,
        "gross_m": gross_m, "fee_m": fee_m, "tick_m": tick_m, "net_m": net_m,
    }


def _eval_picks(
    picks: List[Tuple[int, int]],
    exec_arr: Dict[str, np.ndarray],
    budget: int,
) -> Dict[str, object]:
    intents = len(picks)
    cash_slots = budget - intents
    if intents == 0:
        empty_f = np.empty(0, dtype=np.float64)
        return {
            "intents": 0, "cash_slots": cash_slots,
            "priced": 0, "unbought": 0, "unclosed": 0, "missing": 0,
            "unbought_notional_cny": 0.0, "unclosed_notional_cny": 0.0,
            "gross_bp_closed": 0.0, "fee_bp_closed": 0.0, "tick_bp_closed": 0.0,
            "after_fee_bp_closed": 0.0, "net_bp_closed": 0.0,
            "gross_bp_mark": 0.0, "fee_bp_mark": 0.0, "tick_bp_mark": 0.0,
            "after_fee_bp_mark": 0.0, "net_bp_mark": 0.0,
            "unclosed_mark_net_bp": 0.0,
            "gross_win_cnt_closed": 0, "net_win_cnt_closed": 0, "net_win_cnt_mark": 0,
            "_picks": picks,
            "_slot_gross_c": empty_f, "_slot_fee_c": empty_f, "_slot_tick_c": empty_f, "_slot_net_c": empty_f,
            "_slot_gross_m": empty_f, "_slot_fee_m": empty_f, "_slot_tick_m": empty_f, "_slot_net_m": empty_f,
        }

    rows = np.array([p[0] for p in picks], dtype=np.int32)
    clks = np.array([p[1] for p in picks], dtype=np.int32)
    st = exec_arr["status"][rows, clks]
    is_priced = st == 0
    is_unbought = st == 1
    is_unclosed = st == 2
    is_missing = st == 3

    s_gross_c = np.where(is_priced, exec_arr["gross_c"][rows, clks], 0.0)
    s_fee_c = np.where(is_priced, exec_arr["fee_c"][rows, clks], 0.0)
    s_tick_c = np.where(is_priced, exec_arr["tick_c"][rows, clks], 0.0)
    s_net_c = np.where(is_priced, exec_arr["net_c"][rows, clks], 0.0)

    raw_nm = exec_arr["net_m"][rows, clks]
    ok_m = (is_priced | is_unclosed) & np.isfinite(raw_nm)
    s_gross_m = np.where(ok_m, exec_arr["gross_m"][rows, clks], 0.0)
    s_fee_m = np.where(ok_m, exec_arr["fee_m"][rows, clks], 0.0)
    s_tick_m = np.where(ok_m, exec_arr["tick_m"][rows, clks], 0.0)
    s_net_m = np.where(ok_m, raw_nm, 0.0)

    g_c, f_c, t_c, n_c = (float(x.sum() / budget) for x in (s_gross_c, s_fee_c, s_tick_c, s_net_c))
    g_m, f_m, t_m, n_m = (float(x.sum() / budget) for x in (s_gross_m, s_fee_m, s_tick_m, s_net_m))
    if abs((g_c - f_c - t_c) - n_c) > 1e-9 or abs((g_m - f_m - t_m) - n_m) > 1e-9:
        raise RuntimeError("leadlag cost decomposition identity failed")

    unb_n = int(is_unbought.sum())
    unc_n = int(is_unclosed.sum())
    return {
        "intents": intents,
        "cash_slots": cash_slots,
        "priced": int(is_priced.sum()),
        "unbought": unb_n,
        "unclosed": unc_n,
        "missing": int(is_missing.sum()),
        "unbought_notional_cny": float(unb_n * REF_SLOT_NOTIONAL_CNY),
        "unclosed_notional_cny": float(unc_n * REF_SLOT_NOTIONAL_CNY),
        "gross_bp_closed": g_c,
        "fee_bp_closed": f_c,
        "tick_bp_closed": t_c,
        "after_fee_bp_closed": g_c - f_c,
        "net_bp_closed": n_c,
        "gross_bp_mark": g_m,
        "fee_bp_mark": f_m,
        "tick_bp_mark": t_m,
        "after_fee_bp_mark": g_m - f_m,
        "net_bp_mark": n_m,
        "unclosed_mark_net_bp": float(n_m - n_c),
        "gross_win_cnt_closed": int((is_priced & (s_gross_c > 0.0)).sum()),
        "net_win_cnt_closed": int((is_priced & (s_net_c > 0.0)).sum()),
        "net_win_cnt_mark": int((ok_m & (s_net_m > 0.0)).sum()),
        "_picks": picks,
        "_slot_gross_c": s_gross_c, "_slot_fee_c": s_fee_c, "_slot_tick_c": s_tick_c, "_slot_net_c": s_net_c,
        "_slot_gross_m": s_gross_m, "_slot_fee_m": s_fee_m, "_slot_tick_m": s_tick_m, "_slot_net_m": s_net_m,
    }


def _pair_b_minus_a(arm_b: Dict[str, object], arm_a: Dict[str, object], budget: int = TOP_BUDGET) -> Dict[str, object]:
    pb: List[Tuple[int, int]] = arm_b["_picks"]  # type: ignore[assignment]
    pa: List[Tuple[int, int]] = arm_a["_picks"]  # type: ignore[assignment]
    set_b = set(pb)
    set_a = set(pa)
    common = set_b & set_a
    b_only = set_b - set_a
    a_only = set_a - set_b
    # Also track stock-level overlap (same stock picked at possibly different clocks)
    stocks_b = {p[0] for p in pb}
    stocks_a = {p[0] for p in pa}

    def _sub(picks: List[Tuple[int, int]], vals: np.ndarray, subset: set) -> float:
        if not subset or not picks:
            return 0.0
        mask = np.array([p in subset for p in picks], dtype=bool)
        return float(vals[mask].sum() / budget)

    out: Dict[str, object] = {
        "common_trade_count": len(common),
        "b_only_trade_count": len(b_only),
        "a_only_trade_count": len(a_only),
        "common_stock_any_clock": len(stocks_b & stocks_a),
    }
    for mode, sfx in (("closed", "_c"), ("mark", "_m")):
        for fld in ("gross", "fee", "tick", "net"):
            vb = arm_b[f"_slot_{fld}{sfx}"]
            va = arm_a[f"_slot_{fld}{sfx}"]
            com_bp = _sub(pb, vb, common)
            bo_bp = _sub(pb, vb, b_only)
            ao_bp = _sub(pa, va, a_only)
            diff_bp = float(arm_b[f"{fld}_bp_{mode}"] - arm_a[f"{fld}_bp_{mode}"])  # type: ignore[operator]
            if abs(diff_bp - (bo_bp - ao_bp)) > 1e-9:
                raise RuntimeError(f"leadlag B-A reconciliation failed for {fld}_{mode}")
            out[f"common_{fld}_bp_{mode}"] = com_bp
            out[f"b_only_{fld}_bp_{mode}"] = bo_bp
            out[f"a_only_{fld}_bp_{mode}"] = ao_bp
            out[f"diff_{fld}_bp_{mode}"] = diff_bp
        out[f"diff_after_fee_bp_{mode}"] = float(
            arm_b[f"after_fee_bp_{mode}"] - arm_a[f"after_fee_bp_{mode}"]  # type: ignore[operator]
        )
    return out


class LeadLagStockTracker:
    """In-memory integer-ID cardinality tracker for unique selected and closed-profitable stocks."""

    def __init__(self) -> None:
        self.pool_ids: set = set()
        self.selected: Dict[str, set] = {a: set() for a in ARM_NAMES}
        self.closed_traded: Dict[str, set] = {a: set() for a in ARM_NAMES}
        self.net_win_c: Dict[str, set] = {a: set() for a in ARM_NAMES}
        self.cum_net_c: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}
        self.cum_gross_c: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}
        self.cum_net_m: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}

    def add_day(self, pool_ids: np.ndarray, arm_events: Dict[str, Dict[str, np.ndarray]]) -> None:
        self.pool_ids.update(int(x) for x in pool_ids)
        for arm in ARM_NAMES:
            ev = arm_events[arm]
            gids = ev["global_ids"]
            st = ev["status"]
            gc = ev["gross_c"]
            nc = ev["net_c"]
            nm = ev["net_m"]
            for i in range(gids.size):
                sid = int(gids[i])
                self.selected[arm].add(sid)
                if st[i] == 0:
                    self.closed_traded[arm].add(sid)
                    if nc[i] > 0.0:
                        self.net_win_c[arm].add(sid)
                    self.cum_gross_c[arm][sid] = self.cum_gross_c[arm].get(sid, 0.0) + float(gc[i])
                    self.cum_net_c[arm][sid] = self.cum_net_c[arm].get(sid, 0.0) + float(nc[i])
                if st[i] in (0, 2) and np.isfinite(nm[i]):
                    self.cum_net_m[arm][sid] = self.cum_net_m[arm].get(sid, 0.0) + float(nm[i])

    def summary(self) -> Dict[str, object]:
        by_arm: Dict[str, Dict[str, int]] = {}
        cpos_c: Dict[str, set] = {}
        cpos_m: Dict[str, set] = {}
        for arm in ARM_NAMES:
            pc = {sid for sid, v in self.cum_net_c[arm].items() if v > 0.0}
            pm = {sid for sid, v in self.cum_net_m[arm].items() if v > 0.0}
            pg = {sid for sid, v in self.cum_gross_c[arm].items() if v > 0.0}
            cpos_c[arm] = pc
            cpos_m[arm] = pm
            by_arm[arm] = {
                "unique_selected_stocks": len(self.selected[arm]),
                "unique_closed_traded_stocks": len(self.closed_traded[arm]),
                "unique_net_win_stocks_closed": len(self.net_win_c[arm]),
                "unique_cum_gross_pos_stocks_closed": len(pg),
                "unique_cum_net_pos_stocks_closed": len(pc),
                "unique_cum_net_pos_stocks_mark": len(pm),
            }
        sb, sa = self.selected["arm_b_leadlag"], self.selected["arm_a_reversal"]
        pb, pa = cpos_c["arm_b_leadlag"], cpos_c["arm_a_reversal"]
        pmb, pma = cpos_m["arm_b_leadlag"], cpos_m["arm_a_reversal"]
        return {
            "unique_pool_stocks": len(self.pool_ids),
            "by_arm": by_arm,
            "b_minus_a_deltas": {
                "common_unique_selected": len(sb & sa),
                "b_only_unique_selected": len(sb - sa),
                "a_only_unique_selected": len(sa - sb),
                "net_delta_unique_selected": len(sb) - len(sa),
                "b_only_unique_cum_net_pos_closed": len(pb - pa),
                "a_only_unique_cum_net_pos_closed": len(pa - pb),
                "net_delta_unique_cum_net_pos_closed": len(pb) - len(pa),
                "net_delta_unique_cum_net_pos_mark": len(pmb) - len(pma),
            },
        }


def evaluate_leadlag_day(
    day: str,
    codes: Sequence[str],
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    turnover: np.ndarray,
    history: LeadLagHistory,
    *,
    stage: str = "dev",
) -> Tuple[Optional[Dict[str, object]], Optional[Dict[str, object]]]:
    """Process one trading day in one of three strictly causal stages:
      - 'warmup_stage1': update daily turnover history only (20d prior to stage2).
      - 'warmup_stage2': freeze day's OWN leader group from T-1 turnover, compute R_L(tau) & ret5,
                         push to regression history, then update daily turnover history.
      - 'dev': evaluate Arms A & B strictly causally, then update regression & turnover histories.
    """
    if stage not in ("warmup_stage1", "warmup_stage2", "dev"):
        raise ValueError(f"invalid stage: {stage!r}")
    check_leadlag_date(day, allow_warmup=(stage != "dev"))

    n_stocks = len(codes)
    if open_.shape != (n_stocks, 240):
        raise ValueError(f"unexpected minute matrix shape {open_.shape}")
    if len(set(codes)) != n_stocks:
        raise ValueError(f"duplicate stock codes on {day}")
    for c in codes:
        if not ORDINARY_SZSE_RE.match(c):
            raise ValueError(f"non-ordinary SZSE code on {day}: {c}")

    stock_ids = history.map_codes(codes)
    day_turn = compute_daily_turnover(turnover)

    if stage == "warmup_stage1":
        history.update_daily_turnover(stock_ids, day_turn)
        return None, None

    # Freeze day's OWN leader group strictly from T-1 daily turnover history!
    med_turn, turn_cnt = history.query_daily_turnover_median(stock_ids)
    is_leader, n_ranked, n_leaders = freeze_leader_group(codes, med_turn, turn_cnt)
    ret5 = compute_5m_returns(open_, close)  # (n_stocks, 5)

    # Compute leader equal-weighted mean 5-min return at each of the 5 clocks
    leader_ret5 = np.full(N_CLOCKS, np.nan, dtype=np.float64)
    leader_valid_cnt = np.zeros(N_CLOCKS, dtype=np.int32)
    if n_leaders > 0:
        l_ret = ret5[is_leader, :]
        l_ok = np.isfinite(l_ret)
        leader_valid_cnt = l_ok.sum(axis=0).astype(np.int32)
        with np.errstate(invalid="ignore", divide="ignore"):
            leader_ret5 = np.where(
                leader_valid_cnt > 0,
                np.where(l_ok, l_ret, 0.0).sum(axis=0) / np.maximum(leader_valid_cnt, 1),
                np.nan,
            )

    if stage == "warmup_stage2":
        history.update_regression_pairs(stock_ids, ret5, leader_ret5)
        history.update_daily_turnover(stock_ids, day_turn)
        return None, None

    # DEV EVALUATION: query T-1 OLS betas strictly BEFORE updating histories!
    betas, pair_cnt, var_degen = history.query_ols_betas(stock_ids)
    history.update_regression_pairs(stock_ids, ret5, leader_ret5)
    history.update_daily_turnover(stock_ids, day_turn)

    exec_arr = compute_execution_arrays(volume, turnover, close)
    code_rank_all = np.argsort(np.argsort(list(codes))) if n_stocks else np.empty(0, dtype=np.int32)

    selected_a_set: set = set()
    selected_b_set: set = set()
    picks_a_all: List[Tuple[int, int]] = []
    picks_b_all: List[Tuple[int, int]] = []
    clocks_rec: Dict[str, Dict[str, object]] = {}

    triggered_clocks = 0
    total_dup_a = 0
    total_dup_b = 0
    total_qual_sum = 0
    total_var_degen_sum = 0
    cand_mask = ~is_leader

    for k in range(N_CLOCKS):
        rl = float(leader_ret5[k]) if np.isfinite(leader_ret5[k]) else float("nan")
        triggered = bool(np.isfinite(rl) and rl > 0.0)
        if triggered:
            triggered_clocks += 1

        # Common qualified pool Q_k (candidates only, finite ret5 & finite non-degenerate beta)
        c_ret_ok = cand_mask & np.isfinite(ret5[:, k])
        c_beta_ok = c_ret_ok & np.isfinite(betas[:, k])
        c_degen = c_ret_ok & var_degen[:, k]
        qual_idx = np.flatnonzero(c_beta_ok)
        n_qual = int(qual_idx.size)
        n_degen = int(c_degen.sum())
        total_qual_sum += n_qual
        total_var_degen_sum += n_degen

        picks_a_k: List[Tuple[int, int]] = []
        picks_b_k: List[Tuple[int, int]] = []
        dup_a_k = 0
        dup_b_k = 0
        avail_a_k = 0
        avail_b_k = 0

        if triggered and n_qual > 0:
            # Independent per-arm deduplication
            avail_a = np.array([i for i in qual_idx if int(i) not in selected_a_set], dtype=np.int32)
            avail_b = np.array([i for i in qual_idx if int(i) not in selected_b_set], dtype=np.int32)
            dup_a_k = n_qual - int(avail_a.size)
            dup_b_k = n_qual - int(avail_b.size)
            avail_a_k = int(avail_a.size)
            avail_b_k = int(avail_b.size)
            total_dup_a += dup_a_k
            total_dup_b += dup_b_k

            if avail_a.size > 0:
                # Arm A: lowest 5-min own return first (ret5 ASC, stock_code ASC)
                ord_a = np.lexsort((code_rank_all[avail_a], ret5[avail_a, k]))
                chosen_a = avail_a[ord_a[:CLOCK_BUDGET]]
                for r_i in chosen_a:
                    selected_a_set.add(int(r_i))
                    picks_a_k.append((int(r_i), k))
                picks_a_all.extend(picks_a_k)

            if avail_b.size > 0:
                # Arm B: highest (beta * R_L - ret5) first (tie-break stock_code ASC)
                score_b = betas[avail_b, k] * rl - ret5[avail_b, k]
                ord_b = np.lexsort((code_rank_all[avail_b], -score_b))
                chosen_b = avail_b[ord_b[:CLOCK_BUDGET]]
                for r_i in chosen_b:
                    selected_b_set.add(int(r_i))
                    picks_b_k.append((int(r_i), k))
                picks_b_all.extend(picks_b_k)

        eval_ak = _eval_picks(picks_a_k, exec_arr, CLOCK_BUDGET)
        eval_bk = _eval_picks(picks_b_k, exec_arr, CLOCK_BUDGET)
        pair_k = _pair_b_minus_a(eval_bk, eval_ak, CLOCK_BUDGET)

        clocks_rec[f"c{k}"] = {
            "clock": k,
            "label": CLOCK_LABELS[k],
            "leader_valid_cnt": int(leader_valid_cnt[k]),
            "leader_ret5": None if not np.isfinite(rl) else rl,
            "triggered": int(triggered),
            "qualified_pool": n_qual,
            "var_degenerate_excluded": n_degen,
            "avail_a": avail_a_k,
            "avail_b": avail_b_k,
            "dup_excluded_a": dup_a_k,
            "dup_excluded_b": dup_b_k,
            "arm_a_reversal": {kk: vv for kk, vv in eval_ak.items() if not kk.startswith("_")},
            "arm_b_leadlag": {kk: vv for kk, vv in eval_bk.items() if not kk.startswith("_")},
            "pair_b_minus_a": pair_k,
        }

    eval_a = _eval_picks(picks_a_all, exec_arr, TOP_BUDGET)
    eval_b = _eval_picks(picks_b_all, exec_arr, TOP_BUDGET)
    pair_day = _pair_b_minus_a(eval_b, eval_a, TOP_BUDGET)

    record: Dict[str, object] = {
        "date": day,
        "pool_stocks": int(n_stocks),
        "ranked_turnover_stocks": n_ranked,
        "leader_count": n_leaders,
        "candidate_count": int(n_stocks - n_leaders),
        "cold_start_limited": int(n_leaders == 0 or total_qual_sum == 0),
        "triggered_clocks": triggered_clocks,
        "zero_trigger_day": int(triggered_clocks == 0),
        "qualified_pool_sum": total_qual_sum,
        "var_degenerate_sum": total_var_degen_sum,
        "dup_excluded_a_total": total_dup_a,
        "dup_excluded_b_total": total_dup_b,
        "arms": {
            "arm_a_reversal": {kk: vv for kk, vv in eval_a.items() if not kk.startswith("_")},
            "arm_b_leadlag": {kk: vv for kk, vv in eval_b.items() if not kk.startswith("_")},
        },
        "pair_b_minus_a": pair_day,
        "clocks": clocks_rec,
    }

    def _ev_pack(picks: List[Tuple[int, int]]) -> Dict[str, np.ndarray]:
        if not picks:
            return {
                "global_ids": np.empty(0, dtype=np.int32),
                "status": np.empty(0, dtype=np.int8),
                "gross_c": np.empty(0, dtype=np.float64),
                "net_c": np.empty(0, dtype=np.float64),
                "net_m": np.empty(0, dtype=np.float64),
            }
        rs = np.array([p[0] for p in picks], dtype=np.int32)
        cs = np.array([p[1] for p in picks], dtype=np.int32)
        return {
            "global_ids": stock_ids[rs],
            "status": exec_arr["status"][rs, cs],
            "gross_c": exec_arr["gross_c"][rs, cs],
            "net_c": exec_arr["net_c"][rs, cs],
            "net_m": exec_arr["net_m"][rs, cs],
        }

    mem_events = {
        "pool_ids": stock_ids,
        "arm_events": {
            "arm_a_reversal": _ev_pack(picks_a_all),
            "arm_b_leadlag": _ev_pack(picks_b_all),
        },
    }
    return record, mem_events


def flatten_leadlag_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"],
        "pool_stocks": rec["pool_stocks"],
        "ranked_turnover_stocks": rec["ranked_turnover_stocks"],
        "leader_count": rec["leader_count"],
        "candidate_count": rec["candidate_count"],
        "cold_start_limited": rec["cold_start_limited"],
        "triggered_clocks": rec["triggered_clocks"],
        "zero_trigger_day": rec["zero_trigger_day"],
        "qualified_pool_sum": rec["qualified_pool_sum"],
        "var_degenerate_sum": rec["var_degenerate_sum"],
        "dup_excluded_a_total": rec["dup_excluded_a_total"],
        "dup_excluded_b_total": rec["dup_excluded_b_total"],
    }
    arm_fields = (
        "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
        "unbought_notional_cny", "unclosed_notional_cny",
        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
        "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
        "unclosed_mark_net_bp",
        "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
    )
    for arm in ARM_NAMES:
        ad = rec["arms"][arm]  # type: ignore[index]
        for fld in arm_fields:
            row[f"{arm}__{fld}"] = ad[fld]

    for fld, val in rec["pair_b_minus_a"].items():  # type: ignore[union-attr]
        row[f"pair_b_minus_a__{fld}"] = val

    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        row[f"c{k}__leader_ret5"] = ck["leader_ret5"]
        row[f"c{k}__triggered"] = ck["triggered"]
        row[f"c{k}__qualified_pool"] = ck["qualified_pool"]
        row[f"c{k}__var_degen"] = ck["var_degenerate_excluded"]
        row[f"c{k}__dup_a"] = ck["dup_excluded_a"]
        row[f"c{k}__dup_b"] = ck["dup_excluded_b"]
        for arm in ARM_NAMES:
            ca = ck[arm]
            for fld in ("intents", "cash_slots", "priced", "unbought", "unclosed",
                        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed", "net_bp_mark"):
                row[f"c{k}__{arm}__{fld}"] = ca[fld]
        row[f"c{k}__diff_net_bp_closed"] = ck["pair_b_minus_a"]["diff_net_bp_closed"]
        row[f"c{k}__diff_net_bp_mark"] = ck["pair_b_minus_a"]["diff_net_bp_mark"]
    return row


def summarize_leadlag_slice(
    records: Sequence[Mapping[str, object]],
    stock_card: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    n_days = len(records)

    def _arr(fn) -> np.ndarray:
        vals = [fn(r) for r in records]
        return np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)

    arm_summary: Dict[str, Dict[str, object]] = {}
    for arm in ARM_NAMES:
        hac = {}
        for fld in (
            "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
            "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
            "unclosed_mark_net_bp",
            "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
            "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
        ):
            hac[fld] = newey_west_hac(_arr(lambda r, a=arm, f=fld: r["arms"][a][f]), hac_lag=5)
        af_c = hac["after_fee_bp_closed"]["mean"]
        tk_c = hac["tick_bp_closed"]["mean"]
        af_m = hac["after_fee_bp_mark"]["mean"]
        tk_m = hac["tick_bp_mark"]["mean"]
        tot_slots = n_days * TOP_BUDGET
        tot_int = int(sum(int(r["arms"][arm]["intents"]) for r in records))
        tot_cash = int(sum(int(r["arms"][arm]["cash_slots"]) for r in records))
        tot_unb = int(sum(int(r["arms"][arm]["unbought"]) for r in records))
        tot_unc = int(sum(int(r["arms"][arm]["unclosed"]) for r in records))
        arm_summary[arm] = {
            "totals": {
                "budget_slots": tot_slots,
                "intents": tot_int,
                "cash_slots": tot_cash,
                "priced": int(sum(int(r["arms"][arm]["priced"]) for r in records)),
                "unbought": tot_unb,
                "unclosed": tot_unc,
                "missing": int(sum(int(r["arms"][arm]["missing"]) for r in records)),
                "unbought_notional_cny": float(tot_unb * REF_SLOT_NOTIONAL_CNY),
                "unclosed_notional_cny": float(tot_unc * REF_SLOT_NOTIONAL_CNY),
                "fill_rate_intents": float(tot_int / tot_slots) if tot_slots else None,
                "gross_win_slots_closed": int(sum(int(r["arms"][arm]["gross_win_cnt_closed"]) for r in records)),
                "net_win_slots_closed": int(sum(int(r["arms"][arm]["net_win_cnt_closed"]) for r in records)),
                "net_win_slots_mark": int(sum(int(r["arms"][arm]["net_win_cnt_mark"]) for r in records)),
            },
            "agg_breakeven_ticks_after_fee": {
                "closed_each_way_ticks": float(af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                "closed_roundtrip_ticks": float(2.0 * af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                "mark_each_way_ticks": float(af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
                "mark_roundtrip_ticks": float(2.0 * af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
            },
            "hac5": hac,
        }

    pair_hac = {}
    for mode in ("closed", "mark"):
        for fld in (
            f"diff_net_bp_{mode}", f"diff_gross_bp_{mode}", f"diff_fee_bp_{mode}",
            f"diff_tick_bp_{mode}", f"diff_after_fee_bp_{mode}",
            f"common_net_bp_{mode}", f"b_only_net_bp_{mode}", f"a_only_net_bp_{mode}",
            f"b_only_gross_bp_{mode}", f"a_only_gross_bp_{mode}",
        ):
            pair_hac[fld] = newey_west_hac(_arr(lambda r, f=fld: r["pair_b_minus_a"][f]), hac_lag=5)

    pair_summary = {
        "totals": {
            "common_trades": int(sum(int(r["pair_b_minus_a"]["common_trade_count"]) for r in records)),
            "b_only_trades": int(sum(int(r["pair_b_minus_a"]["b_only_trade_count"]) for r in records)),
            "a_only_trades": int(sum(int(r["pair_b_minus_a"]["a_only_trade_count"]) for r in records)),
            "common_stock_any_clock_sum": int(sum(int(r["pair_b_minus_a"]["common_stock_any_clock"]) for r in records)),
            "days_with_trade_diff": int(sum(1 for r in records if int(r["pair_b_minus_a"]["b_only_trade_count"]) > 0 or int(r["pair_b_minus_a"]["a_only_trade_count"]) > 0)),
        },
        "hac5": pair_hac,
    }

    clock_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_arms = {}
        for arm in ARM_NAMES:
            chac = {}
            for fld in ("gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed",
                        "net_bp_closed", "net_bp_mark", "intents", "cash_slots", "priced", "unbought", "unclosed"):
                chac[fld] = newey_west_hac(_arr(lambda r, c=ck, a=arm, f=fld: r["clocks"][c][a][f]), hac_lag=5)
            af_c = chac["after_fee_bp_closed"]["mean"]
            tk_c = chac["tick_bp_closed"]["mean"]
            c_arms[arm] = {
                "totals": {
                    "budget_slots": n_days * CLOCK_BUDGET,
                    "intents": int(sum(int(r["clocks"][ck][arm]["intents"]) for r in records)),
                    "cash_slots": int(sum(int(r["clocks"][ck][arm]["cash_slots"]) for r in records)),
                    "priced": int(sum(int(r["clocks"][ck][arm]["priced"]) for r in records)),
                    "unbought": int(sum(int(r["clocks"][ck][arm]["unbought"]) for r in records)),
                    "unclosed": int(sum(int(r["clocks"][ck][arm]["unclosed"]) for r in records)),
                },
                "agg_be_roundtrip_ticks_closed": float(2.0 * af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                "hac5": chac,
            }
        clock_summary[ck] = {
            "label": CLOCK_LABELS[k],
            "triggered_days": int(sum(int(r["clocks"][ck]["triggered"]) for r in records)),
            "total_days": n_days,
            "mean_qualified_pool": float(np.mean([int(r["clocks"][ck]["qualified_pool"]) for r in records])) if n_days else None,
            "var_degenerate_total": int(sum(int(r["clocks"][ck]["var_degenerate_excluded"]) for r in records)),
            "dup_excluded_a_total": int(sum(int(r["clocks"][ck]["dup_excluded_a"]) for r in records)),
            "dup_excluded_b_total": int(sum(int(r["clocks"][ck]["dup_excluded_b"]) for r in records)),
            "leader_ret5_hac5": newey_west_hac(_arr(lambda r, c=ck: r["clocks"][c]["leader_ret5"]), hac_lag=5),
            "diff_net_bp_closed_hac5": newey_west_hac(_arr(lambda r, c=ck: r["clocks"][c]["pair_b_minus_a"]["diff_net_bp_closed"]), hac_lag=5),
            "diff_net_bp_mark_hac5": newey_west_hac(_arr(lambda r, c=ck: r["clocks"][c]["pair_b_minus_a"]["diff_net_bp_mark"]), hac_lag=5),
            "arms": c_arms,
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "global_denominators": {
            "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
            "mean_leader_count": float(np.mean([int(r["leader_count"]) for r in records])) if n_days else None,
            "mean_candidate_count": float(np.mean([int(r["candidate_count"]) for r in records])) if n_days else None,
            "cold_start_limited_days": int(sum(int(r["cold_start_limited"]) for r in records)),
            "zero_trigger_days": int(sum(int(r["zero_trigger_day"]) for r in records)),
            "triggered_clock_events": int(sum(int(r["triggered_clocks"]) for r in records)),
            "possible_clock_events": int(n_days * N_CLOCKS),
            "var_degenerate_total": int(sum(int(r["var_degenerate_sum"]) for r in records)),
            "dup_excluded_a_total": int(sum(int(r["dup_excluded_a_total"]) for r in records)),
            "dup_excluded_b_total": int(sum(int(r["dup_excluded_b_total"]) for r in records)),
        },
        "stock_cardinality": stock_card,
        "arms": arm_summary,
        "pair_b_minus_a": pair_summary,
        "clocks": clock_summary,
    }
