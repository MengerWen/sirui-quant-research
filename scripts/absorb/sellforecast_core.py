"""Frozen-v8 sell-first buy-back-later opportunity diagnostic ('sellforecast' v10).

Preregistered specification (sirui-factor-1221 [sellforecast] v10):
- Completely freezes minutetarget v8 (13 expanding folds, 20d warmup + 60d init train + 248 eval days,
  5 fixed clocks 09:40/10:10/10:40/13:10/13:40, unpenalized-intercept ridge lambda=0.001 trained on
  v8's exact buy-side labels, exact unrounded float64 gross return coefficients, same eligible pool).
- Zero model retraining, zero threshold search, zero clock cherry-picking, zero SQL, no inventory claim.
- Sell-side scoring at each (day, clock):
    score_sell = (-pred_gross_bp) - (6.8 + pretrade_tick_bp)   (unrounded exact float64)
  where pretrade_tick_bp = 2 * 0.01 / (close5 + 0.01) * 1e4 (identical ex-ante tick cost to v8).
- Sell-side arms (daily denominator = 50, per-clock denominator = 10; empty days retained as 0):
  - arm_s_full (S): top-10 per clock by descending score_sell (tie-break ascending code),
    independent sell-side intraday dedup.
  - arm_p_pos (P, PRIMARY vs all-cash 0): strict subset of S with score_sell > 0.0; empty slots stay
    cash, NO backfilling, subsequent clocks dedup uses original S.
  - arm_s_drop (S \\ P): score_sell <= 0.0 slots, enforcing exact additivity S = P + S_drop.
  - arm_m_matched_a (M): first m = len(P) picks from original Arm A's top-10 at same (day, clock),
    preserving A's independent original dedup (shortfall if len(A) < m tracked explicitly),
    evaluated on sell-side execution.
  - arm_a_sell (A_sell): full original Arm A top-10 evaluated on sell-side execution.
- Uniform-sampling expectation control (U):
    At each (day, clock k), U_{d,k} = (m_k / 10.0) * S_{d,k}; daily U_d = mean_k U_{d,k}.
- Sell-first execution formula (entry b7 = c+2, cover b22 = c+17):
    sell_exec = sell_vwap - 0.01 (> 0 required), buy_exec = buy_vwap + 0.01 (buy_vwap > 0 required)
    gross_bp = (1 - buy_vwap / sell_vwap) * 1e4
    fee_bp = 6.8
    tick_bp = (0.01 * (sell_vwap + buy_vwap) / (sell_vwap * sell_exec)) * 1e4
    net_bp = ((1 - buy_exec / sell_exec) - 0.00068) * 1e4 == gross_bp - fee_bp - tick_bp
  Mutually exclusive statuses:
    0 = priced (closed), 1 = unsold (e_vol==0), 2 = uncovered (sold, x_vol==0),
    3 = missing (NaN/negative vol/amt or malformed vol==0&amt>0),
    4 = non_positive_price (sell_vwap<=0.01 or buy_vwap<=0).
  Uncovered (status==2):
    - closed_only: 0 return (not counted as closed)
    - mark: valued at exit_close + 0.01 (never called real liquidation)
    - stress10: additional -10% (-1000 bp) per uncovered slot on top of mark and on top of closed_only.
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    FEE_TAX_BP,
    FEE_TAX_DEC,
    ORDINARY_SZSE_RE,
    TICK_CNY,
    TOP_BUDGET,
    check_dev_date,
    newey_west_hac,
)
from abstain_core import SCORE_NEAR_ZERO_EPS, _quantiles_dict, _score_block
from leadlag_core import (
    CLOCK_BUDGET,
    CLOCK_END_IDX,
    CLOCK_LABELS,
    N_CLOCKS,
    REF_SLOT_NOTIONAL_CNY,
    _eval_picks as _eval_buy_picks,
    compute_execution_arrays as compute_buy_execution_arrays,
)
from minutetarget_core import (
    FEATURE_NAMES,
    INIT_TRAIN_DAYS,
    RIDGE_LAMBDA,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
    _pair_decompose_arms,
    build_clock_design,
    build_expanding_folds,
    compute_5m_window_stats,
)

SELL_ARM_NAMES: Tuple[str, ...] = (
    "arm_s_full",
    "arm_p_pos",
    "arm_s_drop",
    "arm_m_matched_a",
    "arm_a_sell",
)

SELL_PAIR_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("p_minus_m", "arm_p_pos", "arm_m_matched_a"),
    ("p_minus_s", "arm_p_pos", "arm_s_full"),
    ("s_minus_a_sell", "arm_s_full", "arm_a_sell"),
)

STRESS10_PER_UNCOVERED_BP = -1000.0  # -10% per uncovered sell slot


def compute_sell_execution_arrays(
    volume: np.ndarray,
    turnover: np.ndarray,
    close: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Precompute sell-first, buy-back-later statuses and exact cost-decomposed bp."""
    n_stocks = volume.shape[0]
    e_idx = CLOCK_END_IDX + 2   # sell bar b7
    x_idx = CLOCK_END_IDX + 17  # cover bar b22

    e_vol = volume[:, e_idx]
    e_amt = turnover[:, e_idx]
    x_vol = volume[:, x_idx]
    x_amt = turnover[:, x_idx]
    x_close = close[:, x_idx]

    e_fin = np.isfinite(e_vol) & np.isfinite(e_amt) & (e_vol >= 0.0) & (e_amt >= 0.0)
    x_fin = np.isfinite(x_vol) & np.isfinite(x_amt) & (x_vol >= 0.0) & (x_amt >= 0.0)
    # Malformed zero-volume with positive turnover is treated as missing
    e_malformed = e_fin & (e_vol == 0.0) & (e_amt > 0.0)
    x_malformed = x_fin & (x_vol == 0.0) & (x_amt > 0.0)
    is_missing = (~e_fin) | (~x_fin) | e_malformed | x_malformed

    is_unsold = (~is_missing) & (e_vol == 0.0)
    has_sell_vol = (~is_missing) & (e_vol > 0.0)

    with np.errstate(invalid="ignore", divide="ignore"):
        sell_vwap = np.where(has_sell_vol, e_amt / e_vol, np.nan)
        buy_vwap = np.where((~is_missing) & (x_vol > 0.0), x_amt / x_vol, np.nan)

    sell_exec = sell_vwap - TICK_CNY
    sell_nonpos = has_sell_vol & (~(np.isfinite(sell_exec) & (sell_exec > 0.0)))
    sell_ok = has_sell_vol & np.isfinite(sell_exec) & (sell_exec > 0.0)

    has_buy_vol = sell_ok & (x_vol > 0.0)
    buy_nonpos = has_buy_vol & (~(np.isfinite(buy_vwap) & (buy_vwap > 0.0)))
    is_nonpos = sell_nonpos | buy_nonpos

    is_priced = has_buy_vol & np.isfinite(buy_vwap) & (buy_vwap > 0.0)
    is_uncovered = sell_ok & (x_vol == 0.0)

    status = np.full((n_stocks, N_CLOCKS), 3, dtype=np.int8)
    status[is_unsold] = 1
    status[is_uncovered] = 2
    status[is_nonpos] = 4
    status[is_priced] = 0

    # Sanity: every (stock, clock) belongs to exactly one status in {0,1,2,3,4}
    covered_mask = is_priced | is_unsold | is_uncovered | is_missing | is_nonpos
    if not np.all(covered_mask):
        raise RuntimeError("sell execution status partition incomplete")

    with np.errstate(invalid="ignore", divide="ignore"):
        buy_exec = buy_vwap + TICK_CNY
        gross_c = np.where(is_priced, (1.0 - buy_vwap / sell_vwap) * 1e4, np.nan)
        fee_c = np.where(is_priced, FEE_TAX_BP, np.nan)
        tick_c = np.where(
            is_priced,
            (TICK_CNY * (sell_vwap + buy_vwap) / (sell_vwap * sell_exec)) * 1e4,
            np.nan,
        )
        net_c = np.where(is_priced, ((1.0 - buy_exec / sell_exec) - FEE_TAX_DEC) * 1e4, np.nan)

        # Mark valuation for uncovered: exit minute close + 1 tick (only if close > 0 & finite)
        mark_valid_unc = is_uncovered & np.isfinite(x_close) & (x_close > 0.0)
        mark_px = np.where(is_priced, buy_vwap, np.where(mark_valid_unc, x_close, np.nan))
        ok_m = is_priced | mark_valid_unc
        mark_buy_exec = mark_px + TICK_CNY
        gross_m = np.where(ok_m, (1.0 - mark_px / sell_vwap) * 1e4, np.nan)
        fee_m = np.where(ok_m, FEE_TAX_BP, np.nan)
        tick_m = np.where(
            ok_m,
            (TICK_CNY * (sell_vwap + mark_px) / (sell_vwap * sell_exec)) * 1e4,
            np.nan,
        )
        net_m = np.where(ok_m, ((1.0 - mark_buy_exec / sell_exec) - FEE_TAX_DEC) * 1e4, np.nan)

    return {
        "status": status,
        "gross_c": gross_c, "fee_c": fee_c, "tick_c": tick_c, "net_c": net_c,
        "gross_m": gross_m, "fee_m": fee_m, "tick_m": tick_m, "net_m": net_m,
        "uncovered_unmarkable": is_uncovered & (~mark_valid_unc),
    }


