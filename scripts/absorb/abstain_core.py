"""Frozen-model ex-ante positive-net abstain diagnostic ('abstain' v9).

Preregistered specification (sirui-factor-1221 [abstain] v9):
- Completely freezes minutetarget v8 (wip/t0live-minutetarget@17e2be30e):
  same 20d warmup + 60d initial train + 13 expanding folds (248 eval days),
  same 5 clocks (09:40, 10:10, 10:40, 13:10, 13:40), same unpenalized-intercept
  ridge (lambda=0.001), same exact unrounded float64 coefficients, same fees/tick
  (6.8 bp + 0.01 CNY each way), same Arm C and Arm A selection & independent dedup.
- Arm definitions (daily denominator = 50, per-clock denominator = 10; empty days retained):
  - arm_c_orig: exact v8 Arm C top-10 per clock, preserving v8 intraday dedup.
  - arm_t_abstain: subset of arm_c_orig with exact unrounded
      score_c = pred_gross_bp - (6.8 + pretrade_tick_bp) > 0.0 (strict > 0).
    Remaining slots stay cash (0 return, 0 fee, 0 tick); NO backfilling from rank 11+,
    and NO releasing intraday dedup for subsequent clocks.
  - arm_drop: complement C \\ T (score_c <= 0.0), enforcing exact additivity C = T + Drop.
  - arm_a_orig: exact v8 Arm A top-10 per clock, independently preserving v8 A dedup.
  - arm_m_matched_a: at each (day, clock), take m = len(T) top-ranked picks from
    arm_a_orig's top-10 list (arm_a_orig[:m]); if len(arm_a_orig) < m, shortfall stays
    cash and is tracked explicitly in m_shortfall_slots.
- Primary tests (HAC5, daily /50 denominator, empty days retained):
  1) arm_t_abstain closed_only net_bp vs 0 (all-cash benchmark)
  2) t_minus_m closed_only diff_net_bp (matched-budget low-cost benchmark)
- Zero SQL, zero retraining, zero threshold search, zero per-security exports.
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from absorb_core import (
    FEE_TAX_BP,
    ORDINARY_SZSE_RE,
    TOP_BUDGET,
    check_dev_date,
    newey_west_hac,
)
from leadlag_core import (
    CLOCK_BUDGET,
    CLOCK_LABELS,
    N_CLOCKS,
    REF_SLOT_NOTIONAL_CNY,
    _eval_picks,
    compute_execution_arrays,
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

ABSTAIN_ARM_NAMES: Tuple[str, ...] = (
    "arm_c_orig",
    "arm_t_abstain",
    "arm_drop",
    "arm_m_matched_a",
    "arm_a_orig",
)

ABSTAIN_PAIR_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("t_minus_m", "arm_t_abstain", "arm_m_matched_a"),
    ("t_minus_c", "arm_t_abstain", "arm_c_orig"),
    ("c_minus_a", "arm_c_orig", "arm_a_orig"),
)

SCORE_NEAR_ZERO_EPS = 1e-6


def _verify_c_t_drop_additivity(
    ev_c: Mapping[str, object],
    ev_t: Mapping[str, object],
    ev_d: Mapping[str, object],
    ev_m: Mapping[str, object],
    m_shortfall: int,
    ctx: str,
) -> None:
    for cnt_k in ("intents", "priced", "unbought", "unclosed", "missing",
                  "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark"):
        if int(ev_c[cnt_k]) != int(ev_t[cnt_k]) + int(ev_d[cnt_k]):
            raise RuntimeError(
                f"abstain count additivity failed ({ctx}, {cnt_k}): "
                f"C={ev_c[cnt_k]} != T={ev_t[cnt_k]} + Drop={ev_d[cnt_k]}"
            )
    if int(ev_t["intents"]) != int(ev_m["intents"]) + int(m_shortfall):
        raise RuntimeError(
            f"matched M count failed ({ctx}): T={ev_t['intents']} != M={ev_m['intents']} + shortfall={m_shortfall}"
        )
    for mode in ("closed", "mark"):
        for fld in ("gross", "fee", "tick", "after_fee", "net"):
            key = f"{fld}_bp_{mode}"
            vc = float(ev_c[key])
            vt = float(ev_t[key])
            vd = float(ev_d[key])
            if abs(vc - (vt + vd)) > 1e-9:
                raise RuntimeError(
                    f"abstain bp additivity failed ({ctx}, {key}): "
                    f"C={vc:.12f} != T={vt:.12f} + Drop={vd:.12f}"
                )
    if abs(float(ev_c["unclosed_mark_net_bp"]) - (float(ev_t["unclosed_mark_net_bp"]) + float(ev_d["unclosed_mark_net_bp"]))) > 1e-9:
        raise RuntimeError(f"abstain unclosed_mark additivity failed ({ctx})")


class AbstainStockTracker:
    """In-memory integer-ID tracker for unique selected and cumulative profitable stocks."""

    def __init__(self) -> None:
        self.pool_ids: set = set()
        self.selected: Dict[str, set] = {a: set() for a in ABSTAIN_ARM_NAMES}
        self.net_win_c: Dict[str, set] = {a: set() for a in ABSTAIN_ARM_NAMES}
        self.cum_gross_c: Dict[str, Dict[int, float]] = {a: {} for a in ABSTAIN_ARM_NAMES}
        self.cum_net_c: Dict[str, Dict[int, float]] = {a: {} for a in ABSTAIN_ARM_NAMES}
        self.cum_net_m: Dict[str, Dict[int, float]] = {a: {} for a in ABSTAIN_ARM_NAMES}

    def add_day(self, pool_ids: np.ndarray, arm_events: Mapping[str, Mapping[str, np.ndarray]]) -> None:
        self.pool_ids.update(int(x) for x in pool_ids)
        for arm in ABSTAIN_ARM_NAMES:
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
        for arm in ABSTAIN_ARM_NAMES:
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
        for pname, a_name, b_name in ABSTAIN_PAIR_SPECS:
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


def _score_block(scores: np.ndarray, budget: int) -> Dict[str, object]:
    n_c = int(scores.size)
    if n_c == 0:
        return {
            "c_selected": 0,
            "t_retained": 0,
            "drop_count": 0,
            "retention_rate": None,
            "score_pos_cnt": 0,
            "score_zero_cnt": 0,
            "score_neg_cnt": 0,
            "score_near_zero_1e6_cnt": 0,
            "pred_net_sum_c": 0.0,
            "pred_net_sum_t": 0.0,
            "pred_net_sum_drop": 0.0,
            "pred_net_port_bp_c": 0.0,
            "pred_net_port_bp_t": 0.0,
            "pred_net_port_bp_drop": 0.0,
            "pred_net_mean_c": None,
            "pred_net_mean_t": None,
            "pred_net_mean_drop": None,
            "pred_net_min_c": None,
            "pred_net_max_c": None,
            "pred_net_min_t": None,
            "pred_net_max_t": None,
        }
    if not np.all(np.isfinite(scores)):
        raise RuntimeError("non-finite Arm C ex-ante scores encountered")
    t_mask = scores > 0.0
    n_t = int(t_mask.sum())
    n_d = n_c - n_t
    sum_c = float(scores.sum())
    sum_t = float(scores[t_mask].sum()) if n_t > 0 else 0.0
    sum_d = float(scores[~t_mask].sum()) if n_d > 0 else 0.0
    if abs(sum_c - (sum_t + sum_d)) > 1e-9:
        raise RuntimeError("pred_net_sum additivity failed")
    return {
        "c_selected": n_c,
        "t_retained": n_t,
        "drop_count": n_d,
        "retention_rate": float(n_t / n_c),
        "score_pos_cnt": n_t,
        "score_zero_cnt": int((scores == 0.0).sum()),
        "score_neg_cnt": int((scores < 0.0).sum()),
        "score_near_zero_1e6_cnt": int((np.abs(scores) <= SCORE_NEAR_ZERO_EPS).sum()),
        "pred_net_sum_c": sum_c,
        "pred_net_sum_t": sum_t,
        "pred_net_sum_drop": sum_d,
        "pred_net_port_bp_c": float(sum_c / budget),
        "pred_net_port_bp_t": float(sum_t / budget),
        "pred_net_port_bp_drop": float(sum_d / budget),
        "pred_net_mean_c": float(sum_c / n_c),
        "pred_net_mean_t": float(sum_t / n_t) if n_t > 0 else None,
        "pred_net_mean_drop": float(sum_d / n_d) if n_d > 0 else None,
        "pred_net_min_c": float(scores.min()),
        "pred_net_max_c": float(scores.max()),
        "pred_net_min_t": float(scores[t_mask].min()) if n_t > 0 else None,
        "pred_net_max_t": float(scores[t_mask].max()) if n_t > 0 else None,
    }


def process_abstain_day(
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
    """Process one day strictly causally, freezing v8's exact Arm C and Arm A trajectories."""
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

    # Query T-1 5m turnover median strictly BEFORE updating turnover history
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

    assert coefs_gross is not None and fold_id is not None
    code_rank_all = np.argsort(np.argsort(list(codes))) if n_stocks else np.empty(0, dtype=np.int32)

    # Independent v8 dedup sets for Arm C and Arm A; T/Drop inherit C's exact dedup, M inherits A's!
    sel_set_c: set = set()
    sel_set_a: set = set()
    picks_all: Dict[str, List[Tuple[int, int]]] = {arm: [] for arm in ABSTAIN_ARM_NAMES}
    dup_c_total = 0
    dup_a_total = 0
    m_shortfall_total = 0
    clocks_rec: Dict[str, Dict[str, object]] = {}
    elig_sum = 0
    day_c_scores_parts: List[np.ndarray] = []

    for k in range(N_CLOCKS):
        elig_idx, X, pre_tick_bp = clock_designs[k]
        n_e = int(elig_idx.size)
        elig_sum += n_e

        # Unrounded exact float64 prediction from frozen v8 Ridge coefficients
        pred_g = X @ coefs_gross[k] if n_e > 0 else np.empty(0, dtype=np.float64)
        score_c_all = pred_g - (FEE_TAX_BP + pre_tick_bp)
        score_a_all = -pre_tick_bp

        picks_c_k: List[Tuple[int, int]] = []
        picks_t_k: List[Tuple[int, int]] = []
        picks_d_k: List[Tuple[int, int]] = []
        picks_a_k: List[Tuple[int, int]] = []
        picks_m_k: List[Tuple[int, int]] = []
        chosen_scores_c = np.empty(0, dtype=np.float64)

        if n_e > 0:
            # 1) Arm C (exact v8 selection + original dedup preserved regardless of score sign)
            keep_pos_c = np.array([pos for pos, r_i in enumerate(elig_idx) if int(r_i) not in sel_set_c], dtype=np.int32)
            dup_c_k = n_e - int(keep_pos_c.size)
            dup_c_total += dup_c_k
            if keep_pos_c.size > 0:
                cand_rows_c = elig_idx[keep_pos_c]
                cand_scores_c = score_c_all[keep_pos_c]
                order_c = np.lexsort((code_rank_all[cand_rows_c], -cand_scores_c))
                top_ord_c = order_c[:CLOCK_BUDGET]
                chosen_rows_c = cand_rows_c[top_ord_c]
                chosen_scores_c = cand_scores_c[top_ord_c].astype(np.float64, copy=True)
                for r_i, sc in zip(chosen_rows_c, chosen_scores_c):
                    ri = int(r_i)
                    sel_set_c.add(ri)  # NEVER released even if dropped by T!
                    picks_c_k.append((ri, k))
                    if float(sc) > 0.0:
                        picks_t_k.append((ri, k))
                    else:
                        picks_d_k.append((ri, k))

            # 2) Arm A (exact v8 selection + independent A dedup preserved)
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
        else:
            dup_c_k = 0
            dup_a_k = 0

        # 3) Arm M: first m = len(T) picks from Arm A's top-10 at clock k
        m_k = len(picks_t_k)
        picks_m_k = picks_a_k[:m_k]
        m_shortfall_k = m_k - len(picks_m_k)
        m_shortfall_total += m_shortfall_k

        day_c_scores_parts.append(chosen_scores_c)
        picks_all["arm_c_orig"].extend(picks_c_k)
        picks_all["arm_t_abstain"].extend(picks_t_k)
        picks_all["arm_drop"].extend(picks_d_k)
        picks_all["arm_m_matched_a"].extend(picks_m_k)
        picks_all["arm_a_orig"].extend(picks_a_k)

        clk_picks_map = {
            "arm_c_orig": picks_c_k,
            "arm_t_abstain": picks_t_k,
            "arm_drop": picks_d_k,
            "arm_m_matched_a": picks_m_k,
            "arm_a_orig": picks_a_k,
        }
        clk_evals = {arm: _eval_picks(clk_picks_map[arm], exec_arr, CLOCK_BUDGET) for arm in ABSTAIN_ARM_NAMES}
        _verify_c_t_drop_additivity(
            clk_evals["arm_c_orig"],
            clk_evals["arm_t_abstain"],
            clk_evals["arm_drop"],
            clk_evals["arm_m_matched_a"],
            m_shortfall_k,
            ctx=f"{day} c{k}",
        )
        clk_pairs = {
            pname: _pair_decompose_arms(clk_evals[a_name], clk_evals[b_name], CLOCK_BUDGET)
            for pname, a_name, b_name in ABSTAIN_PAIR_SPECS
        }
        # Verify T - C == -Drop at clock k
        for mode in ("closed", "mark"):
            for fld in ("gross", "fee", "tick", "after_fee", "net"):
                tc_val = float(clk_pairs["t_minus_c"][f"diff_{fld}_bp_{mode}"])
                dr_val = float(clk_evals["arm_drop"][f"{fld}_bp_{mode}"])
                if abs(tc_val + dr_val) > 1e-9:
                    raise RuntimeError(f"T-C != -Drop at {day} c{k} {fld}_{mode}")

        clocks_rec[f"c{k}"] = {
            "clock": k,
            "label": CLOCK_LABELS[k],
            "eligible_pool": n_e,
            "dup_excluded": {"arm_c_orig": dup_c_k, "arm_a_orig": dup_a_k},
            "m_shortfall_slots": m_shortfall_k,
            "scores": _score_block(chosen_scores_c, CLOCK_BUDGET),
            "arms": {arm: {kk: vv for kk, vv in clk_evals[arm].items() if not kk.startswith("_")} for arm in ABSTAIN_ARM_NAMES},
            "pairs": clk_pairs,
        }

    # Accumulate day's mature labels into expanding ridge state AFTER evaluation (identical to v8)
    for k in range(N_CLOCKS):
        elig_idx, X, _ = clock_designs[k]
        ridge_state.add_day_clock(k, X, elig_idx, exec_arr)
    ridge_state.days_accumulated += 1

    day_evals = {arm: _eval_picks(picks_all[arm], exec_arr, TOP_BUDGET) for arm in ABSTAIN_ARM_NAMES}
    _verify_c_t_drop_additivity(
        day_evals["arm_c_orig"],
        day_evals["arm_t_abstain"],
        day_evals["arm_drop"],
        day_evals["arm_m_matched_a"],
        m_shortfall_total,
        ctx=f"{day} day",
    )
    day_pairs = {
        pname: _pair_decompose_arms(day_evals[a_name], day_evals[b_name], TOP_BUDGET)
        for pname, a_name, b_name in ABSTAIN_PAIR_SPECS
    }
    for mode in ("closed", "mark"):
        for fld in ("gross", "fee", "tick", "after_fee", "net"):
            tc_val = float(day_pairs["t_minus_c"][f"diff_{fld}_bp_{mode}"])
            dr_val = float(day_evals["arm_drop"][f"{fld}_bp_{mode}"])
            if abs(tc_val + dr_val) > 1e-9:
                raise RuntimeError(f"T-C != -Drop on {day} {fld}_{mode}")

    day_c_scores = np.concatenate(day_c_scores_parts) if day_c_scores_parts else np.empty(0, dtype=np.float64)
    day_score_blk = _score_block(day_c_scores, TOP_BUDGET)

    record: Dict[str, object] = {
        "date": day,
        "fold": int(fold_id),
        "pool_stocks": int(n_stocks),
        "eligible_pool_sum": elig_sum,
        "dup_excluded": {"arm_c_orig": dup_c_total, "arm_a_orig": dup_a_total},
        "m_shortfall_slots": m_shortfall_total,
        "t_active_day": 1 if day_score_blk["t_retained"] > 0 else 0,
        "scores": day_score_blk,
        "arms": {arm: {kk: vv for kk, vv in day_evals[arm].items() if not kk.startswith("_")} for arm in ABSTAIN_ARM_NAMES},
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
        "arm_events": {arm: _ev_pack(picks_all[arm]) for arm in ABSTAIN_ARM_NAMES},
        "c_scores": day_c_scores,  # anonymous scalar floats, zero stock IDs
    }
    return record, mem_events


