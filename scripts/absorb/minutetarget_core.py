"""Expanding-window 5-clock minute-bar target prediction diagnostic ('minutetarget' v8).

Preregistered specification (sirui-factor-1221 [minutetarget] v8):
- Reuses leadlag@263f80de5 reading, 308d Dev calendar + 20d warmup, 5 fixed clocks
  (09:40, 10:10, 10:40, 13:10, 13:40), skip-1m entry VWAP+0.01, +15m exit VWAP-0.01,
  6.8 bp fees/tax, per-arm independent no-reselection, 10/clock (50/day) cash-padded budget.
- Full SZSE ordinary A-share minute pool (no leader-group trigger).
- Strictly pre-trade common eligibility: valid 5m OHLC (>0), positive 5m vol & turnover,
  and >= 10 valid prior days (out of preceding 20) for same-clock 5m turnover median (>0).
- 13 expanding folds over 308 Dev days:
    Initial train: Dev days 0..59 (60d).
    Eval: Dev days 60..307 (248d = 12 folds x 20d + 1 fold x 8d).
    Trained independently per clock using strictly mature pre-fold samples (zero tuning).
- Features (13 columns = intercept + 6 centered percentile ranks + 6 squares):
    f1: 0.01 / close5, f2: close5/open1 - 1, f3: (high5 - low5)/open1,
    f4: close5/vwap5 - 1, f5: turn5, f6: turn5 / hist_turn5_med.
- Unpenalized-intercept ridge: min mean((y - Xb)^2) + 0.001 * ||b[1:]||^2,
  fitted separately to mark-convention gross_bp and net_bp (unbought=0, unclosed=mark_close,
  missing excluded from training and never filled with future values).
- 4 equal-budget arms (independent no-reselection, deterministic code tie-break):
    A: lowest ex-ante round-trip 1-tick-each-way cost
    B: highest pred_gross_bp
    C: highest pred_gross_bp - (6.8 + pretrade_tick_bp)
    D: highest pred_net_bp
"""
from __future__ import annotations

import hashlib
import json
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    FEE_TAX_BP,
    ORDINARY_SZSE_RE,
    TICK_CNY,
    TOP_BUDGET,
    check_dev_date,
    newey_west_hac,
    rankdata_average,
)
from leadlag_core import (
    CLOCK_BUDGET,
    CLOCK_END_IDX,
    CLOCK_LABELS,
    N_CLOCKS,
    REF_SLOT_NOTIONAL_CNY,
    _eval_picks,
    compute_execution_arrays,
)

HIST_WINDOW = 20
HIST_MIN_VALID = 10
INIT_TRAIN_DAYS = 60
FOLD_STEP_DAYS = 20
RIDGE_LAMBDA = 0.001
N_BASE_FEATURES = 6
N_DESIGN_COLS = 1 + 2 * N_BASE_FEATURES  # 13: [1, z1..z6, z1^2..z6^2]

FEATURE_NAMES: Tuple[str, ...] = (
    "intercept",
    "z_tick_ratio", "z_ret5", "z_range5", "z_close_vs_vwap5", "z_turn5", "z_turn5_rel",
    "z2_tick_ratio", "z2_ret5", "z2_range5", "z2_close_vs_vwap5", "z2_turn5", "z2_turn5_rel",
)

ARM_NAMES: Tuple[str, ...] = (
    "arm_a_cost",
    "arm_b_gross",
    "arm_c_gross_minus_cost",
    "arm_d_net",
)

PAIR_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("c_minus_a", "arm_c_gross_minus_cost", "arm_a_cost"),
    ("c_minus_b", "arm_c_gross_minus_cost", "arm_b_gross"),
    ("d_minus_c", "arm_d_net", "arm_c_gross_minus_cost"),
)


def build_expanding_folds(
    dev_dates: Sequence[str],
    *,
    init_train: int = INIT_TRAIN_DAYS,
    step: int = FOLD_STEP_DAYS,
) -> List[Dict[str, object]]:
    n = len(dev_dates)
    if n <= init_train:
        raise ValueError(f"need > {init_train} dev days, got {n}")
    folds: List[Dict[str, object]] = []
    fid = 0
    start = init_train
    while start < n:
        end = min(start + step, n)
        folds.append({
            "fold": fid,
            "train_start_idx": 0,
            "train_end_idx_excl": start,
            "train_days": start,
            "train_start_date": dev_dates[0],
            "train_end_date": dev_dates[start - 1],
            "eval_start_idx": start,
            "eval_end_idx_excl": end,
            "eval_days": end - start,
            "eval_start_date": dev_dates[start],
            "eval_end_date": dev_dates[end - 1],
        })
        fid += 1
        start = end
    return folds