def _eval_sell_picks(
    picks: List[Tuple[int, int]],
    exec_arr: Mapping[str, np.ndarray],
    budget: int,
) -> Dict[str, object]:
    intents = len(picks)
    cash_slots = budget - intents
    if intents == 0:
        empty_f = np.empty(0, dtype=np.float64)
        return {
            "intents": 0, "cash_slots": cash_slots,
            "priced": 0, "unsold": 0, "uncovered": 0, "uncovered_unmarkable": 0,
            "missing": 0, "non_positive_price": 0,
            "unsold_notional_cny": 0.0, "uncovered_notional_cny": 0.0,
            "gross_bp_closed": 0.0, "fee_bp_closed": 0.0, "tick_bp_closed": 0.0,
            "after_fee_bp_closed": 0.0, "net_bp_closed": 0.0,
            "gross_bp_mark": 0.0, "fee_bp_mark": 0.0, "tick_bp_mark": 0.0,
            "after_fee_bp_mark": 0.0, "net_bp_mark": 0.0,
            "uncovered_mark_net_bp": 0.0,
            "stress10_penalty_bp": 0.0,
            "net_bp_stress10_on_mark": 0.0,
            "net_bp_stress10_on_closed": 0.0,
            "gross_win_cnt_closed": 0, "net_win_cnt_closed": 0, "net_win_cnt_mark": 0,
            "_picks": picks,
            "_slot_gross_c": empty_f, "_slot_fee_c": empty_f, "_slot_tick_c": empty_f, "_slot_net_c": empty_f,
            "_slot_gross_m": empty_f, "_slot_fee_m": empty_f, "_slot_tick_m": empty_f, "_slot_net_m": empty_f,
        }

    rows = np.array([p[0] for p in picks], dtype=np.int32)
    clks = np.array([p[1] for p in picks], dtype=np.int32)
    st = exec_arr["status"][rows, clks]
    is_priced = st == 0
    is_unsold = st == 1
    is_uncovered = st == 2
    is_missing = st == 3
    is_nonpos = st == 4
    n_unc_unm = int(exec_arr["uncovered_unmarkable"][rows, clks].sum())

    s_gross_c = np.where(is_priced, exec_arr["gross_c"][rows, clks], 0.0)
    s_fee_c = np.where(is_priced, exec_arr["fee_c"][rows, clks], 0.0)
    s_tick_c = np.where(is_priced, exec_arr["tick_c"][rows, clks], 0.0)
    s_net_c = np.where(is_priced, exec_arr["net_c"][rows, clks], 0.0)

    raw_nm = exec_arr["net_m"][rows, clks]
    ok_m = (is_priced | is_uncovered) & np.isfinite(raw_nm)
    s_gross_m = np.where(ok_m, exec_arr["gross_m"][rows, clks], 0.0)
    s_fee_m = np.where(ok_m, exec_arr["fee_m"][rows, clks], 0.0)
    s_tick_m = np.where(ok_m, exec_arr["tick_m"][rows, clks], 0.0)
    s_net_m = np.where(ok_m, raw_nm, 0.0)

    g_c, f_c, t_c, n_c = (float(x.sum() / budget) for x in (s_gross_c, s_fee_c, s_tick_c, s_net_c))
    g_m, f_m, t_m, n_m = (float(x.sum() / budget) for x in (s_gross_m, s_fee_m, s_tick_m, s_net_m))
    if abs((g_c - f_c - t_c) - n_c) > 1e-9 or abs((g_m - f_m - t_m) - n_m) > 1e-9:
        raise RuntimeError("sellforecast cost decomposition identity failed")

    n_unsold = int(is_unsold.sum())
    n_unc = int(is_uncovered.sum())
    stress10_pen = float((n_unc * STRESS10_PER_UNCOVERED_BP) / budget)
    return {
        "intents": intents,
        "cash_slots": cash_slots,
        "priced": int(is_priced.sum()),
        "unsold": n_unsold,
        "uncovered": n_unc,
        "uncovered_unmarkable": n_unc_unm,
        "missing": int(is_missing.sum()),
        "non_positive_price": int(is_nonpos.sum()),
        "unsold_notional_cny": float(n_unsold * REF_SLOT_NOTIONAL_CNY),
        "uncovered_notional_cny": float(n_unc * REF_SLOT_NOTIONAL_CNY),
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
        "uncovered_mark_net_bp": n_m - n_c,
        "stress10_penalty_bp": stress10_pen,
        "net_bp_stress10_on_mark": n_m + stress10_pen,
        "net_bp_stress10_on_closed": n_c + stress10_pen,
        "gross_win_cnt_closed": int((is_priced & (s_gross_c > 0.0)).sum()),
        "net_win_cnt_closed": int((is_priced & (s_net_c > 0.0)).sum()),
        "net_win_cnt_mark": int((ok_m & (s_net_m > 0.0)).sum()),
        "_picks": picks,
        "_slot_gross_c": s_gross_c, "_slot_fee_c": s_fee_c, "_slot_tick_c": s_tick_c, "_slot_net_c": s_net_c,
        "_slot_gross_m": s_gross_m, "_slot_fee_m": s_fee_m, "_slot_tick_m": s_tick_m, "_slot_net_m": s_net_m,
    }