def flatten_abstain_day(rec: Mapping[str, object]) -> Dict[str, object]:
    row: Dict[str, object] = {
        "date": rec["date"],
        "fold": rec["fold"],
        "pool_stocks": rec["pool_stocks"],
        "eligible_pool_sum": rec["eligible_pool_sum"],
        "arm_c_orig__dup_excluded": rec["dup_excluded"]["arm_c_orig"],  # type: ignore[index]
        "arm_a_orig__dup_excluded": rec["dup_excluded"]["arm_a_orig"],  # type: ignore[index]
        "m_shortfall_slots": rec["m_shortfall_slots"],
        "t_active_day": rec["t_active_day"],
    }
    for sfld, sval in rec["scores"].items():  # type: ignore[union-attr]
        row[f"score__{sfld}"] = sval
    arm_fields = (
        "intents", "cash_slots", "priced", "unbought", "unclosed", "missing",
        "unbought_notional_cny", "unclosed_notional_cny",
        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "after_fee_bp_closed", "net_bp_closed",
        "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "after_fee_bp_mark", "net_bp_mark",
        "unclosed_mark_net_bp",
        "gross_win_cnt_closed", "net_win_cnt_closed", "net_win_cnt_mark",
    )
    for arm in ABSTAIN_ARM_NAMES:
        ad = rec["arms"][arm]  # type: ignore[index]
        for fld in arm_fields:
            row[f"{arm}__{fld}"] = ad[fld]
    for pname, _, _ in ABSTAIN_PAIR_SPECS:
        pd = rec["pairs"][pname]  # type: ignore[index]
        for fld, val in pd.items():
            row[f"pair__{pname}__{fld}"] = val
    for k in range(N_CLOCKS):
        ck = rec["clocks"][f"c{k}"]  # type: ignore[index]
        row[f"c{k}__eligible_pool"] = ck["eligible_pool"]
        row[f"c{k}__m_shortfall_slots"] = ck["m_shortfall_slots"]
        for sfld in ("c_selected", "t_retained", "drop_count", "retention_rate",
                     "pred_net_port_bp_c", "pred_net_port_bp_t", "pred_net_port_bp_drop",
                     "pred_net_mean_c", "pred_net_mean_t"):
            row[f"c{k}__score__{sfld}"] = ck["scores"][sfld]
        for arm in ABSTAIN_ARM_NAMES:
            ca = ck["arms"][arm]
            for fld in ("intents", "cash_slots", "priced", "unbought", "unclosed",
                        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed", "net_bp_mark"):
                row[f"c{k}__{arm}__{fld}"] = ca[fld]
        for pname, _, _ in ABSTAIN_PAIR_SPECS:
            row[f"c{k}__{pname}__diff_gross_c"] = ck["pairs"][pname]["diff_gross_bp_closed"]
            row[f"c{k}__{pname}__diff_net_c"] = ck["pairs"][pname]["diff_net_bp_closed"]
            row[f"c{k}__{pname}__diff_net_m"] = ck["pairs"][pname]["diff_net_bp_mark"]
    return row


def _quantiles_dict(vals: np.ndarray) -> Dict[str, Optional[float]]:
    if vals.size == 0:
        return {k: None for k in ("min", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "max", "mean", "std")}
    qs = np.quantile(vals, [0.0, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99, 1.0])
    keys = ("min", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "max")
    out: Dict[str, Optional[float]] = {k: float(v) for k, v in zip(keys, qs)}
    out["mean"] = float(np.mean(vals))
    out["std"] = float(np.std(vals, ddof=1)) if vals.size > 1 else 0.0
    return out


def summarize_abstain_slice(
    records: Sequence[Mapping[str, object]],
    stock_card: Optional[Dict[str, object]] = None,
    c_scores_all: Optional[np.ndarray] = None,
) -> Dict[str, object]:
    n_days = len(records)

    def _arr(fn) -> np.ndarray:
        vals = [fn(r) for r in records]
        return np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)

    arm_summary: Dict[str, Dict[str, object]] = {}
    for arm in ABSTAIN_ARM_NAMES:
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
        tot_priced = int(sum(int(r["arms"][arm]["priced"]) for r in records))
        tot_unb = int(sum(int(r["arms"][arm]["unbought"]) for r in records))
        tot_unc = int(sum(int(r["arms"][arm]["unclosed"]) for r in records))
        tot_miss = int(sum(int(r["arms"][arm]["missing"]) for r in records))
        arm_summary[arm] = {
            "totals": {
                "budget_slots": tot_slots,
                "intents": tot_int,
                "cash_slots": tot_cash,
                "priced": tot_priced,
                "unbought": tot_unb,
                "unclosed": tot_unc,
                "missing": tot_miss,
                "unbought_notional_cny": float(tot_unb * REF_SLOT_NOTIONAL_CNY),
                "unclosed_notional_cny": float(tot_unc * REF_SLOT_NOTIONAL_CNY),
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
    for pname, _, _ in ABSTAIN_PAIR_SPECS:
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

    # Retention, shortfall, and ex-ante predicted net vs realized net diagnostics
    tot_c_sel = int(sum(int(r["scores"]["c_selected"]) for r in records))
    tot_t_ret = int(sum(int(r["scores"]["t_retained"]) for r in records))
    tot_drop = int(sum(int(r["scores"]["drop_count"]) for r in records))
    tot_shortfall = int(sum(int(r["m_shortfall_slots"]) for r in records))
    active_days_t = int(sum(int(r["t_active_day"]) for r in records))
    empty_days_t = n_days - active_days_t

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

    score_arr = c_scores_all if c_scores_all is not None else np.empty(0, dtype=np.float64)
    t_score_arr = score_arr[score_arr > 0.0] if score_arr.size > 0 else np.empty(0, dtype=np.float64)
    drop_score_arr = score_arr[score_arr <= 0.0] if score_arr.size > 0 else np.empty(0, dtype=np.float64)

    abstain_diag = {
        "all_empty_t": tot_t_ret == 0,
        "c_selected_total": tot_c_sel,
        "t_retained_total": tot_t_ret,
        "drop_total": tot_drop,
        "retention_rate_overall": float(tot_t_ret / tot_c_sel) if tot_c_sel > 0 else None,
        "daily_retention_rate_hac5": newey_west_hac(_arr(lambda r: r["scores"]["retention_rate"]), hac_lag=5),
        "active_days_t": active_days_t,
        "empty_days_t": empty_days_t,
        "m_shortfall_slots_total": tot_shortfall,
        "score_threshold_counts": {
            "gt_0": int(sum(int(r["scores"]["score_pos_cnt"]) for r in records)),
            "eq_0": int(sum(int(r["scores"]["score_zero_cnt"]) for r in records)),
            "lt_0": int(sum(int(r["scores"]["score_neg_cnt"]) for r in records)),
            "abs_le_1e6": int(sum(int(r["scores"]["score_near_zero_1e6_cnt"]) for r in records)),
        },
        "c_score_distribution_bp": _quantiles_dict(score_arr),
        "t_score_distribution_bp": _quantiles_dict(t_score_arr),
        "drop_score_distribution_bp": _quantiles_dict(drop_score_arr),
        "pred_vs_realized": {
            "arm_c_orig": _pred_vs_real("arm_c_orig", "pred_net_sum_c", "pred_net_port_bp_c"),
            "arm_t_abstain": _pred_vs_real("arm_t_abstain", "pred_net_sum_t", "pred_net_port_bp_t"),
            "arm_drop": _pred_vs_real("arm_drop", "pred_net_sum_drop", "pred_net_port_bp_drop"),
        },
    }

    clock_summary: Dict[str, Dict[str, object]] = {}
    for k in range(N_CLOCKS):
        ck = f"c{k}"
        c_arms = {}
        for arm in ABSTAIN_ARM_NAMES:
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
        for pname, _, _ in ABSTAIN_PAIR_SPECS:
            c_pairs[pname] = {
                "diff_gross_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_gross_bp_closed"]), hac_lag=5),
                "diff_net_bp_closed": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_closed"]), hac_lag=5),
                "diff_net_bp_mark": newey_west_hac(_arr(lambda r, c=ck, p=pname: r["clocks"][c]["pairs"][p]["diff_net_bp_mark"]), hac_lag=5),
            }
        ck_c_sel = int(sum(int(r["clocks"][ck]["scores"]["c_selected"]) for r in records))
        ck_t_ret = int(sum(int(r["clocks"][ck]["scores"]["t_retained"]) for r in records))
        ck_act = int(sum(1 for r in records if int(r["clocks"][ck]["scores"]["t_retained"]) > 0))
        ck_pred_c_sum = float(sum(float(r["clocks"][ck]["scores"]["pred_net_sum_c"]) for r in records))
        ck_pred_t_sum = float(sum(float(r["clocks"][ck]["scores"]["pred_net_sum_t"]) for r in records))
        clock_summary[ck] = {
            "label": CLOCK_LABELS[k],
            "mean_eligible_pool": float(np.mean([int(r["clocks"][ck]["eligible_pool"]) for r in records])) if n_days else None,
            "c_selected_total": ck_c_sel,
            "t_retained_total": ck_t_ret,
            "retention_rate": float(ck_t_ret / ck_c_sel) if ck_c_sel > 0 else None,
            "active_days_t": ck_act,
            "m_shortfall_slots": int(sum(int(r["clocks"][ck]["m_shortfall_slots"]) for r in records)),
            "per_intent_pred_net_c_bp": float(ck_pred_c_sum / ck_c_sel) if ck_c_sel > 0 else None,
            "per_intent_pred_net_t_bp": float(ck_pred_t_sum / ck_t_ret) if ck_t_ret > 0 else None,
            "arms": c_arms,
            "pairs": c_pairs,
        }

    return {
        "n_days": n_days,
        "date_start": records[0]["date"] if records else None,
        "date_end": records[-1]["date"] if records else None,
        "pool_stock_days": int(sum(int(r["pool_stocks"]) for r in records)),
        "stock_cardinality": stock_card,
        "abstain_diagnostics": abstain_diag,
        "arms": arm_summary,
        "pairs": pair_summary,
        "clocks": clock_summary,
    }