class Rolling5mTurnoverHistory:
    """Strictly causal T-1 20-day rolling median of per-stock 5-minute turnover at the 5 clocks."""

    def __init__(self, *, window: int = HIST_WINDOW, min_valid: int = HIST_MIN_VALID,
                 initial_capacity: int = 3200):
        self.window = int(window)
        self.min_valid = int(min_valid)
        self.capacity = int(initial_capacity)
        self.code_to_id: Dict[str, int] = {}
        self.buf = np.full((self.window, self.capacity, N_CLOCKS), np.nan, dtype=np.float64)
        self.pos = 0
        self.days_seen = 0

    def _ensure_capacity(self, needed: int) -> None:
        if needed <= self.capacity:
            return
        new_cap = max(needed + 256, int(self.capacity * 1.5))
        nb = np.full((self.window, new_cap, N_CLOCKS), np.nan, dtype=np.float64)
        nb[:, :self.capacity, :] = self.buf
        self.buf = nb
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
        n = int(stock_ids.size)
        if self.days_seen == 0 or n == 0:
            return (
                np.full((n, N_CLOCKS), np.nan, dtype=np.float64),
                np.zeros((n, N_CLOCKS), dtype=np.int16),
            )
        active = min(self.days_seen, self.window)
        sub = self.buf[:active, stock_ids, :]
        cnt = np.isfinite(sub).sum(axis=0).astype(np.int16)
        if self.days_seen < self.min_valid:
            return np.full((n, N_CLOCKS), np.nan, dtype=np.float64), cnt
        s = np.sort(sub, axis=0)
        lo = np.maximum((cnt - 1) // 2, 0)
        hi = np.maximum(cnt // 2, 0)
        rows = np.arange(n)[:, None]
        cols = np.arange(N_CLOCKS)[None, :]
        med = 0.5 * (s[lo, rows, cols] + s[hi, rows, cols])
        med = np.where(cnt >= self.min_valid, med, np.nan)
        return med, cnt

    def update(self, stock_ids: np.ndarray, turn5: np.ndarray) -> None:
        self._ensure_capacity(len(self.code_to_id))
        slot = self.buf[self.pos]
        slot[:, :] = np.nan
        clean = np.where(np.isfinite(turn5) & (turn5 >= 0.0), turn5, np.nan)
        slot[stock_ids, :] = clean
        self.pos = (self.pos + 1) % self.window
        self.days_seen += 1


def compute_5m_window_stats(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    turnover: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Extract 5-bar window primitives for all stocks across the 5 fixed clocks."""
    n = open_.shape[0]
    turn5 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    vol5 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    open1 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    close5 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    high5 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    low5 = np.full((n, N_CLOCKS), np.nan, dtype=np.float64)
    price_ok = np.zeros((n, N_CLOCKS), dtype=bool)
    vt_ok = np.zeros((n, N_CLOCKS), dtype=bool)

    for k, c_idx in enumerate(CLOCK_END_IDX):
        sl = slice(int(c_idx) - 4, int(c_idx) + 1)
        ow, hw, lw, cw = open_[:, sl], high[:, sl], low[:, sl], close[:, sl]
        vw, tw = volume[:, sl], turnover[:, sl]

        p_fin = (
            np.all(np.isfinite(ow) & (ow > 0.0), axis=1)
            & np.all(np.isfinite(hw) & (hw > 0.0), axis=1)
            & np.all(np.isfinite(lw) & (lw > 0.0), axis=1)
            & np.all(np.isfinite(cw) & (cw > 0.0), axis=1)
        )
        v_fin = np.all(np.isfinite(vw) & (vw >= 0.0), axis=1)
        t_fin = np.all(np.isfinite(tw) & (tw >= 0.0), axis=1)

        with np.errstate(invalid="ignore"):
            vsum = np.where(v_fin, vw.sum(axis=1), np.nan)
            tsum = np.where(t_fin, tw.sum(axis=1), np.nan)
            hmax = np.where(p_fin, hw.max(axis=1), np.nan)
            lmin = np.where(p_fin, lw.min(axis=1), np.nan)

        vol5[:, k] = vsum
        turn5[:, k] = tsum
        open1[:, k] = np.where(p_fin, ow[:, 0], np.nan)
        close5[:, k] = np.where(p_fin, cw[:, 4], np.nan)
        high5[:, k] = hmax
        low5[:, k] = lmin
        price_ok[:, k] = p_fin & (hmax >= lmin) & (lmin > 0.0)
        vt_ok[:, k] = v_fin & t_fin & (vsum > 0.0) & (tsum > 0.0)

    return {
        "open1": open1, "close5": close5, "high5": high5, "low5": low5,
        "vol5": vol5, "turn5": turn5, "price_ok": price_ok, "vt_ok": vt_ok,
    }


def build_clock_design(
    wstats: Mapping[str, np.ndarray],
    hist_med: np.ndarray,
    hist_cnt: np.ndarray,
    k: int,
    *,
    min_valid: int = HIST_MIN_VALID,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Construct common eligible index, 13-col design matrix X, and ex-ante tick cost bp at clock k."""
    o1 = wstats["open1"][:, k]
    c5 = wstats["close5"][:, k]
    h5 = wstats["high5"][:, k]
    l5 = wstats["low5"][:, k]
    v5 = wstats["vol5"][:, k]
    t5 = wstats["turn5"][:, k]
    hm = hist_med[:, k]
    hc = hist_cnt[:, k]

    elig = (
        wstats["price_ok"][:, k]
        & wstats["vt_ok"][:, k]
        & (hc >= min_valid)
        & np.isfinite(hm) & (hm > 0.0)
    )
    elig_idx = np.flatnonzero(elig).astype(np.int32)
    n_e = int(elig_idx.size)
    if n_e == 0:
        return (
            elig_idx,
            np.empty((0, N_DESIGN_COLS), dtype=np.float64),
            np.empty(0, dtype=np.float64),
        )

    o1_e, c5_e = o1[elig_idx], c5[elig_idx]
    h5_e, l5_e = h5[elig_idx], l5[elig_idx]
    v5_e, t5_e, hm_e = v5[elig_idx], t5[elig_idx], hm[elig_idx]
    vwap5_e = t5_e / v5_e

    raw_feats = (
        TICK_CNY / c5_e,                 # f1: 1-tick / close5
        c5_e / o1_e - 1.0,               # f2: 5m return
        (h5_e - l5_e) / o1_e,            # f3: 5m high-low range / open1
        c5_e / vwap5_e - 1.0,            # f4: close5 vs 5m VWAP
        t5_e,                            # f5: 5m turnover
        t5_e / hm_e,                     # f6: 5m turnover / 20d median
    )
    X = np.empty((n_e, N_DESIGN_COLS), dtype=np.float64)
    X[:, 0] = 1.0
    for j, fj in enumerate(raw_feats):
        z = (rankdata_average(fj) - 0.5) / float(n_e) - 0.5
        X[:, 1 + j] = z
        X[:, 1 + N_BASE_FEATURES + j] = z * z

    # Ex-ante round-trip 1-tick-each-way cost in bp at close5: (c5-0.01)/(c5+0.01) - 1 = -0.02/(c5+0.01)
    pretrade_tick_bp = (2.0 * TICK_CNY / (c5_e + TICK_CNY)) * 1e4
    return elig_idx, X, pretrade_tick_bp


def ridge_solve_from_stats(
    xtx: np.ndarray,
    xty: np.ndarray,
    n_obs: int,
    *,
    lam: float = RIDGE_LAMBDA,
) -> np.ndarray:
    """Solve unpenalized-intercept ridge: min mean((y - Xb)^2) + lam * ||b[1:]||^2."""
    p = xtx.shape[0]
    if n_obs <= p:
        raise ValueError(f"insufficient training observations {n_obs} for {p} parameters")
    pen = np.eye(p, dtype=np.float64) * (float(n_obs) * lam)
    pen[0, 0] = 0.0
    coef = np.linalg.solve(xtx + pen, xty)
    if not np.all(np.isfinite(coef)):
        raise RuntimeError("non-finite ridge coefficients")
    return coef


def ridge_fit_direct(X: np.ndarray, y: np.ndarray, *, lam: float = RIDGE_LAMBDA) -> np.ndarray:
    """Direct stacked ridge fit (used to cross-check streaming sufficient statistics)."""
    return ridge_solve_from_stats(X.T @ X, X.T @ y, int(len(y)), lam=lam)


class ExpandingClockRidgeState:
    """Exact streaming sufficient statistics per clock for expanding-window ridge."""

    def __init__(self, *, lam: float = RIDGE_LAMBDA):
        self.lam = float(lam)
        self.xtx = [np.zeros((N_DESIGN_COLS, N_DESIGN_COLS), dtype=np.float64) for _ in range(N_CLOCKS)]
        self.xty_gross = [np.zeros(N_DESIGN_COLS, dtype=np.float64) for _ in range(N_CLOCKS)]
        self.xty_net = [np.zeros(N_DESIGN_COLS, dtype=np.float64) for _ in range(N_CLOCKS)]
        self.n_obs = [0 for _ in range(N_CLOCKS)]
        self.n_unbought = [0 for _ in range(N_CLOCKS)]
        self.n_unclosed_marked = [0 for _ in range(N_CLOCKS)]
        self.n_missing_excluded = [0 for _ in range(N_CLOCKS)]
        self.days_accumulated = 0

    def add_day_clock(
        self,
        k: int,
        X: np.ndarray,
        elig_idx: np.ndarray,
        exec_arr: Mapping[str, np.ndarray],
    ) -> Dict[str, int]:
        """Accumulate mature day's mark-convention training labels at clock k."""
        if elig_idx.size == 0:
            return {"used": 0, "priced": 0, "unbought": 0, "unclosed_marked": 0, "missing_excluded": 0}
        st = exec_arr["status"][elig_idx, k]
        gc = exec_arr["gross_c"][elig_idx, k]
        nc = exec_arr["net_c"][elig_idx, k]
        gm = exec_arr["gross_m"][elig_idx, k]
        nm = exec_arr["net_m"][elig_idx, k]

        is_priced = st == 0
        is_unbought = st == 1
        is_unclosed_ok = (st == 2) & np.isfinite(gm) & np.isfinite(nm)
        usable = is_priced | is_unbought | is_unclosed_ok
        n_miss = int((~usable).sum())

        y_g = np.where(is_priced, gc, np.where(is_unbought, 0.0, np.where(is_unclosed_ok, gm, np.nan)))
        y_n = np.where(is_priced, nc, np.where(is_unbought, 0.0, np.where(is_unclosed_ok, nm, np.nan)))

        Xu = X[usable]
        ygu = y_g[usable]
        ynu = y_n[usable]
        n_u = int(Xu.shape[0])
        if n_u > 0:
            self.xtx[k] += Xu.T @ Xu
            self.xty_gross[k] += Xu.T @ ygu
            self.xty_net[k] += Xu.T @ ynu
            self.n_obs[k] += n_u
        self.n_unbought[k] += int(is_unbought.sum())
        self.n_unclosed_marked[k] += int(is_unclosed_ok.sum())
        self.n_missing_excluded[k] += n_miss
        return {
            "used": n_u,
            "priced": int(is_priced.sum()),
            "unbought": int(is_unbought.sum()),
            "unclosed_marked": int(is_unclosed_ok.sum()),
            "missing_excluded": n_miss,
        }

    def fit_fold(self, fold_meta: Mapping[str, object]) -> Tuple[List[np.ndarray], List[np.ndarray], Dict[str, object]]:
        """Fit per-clock gross and net ridge models and return anonymous fold signature."""
        coefs_g: List[np.ndarray] = []
        coefs_n: List[np.ndarray] = []
        clock_sigs: Dict[str, Dict[str, object]] = {}
        for k in range(N_CLOCKS):
            bg = ridge_solve_from_stats(self.xtx[k], self.xty_gross[k], self.n_obs[k], lam=self.lam)
            bn = ridge_solve_from_stats(self.xtx[k], self.xty_net[k], self.n_obs[k], lam=self.lam)
            coefs_g.append(bg)
            coefs_n.append(bn)
            g_list = [round(float(v), 10) for v in bg]
            n_list = [round(float(v), 10) for v in bn]
            clock_sigs[f"c{k}"] = {
                "label": CLOCK_LABELS[k],
                "n_train_rows": int(self.n_obs[k]),
                "n_train_unbought_zero": int(self.n_unbought[k]),
                "n_train_unclosed_marked": int(self.n_unclosed_marked[k]),
                "n_train_missing_excluded": int(self.n_missing_excluded[k]),
                "coef_gross_sha256": hashlib.sha256(json.dumps(g_list).encode("ascii")).hexdigest(),
                "coef_net_sha256": hashlib.sha256(json.dumps(n_list).encode("ascii")).hexdigest(),
                "coef_gross": g_list,
                "coef_net": n_list,
            }
        sig = {
            **dict(fold_meta),
            "days_accumulated": int(self.days_accumulated),
            "clocks": clock_sigs,
        }
        sig["fold_signature_sha256"] = hashlib.sha256(
            json.dumps(sig, sort_keys=True, separators=(",", ":")).encode("ascii")
        ).hexdigest()
        return coefs_g, coefs_n, sig


def _pair_decompose_arms(a: Mapping[str, object], b: Mapping[str, object], budget: int = TOP_BUDGET) -> Dict[str, object]:
    pa: List[Tuple[int, int]] = a["_picks"]  # type: ignore[assignment]
    pb: List[Tuple[int, int]] = b["_picks"]  # type: ignore[assignment]
    set_a = set(pa)
    set_b = set(pb)
    common = set_a & set_b
    a_only = set_a - set_b
    b_only = set_b - set_a
    stocks_a = {p[0] for p in pa}
    stocks_b = {p[0] for p in pb}

    def _sub(picks: List[Tuple[int, int]], vals: np.ndarray, subset: set) -> float:
        if not subset or not picks:
            return 0.0
        mask = np.array([p in subset for p in picks], dtype=bool)
        return float(vals[mask].sum() / budget)

    out: Dict[str, object] = {
        "common_trade_count": len(common),
        "a_only_trade_count": len(a_only),
        "b_only_trade_count": len(b_only),
        "common_stock_any_clock": len(stocks_a & stocks_b),
    }
    for mode, sfx in (("closed", "_c"), ("mark", "_m")):
        for fld in ("gross", "fee", "tick", "net"):
            va = a[f"_slot_{fld}{sfx}"]
            vb = b[f"_slot_{fld}{sfx}"]
            com_bp = _sub(pa, va, common)
            ao_bp = _sub(pa, va, a_only)
            bo_bp = _sub(pb, vb, b_only)
            diff_bp = float(a[f"{fld}_bp_{mode}"] - b[f"{fld}_bp_{mode}"])  # type: ignore[operator]
            if abs(diff_bp - (ao_bp - bo_bp)) > 1e-9:
                raise RuntimeError(f"minutetarget pair reconciliation failed for {fld}_{mode}")
            out[f"common_{fld}_bp_{mode}"] = com_bp
            out[f"a_only_{fld}_bp_{mode}"] = ao_bp
            out[f"b_only_{fld}_bp_{mode}"] = bo_bp
            out[f"diff_{fld}_bp_{mode}"] = diff_bp
        out[f"diff_after_fee_bp_{mode}"] = float(
            a[f"after_fee_bp_{mode}"] - b[f"after_fee_bp_{mode}"]  # type: ignore[operator]
        )
    return out


class MinuteTargetStockTracker:
    """In-memory integer-ID tracker for unique selected and cumulative profitable stocks."""

    def __init__(self) -> None:
        self.pool_ids: set = set()
        self.selected: Dict[str, set] = {a: set() for a in ARM_NAMES}
        self.net_win_c: Dict[str, set] = {a: set() for a in ARM_NAMES}
        self.cum_gross_c: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}
        self.cum_net_c: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}
        self.cum_net_m: Dict[str, Dict[int, float]] = {a: {} for a in ARM_NAMES}

    def add_day(self, pool_ids: np.ndarray, arm_events: Mapping[str, Mapping[str, np.ndarray]]) -> None:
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
                "unique_net_win_stocks_closed": len(self.net_win_c[arm]),
                "unique_cum_gross_pos_stocks_closed": len(pg),
                "unique_cum_net_pos_stocks_closed": len(pc),
                "unique_cum_net_pos_stocks_mark": len(pm),
            }
        pair_deltas: Dict[str, Dict[str, int]] = {}
        for pname, a_name, b_name in PAIR_SPECS:
            sa, sb = self.selected[a_name], self.selected[b_name]
            pa, pb = cpos_c[a_name], cpos_c[b_name]
            pma, pmb = cpos_m[a_name], cpos_m[b_name]
            pair_deltas[pname] = {
                "common_unique_selected": len(sa & sb),
                "a_only_unique_selected": len(sa - sb),
                "b_only_unique_selected": len(sb - sa),
                "net_delta_unique_selected": len(sa) - len(sb),
                "net_delta_unique_cum_net_pos_closed": len(pa) - len(pb),
                "net_delta_unique_cum_net_pos_mark": len(pma) - len(pmb),
            }
        return {
            "unique_pool_stocks": len(self.pool_ids),
            "by_arm": by_arm,
            "pair_deltas": pair_deltas,
        }


