"""Equal-budget 5-block intraday time-allocation diagnostic ('timebudget' v6).

Strictly reuses wip/t0live-absorb@1472dff7a minute definitions, 20-day causal T-1
warmup, global first-trigger-per-stock-per-day (NO reset across blocks), signal
definitions (bounce & absorb), and execution cost proxy (6.8 bp + 1 tick each way).

Primary contrast (equal budget = 50 slots/day):
  split5_bounce - first50_bounce
where 194 continuous-auction decision positions are split via numpy.array_split(..., 5)
into 5 consecutive fixed blocks (39, 39, 39, 39, 38 minutes), each capped at 10 slots
with unfilled slots left in 0-return cash (no cross-block rollover).
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    CLOCK,
    DECISION_IDX,
    DECISION_MINUTES,
    FEE_TAX_BP,
    FEE_TAX_DEC,
    N_DECISIONS,
    ORDINARY_SZSE_RE,
    TICK_CNY,
    TOP_BUDGET,
    TURN_MULT_MIN,
    Rolling3BarTurnoverHistory,
    check_dev_date,
    compute_3bar_features,
    minute_label,
    newey_west_hac,
)

N_BLOCKS = 5
BLOCK_BUDGET = 10
assert N_BLOCKS * BLOCK_BUDGET == TOP_BUDGET

REF_SLOT_NOTIONAL_CNY = 100000.0  # Normalized reference 100k CNY/slot (5M CNY / 50 slots)

BLOCK_POSITIONS: Tuple[np.ndarray, ...] = tuple(
    arr.astype(np.int32) for arr in np.array_split(np.arange(N_DECISIONS, dtype=np.int32), N_BLOCKS)
)


def _build_decision_block_map() -> Tuple[np.ndarray, List[Dict[str, object]]]:
    bmap = np.full(N_DECISIONS, -1, dtype=np.int32)
    meta: List[Dict[str, object]] = []
    for k, pos_arr in enumerate(BLOCK_POSITIONS):
        bmap[pos_arr] = k
        mins = DECISION_MINUTES[pos_arr]
        am_mins = mins[mins <= 690]
        pm_mins = mins[mins >= 781]
        parts = []
        if am_mins.size:
            parts.append(f"{minute_label(int(am_mins[0]))}..{minute_label(int(am_mins[-1]))}")
        if pm_mins.size:
            parts.append(f"{minute_label(int(pm_mins[0]))}..{minute_label(int(pm_mins[-1]))}")
        meta.append({
            "block": k,
            "pos_start": int(pos_arr[0]),
            "pos_end": int(pos_arr[-1]),
            "n_minutes": int(pos_arr.size),
            "budget": BLOCK_BUDGET,
            "start_minute": minute_label(int(mins[0])),
            "end_minute": minute_label(int(mins[-1])),
            "label": " & ".join(parts),
        })
    if np.any(bmap < 0):
        raise RuntimeError("unmapped decision position in 5-block partition")
    return bmap, meta


DECISION_BLOCK, BLOCK_META = _build_decision_block_map()

ARM_NAMES: Tuple[str, ...] = (
    "first50_bounce",
    "split5_bounce",
    "first50_absorb",
    "split5_absorb",
)


def _select_first50(
    t_minute: np.ndarray,
    factor: np.ndarray,
    code_rank: np.ndarray,
    budget: int = TOP_BUDGET,
) -> np.ndarray:
    if t_minute.size == 0:
        return np.empty(0, dtype=np.int32)
    order = np.lexsort((code_rank, -factor, t_minute))
    return order[:budget].astype(np.int32)


def _select_split5(
    t_block: np.ndarray,
    t_minute: np.ndarray,
    factor: np.ndarray,
    code_rank: np.ndarray,
    block_budget: int = BLOCK_BUDGET,
) -> Tuple[np.ndarray, List[np.ndarray]]:
    per_block: List[np.ndarray] = []
    for k in range(N_BLOCKS):
        idx = np.flatnonzero(t_block == k)
        if idx.size == 0:
            per_block.append(np.empty(0, dtype=np.int32))
            continue
        sub_order = np.lexsort((code_rank[idx], -factor[idx], t_minute[idx]))
        per_block.append(idx[sub_order[:block_budget]].astype(np.int32))
    chosen = np.concatenate(per_block) if any(a.size for a in per_block) else np.empty(0, dtype=np.int32)
    return chosen, per_block


def _eval_arm_slots(
    chosen: np.ndarray,
    status: np.ndarray,
    t_minute: np.ndarray,
    entry_minute: np.ndarray,
    exit_minute: np.ndarray,
    gross_c: np.ndarray,
    fee_c: np.ndarray,
    tick_c: np.ndarray,
    net_c: np.ndarray,
    gross_m: np.ndarray,
    fee_m: np.ndarray,
    tick_m: np.ndarray,
    net_m: np.ndarray,
    budget: int = TOP_BUDGET,
) -> Dict[str, object]:
    intents = int(chosen.size)
    cash_slots = int(budget - intents)
    st = status[chosen] if intents else np.empty(0, dtype=np.int8)
    is_priced = st == 0
    is_unbought = st == 1
    is_unclosed = st == 2
    is_missing = st == 3

    s_gross_c = np.where(is_priced, gross_c[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_fee_c = np.where(is_priced, fee_c[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_tick_c = np.where(is_priced, tick_c[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_net_c = np.where(is_priced, net_c[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)

    ok_mark = (is_priced | is_unclosed) & np.isfinite(net_m[chosen]) if intents else np.empty(0, dtype=bool)
    s_gross_m = np.where(ok_mark, gross_m[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_fee_m = np.where(ok_mark, fee_m[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_tick_m = np.where(ok_mark, tick_m[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)
    s_net_m = np.where(ok_mark, net_m[chosen], 0.0) if intents else np.empty(0, dtype=np.float64)

    g_c = float(s_gross_c.sum() / budget)
    f_c = float(s_fee_c.sum() / budget)
    t_c = float(s_tick_c.sum() / budget)
    n_c = float(s_net_c.sum() / budget)
    af_c = g_c - f_c

    g_m = float(s_gross_m.sum() / budget)
    f_m = float(s_fee_m.sum() / budget)
    t_m = float(s_tick_m.sum() / budget)
    n_m = float(s_net_m.sum() / budget)
    af_m = g_m - f_m

    if abs((g_c - f_c - t_c) - n_c) > 1e-9:
        raise RuntimeError("closed cost decomposition identity failed")
    if abs((g_m - f_m - t_m) - n_m) > 1e-9:
        raise RuntimeError("mark cost decomposition identity failed")

    # Key signal and execution timestamps
    if intents:
        sig_m = t_minute[chosen]
        ent_m = entry_minute[chosen]
        ext_m = exit_minute[chosen]
        first_sig = minute_label(int(sig_m.min()))
        med_sig = minute_label(int(np.median(sig_m)))
        last_sig = minute_label(int(sig_m.max()))
        first_ent = minute_label(int(ent_m.min()))
        med_ent = minute_label(int(np.median(ent_m)))
        last_ent = minute_label(int(ent_m.max()))
        last_ext = minute_label(int(ext_m.max()))
    else:
        first_sig = med_sig = last_sig = None
        first_ent = med_ent = last_ent = last_ext = None

    priced_n = int(is_priced.sum())
    unbought_n = int(is_unbought.sum())
    unclosed_n = int(is_unclosed.sum())
    missing_n = int(is_missing.sum())

    return {
        "intents": intents,
        "cash_slots": cash_slots,
        "priced": priced_n,
        "unbought": unbought_n,
        "unclosed": unclosed_n,
        "missing": missing_n,
        "invested_share": float((priced_n + unclosed_n) / budget),
        "unbought_share": float(unbought_n / budget),
        "unclosed_share": float(unclosed_n / budget),
        "cash_share": float(cash_slots / budget),
        "unbought_notional_cny": float(unbought_n * REF_SLOT_NOTIONAL_CNY),
        "unclosed_notional_cny": float(unclosed_n * REF_SLOT_NOTIONAL_CNY),
        "gross_bp_closed": g_c,
        "fee_bp_closed": f_c,
        "tick_bp_closed": t_c,
        "after_fee_bp_closed": af_c,
        "net_bp_closed": n_c,
        "gross_bp_mark": g_m,
        "fee_bp_mark": f_m,
        "tick_bp_mark": t_m,
        "after_fee_bp_mark": af_m,
        "net_bp_mark": n_m,
        "unclosed_mark_net_bp": float(n_m - n_c),
        "be_each_way_ticks_closed": float(af_c / t_c) if t_c > 0.0 else None,
        "be_roundtrip_ticks_closed": float(2.0 * af_c / t_c) if t_c > 0.0 else None,
        "be_each_way_ticks_mark": float(af_m / t_m) if t_m > 0.0 else None,
        "be_roundtrip_ticks_mark": float(2.0 * af_m / t_m) if t_m > 0.0 else None,
        "gross_win_cnt_closed": int((is_priced & (s_gross_c > 0.0)).sum()) if intents else 0,
        "net_win_cnt_closed": int((is_priced & (s_net_c > 0.0)).sum()) if intents else 0,
        "net_win_cnt_mark": int((ok_mark & (s_net_m > 0.0)).sum()) if intents else 0,
        "first_sig_min": first_sig,
        "median_sig_min": med_sig,
        "last_sig_min": last_sig,
        "first_entry_min": first_ent,
        "median_entry_min": med_ent,
        "last_entry_min": last_ent,
        "last_exit_min": last_ext,
        # Internal arrays stripped before JSON/CSV export
        "_chosen": chosen,
        "_slot_gross_c": s_gross_c,
        "_slot_fee_c": s_fee_c,
        "_slot_tick_c": s_tick_c,
        "_slot_net_c": s_net_c,
        "_slot_gross_m": s_gross_m,
        "_slot_fee_m": s_fee_m,
        "_slot_tick_m": s_tick_m,
        "_slot_net_m": s_net_m,
    }


def _pair_decompose(
    a: Dict[str, object],
    b: Dict[str, object],
    budget: int = TOP_BUDGET,
) -> Dict[str, object]:
    ca: np.ndarray = a["_chosen"]  # type: ignore[assignment]
    cb: np.ndarray = b["_chosen"]  # type: ignore[assignment]
    set_a = set(int(i) for i in ca)
    set_b = set(int(i) for i in cb)
    common = set_a & set_b
    a_only = set_a - set_b
    b_only = set_b - set_a

    def _sub(chosen: np.ndarray, vals: np.ndarray, subset: set) -> float:
        if not subset or chosen.size == 0:
            return 0.0
        mask = np.array([int(i) in subset for i in chosen], dtype=bool)
        return float(vals[mask].sum() / budget)

    out: Dict[str, object] = {
        "common_count": int(len(common)),
        "a_only_count": int(len(a_only)),
        "b_only_count": int(len(b_only)),
    }
    for mode, sfx in (("closed", "_c"), ("mark", "_m")):
        for fld in ("gross", "fee", "tick", "net"):
            va = a[f"_slot_{fld}{sfx}"]
            vb = b[f"_slot_{fld}{sfx}"]
            com_bp = _sub(ca, va, common)
            ao_bp = _sub(ca, va, a_only)
            bo_bp = _sub(cb, vb, b_only)
            diff_bp = float(a[f"{fld}_bp_{mode}"] - b[f"{fld}_bp_{mode}"])  # type: ignore[operator]
            if abs(diff_bp - (ao_bp - bo_bp)) > 1e-9:
                raise RuntimeError(f"pair reconciliation failed for {fld}_{mode}")
            out[f"common_{fld}_bp_{mode}"] = com_bp
            out[f"a_only_{fld}_bp_{mode}"] = ao_bp
            out[f"b_only_{fld}_bp_{mode}"] = bo_bp
            out[f"diff_{fld}_bp_{mode}"] = diff_bp
        out[f"diff_after_fee_bp_{mode}"] = float(
            a[f"after_fee_bp_{mode}"] - b[f"after_fee_bp_{mode}"]  # type: ignore[operator]
        )
    return out


class SliceStockCardinalityTracker:
    """In-memory integer-ID tracker for unique selected and profitable stocks (ZERO code export)."""

    def __init__(self) -> None:
        self.pool_ids: set = set()
        self.trig_ids: set = set()
        self.selected: Dict[str, set] = {arm: set() for arm in ARM_NAMES}
        self.gross_win_c: Dict[str, set] = {arm: set() for arm in ARM_NAMES}
        self.net_win_c: Dict[str, set] = {arm: set() for arm in ARM_NAMES}
        self.net_win_m: Dict[str, set] = {arm: set() for arm in ARM_NAMES}
        self.cum_gross_c: Dict[str, Dict[int, float]] = {arm: {} for arm in ARM_NAMES}
        self.cum_net_c: Dict[str, Dict[int, float]] = {arm: {} for arm in ARM_NAMES}
        self.cum_net_m: Dict[str, Dict[int, float]] = {arm: {} for arm in ARM_NAMES}

    def add_day(self, pool_ids: np.ndarray, trig_ids: np.ndarray, arm_events: Dict[str, Dict[str, np.ndarray]]) -> None:
        self.pool_ids.update(int(x) for x in pool_ids)
        self.trig_ids.update(int(x) for x in trig_ids)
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
                    if gc[i] > 0.0:
                        self.gross_win_c[arm].add(sid)
                    if nc[i] > 0.0:
                        self.net_win_c[arm].add(sid)
                    self.cum_gross_c[arm][sid] = self.cum_gross_c[arm].get(sid, 0.0) + float(gc[i])
                    self.cum_net_c[arm][sid] = self.cum_net_c[arm].get(sid, 0.0) + float(nc[i])
                if st[i] in (0, 2) and np.isfinite(nm[i]):
                    if nm[i] > 0.0:
                        self.net_win_m[arm].add(sid)
                    self.cum_net_m[arm][sid] = self.cum_net_m[arm].get(sid, 0.0) + float(nm[i])

    def summary(self) -> Dict[str, object]:
        by_arm: Dict[str, Dict[str, int]] = {}
        cum_pos_c_sets: Dict[str, set] = {}
        cum_pos_m_sets: Dict[str, set] = {}
        for arm in ARM_NAMES:
            cp_c = {sid for sid, v in self.cum_net_c[arm].items() if v > 0.0}
            cp_m = {sid for sid, v in self.cum_net_m[arm].items() if v > 0.0}
            cg_c = {sid for sid, v in self.cum_gross_c[arm].items() if v > 0.0}
            cum_pos_c_sets[arm] = cp_c
            cum_pos_m_sets[arm] = cp_m
            by_arm[arm] = {
                "unique_selected_stocks": len(self.selected[arm]),
                "unique_gross_win_stocks_closed": len(self.gross_win_c[arm]),
                "unique_net_win_stocks_closed": len(self.net_win_c[arm]),
                "unique_net_win_stocks_mark": len(self.net_win_m[arm]),
                "unique_cum_gross_pos_stocks_closed": len(cg_c),
                "unique_cum_net_pos_stocks_closed": len(cp_c),
                "unique_cum_net_pos_stocks_mark": len(cp_m),
            }

        def _pair_uniq(a_name: str, b_name: str) -> Dict[str, int]:
            sa, sb = self.selected[a_name], self.selected[b_name]
            wa, wb = self.net_win_c[a_name], self.net_win_c[b_name]
            ca, cb = cum_pos_c_sets[a_name], cum_pos_c_sets[b_name]
            cm_a, cm_b = cum_pos_m_sets[a_name], cum_pos_m_sets[b_name]
            return {
                "common_unique_selected": len(sa & sb),
                "a_added_unique_selected": len(sa - sb),
                "b_only_unique_selected": len(sb - sa),
                "net_delta_unique_selected": len(sa) - len(sb),
                "a_added_unique_net_win_closed": len(wa - wb),
                "net_delta_unique_net_win_closed": len(wa) - len(wb),
                "a_added_unique_cum_net_pos_closed": len(ca - cb),
                "net_delta_unique_cum_net_pos_closed": len(ca) - len(cb),
                "net_delta_unique_cum_net_pos_mark": len(cm_a) - len(cm_b),
            }

        return {
            "unique_pool_stocks": len(self.pool_ids),
            "unique_triggered_stocks": len(self.trig_ids),
            "by_arm": by_arm,
            "pair_deltas": {
                "split5_minus_first50_bounce": _pair_uniq("split5_bounce", "first50_bounce"),
                "split5_minus_first50_absorb": _pair_uniq("split5_absorb", "first50_absorb"),
                "split5_absorb_minus_bounce": _pair_uniq("split5_absorb", "split5_bounce"),
            },
        }


def evaluate_timebudget_day(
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
) -> Tuple[Optional[Dict[str, object]], Optional[Dict[str, object]]]:
    """Evaluate one trading day for timebudget v6 (strictly causal T-1 history).

    Returns (anonymous_day_record, in_memory_stock_id_events) or (None, None) if warmup.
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
        return None, None

    # Strictly causal T-1 query BEFORE updating history with day t
    hist_med, hist_cnt = history.query_median(stock_ids)
    history.update(stock_ids, turn_3bar)

    with np.errstate(invalid="ignore", divide="ignore"):
        turn_mult = turn_3bar / np.where(hist_med > 0.0, hist_med, np.nan)
        denom = np.maximum(high3 - low3, TICK_CNY)
        absorb_mat = (close5 - low3) / denom
        bounce_mat = (close5 - close3) / close3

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

    # Global first qualifying event per stock per day (NEVER resets across blocks!)
    has_trigger = qual.any(axis=1)
    trig_rows = np.flatnonzero(has_trigger)
    trig_dec_pos = np.argmax(qual[trig_rows], axis=1).astype(np.int32)
    n_triggered = int(trig_rows.size)
    trig_global_ids = stock_ids[trig_rows]

    t_b5_idx = DECISION_IDX[trig_dec_pos]
    t_minute = DECISION_MINUTES[trig_dec_pos]
    t_block = DECISION_BLOCK[trig_dec_pos]
    t_absorb = absorb_mat[trig_rows, trig_dec_pos]
    t_bounce = bounce_mat[trig_rows, trig_dec_pos]

    entry_bar = t_b5_idx + 2
    exit_bar = t_b5_idx + 17
    entry_minute = CLOCK[entry_bar]
    exit_minute = CLOCK[exit_bar]

    e_vol = volume[trig_rows, entry_bar]
    e_amt = turnover[trig_rows, entry_bar]
    x_vol = volume[trig_rows, exit_bar]
    x_amt = turnover[trig_rows, exit_bar]
    x_close = close[trig_rows, exit_bar]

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
        # Closed-only components
        gross_c = np.where(closed, (exit_vwap / entry_vwap - 1.0) * 1e4, np.nan)
        fee_c = np.where(closed, FEE_TAX_BP, np.nan)
        tick_c = np.where(
            closed,
            (TICK_CNY * (entry_vwap + exit_vwap) / (entry_vwap * buy_exec)) * 1e4,
            np.nan,
        )
        net_c = np.where(closed, (((exit_vwap - TICK_CNY) / buy_exec - 1.0) - FEE_TAX_DEC) * 1e4, np.nan)

        # Mark-to-b22-close components (priced uses exit_vwap; unclosed uses close[b22] if > TICK_CNY)
        mark_px = np.where(closed, exit_vwap, np.where(is_unclosed & np.isfinite(x_close) & (x_close > TICK_CNY), x_close, np.nan))
        ok_m = closed | (is_unclosed & np.isfinite(mark_px) & (mark_px > TICK_CNY))
        gross_m = np.where(ok_m, (mark_px / entry_vwap - 1.0) * 1e4, np.nan)
        fee_m = np.where(ok_m, FEE_TAX_BP, np.nan)
        tick_m = np.where(
            ok_m,
            (TICK_CNY * (entry_vwap + mark_px) / (entry_vwap * buy_exec)) * 1e4,
            np.nan,
        )
        net_m = np.where(ok_m, (((mark_px - TICK_CNY) / buy_exec - 1.0) - FEE_TAX_DEC) * 1e4, np.nan)

    n_priced = int((status == 0).sum())
    n_unbought = int((status == 1).sum())
    n_unclosed = int((status == 2).sum())
    n_missing = int((status == 3).sum())
    if n_priced + n_unbought + n_unclosed + n_missing != n_triggered:
        raise RuntimeError(f"trigger conservation failed on {day}")

    # Deterministic stock code tie-break rank (matches v5 exactly)
    code_rank = np.argsort(np.argsort([codes[r] for r in trig_rows])) if n_triggered else np.empty(0, dtype=np.int32)

    ch_f50_b = _select_first50(t_minute, t_bounce, code_rank, TOP_BUDGET)
    ch_f50_a = _select_first50(t_minute, t_absorb, code_rank, TOP_BUDGET)
    ch_sp5_b, blk_sp5_b = _select_split5(t_block, t_minute, t_bounce, code_rank, BLOCK_BUDGET)
    ch_sp5_a, blk_sp5_a = _select_split5(t_block, t_minute, t_absorb, code_rank, BLOCK_BUDGET)

    chosen_by_arm = {
        "first50_bounce": ch_f50_b,
        "split5_bounce": ch_sp5_b,
        "first50_absorb": ch_f50_a,
        "split5_absorb": ch_sp5_a,
    }
    evals: Dict[str, Dict[str, object]] = {}
    for arm in ARM_NAMES:
        evals[arm] = _eval_arm_slots(
            chosen_by_arm[arm], status, t_minute, entry_minute, exit_minute,
            gross_c, fee_c, tick_c, net_c, gross_m, fee_m, tick_m, net_m,
            budget=TOP_BUDGET,
        )

    # Per-block stats (block budget = 10; return reported BOTH per-block /10 AND contribution to /50 portfolio)
    blocks_record: Dict[str, Dict[str, object]] = {}
    for k in range(N_BLOCKS):
        b_all = np.flatnonzero(t_block == k)
        b_st = status[b_all]
        sb_eval = _eval_arm_slots(
            blk_sp5_b[k], status, t_minute, entry_minute, exit_minute,
            gross_c, fee_c, tick_c, net_c, gross_m, fee_m, tick_m, net_m,
            budget=BLOCK_BUDGET,
        )
        sa_eval = _eval_arm_slots(
            blk_sp5_a[k], status, t_minute, entry_minute, exit_minute,
            gross_c, fee_c, tick_c, net_c, gross_m, fee_m, tick_m, net_m,
            budget=BLOCK_BUDGET,
        )
        blocks_record[f"b{k}"] = {
            "block": k,
            "label": BLOCK_META[k]["label"],
            "triggered": int(b_all.size),
            "priced": int((b_st == 0).sum()),
            "unbought": int((b_st == 1).sum()),
            "unclosed": int((b_st == 2).sum()),
            "missing": int((b_st == 3).sum()),
            "covered": int(b_all.size > 0),
            "full_10": int(b_all.size >= BLOCK_BUDGET),
            "split5_bounce": {kk: vv for kk, vv in sb_eval.items() if not kk.startswith("_")},
            "split5_absorb": {kk: vv for kk, vv in sa_eval.items() if not kk.startswith("_")},
        }

    pairs = {
        "primary_split5_minus_first50_bounce": _pair_decompose(evals["split5_bounce"], evals["first50_bounce"]),
        "aux_split5_minus_first50_absorb": _pair_decompose(evals["split5_absorb"], evals["first50_absorb"]),
        "aux_split5_absorb_minus_bounce": _pair_decompose(evals["split5_absorb"], evals["split5_bounce"]),
        "v5_first50_absorb_minus_bounce": _pair_decompose(evals["first50_absorb"], evals["first50_bounce"]),
    }

    # Build flat anonymous daily record (ZERO stock codes!)
    record: Dict[str, object] = {
        "date": day,
        "pool_stocks": int(n_stocks),
        "n_triggered": n_triggered,
        "n_priced": n_priced,
        "n_unbought": n_unbought,
        "n_unclosed": n_unclosed,
        "n_missing": n_missing,
        "zero_signal_day": int(n_triggered == 0),
        "arms": {
            arm: {kk: vv for kk, vv in evals[arm].items() if not kk.startswith("_")}
            for arm in ARM_NAMES
        },
        "pairs": pairs,
        "blocks": blocks_record,
    }

    # In-memory integer stock-ID events for slice cardinality tracking (never written to disk!)
    arm_events: Dict[str, Dict[str, np.ndarray]] = {}
    for arm in ARM_NAMES:
        ch = chosen_by_arm[arm]
        arm_events[arm] = {
            "global_ids": trig_global_ids[ch],
            "status": status[ch],
            "gross_c": gross_c[ch],
            "net_c": net_c[ch],
            "net_m": net_m[ch],
        }
    mem_events = {
        "pool_ids": stock_ids,
        "trig_ids": trig_global_ids,
        "arm_events": arm_events,
    }
    return record, mem_events