def _verify_s_p_drop_additivity(
    ev_s: Mapping[str, object],
    ev_p: Mapping[str, object],
    ev_d: Mapping[str, object],
    ev_m: Mapping[str, object],
    m_shortfall: int,
    ctx: str,
) -> None:
    for cnt_k in ("intents", "priced", "unsold", "uncovered", "uncovered_unmarkable",
                  "missing", "non_positive_price",
                  "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark"):
        if int(ev_s[cnt_k]) != int(ev_p[cnt_k]) + int(ev_d[cnt_k]):
            raise RuntimeError(f"sell count additivity failed ({ctx}, {cnt_k})")
    if int(ev_p["intents"]) != int(ev_m["intents"]) + int(m_shortfall):
        raise RuntimeError(f"sell M count failed ({ctx})")
    for key in (
        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
        "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
        "uncovered_mark_net_bp", "stress10_penalty_bp", "net_bp_stress10_on_mark", "net_bp_stress10_on_closed",
    ):
        if abs(float(ev_s[key]) - (float(ev_p[key]) + float(ev_d[key]))) > 1e-9:
            raise RuntimeError(f"sell bp additivity failed ({ctx}, {key})")


class SellForecastStockTracker:
    """In-memory integer-ID tracker for unique selected and cumulative profitable stocks."""

    def __init__(self) -> None:
        self.pool_ids: set = set()
        self.selected: Dict[str, set] = {a: set() for a in SELL_ARM_NAMES}
        self.net_win_c: Dict[str, set] = {a: set() for a in SELL_ARM_NAMES}
        self.cum_gross_c: Dict[str, Dict[int, float]] = {a: {} for a in SELL_ARM_NAMES}
        self.cum_net_c: Dict[str, Dict[int, float]] = {a: {} for a in SELL_ARM_NAMES}
        self.cum_net_m: Dict[str, Dict[int, float]] = {a: {} for a in SELL_ARM_NAMES}

    def add_day(self, pool_ids: np.ndarray, arm_events: Mapping[str, Mapping[str, np.ndarray]]) -> None:
        self.pool_ids.update(int(x) for x in pool_ids)
        for arm in SELL_ARM_NAMES:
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
        for arm in SELL_ARM_NAMES:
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
        for pname, a_name, b_name in SELL_PAIR_SPECS:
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


UNIFORM_BP_FIELDS: Tuple[str, ...] = (
    "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
    "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
    "stress10_penalty_bp", "net_bp_stress10_on_mark", "net_bp_stress10_on_closed",
)