def process_minutetarget_day(
    day: str,
    codes: Sequence[str],
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    turnover: np.ndarray,
    turn_hist: Rolling5mTurnoverHistory,
    ridge_state: ExpandingClockRidgeState,
    *,
    stage: str,
    fold_id: Optional[int] = None,
    coefs_gross: Optional[Sequence[np.ndarray]] = None,
    coefs_net: Optional[Sequence[np.ndarray]] = None,
) -> Tuple[Optional[Dict[str, object]], Optional[Dict[str, object]]]:
    """Process one day strictly causally in one of 3 stages:
      - 'warmup': update 5m turnover rolling history only (20d pre-July).
      - 'train_only': query T-1 turnover median, build features, accumulate into ridge_state, update turnover history.
      - 'eval': query T-1 turnover median, evaluate 4 arms using frozen pre-fold coefs, THEN accumulate day into ridge_state & update turnover history!
    """
    if stage not in ("warmup", "train_only", "eval"):
        raise ValueError(f"invalid stage: {stage!r}")
    check_dev_date(day, allow_warmup=(stage == "warmup"))
    n_stocks = len(codes)
    if open_.shape != (n_stocks, 240):
        raise ValueError(f"unexpected minute matrix shape {open_.shape}")
    if len(set(codes)) != n_stocks:
        raise ValueError(f"duplicate stock codes on {day}")
    for c in codes:
        if not ORDINARY_SZSE_RE.match(c):
            raise ValueError(f"non-ordinary SZSE code on {day}: {c}")

    stock_ids = turn_hist.map_codes(codes)
    wstats = compute_5m_window_stats(open_, high, low, close, volume, turnover)

    if stage == "warmup":
        turn_hist.update(stock_ids, wstats["turn5"])
        return None, None

    # Query T-1 5m turnover median strictly BEFORE updating turnover history!
    hist_med, hist_cnt = turn_hist.query_median(stock_ids)
    turn_hist.update(stock_ids, wstats["turn5"])

    exec_arr = compute_execution_arrays(volume, turnover, close)
    clock_designs = [build_clock_design(wstats, hist_med, hist_cnt, k) for k in range(N_CLOCKS)]

    if stage == "train_only":
        for k in range(N_CLOCKS):
            elig_idx, X, _ = clock_designs[k]
            ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
        ridge_state.days_accumulated += 1
        return None, None

    # EVAL STAGE: use strictly pre-fold frozen coefs_gross / coefs_net!
    assert coefs_gross is not None and coefs_net is not None and fold_id is not None
    code_rank_all = np.argsort(np.argsort(list(codes))) if n_stocks else np.empty(0, dtype=np.int32)

    selected_sets: Dict[str, set] = {arm: set() for arm in ARM_NAMES}
    picks_all: Dict[str, List[Tuple[int, int]]] = {arm: [] for arm in ARM_NAMES}
    dup_totals: Dict[str, int] = {arm: 0 for arm in ARM_NAMES}
    clocks_rec: Dict[str, Dict[str, object]] = {}
    elig_sum = 0

    for k in range(N_CLOCKS):
        elig_idx, X, pre_tick_bp = clock_designs[k]
        n_e = int(elig_idx.size)
        elig_sum += n_e
        pred_g = X @ coefs_gross[k] if n_e > 0 else np.empty(0, dtype=np.float64)
        pred_n = X @ coefs_net[k] if n_e > 0 else np.empty(0, dtype=np.float64)
        score_map = {
            "arm_a_cost": -pre_tick_bp,                                # lowest tick cost -> highest -pre_tick_bp
            "arm_b_gross": pred_g,                                     # highest predicted gross bp
            "arm_c_gross_minus_cost": pred_g - (FEE_TAX_BP + pre_tick_bp),  # highest pred_gross - ex-ante cost
            "arm_d_net": pred_n,                                       # highest predicted net bp
        }
        clk_evals: Dict[str, Dict[str, object]] = {}
        clk_dups: Dict[str, int] = {}
        for arm in ARM_NAMES:
            picks_k: List[Tuple[int, int]] = []
            if n_e > 0:
                sel_set = selected_sets[arm]
                keep_pos = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set], dtype=np.int32)
                dup_k = n_e - int(keep_pos.size)
                clk_dups[arm] = dup_k
                dup_totals[arm] += dup_k
                if keep_pos.size > 0:
                    cand_rows = elig_idx[keep_pos]
                    cand_scores = score_map[arm][keep_pos]
                    order = np.lexsort((code_rank_all[cand_rows], -cand_scores))
                    chosen_rows = cand_rows[order[:CLOCK_BUDGET]]
                    for r_i in chosen_rows:
                        sel_set.add(int(r_i))
                        picks_k.append((int(r_i), k))
                    picks_all[arm].extend(picks_k)
            else:
                clk_dups[arm] = 0
            clk_evals[arm] = _eval_picks(picks_k, exec_arr, CLOCK_BUDGET)

        clk_pairs = {
            pname: _pair_decompose_arms(clk_evals[a_name], clk_evals[b_name], CLOCK_BUDGET)
            for pname, a_name, b_name in PAIR_SPECS
        }
        clocks_rec[f"c{k}"] = {
            "clock": k,
            "label": CLOCK_LABELS[k],
            "eligible_pool": n_e,
            "dup_excluded": clk_dups,
            "arms": {arm: {kk: vv for kk, vv in clk_evals[arm].items() if not kk.startswith("_")} for arm in ARM_NAMES},
            "pairs": clk_pairs,
        }

    # Accumulate day's mature labels into expanding ridge state AFTER evaluation (for future folds only!)
    for k in range(N_CLOCKS):
        elig_idx, X, _ = clock_designs[k]
        ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
    ridge_state.days_accumulated += 1

    day_evals = {arm: _eval_picks(picks_all[arm], exec_arr, TOP_BUDGET) for arm in ARM_NAMES}
    day_pairs = {
        pname: _pair_decompose_arms(day_evals[a_name], day_evals[b_name], TOP_BUDGET)
        for pname, a_name, b_name in PAIR_SPECS
    }

    record: Dict[str, object] = {
        "date": day,
        "fold": int(fold_id),
        "pool_stocks": int(n_stocks),
        "eligible_pool_sum": elig_sum,
        "dup_excluded": dup_totals,
        "arms": {arm: {kk: vv for kk, vv in day_evals[arm].items() if not kk.startswith("_")} for arm in ARM_NAMES},
        "pairs": day_pairs,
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
        "arm_events": {arm: _ev_pack(picks_all[arm]) for arm in ARM_NAMES},
    }
    return record, mem_events