def flatten_day_for_csv(rec: Mapping[str, object]) -> Dict[str, object]:
    """Flatten one anonymous day record into a wide CSV row (ZERO stock codes)."""
    row: Dict[str, object] = {
        "date": rec["date"],
        "pool_stocks": rec["pool_stocks"],
        "n_triggered": rec["n_triggered"],
        "n_priced": rec["n_priced"],
        "n_unbought": rec["n_unbought"],
        "n_unclosed": rec["n_unclosed"],
        "n_missing": rec["n_missing"],
        "zero_signal_day": rec["zero_signal_day"],
    }
    arms = rec["arms"]  # type: ignore[index]
    arm_fields = (
        "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
        "invested_share", "unbought_share", "unclosed_share", "cash_share",
        "unbought_notional_cny", "unclosed_notional_cny",
        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
        "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
        "unclosed_mark_net_bp",
        "be_each_way_ticks_closed", "be_roundtrip_ticks_closed",
        "be_each_way_ticks_mark", "be_roundtrip_ticks_mark",
        "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
        "first_sig_min", "median_sig_min", "last_sig_min",
        "first_entry_min", "median_entry_min", "last_entry_min", "last_exit_min",
    )
    for arm in ARM_NAMES:
        ad = arms[arm]
        for fld in arm_fields:
            row[f"{arm}__{fld}"] = ad[fld]

    pairs = rec["pairs"]  # type: ignore[index]
    for pname, pdict in pairs.items():
        for fld, val in pdict.items():
            row[f"pair__{pname}__{fld}"] = val

    blocks = rec["blocks"]  # type: ignore[index]
    for k in range(N_BLOCKS):
        bk = blocks[f"b{k}"]
        row[f"b{k}__triggered"] = bk["triggered"]
        row[f"b{k}__priced"] = bk["priced"]
        row[f"b{k}__unbought"] = bk["unbought"]
        row[f"b{k}__unclosed"] = bk["unclosed"]
        row[f"b{k}__missing"] = bk["missing"]
        for barm in ("split5_bounce", "split5_absorb"):
            ba = bk[barm]
            for fld in (
                "intents", "cash_slots", "priced", "unbought", "unclosed",
                "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed",
                "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "net_bp_mark",
                "net_win_cnt_closed", "first_sig_min", "last_sig_min",
            ):
                row[f"b{k}__{barm}__{fld}"] = ba[fld]
    return row