def process_sellforecast_day(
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
) -> Tuple[Optional[Dict[str, object]], Optional[Dict[str, object]]]:
    """Process one day strictly causally, keeping v8 training labels frozen and evaluating sell-first arms."""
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

    hist_med, hist_cnt = turn_hist.query_median(stock_ids)
    turn_hist.update(stock_ids, wstats["turn5"])

    # Frozen v8 buy-side labels (strictly for v8 ridge accumulation & v8 A/C daily parity check)
    exec_buy = compute_buy_execution_arrays(volume, turnover, close)
    clock_designs = [build_clock_design(wstats, hist_med, hist_cnt, k) for k in range(N_CLOCKS)]

    if stage == "train_only":
        for k in range(N_CLOCKS):
            elig_idx, X, _ = clock_designs[k]
            ridge_state.add_day_clock(k, X, elig_idx, exec_buy)
        ridge_state.days_accumulated += 1
        return None, None

    assert coefs_gross is not None and fold_id is not None
    exec_sell = compute_sell_execution_arrays(volume, turnover, close)
    code_rank_all = np.argsort(np.argsort(list(codes))) if n_stocks else np.empty(0, dtype=np.int32)

    sel_set_s: set = set()       # independent sell-side dedup (shared by S -> P/Drop)
    sel_set_a: set = set()       # original v8 Arm A dedup (shared by A -> M)
    sel_set_c_buy: set = set()   # original v8 buy-side Arm C dedup (parity check only)

    picks_all: Dict[str, List[Tuple[int, int]]] = {arm: [] for arm in SELL_ARM_NAMES}
    picks_buy_c: List[Tuple[int, int]] = []
    picks_buy_a: List[Tuple[int, int]] = []

    dup_s_total = 0
    dup_a_total = 0
    m_shortfall_total = 0
    clocks_rec: Dict[str, Dict[str, object]] = {}
    elig_sum = 0
    day_s_scores_parts: List[np.ndarray] = []
    unif_day_acc: Dict[str, float] = {f: 0.0 for f in UNIFORM_BP_FIELDS}

    for k in range(N_CLOCKS):
        elig_idx, X, pre_tick_bp = clock_designs[k]
        n_e = int(elig_idx.size)
        elig_sum += n_e

        pred_g = X @ coefs_gross[k] if n_e > 0 else np.empty(0, dtype=np.float64)
        score_sell_all = (-pred_g) - (FEE_TAX_BP + pre_tick_bp)
        score_buy_c_all = pred_g - (FEE_TAX_BP + pre_tick_bp)
        score_a_all = -pre_tick_bp

        picks_s_k: List[Tuple[int, int]] = []
        picks_p_k: List[Tuple[int, int]] = []
        picks_d_k: List[Tuple[int, int]] = []
        picks_a_k: List[Tuple[int, int]] = []
        picks_m_k: List[Tuple[int, int]] = []
        chosen_scores_s = np.empty(0, dtype=np.float64)

        if n_e > 0:
            # 1) Sell Arm S (full top-10 by score_sell desc, code asc) + P (strict > 0) + S_drop
            keep_pos_s = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set_s], dtype=np.int32)
            dup_s_k = n_e - int(keep_pos_s.size)
            dup_s_total += dup_s_k
            if keep_pos_s.size > 0:
                cand_rows_s = elig_idx[keep_pos_s]
                cand_scores_s = score_sell_all[keep_pos_s]
                order_s = np.lexsort((code_rank_all[cand_rows_s], -cand_scores_s))
                top_ord_s = order_s[:CLOCK_BUDGET]
                chosen_rows_s = cand_rows_s[top_ord_s]
                chosen_scores_s = cand_scores_s[top_ord_s].astype(np.float64, copy=True)
                for r_i, sc in zip(chosen_rows_s, chosen_scores_s):
                    ri = int(r_i)
                    sel_set_s.add(ri)  # subsequent clocks dedup using original S!
                    picks_s_k.append((ri, k))
                    if float(sc) > 0.0:
                        picks_p_k.append((ri, k))
                    else:
                        picks_d_k.append((ri, k))

            # 2) Original Arm A (independent dedup preserved)
            keep_pos_a = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set_a], dtype=np.int32)
            dup_a_k = n_e - int(keep_pos_a.size)
            dup_a_total += dup_a_k
            if keep_pos_a.size > 0:
                cand_rows_a = elig_idx[keep_pos_a]
                cand_scores_a = score_a_all[keep_pos_a]
                order_a = np.lexsort((code_rank_all[cand_rows_a], -cand_scores_a))
                chosen_rows_a = cand_rows_a[order_a[:CLOCK_BUDGET]]
                for r_i in chosen_rows_a:
                    ri = int(r_i)
                    sel_set_a.add(ri)
                    picks_a_k.append((ri, k))
                    picks_buy_a.append((ri, k))

            # 3) Original buy-side Arm C solely for v8 daily parity verification
            keep_pos_cb = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set_c_buy], dtype=np.int32)
            if keep_pos_cb.size > 0:
                cand_rows_cb = elig_idx[keep_pos_cb]
                cand_scores_cb = score_buy_c_all[keep_pos_cb]
                order_cb = np.lexsort((code_rank_all[cand_rows_cb], -cand_scores_cb))
                for r_i in cand_rows_cb[order_cb[:CLOCK_BUDGET]]:
                    ri = int(r_i)
                    sel_set_c_buy.add(ri)
                    picks_buy_c.append((ri, k))
        else:
            dup_s_k = 0
            dup_a_k = 0

        # 4) Matched M: first m = len(P) of original Arm A at clock k
        m_k = len(picks_p_k)
        picks_m_k = picks_a_k[:m_k]
        m_shortfall_k = m_k - len(picks_m_k)
        m_shortfall_total += m_shortfall_k

        day_s_scores_parts.append(chosen_scores_s)
        picks_all["arm_s_full"].extend(picks_s_k)
        picks_all["arm_p_pos"].extend(picks_p_k)
        picks_all["arm_s_drop"].extend(picks_d_k)
        picks_all["arm_m_matched_a"].extend(picks_m_k)
        picks_all["arm_a_sell"].extend(picks_a_k)

        clk_picks_map = {
            "arm_s_full": picks_s_k,
            "arm_p_pos": picks_p_k,
            "arm_s_drop": picks_d_k,
            "arm_m_matched_a": picks_m_k,
            "arm_a_sell": picks_a_k,
        }
        clk_evals = {arm: _eval_sell_picks(clk_picks_map[arm], exec_sell, CLOCK_BUDGET) for arm in SELL_ARM_NAMES}
        _verify_s_p_drop_additivity(
            clk_evals["arm_s_full"], clk_evals["arm_p_pos"], clk_evals["arm_s_drop"],
            clk_evals["arm_m_matched_a"], m_shortfall_k, ctx=f"{day} c{k}",
        )
        clk_pairs = {
            pname: _pair_decompose_arms(clk_evals[a_name], clk_evals[b_name], CLOCK_BUDGET)
            for pname, a_name, b_name in SELL_PAIR_SPECS
        }
        for mode in ("closed", "mark"):
            for fld in ("gross", "fee", "tick", "after_fee", "net"):
                if abs(float(clk_pairs["p_minus_s"][f"diff_{fld}_bp_{mode}"]) + float(clk_evals["arm_s_drop"][f"{fld}_bp_{mode}"])) > 1e-9:
                    raise RuntimeError(f"P-S != -S_drop at {day} c{k} {fld}_{mode}")

        # Uniform-sampling expectation control at clock k: (m_k / 10) * S_{d,k}
        scale_k = float(m_k) / float(CLOCK_BUDGET)
        clk_unif = {f: scale_k * float(clk_evals["arm_s_full"][f]) for f in UNIFORM_BP_FIELDS}
        clk_p_minus_u = {f"diff_{f}": float(clk_evals["arm_p_pos"][f]) - clk_unif[f] for f in UNIFORM_BP_FIELDS}
        for f in UNIFORM_BP_FIELDS:
            unif_day_acc[f] += clk_unif[f] / float(N_CLOCKS)

        clocks_rec[f"c{k}"] = {
            "clock": k,
            "label": CLOCK_LABELS[k],
            "eligible_pool": n_e,
            "dup_excluded": {"arm_s_full": dup_s_k, "arm_a_orig": dup_a_k},
            "m_shortfall_slots": m_shortfall_k,
            "scores": _score_block(chosen_scores_s, CLOCK_BUDGET),
            "arms": {arm: {kk: vv for kk, vv in clk_evals[arm].items() if not kk.startswith("_")} for arm in SELL_ARM_NAMES},
            "pairs": clk_pairs,
            "uniform_s": clk_unif,
            "p_minus_uniform": clk_p_minus_u,
        }

    # Accumulate v8 buy-side mature labels AFTER eval (strictly identical to v8)
    for k in range(N_CLOCKS):
        elig_idx, X, _ = clock_designs[k]
        ridge_state.add_day_clock(k, X, elig_idx, exec_buy)
    ridge_state.days_accumulated += 1

    day_evals = {arm: _eval_sell_picks(picks_all[arm], exec_sell, TOP_BUDGET) for arm in SELL_ARM_NAMES}
    _verify_s_p_drop_additivity(
        day_evals["arm_s_full"], day_evals["arm_p_pos"], day_evals["arm_s_drop"],
        day_evals["arm_m_matched_a"], m_shortfall_total, ctx=f"{day} day",
    )
    day_pairs = {
        pname: _pair_decompose_arms(day_evals[a_name], day_evals[b_name], TOP_BUDGET)
        for pname, a_name, b_name in SELL_PAIR_SPECS
    }
    for mode in ("closed", "mark"):
        for fld in ("gross", "fee", "tick", "after_fee", "net"):
            if abs(float(day_pairs["p_minus_s"][f"diff_{fld}_bp_{mode}"]) + float(day_evals["arm_s_drop"][f"{fld}_bp_{mode}"])) > 1e-9:
                raise RuntimeError(f"P-S != -S_drop on {day} {fld}_{mode}")

    # Stress10 pair diffs (exact differences on daily /50 scale)
    for pname, a_name, b_name in SELL_PAIR_SPECS:
        day_pairs[pname]["diff_stress10_penalty_bp"] = float(
            day_evals[a_name]["stress10_penalty_bp"] - day_evals[b_name]["stress10_penalty_bp"]  # type: ignore[operator]
        )
        day_pairs[pname]["diff_net_bp_stress10_on_mark"] = float(
            day_evals[a_name]["net_bp_stress10_on_mark"] - day_evals[b_name]["net_bp_stress10_on_mark"]  # type: ignore[operator]
        )
        day_pairs[pname]["diff_net_bp_stress10_on_closed"] = float(
            day_evals[a_name]["net_bp_stress10_on_closed"] - day_evals[b_name]["net_bp_stress10_on_closed"]  # type: ignore[operator]
        )

    day_p_minus_u = {f"diff_{f}": float(day_evals["arm_p_pos"][f]) - unif_day_acc[f] for f in UNIFORM_BP_FIELDS}

    # v8 buy-side A/C parity block
    ev_buy_c = _eval_buy_picks(picks_buy_c, exec_buy, TOP_BUDGET)
    ev_buy_a = _eval_buy_picks(picks_buy_a, exec_buy, TOP_BUDGET)
    v8_buy_parity = {
        "buy_c_intents": ev_buy_c["intents"],
        "buy_c_gross_bp_closed": ev_buy_c["gross_bp_closed"],
        "buy_c_net_bp_closed": ev_buy_c["net_bp_closed"],
        "buy_c_net_bp_mark": ev_buy_c["net_bp_mark"],
        "buy_a_intents": ev_buy_a["intents"],
        "buy_a_gross_bp_closed": ev_buy_a["gross_bp_closed"],
        "buy_a_net_bp_closed": ev_buy_a["net_bp_closed"],
        "buy_a_net_bp_mark": ev_buy_a["net_bp_mark"],
    }

    day_s_scores = np.concatenate(day_s_scores_parts) if day_s_scores_parts else np.empty(0, dtype=np.float64)
    day_score_blk = _score_block(day_s_scores, TOP_BUDGET)

    record: Dict[str, object] = {
        "date": day,
        "fold": int(fold_id),
        "pool_stocks": int(n_stocks),
        "eligible_pool_sum": elig_sum,
        "dup_excluded": {"arm_s_full": dup_s_total, "arm_a_orig": dup_a_total},
        "m_shortfall_slots": m_shortfall_total,
        "p_active_day": 1 if day_score_blk["t_retained"] > 0 else 0,
        "scores": day_score_blk,
        "arms": {arm: {kk: vv for kk, vv in day_evals[arm].items() if not kk.startswith("_")} for arm in SELL_ARM_NAMES},
        "pairs": day_pairs,
        "uniform_s": unif_day_acc,
        "p_minus_uniform": day_p_minus_u,
        "v8_buy_parity": v8_buy_parity,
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
            "status": exec_sell["status"][rs, cs],
            "gross_c": exec_sell["gross_c"][rs, cs],
            "net_c": exec_sell["net_c"][rs, cs],
            "net_m": exec_sell["net_m"][rs, cs],
        }

    mem_events = {
        "pool_ids": stock_ids,
        "arm_events": {arm: _ev_pack(picks_all[arm]) for arm in SELL_ARM_NAMES},
        "s_scores": day_s_scores,
    }
    return record, mem_events