def flatten_minutetarget_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"],
        "fold": rec["fold"],
        "pool_stocks": rec["pool_stocks"],
        "eligible_pool_sum": rec["eligible_pool_sum"],
    }
    for arm in ARM_NAMES:
        row[f"{arm}__dup_excluded"] = rec["dup_excluded"][arm]  # type: ignore[index]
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
    for pname, _, _ in PAIR_SPECS:
        pd = rec["pairs"][pname]  # type: ignore[index]
        for fld, val in pd.items():
            row[f"pair__{pname}__{fld}"] = val
    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        row[f"c{k}__eligible_pool"] = ck["eligible_pool"]
        for arm in ARM_NAMES:
            ca = ck["arms"][arm]
            for fld in ("intents", "cash_slots", "priced", "unbought", "unclosed",
                        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed", "net_bp_mark"):
                row[f"c{k}__{arm}__{fld}"] = ca[fld]
        for pname, _, _ in PAIR_SPECS:
            row[f"c{k}__{pname}__diff_gross_c"] = ck["pairs"][pname]["diff_gross_bp_closed"]
            row[f"c{k}__{pname}__diff_net_c"] = ck["pairs"][pname]["diff_net_bp_closed"]
            row[f"c{k}__{pname}__diff_net_m"] = ck["pairs"][pname]["diff_net_bp_mark"]
    return row


def summarize_minutetarget_slice(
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
                "gross_win_slots_closed": int(sum(int(r["arms"][arm]["gross_win_cnt_closed"]) for r in records)),
                "net_win_slots_closed": int(sum(int(r["arms"][arm]["net_win_cnt_closed"]) for r in records)),
                "net_win_slots_mark": int(sum(int(r["arms"][arm]["net_win_cnt_mark"]) for r in records)),
                "dup_excluded_total": int(sum(int(r["dup_excluded"][arm]) for r in records)),
            },
            "agg_breakeven_ticks_after_fee": {
                "closed_each_way_ticks": float(af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                "closed_roundtrip_ticks": float(2.0 * af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                "mark_each_way_ticks": float(af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
                "mark_roundtrip_ticks": float(2.0 * af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
            },
            "hac5": hac,
        }

    pair_summary: Dict[str, Dict[str, object]] = {}
    for pname, _, _ in PAIR_SPECS:
        phac = {}
        for mode in ("closed", "mark"):
            for fld in (
                f"diff_gross_bp_{mode}", f"diff_fee_bp_{mode}", f"diff_tick_bp_{mode}",
                f"diff_after_fee_bp_{mode}", f"diff_net_bp_{mode}",
                f"common_net_bp_{mode}", f"a_only_net_bp_{mode}", f"b_only_net_bp_{mode}",
                f"common_gross_bp_{mode}", f"a_only_gross_bp_{mode}", f"b_only_gross_bp_{mode}",
            ):
                phac[fld] = newey_west_hac(_arr(lambda r, p=pname, f=fld: r["pairs"][p][f]), hac_lag=5)
        pair_summary[pname] = {
            "totals": {
                "common_trades": int(sum(int(r["pairs"][pname]["common_trade_count"]) for r in records)),
                "a_only_trades": int(sum(int(r["pairs"][pname]["a_only_trade_count"]) for r in records)),
                "b_only_trades": int(sum(int(r["pairs"][pname]["b_only_trade_count"]) for r in records)),
                "common_stock_any_clock_sum": int(sum(int(r["pairs"][pname]["common_stock_any_clock"]) for r in records)),
            },
            "hac5": phac,
        }

    clock_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_arms = {}
        for arm in ARM_NAMES:
            chac = {}
            for fld in ("gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed",
                        "net_bp_closed", "net_bp_mark"):
                chac[fld] = newey_west_hac(_arr(lambda r, c=ck, a=arm, f=fld: r["clocks"][c]["arms"][a][f]), hac_lag=5)
            c_arms[arm] = {
                "totals": {
                    "budget_slots": n_days * CLOCK_BUDGET,
                    "intents": int(sum(int(r["clocks"][ck]["arms"][arm]["intents"]) for r in records)),
                    "cash_slots": int(sum(int(r["clocks"][ck]["arms"][arm]["cash_slots"]) for r in records)),
                    "priced": int(sum(int(r["clocks"][ck]["arms"][arm]["priced"]) for r in records)),
                    "unbought": int(sum(int(r["clocks"][ck]["arms"][arm]["unbought"]) for r in records)),
                    "unclosed": int(sum(int(r["clocks"][ck]["arms"][arm]["unclosed"]) for r in records)),
                },
                "hac5": chac,
            }
        c_pairs = {}
        for pname, _, _ in PAIR_SPECS:
            c_pairs[pname] = {
                "diff_gross_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_gross_bp_closed"]), hac_lag=5),
                "diff_net_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_closed"]), hac_lag=5),
                "diff_net_bp_mark": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_mark"]), hac_lag=5),
            }
        clock_summary[ck] = {
            "label": CLOCK_LABELS[k],
            "mean_eligible_pool": float(np.mean([int(r["clocks"][ck]["eligible_pool"]) for r in records])) if n_days else None,
            "arms": c_arms,
            "pairs": c_pairs,
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
        "stock_cardinality": stock_card,
        "arms": arm_summary,
        "pairs": pair_summary,
        "clocks": clock_summary,
    }