def summarize_timebudget_slice(
    records: Sequence[Mapping[str, object]],
    stock_card: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Compute HAC(5), cost decomposition, aggregate breakeven ticks, block stats, and paired contrasts."""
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
            "be_each_way_ticks_closed", "be_roundtrip_ticks_closed",
            "be_each_way_ticks_mark", "be_roundtrip_ticks_mark",
            "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
            "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
        ):
            hac[fld] = newey_west_hac(_arr(lambda r, a=arm, f=fld: r["arms"][a][f]), hac_lag=5)

        tot_intents = int(sum(int(r["arms"][arm]["intents"]) for r in records))
        tot_cash = int(sum(int(r["arms"][arm]["cash_slots"]) for r in records))
        tot_priced = int(sum(int(r["arms"][arm]["priced"]) for r in records))
        tot_unbought = int(sum(int(r["arms"][arm]["unbought"]) for r in records))
        tot_unclosed = int(sum(int(r["arms"][arm]["unclosed"]) for r in records))
        tot_missing = int(sum(int(r["arms"][arm]["missing"]) for r in records))
        tot_slots = n_days * TOP_BUDGET

        # Aggregate breakeven ticks after 6.8 bp fee (ratio of slice means)
        af_c_mean = hac["after_fee_bp_closed"]["mean"]
        tk_c_mean = hac["tick_bp_closed"]["mean"]
        af_m_mean = hac["after_fee_bp_mark"]["mean"]
        tk_m_mean = hac["tick_bp_mark"]["mean"]

        arm_summary[arm] = {
            "totals": {
                "budget_slots": tot_slots,
                "intents": tot_intents,
                "cash_slots": tot_cash,
                "priced": tot_priced,
                "unbought": tot_unbought,
                "unclosed": tot_unclosed,
                "missing": tot_missing,
                "fill_rate_intents": float(tot_intents / tot_slots) if tot_slots else None,
                "unbought_share_of_budget": float(tot_unbought / tot_slots) if tot_slots else None,
                "unclosed_share_of_budget": float(tot_unclosed / tot_slots) if tot_slots else None,
                "cash_share_of_budget": float(tot_cash / tot_slots) if tot_slots else None,
                "unbought_notional_cny_total": float(tot_unbought * REF_SLOT_NOTIONAL_CNY),
                "unclosed_notional_cny_total": float(tot_unclosed * REF_SLOT_NOTIONAL_CNY),
                "gross_win_slots_closed": int(sum(int(r["arms"][arm]["gross_win_cnt_closed"]) for r in records)),
                "net_win_slots_closed": int(sum(int(r["arms"][arm]["net_win_cnt_closed"]) for r in records)),
                "net_win_slots_mark": int(sum(int(r["arms"][arm]["net_win_cnt_mark"]) for r in records)),
                "days_cutoff_0936": int(sum(1 for r in records if r["arms"][arm]["last_sig_min"] == "09:36")),
                "days_full_50": int(sum(1 for r in records if int(r["arms"][arm]["intents"]) == TOP_BUDGET)),
                "days_zero_intents": int(sum(1 for r in records if int(r["arms"][arm]["intents"]) == 0)),
            },
            "agg_breakeven_ticks_after_fee": {
                "closed_each_way_ticks": float(af_c_mean / tk_c_mean) if (af_c_mean is not None and tk_c_mean and tk_c_mean > 0) else None,
                "closed_roundtrip_ticks": float(2.0 * af_c_mean / tk_c_mean) if (af_c_mean is not None and tk_c_mean and tk_c_mean > 0) else None,
                "mark_each_way_ticks": float(af_m_mean / tk_m_mean) if (af_m_mean is not None and tk_m_mean and tk_m_mean > 0) else None,
                "mark_roundtrip_ticks": float(2.0 * af_m_mean / tk_m_mean) if (af_m_mean is not None and tk_m_mean and tk_m_mean > 0) else None,
            },
            "hac5": hac,
        }

    pair_names = (
        "primary_split5_minus_first50_bounce",
        "aux_split5_minus_first50_absorb",
        "aux_split5_absorb_minus_bounce",
        "v5_first50_absorb_minus_bounce",
    )
    pair_summary: Dict[str, Dict[str, object]] = {}
    for pname in pair_names:
        phac = {}
        for mode in ("closed", "mark"):
            for fld in (
                f"diff_net_bp_{mode}", f"diff_gross_bp_{mode}", f"diff_fee_bp_{mode}",
                f"diff_tick_bp_{mode}", f"diff_after_fee_bp_{mode}",
                f"common_net_bp_{mode}", f"a_only_net_bp_{mode}", f"b_only_net_bp_{mode}",
                f"a_only_gross_bp_{mode}", f"b_only_gross_bp_{mode}",
            ):
                phac[fld] = newey_west_hac(_arr(lambda r, p=pname, f=fld: r["pairs"][p][f]), hac_lag=5)
        pair_summary[pname] = {
            "totals": {
                "common_slots": int(sum(int(r["pairs"][pname]["common_count"]) for r in records)),
                "a_only_slots": int(sum(int(r["pairs"][pname]["a_only_count"]) for r in records)),
                "b_only_slots": int(sum(int(r["pairs"][pname]["b_only_count"]) for r in records)),
                "days_with_diff": int(sum(1 for r in records if int(r["pairs"][pname]["a_only_count"]) > 0 or int(r["pairs"][pname]["b_only_count"]) > 0)),
            },
            "hac5": phac,
        }

    block_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_BLOCKS):
        bk_key = f"b{k}"
        b_arms = {}
        for barm in ("split5_bounce", "split5_absorb"):
            bhac = {}
            for fld in (
                "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
                "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
                "intents", "cash_slots", "priced", "unbought", "unclosed", "net_win_cnt_closed",
            ):
                bhac[fld] = newey_west_hac(_arr(lambda r, bk=bk_key, ba=barm, f=fld: r["blocks"][bk][ba][f]), hac_lag=5)
            af_c = bhac["after_fee_bp_closed"]["mean"]
            tk_c = bhac["tick_bp_closed"]["mean"]
            af_m = bhac["after_fee_bp_mark"]["mean"]
            tk_m = bhac["tick_bp_mark"]["mean"]
            b_arms[barm] = {
                "totals": {
                    "budget_slots": n_days * BLOCK_BUDGET,
                    "intents": int(sum(int(r["blocks"][bk_key][barm]["intents"]) for r in records)),
                    "cash_slots": int(sum(int(r["blocks"][bk_key][barm]["cash_slots"]) for r in records)),
                    "priced": int(sum(int(r["blocks"][bk_key][barm]["priced"]) for r in records)),
                    "unbought": int(sum(int(r["blocks"][bk_key][barm]["unbought"]) for r in records)),
                    "unclosed": int(sum(int(r["blocks"][bk_key][barm]["unclosed"]) for r in records)),
                    "missing": int(sum(int(r["blocks"][bk_key][barm]["missing"]) for r in records)),
                    "net_win_slots_closed": int(sum(int(r["blocks"][bk_key][barm]["net_win_cnt_closed"]) for r in records)),
                },
                "agg_breakeven_ticks_after_fee": {
                    "closed_each_way_ticks": float(af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                    "closed_roundtrip_ticks": float(2.0 * af_c / tk_c) if (af_c is not None and tk_c and tk_c > 0) else None,
                    "mark_each_way_ticks": float(af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
                    "mark_roundtrip_ticks": float(2.0 * af_m / tk_m) if (af_m is not None and tk_m and tk_m > 0) else None,
                },
                "hac5": bhac,
            }
        block_summary[bk_key] = {
            "meta": BLOCK_META[k],
            "triggered_total": int(sum(int(r["blocks"][bk_key]["triggered"]) for r in records)),
            "priced_total": int(sum(int(r["blocks"][bk_key]["priced"]) for r in records)),
            "unbought_total": int(sum(int(r["blocks"][bk_key]["unbought"]) for r in records)),
            "unclosed_total": int(sum(int(r["blocks"][bk_key]["unclosed"]) for r in records)),
            "missing_total": int(sum(int(r["blocks"][bk_key]["missing"]) for r in records)),
            "covered_days": int(sum(int(r["blocks"][bk_key]["covered"]) for r in records)),
            "full_10_days": int(sum(int(r["blocks"][bk_key]["full_10"]) for r in records)),
            "arms": b_arms,
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "global_denominators": {
            "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
            "triggered_stock_days": int(sum(int(r["n_triggered"]) for r in records)),
            "priced_stock_days": int(sum(int(r["n_priced"]) for r in records)),
            "unbought_stock_days": int(sum(int(r["n_unbought"]) for r in records)),
            "unclosed_stock_days": int(sum(int(r["n_unclosed"]) for r in records)),
            "missing_stock_days": int(sum(int(r["n_missing"]) for r in records)),
            "zero_signal_days": int(sum(int(r["zero_signal_day"]) for r in records)),
        },
        "stock_cardinality": stock_card,
        "arms": arm_summary,
        "pairs": pair_summary,
        "blocks": block_summary,
    }