def flatten_sellforecast_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"],
        "fold": rec["fold"],
        "pool_stocks": rec["pool_stocks"],
        "eligible_pool_sum": rec["eligible_pool_sum"],
        "arm_s_full__dup_excluded": rec["dup_excluded"]["arm_s_full"],  # type: ignore[index]
        "arm_a_orig__dup_excluded": rec["dup_excluded"]["arm_a_orig"],  # type: ignore[index]
        "m_shortfall_slots": rec["m_shortfall_slots"],
        "p_active_day": rec["p_active_day"],
    }
    for k, v in rec["v8_buy_parity"].items():  # type: ignore[union-attr]
        row[f"v8_parity__{k}"] = v
    for sfld, sval in rec["scores"].items():  # type: ignore[union-attr]
        row[f"score__{sfld}"] = sval
    arm_fields = (
        "intents", "cash_slots", "priced", "unsold", "uncovered", "uncovered_unmarkable",
        "missing", "non_positive_price",
        "unsold_notional_cny", "uncovered_notional_cny",
        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
        "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
        "uncovered_mark_net_bp", "stress10_penalty_bp", "net_bp_stress10_on_mark", "net_bp_stress10_on_closed",
        "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
    )
    for arm in SELL_ARM_NAMES:
        ad = rec["arms"][arm]  # type: ignore[index]
        for fld in arm_fields:
            row[f"{arm}__{fld}"] = ad[fld]
    for pname, _, _ in SELL_PAIR_SPECS:
        pd = rec["pairs"][pname]  # type: ignore[index]
        for fld, val in pd.items():
            row[f"pair__{pname}__{fld}"] = val
    for f in UNIFORM_BP_FIELDS:
        row[f"uniform_s__{f}"] = rec["uniform_s"][f]  # type: ignore[index]
        row[f"p_minus_uniform__diff_{f}"] = rec["p_minus_uniform"][f"diff_{f}"]  # type: ignore[index]
    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        row[f"c{k}__eligible_pool"] = ck["eligible_pool"]
        row[f"c{k}__m_shortfall_slots"] = ck["m_shortfall_slots"]
        for sfld in ("c_selected", "t_retained", "drop_count", "retention_rate",
                     "pred_net_port_bp_c", "pred_net_port_bp_t", "pred_net_mean_c", "pred_net_mean_t"):
            row[f"c{k}__score__{sfld}"] = ck["scores"][sfld]
        for arm in SELL_ARM_NAMES:
            ca = ck["arms"][arm]
            for fld in ("intents", "cash_slots", "priced", "unsold", "uncovered", "missing", "non_positive_price",
                        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed", "net_bp_mark",
                        "stress10_penalty_bp", "net_bp_stress10_on_mark"):
                row[f"c{k}__{arm}__{fld}"] = ca[fld]
        for pname, _, _ in SELL_PAIR_SPECS:
            row[f"c{k}__{pname}__diff_gross_c"] = ck["pairs"][pname]["diff_gross_bp_closed"]
            row[f"c{k}__{pname}__diff_net_c"] = ck["pairs"][pname]["diff_net_bp_closed"]
            row[f"c{k}__{pname}__diff_net_m"] = ck["pairs"][pname]["diff_net_bp_mark"]
        row[f"c{k}__uniform_s__net_bp_closed"] = ck["uniform_s"]["net_bp_closed"]
        row[f"c{k}__p_minus_uniform__diff_net_bp_closed"] = ck["p_minus_uniform"]["diff_net_bp_closed"]
    return row


def summarize_sellforecast_slice(
    records: Sequence[Mapping[str, object]],
    stock_card: Optional[Dict[str, object]] = None,
    s_scores_all: Optional[np.ndarray] = None,
) -> Dict[str, object]:
    n_days = len(records)

    def _arr(fn) -> np.ndarray:
        vals = [fn(r) for r in records]
        return np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)

    arm_summary: Dict[str, Dict[str, object]] = {}
    for arm in SELL_ARM_NAMES:
        hac = {}
        for fld in (
            "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
            "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
            "uncovered_mark_net_bp", "stress10_penalty_bp", "net_bp_stress10_on_mark", "net_bp_stress10_on_closed",
            "intents", "cash_slots", "priced", "unsold", "uncovered", "missing", "non_positive_price",
        ):
            hac[fld] = newey_west_hac(_arr(lambda r, a=arm, f=fld: r["arms"][a][f]), hac_lag=5)
        af_c = hac["after_fee_bp_closed"]["mean"]
        tk_c = hac["tick_bp_closed"]["mean"]
        af_m = hac["after_fee_bp_mark"]["mean"]
        tk_m = hac["tick_bp_mark"]["mean"]
        tot_uns = int(sum(int(r["arms"][arm]["unsold"]) for r in records))
        tot_unc = int(sum(int(r["arms"][arm]["uncovered"]) for r in records))
        arm_summary[arm] = {
            "totals": {
                "budget_slots": n_days * TOP_BUDGET,
                "intents": int(sum(int(r["arms"][arm]["intents"]) for r in records)),
                "cash_slots": int(sum(int(r["arms"][arm]["cash_slots"]) for r in records)),
                "priced": int(sum(int(r["arms"][arm]["priced"]) for r in records)),
                "unsold": tot_uns,
                "uncovered": tot_unc,
                "uncovered_unmarkable": int(sum(int(r["arms"][arm]["uncovered_unmarkable"]) for r in records)),
                "missing": int(sum(int(r["arms"][arm]["missing"]) for r in records)),
                "non_positive_price": int(sum(int(r["arms"][arm]["non_positive_price"]) for r in records)),
                "unsold_notional_cny": float(tot_uns * REF_SLOT_NOTIONAL_CNY),
                "uncovered_notional_cny": float(tot_unc * REF_SLOT_NOTIONAL_CNY),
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

    pair_summary: Dict[str, Dict[str, object]] = {}
    for pname, _, _ in SELL_PAIR_SPECS:
        phac = {}
        for mode in ("closed", "mark"):
            for fld in (
                f"diff_gross_bp_{mode}", f"diff_fee_bp_{mode}", f"diff_tick_bp_{mode}",
                f"diff_after_fee_bp_{mode}", f"diff_net_bp_{mode}",
                f"common_net_bp_{mode}", f"a_only_net_bp_{mode}", f"b_only_net_bp_{mode}",
                f"common_gross_bp_{mode}", f"a_only_gross_bp_{mode}", f"b_only_gross_bp_{mode}",
            ):
                phac[fld] = newey_west_hac(_arr(lambda r, p=pname, f=fld: r["pairs"][p][f]), hac_lag=5)
        for sf in ("diff_stress10_penalty_bp", "diff_net_bp_stress10_on_mark", "diff_net_bp_stress10_on_closed"):
            phac[sf] = newey_west_hac(_arr(lambda r, p=pname, f=sf: r["pairs"][p][f]), hac_lag=5)
        pair_summary[pname] = {
            "totals": {
                "common_trades": int(sum(int(r["pairs"][pname]["common_trade_count"]) for r in records)),
                "a_only_trades": int(sum(int(r["pairs"][pname]["a_only_trade_count"]) for r in records)),
                "b_only_trades": int(sum(int(r["pairs"][pname]["b_only_trade_count"]) for r in records)),
                "common_stock_any_clock_sum": int(sum(int(r["pairs"][pname]["common_stock_any_clock"]) for r in records)),
            },
            "hac5": phac,
        }

    uniform_summary = {
        "uniform_s_hac5": {f: newey_west_hac(_arr(lambda r, fld=f: r["uniform_s"][fld]), hac_lag=5) for f in UNIFORM_BP_FIELDS},
        "p_minus_uniform_hac5": {
            f"diff_{f}": newey_west_hac(_arr(lambda r, fld=f: r["p_minus_uniform"][f"diff_{fld}"]), hac_lag=5)
            for f in UNIFORM_BP_FIELDS
        },
    }

    tot_s_sel = int(sum(int(r["scores"]["c_selected"]) for r in records))
    tot_p_ret = int(sum(int(r["scores"]["t_retained"]) for r in records))
    tot_drop = int(sum(int(r["scores"]["drop_count"]) for r in records))
    tot_shortfall = int(sum(int(r["m_shortfall_slots"]) for r in records))
    active_days_p = int(sum(int(r["p_active_day"]) for r in records))
    empty_days_p = n_days - active_days_p

    def _pred_vs_real(arm_key: str, sum_key: str, port_key: str) -> Dict[str, object]:
        pred_sum = float(sum(float(r["scores"][sum_key]) for r in records))
        real_c_sum = float(sum(float(r["arms"][arm_key]["net_bp_closed"]) * TOP_BUDGET for r in records))
        real_m_sum = float(sum(float(r["arms"][arm_key]["net_bp_mark"]) * TOP_BUDGET for r in records))
        n_int = arm_summary[arm_key]["totals"]["intents"]
        n_pr = arm_summary[arm_key]["totals"]["priced"]
        return {
            "intents": n_int,
            "priced": n_pr,
            "pred_net_port_bp_hac5": newey_west_hac(_arr(lambda r, pk=port_key: r["scores"][pk]), hac_lag=5),
            "realized_net_closed_port_bp_mean": arm_summary[arm_key]["hac5"]["net_bp_closed"]["mean"],
            "realized_net_mark_port_bp_mean": arm_summary[arm_key]["hac5"]["net_bp_mark"]["mean"],
            "per_intent_pred_net_bp": float(pred_sum / n_int) if n_int > 0 else None,
            "per_intent_realized_net_closed_bp": float(real_c_sum / n_int) if n_int > 0 else None,
            "per_intent_realized_net_mark_bp": float(real_m_sum / n_int) if n_int > 0 else None,
            "per_closed_trade_realized_net_bp": float(real_c_sum / n_pr) if n_pr > 0 else None,
        }

    score_arr = s_scores_all if s_scores_all is not None else np.empty(0, dtype=np.float64)
    p_score_arr = score_arr[score_arr > 0.0] if score_arr.size > 0 else np.empty(0, dtype=np.float64)
    drop_score_arr = score_arr[score_arr <= 0.0] if score_arr.size > 0 else np.empty(0, dtype=np.float64)

    sell_diag = {
        "all_empty_p": tot_p_ret == 0,
        "s_selected_total": tot_s_sel,
        "p_retained_total": tot_p_ret,
        "drop_total": tot_drop,
        "retention_rate_overall": float(tot_p_ret / tot_s_sel) if tot_s_sel > 0 else None,
        "daily_retention_rate_hac5": newey_west_hac(_arr(lambda r: r["scores"]["retention_rate"]), hac_lag=5),
        "active_days_p": active_days_p,
        "empty_days_p": empty_days_p,
        "m_shortfall_slots_total": tot_shortfall,
        "score_threshold_counts": {
            "gt_0": int(sum(int(r["scores"]["score_pos_cnt"]) for r in records)),
            "eq_0": int(sum(int(r["scores"]["score_zero_cnt"]) for r in records)),
            "lt_0": int(sum(int(r["scores"]["score_neg_cnt"]) for r in records)),
            "abs_le_1e6": int(sum(int(r["scores"]["score_near_zero_1e6_cnt"]) for r in records)),
        },
        "s_score_distribution_bp": _quantiles_dict(score_arr),
        "p_score_distribution_bp": _quantiles_dict(p_score_arr),
        "drop_score_distribution_bp": _quantiles_dict(drop_score_arr),
        "pred_vs_realized": {
            "arm_s_full": _pred_vs_real("arm_s_full", "pred_net_sum_c", "pred_net_port_bp_c"),
            "arm_p_pos": _pred_vs_real("arm_p_pos", "pred_net_sum_t", "pred_net_port_bp_t"),
            "arm_s_drop": _pred_vs_real("arm_s_drop", "pred_net_sum_drop", "pred_net_port_bp_drop"),
        },
    }

    clock_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_arms = {}
        for arm in SELL_ARM_NAMES:
            chac = {}
            for fld in ("gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed",
                        "net_bp_closed", "net_bp_mark", "stress10_penalty_bp", "net_bp_stress10_on_mark"):
                chac[fld] = newey_west_hac(_arr(lambda r, c=ck, a=arm, f=fld: r["clocks"][c]["arms"][a][f]), hac_lag=5)
            c_arms[arm] = {
                "totals": {
                    "budget_slots": n_days * CLOCK_BUDGET,
                    "intents": int(sum(int(r["clocks"][ck]["arms"][arm]["intents"]) for r in records)),
                    "cash_slots": int(sum(int(r["clocks"][ck]["arms"][arm]["cash_slots"]) for r in records)),
                    "priced": int(sum(int(r["clocks"][ck]["arms"][arm]["priced"]) for r in records)),
                    "unsold": int(sum(int(r["clocks"][ck]["arms"][arm]["unsold"]) for r in records)),
                    "uncovered": int(sum(int(r["clocks"][ck]["arms"][arm]["uncovered"]) for r in records)),
                    "missing": int(sum(int(r["clocks"][ck]["arms"][arm]["missing"]) for r in records)),
                    "non_positive_price": int(sum(int(r["clocks"][ck]["arms"][arm]["non_positive_price"]) for r in records)),
                },
                "hac5": chac,
            }
        c_pairs = {}
        for pname, _, _ in SELL_PAIR_SPECS:
            c_pairs[pname] = {
                "diff_gross_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_gross_bp_closed"]), hac_lag=5),
                "diff_net_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_closed"]), hac_lag=5),
                "diff_net_bp_mark": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_mark"]), hac_lag=5),
            }
        ck_s_sel = int(sum(int(r["clocks"][ck]["scores"]["c_selected"]) for r in records))
        ck_p_ret = int(sum(int(r["clocks"][ck]["scores"]["t_retained"]) for r in records))
        ck_act = int(sum(1 for r in records if int(r["clocks"][ck]["scores"]["t_retained"]) > 0))
        ck_pred_s_sum = float(sum(float(r["clocks"][ck]["scores"]["pred_net_sum_c"]) for r in records))
        ck_pred_p_sum = float(sum(float(r["clocks"][ck]["scores"]["pred_net_sum_t"]) for r in records))
        clock_summary[ck] = {
            "label": CLOCK_LABELS[k],
            "mean_eligible_pool": float(np.mean([int(r["clocks"][ck]["eligible_pool"]) for r in records])) if n_days else None,
            "s_selected_total": ck_s_sel,
            "p_retained_total": ck_p_ret,
            "retention_rate": float(ck_p_ret / ck_s_sel) if ck_s_sel > 0 else None,
            "active_days_p": ck_act,
            "m_shortfall_slots": int(sum(int(r["clocks"][ck]["m_shortfall_slots"]) for r in records)),
            "per_intent_pred_net_s_bp": float(ck_pred_s_sum / ck_s_sel) if ck_s_sel > 0 else None,
            "per_intent_pred_net_p_bp": float(ck_pred_p_sum / ck_p_ret) if ck_p_ret > 0 else None,
            "uniform_s_net_closed": newey_west_hac(_arr(lambda r, c=ck: r["clocks"][c]["uniform_s"]["net_bp_closed"]), hac_lag=5),
            "p_minus_uniform_net_closed": newey_west_hac(_arr(lambda r, c=ck: r["clocks"][c]["p_minus_uniform"]["diff_net_bp_closed"]), hac_lag=5),
            "arms": c_arms,
            "pairs": c_pairs,
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
        "stock_cardinality": stock_card,
        "sell_diagnostics": sell_diag,
        "arms": arm_summary,
        "pairs": pair_summary,
        "uniform_control": uniform_summary,
        "clocks": clock_summary,
    }
