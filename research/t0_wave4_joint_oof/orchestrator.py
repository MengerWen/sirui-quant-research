"""波次 4 编排器：阶段 A（真实 wenjie 轨 2 挂载 + 4 日速度门 + 117 日真实面板预热就绪与压测）与受门控 Step 4.B。

严格隔离：
- 阶段 A（`mount-track2-warmup` / `phase-a-speed-gate` / `phase-a-warmup-readiness`）：
  严锁 `<= 2024-06-28`，`oof_days_touched == 0`，`database_queries == 0`，
  `TrialLedger` 保持 `XSHE == 8`, `XSHG == 3`, `global_consecutive_nonpositive_waves == 1` 零修改；
- Step 4.B（`step4-b-joint-oof`）：
  须显式传入 `--authorize-step4b-exam`、合规 `watch_max_hours >= 6.0` 与已核验阶段 A 回执方可执行。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import pickle
try:
    import resource
except ImportError:
    resource = None  # type: ignore[assignment]
import tempfile
import time
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, infer_board
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    INITIAL_EQUITY_RMB,
)
from research.t0_wave3_joint_oof.data_loader import (
    LargeObjectNativeS3,
    OOF_START_DATE,
    WARMUP_END_DATE,
    WARMUP_START_DATE,
    _board_id_to_str,
    build_authoritative_plugin_registry,
    build_daily_limit_maps,
    list_trading_dates_from_s3,
    load_market_panel_compact,
)
from research.t0_wave3_joint_oof.orchestrator import (
    _biweekly_warmup_fold_starts,
    compute_nonlinear_308d_oof_projection,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    AUTHORITATIVE_TRACK_A_GIT_REVISION,
    DEFAULT_ENSEMBLE_SPECS,
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    WARMUP_CUTOFF_DATE,
    _SharedArrayPool,
    _malloc_trim_os,
    _open_shm_readonly,
    configure_worker_thread_env,
    get_safe_fold_mp_context,
    load_authoritative_unlock_manifest,
    validate_core_budget,
)

from .continuous_sizing import (
    DEFAULT_PHI_SYNTHETIC,
    calibrate_phi_by_signal_tercile,
    compute_xshg_conservative_entry_px,
    legal_close_quantity,
    solve_optimal_order_shares_q_star,
)
from .contracts import (
    CheckpointIntegrityError,
    ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    replay_frozen_wave3_60m_baseline,
    verify_checkpoint_manifest,
    verify_wave4_joint_contracts,
    write_checkpoint_manifest,
)
from .decay_curve_engine import (
    WAVE4_HORIZONS,
    aggregate_w4_p14_fold_audits,
    build_dual_anchor_horizon_targets,
    fit_predict_wave4_asymmetric_fold,
)
from .feature_mount import (
    attach_wave4_track2_features_to_panel,
    mount_and_screen_wenjie_track2_warmup,
)
from .stopping_and_replacement import (
    StoppingAndReplacementConfig,
    evaluate_continuation_decision,
    evaluate_rmb_replacement,
)

SPEED_GATE_DAYS = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27")
MIN_STEP4B_WATCH_MAX_HOURS = 6.0
_XSHE_LOAD_HORIZONS: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
_XSHG_LOAD_HORIZONS: tuple[str, ...] = ("15m", "30m", "60m", "session")
_HORIZON_TO_MINUTES: dict[str, float] = {
    "1m": 1.0,
    "3m": 3.0,
    "5m": 5.0,
    "15m": 15.0,
    "30m": 30.0,
    "60m": 60.0,
    "session_end": 120.0,
}


def _peak_rss_gib() -> float:
    if resource is None or os.name != "posix":
        return 0.0
    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / (1024.0 * 1024.0)


def _write_clean_json(path: Path, payload: Mapping[str, Any]) -> str:
    assert_zero_security_codes(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return sha256(raw).hexdigest()


def _load_w3_admitted_cols(inputs_dir: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for mkt in ("XSHE", "XSHG"):
        p = inputs_dir / f"factor_screen_ledger_w3_{mkt.lower()}_warmup_v2.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        if int(doc.get("oof_label_days_touched", -1)) != 0 or int(doc.get("database_queries", -1)) != 0:
            raise CausalLeakageError(f"轨 A 台账未过防火墙: {p}")
        out[mkt] = [str(c) for c in doc.get("admitted_factors", ())]
    return out


def _run_w4_p15_extreme_stress_suite(*, warmup_end_date: str = WARMUP_END_DATE) -> dict[str, Any]:
    """W4-P15 / W4-P17 / W4-P9：极端零股残余挂账、中金所期指涨跌停不可强平顺延 T+1 与守恒压测。"""
    from datetime import date as _dt_date, timedelta as _td

    d1 = str(warmup_end_date)[:10]
    d0 = (_dt_date.fromisoformat(d1) - _td(days=1)).isoformat()
    if d0 >= d1:
        raise ValueError(f"W4-P15 压测日期非法: d0={d0} >= d1={d1}")
    t_base = (10 * 3600) * 1_000_000_000
    marks0 = {"000001": 10.0}
    lu0 = {"000001": 11.0}
    ld0 = {"000001": 9.0}

    # 1. W4-P9 零股残余挂账压测：买先 200 股 -> 部分成交 137 股 -> LegalClose 平 100 股 -> 37 股挂 rebalance_pending
    init_sh_1 = {"000001": 100_000}
    l_odd = DynamicT1RelayLedger(
        current_date=d0,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB - 1_000_000.0,
        initial_settled_shares=init_sh_1,
        initial_marks=marks0,
        limit_up_prices=lu0,
        limit_down_prices=ld0,
        code_boards={"000001": "00"},
    )
    ok_b, rsn_b = l_odd.submit_buy_first_entry(
        order_id="rb_o1",
        leg_id="rb_l1",
        code="000001",
        qty=200,
        order_limit_px=10.20,
        t_decision_ns=t_base,
        t_order_send_ns=t_base + 1_000_000,
    )
    if not ok_b:
        raise RuntimeError(f"W4-P15 零股压测开仓失败: {rsn_b}")
    l_odd.on_buy_first_entry_fill(
        FillEvent(
            order_id="rb_o1",
            leg_role="buy_first_entry",
            code="000001",
            side="buy",
            t_order_send_ns=t_base + 1_000_000,
            t_fill_exch_ns=t_base + 2_000_000,
            t_ack_ns=t_base + 52_000_000,
            filled_shares=137,
            fill_px=10.0,
            fee_rmb=137 * 10.0 * 0.9e-4,
        )
    )
    l_odd.on_buy_first_entry_ack("rb_o1", t_base + 52_000_000)
    lc = legal_close_quantity(
        market="XSHE", board="00", side="sell", filled_shares=137, sellable_shares=100_000
    )
    if lc.close_shares != 100 or lc.residual_shares != 37:
        raise RuntimeError(f"W4-P9 LegalClose 137 股结果异常: {lc}")
    ok_x, rsn_x = l_odd.submit_buy_first_exit(
        order_id="rb_o1_x",
        leg_id="rb_l1",
        qty=lc.close_shares,
        t_order_send_ns=t_base + 60_000_000_000,
    )
    if not ok_x:
        raise RuntimeError(f"W4-P15 零股压测平仓失败: {rsn_x}")
    l_odd.on_buy_first_exit_fill(
        FillEvent(
            order_id="rb_o1_x",
            leg_role="buy_first_exit",
            code="000001",
            side="sell",
            t_order_send_ns=t_base + 60_000_000_000,
            t_fill_exch_ns=t_base + 60_001_000_000,
            t_ack_ns=t_base + 60_051_000_000,
            filled_shares=100,
            fill_px=10.05,
            fee_rmb=100 * 10.05 * 5.9e-4,
        )
    )
    l_odd.on_buy_first_exit_ack("rb_o1_x", t_base + 60_051_000_000)
    l_odd.route_odd_lot_residual_to_rebalance_pending("rb_l1", lc.residual_shares, t_base + 60_051_000_000)
    l_odd.mark_stock_price("000001", 10.50, t_base + 60_052_000_000)
    err_odd_cons = float(l_odd.snapshot().conservation_err_rmb)
    err_odd_mv = float(l_odd.assert_exact_spot_mv_audit())
    if err_odd_cons >= EQUITY_CONSERVATION_TOL_RMB or err_odd_mv >= EQUITY_CONSERVATION_TOL_RMB:
        raise RuntimeError(f"W4-P15 零股压测守恒超差: cons={err_odd_cons}, mv={err_odd_mv}")

    # 2. W4-P17 中金所期指涨跌停不可强平顺延 T+1 压测（低现金 + 真实 500k 股买先腿 -> 涨停锁板 -> 强制顺延借入）
    init_sh_2 = {"000001": 9_400_000}
    l_cf = DynamicT1RelayLedger(
        current_date=d0,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=INITIAL_EQUITY_RMB - 94_000_000.0,
        initial_settled_shares=init_sh_2,
        initial_marks=marks0,
        limit_up_prices=lu0,
        limit_down_prices=ld0,
        code_boards={"000001": "00"},
        allow_intraday_futures_hedge=True,
        dynamic_hedge_instruments=(("IF", 300.0),),
        dynamic_hedge_initial_marks={"IF": 3500.0},
    )
    ok_h, rsn_h = l_cf.submit_buy_first_entry(
        order_id="cf_o1",
        leg_id="cf_l1",
        code="000001",
        qty=500_000,
        order_limit_px=10.20,
        t_decision_ns=t_base,
        t_order_send_ns=t_base + 1_000_000,
        beta_h=1.0,
    )
    if not ok_h:
        raise RuntimeError(f"W4-P17 压测股票腿开仓失败: {rsn_h}")
    l_cf.on_buy_first_entry_fill(
        FillEvent(
            order_id="cf_o1",
            leg_role="buy_first_entry",
            code="000001",
            side="buy",
            t_order_send_ns=t_base + 1_000_000,
            t_fill_exch_ns=t_base + 2_000_000,
            t_ack_ns=t_base + 52_000_000,
            filled_shares=500_000,
            fill_px=10.0,
            fee_rmb=500_000 * 10.0 * 0.9e-4,
        )
    )
    l_cf.on_buy_first_entry_ack("cf_o1", t_base + 52_000_000)
    l_cf.rebalance_dynamic_hedge(
        t_base + 53_000_000,
        futures_marks={"IF": 3500.0},
        futures_limit_states={"IF": {"limit_up_locked": False, "limit_down_locked": False}},
    )
    # 标的期指 IF 暴涨 10% 封涨停板，导致空头对冲头寸亏损击穿剩余现金且不可买平强平
    l_cf.mark_dynamic_hedge_futures(
        {"IF": 3850.0},
        t_base + 60_000_000_000,
        futures_limit_states={"IF": {"limit_up_locked": True, "limit_down_locked": False}},
    )
    err_cf_cons = float(l_cf.snapshot().conservation_err_rmb)
    err_cf_mv = float(l_cf.assert_exact_spot_mv_audit())
    l_cf.end_of_day_rollover(
        d1,
        next_limit_ups=lu0,
        next_limit_downs=ld0,
    )
    err_roll_cons = float(l_cf.snapshot().conservation_err_rmb)
    if l_cf.cffex_limit_lock_blocked_events < 1 or l_cf.cffex_forced_carry_events < 1:
        raise RuntimeError(
            f"W4-P17 压测未触发期指涨停封板顺延: blocked={l_cf.cffex_limit_lock_blocked_events}, "
            f"carry={l_cf.cffex_forced_carry_events}"
        )
    max_err = max(err_odd_cons, err_odd_mv, err_cf_cons, err_cf_mv, err_roll_cons)
    if max_err >= EQUITY_CONSERVATION_TOL_RMB:
        raise RuntimeError(f"W4-P15 极端强平压测权益守恒超差: {max_err}")
    return {
        "schema": "t0fp.wave4.w4_p15_stress_suite.v1",
        "odd_lot_137_close_shares": lc.close_shares,
        "odd_lot_137_residual_shares": lc.residual_shares,
        "rebalance_pending_shares_after_route": int(l_odd.rebalance_pending_shares.get("000001", 0)),
        "rebalance_pending_mtm_pnl_rmb": round(float(l_odd.cum_rebalance_pending_mtm_pnl_rmb), 4),
        "cffex_limit_lock_blocked_events": int(l_cf.cffex_limit_lock_blocked_events),
        "cffex_forced_carry_events": int(l_cf.cffex_forced_carry_events),
        "peak_cffex_margin_deficit_rmb": round(float(l_cf.peak_cffex_margin_deficit_rmb), 4),
        "max_conservation_err_rmb": float(max_err),
        "conservation_tol_rmb": float(EQUITY_CONSERVATION_TOL_RMB),
        "passed": True,
    }


def _subsample_indices(idx: np.ndarray, max_rows: int) -> np.ndarray:
    if len(idx) <= max_rows:
        return idx
    step = max(1, len(idx) // max_rows)
    return idx[::step][:max_rows]


def _normalize_exit_map_for_bundle(
    market: str,
    bundle_exit: Mapping[str, Mapping[str, np.ndarray]],
    row_mask: np.ndarray,
    side: str,
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, str]]:
    h_src: dict[str, str] = {}
    out_exit: dict[str, dict[str, np.ndarray]] = {}
    lock_key = "buy_locked" if side == "buy" else "sell_locked"
    for h in WAVE4_HORIZONS:
        # 严格禁止 1m K-bar VWAP 充当 R-clock L10；XSHG Snap v1 仅含 15m/30m/60m/session
        src_k = "session" if (market == "XSHG" and h == "session_end") else h
        if h == "1m" or (market == "XSHG" and h in ("3m", "5m")) or src_k not in bundle_exit:
            h_src[h] = "unavailable"
            continue
        hd = bundle_exit[src_k]
        h_src[h] = "r_clock_l10"
        out_exit[h] = {
            "bid1": np.asarray(hd["bid1"][row_mask], dtype=np.float64),
            "ask1": np.asarray(hd["ask1"][row_mask], dtype=np.float64),
            "locked": np.asarray(hd[lock_key][row_mask], dtype=bool),
        }
    return out_exit, h_src


def _build_signals_from_predictions(
    *,
    market: str,
    side: str,
    regime: str,
    test_rows: np.ndarray,
    bundle: Any,
    pred_entry_lcb_by_h: Mapping[str, np.ndarray],
    pred_haz_by_h: Mapping[str, np.ndarray],
    r7_by_market_board: Mapping[str, Mapping[str, Any]],
    lim_up: Mapping[str, Mapping[str, float]],
    lim_dn: Mapping[str, Mapping[str, float]],
    phi_val: float,
    max_signals_per_fold: int = 2000,
) -> tuple[list[CandidateSignal], dict[str, Any]]:
    avail_hs = [h for h in WAVE4_HORIZONS if h in pred_entry_lcb_by_h]
    if not avail_hs or len(test_rows) == 0:
        return [], {"signals_emitted": 0, "q_star_evaluated": 0, "marginal_cap_samples": []}
    # 按行选择最高校准 LCB 期限
    lcb_mat = np.column_stack([np.asarray(pred_entry_lcb_by_h[h], dtype=np.float64) for h in avail_hs])
    lcb_safe = np.where(np.isfinite(lcb_mat), lcb_mat, -np.inf)
    best_k = np.argmax(lcb_safe, axis=1)
    best_lcb = lcb_safe[np.arange(len(test_rows)), best_k]
    cand_pos = np.flatnonzero(best_lcb > 0.0)
    if len(cand_pos) > max_signals_per_fold:
        top_ord = np.argsort(-best_lcb[cand_pos])[:max_signals_per_fold]
        cand_pos = cand_pos[top_ord]

    signals: list[CandidateSignal] = []
    marg_caps: list[float] = []
    q_eval = 0
    codes_vocab = bundle.codes_vocab
    for pos in cand_pos.tolist():
        ri = int(test_rows[pos])
        di = int(bundle.day_idx[ri])
        d_str = bundle.dates[di]
        code = codes_vocab[int(bundle.code_id[ri])]
        board = _board_id_to_str(int(bundle.board_code[ri]))
        h_name = avail_hs[int(best_k[pos])]
        src_k = "session" if (market == "XSHG" and h_name == "session_end") else h_name
        if src_k not in bundle.exit_data_by_horizon:
            continue
        hd = bundle.exit_data_by_horizon[src_k]
        t_dec = int(bundle.decision_at_ns[ri])
        t_exit = int(hd["exit_at_ns"][ri])
        if t_exit <= t_dec:
            continue
        pb = float(bundle.pre_bid1[ri])
        pa_q = float(bundle.pre_ask1[ri])
        if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
            continue
        ref_px = 0.5 * (pb + pa_q)
        lu_px = float(lim_up.get(d_str, {}).get(code, ref_px * (1.20 if board in ("300", "688") else 1.10)))
        ld_px = float(lim_dn.get(d_str, {}).get(code, ref_px * (0.80 if board in ("300", "688") else 0.90)))
        gross_lcb = float(best_lcb[pos]) + FEE_BP
        adv_3m = max(1.0, float(bundle.turnover_3m_rmb[ri])) if math.isfinite(float(bundle.turnover_3m_rmb[ri])) else 1_000_000.0
        d10_proxy = max(20_000.0, adv_3m * 0.15)
        haz_p = float(pred_haz_by_h.get(h_name, np.zeros(len(test_rows)))[pos])
        if haz_p >= 0.15:
            continue
        q_res = solve_optimal_order_shares_q_star(
            board=board,
            side=side,
            ref_price=ref_px,
            limit_down_px=ld_px,
            limit_up_px=lu_px,
            gross_edge_lcb_bp=gross_lcb,
            horizon_minutes=_HORIZON_TO_MINUTES.get(h_name, 15.0),
            lambda_t_bp_per_min=0.0,
            d10_opp_rmb=d10_proxy,
            prior_20d_3m_turnover_med_rmb=adv_3m,
            phi=phi_val,
            free_cash_rmb=5_000_000.0,
        )
        q_eval += 1
        if q_res.q_star <= 0:
            continue
        marg_caps.append(float(q_res.marginal_t0_capacity_bp_per_rmb))
        if market == "XSHG":
            in_px, _ = compute_xshg_conservative_entry_px(
                board=board,
                side=side,
                pre_bid1=pb,
                pre_ask1=pa_q,
                entry_1m_vwap=float(bundle.entry_1m_vwap[ri]),
                limit_down_px=ld_px,
                limit_up_px=lu_px,
                r7_by_market_board=r7_by_market_board,
            )
        else:
            en_b = float(bundle.entry_next_snap_bid1[ri])
            en_a = float(bundle.entry_next_snap_ask1[ri])
            ex_s = float(bundle.entry_buy_sweep_extra_bp[ri] if side == "buy" else bundle.entry_sell_sweep_extra_bp[ri])
            if not (math.isfinite(en_b) and math.isfinite(en_a) and en_b > 0.0 and en_a > 0.0):
                continue
            ex_s = max(0.0, ex_s) if math.isfinite(ex_s) else 0.0
            in_px = (en_a * (1.0 + ex_s * 1e-4)) if side == "buy" else (en_b * (1.0 - ex_s * 1e-4))
            in_px = float(min(lu_px, max(ld_px, in_px)))
        ex_px = float(hd["bid1"][ri] if side == "buy" else hd["ask1"][ri])
        if not (math.isfinite(ex_px) and ex_px > 0.0):
            continue
        ex_px = float(min(lu_px, max(ld_px, ex_px)))
        sp_bp = float(bundle.spread_bp[ri]) if math.isfinite(float(bundle.spread_bp[ri])) else 10.0
        signals.append(
            CandidateSignal(
                date=d_str,
                decision_at_ns=t_dec,
                info_available_at_ns=t_dec,
                exit_at_ns=t_exit,
                horizon_tag=h_name,
                code=code,
                market=market,
                board=board,
                pool_slice="PURE_SPOT_100_0",
                regime_source=regime,
                side=side,
                resid_edge_bp=gross_lcb,
                resid_edge_lcb_bp=gross_lcb,
                beta_h=1.0,
                beta_20d_mkt=float(bundle.beta_20d_mkt[ri]) if math.isfinite(float(bundle.beta_20d_mkt[ri])) else 1.0,
                mkt_drift_bp=0.0,
                mkt_drift_lcb_bp=0.0,
                mkt_drift_ucb_bp=0.0,
                gross_edge_lcb_bp=gross_lcb,
                exec_mode="ioc_sweep",
                cost_est_bp=sp_bp + FEE_BP,
                cost_ucb_bp=sp_bp + FEE_BP,
                net_edge_lcb_bp=float(best_lcb[pos]),
                prior_20d_3m_turnover_med_rmb=adv_3m,
                pre_opp_l2_depth_rmb=d10_proxy,
                suggested_order_rmb=float(q_res.planned_notional_rmb),
                ref_price=ref_px,
                entry_exec_px=in_px,
                exit_exec_px=ex_px,
                order_limit_px=q_res.price_cage_limit_px,
            )
        )
    return signals, {
        "signals_emitted": len(signals),
        "q_star_evaluated": int(q_eval),
        "marginal_cap_samples": marg_caps,
    }


def _replay_pure_spot_ledger(
    *,
    eval_dates: Sequence[str],
    signals: Sequence[CandidateSignal],
    close_marks: Mapping[str, Mapping[str, float]],
    lim_up: Mapping[str, Mapping[str, float]],
    lim_dn: Mapping[str, Mapping[str, float]],
    code_boards: Mapping[str, str],
) -> dict[str, Any]:
    first_d = eval_dates[0]
    ref_marks = close_marks.get(first_d, {})
    if not ref_marks:
        # 找不到首日收盘价时，回退取最近有行情日
        for d in eval_dates:
            if close_marks.get(d):
                ref_marks = close_marks[d]
                break
    live_codes = sorted(c for c, px in ref_marks.items() if math.isfinite(px) and px > 0.0)
    if not live_codes:
        return {
            "summary": {
                "pure_t0_net_bp": 0.0,
                "inventory_insufficient_rejects": 0,
                "cash_insufficient_rejects": 0,
                "odd_lot_residual_shares": 0,
                "max_conservation_err_rmb": 0.0,
            },
            "daily_pure_t0_net_bp": [0.0 for _ in eval_dates],
            "daily_dates": list(eval_dates),
        }
    target_per_code = (INITIAL_EQUITY_RMB * 0.90) / float(len(live_codes))
    init_sh: dict[str, int] = {}
    spot_mv = 0.0
    for c in live_codes:
        px = float(ref_marks[c])
        b = code_boards.get(c, infer_board(c))
        lot = 1 if b == "688" else 100
        raw_q = int(math.floor(target_per_code / px))
        q = (raw_q if raw_q >= 200 else 0) if lot == 1 else (raw_q // 100) * 100
        if q > 0:
            init_sh[c] = q
            spot_mv += float(q) * px
    init_cash = INITIAL_EQUITY_RMB - spot_mv
    ledger = DynamicT1RelayLedger(
        current_date=first_d,
        initial_equity_rmb=INITIAL_EQUITY_RMB,
        initial_free_cash_rmb=init_cash,
        initial_settled_shares=init_sh,
        initial_marks=ref_marks,
        limit_up_prices=lim_up.get(first_d, {}),
        limit_down_prices=lim_dn.get(first_d, {}),
        code_boards=code_boards,
    )
    res = ledger.run_signal_stream(
        trading_dates=eval_dates,
        signals=signals,
        daily_close_marks=close_marks,
        daily_limit_ups=lim_up,
        daily_limit_downs=lim_dn,
        strict_audit_each_day=True,
    )
    s = res["summary"]
    daily_bp = [float(r["day_pure_t0_net_bp"]) for r in res["daily_records"]]
    return {
        "summary": {
            "pure_t0_net_bp": float(s["pure_t0_net_bp"]),
            "pure_t0_net_pnl_rmb": float(s["pure_t0_net_pnl_rmb"]),
            "filled_entries": int(s["filled_entries"]),
            "filled_exits": int(s["filled_exits"]),
            "inventory_insufficient_rejects": int(s["inventory_insufficient_rejects"]),
            "cash_insufficient_rejects": int(s["cash_insufficient_rejects"]),
            "odd_lot_residual_shares": int(s["odd_lot_residual_shares"]),
            "max_conservation_err_rmb": float(s["max_conservation_err_rmb"]),
            "four_column_reconciliation_err_rmb": float(s["four_column_reconciliation_err_rmb"]),
        },
        "daily_pure_t0_net_bp": daily_bp,
        "daily_dates": list(eval_dates),
    }


_W4_WORKER_SHM_HANDLE: Any = None
_W4_WORKER_X: np.ndarray | None = None
_W4_WORKER_TPW: int = 1


def _w4_fold_worker_init(threads_per_worker: int, x_spec: tuple[str, tuple[int, ...], str]) -> None:
    global _W4_WORKER_SHM_HANDLE, _W4_WORKER_X, _W4_WORKER_TPW
    _W4_WORKER_TPW = int(threads_per_worker)
    configure_worker_thread_env(_W4_WORKER_TPW)
    name, shape, dt_str = x_spec
    shm = _open_shm_readonly(name)
    _W4_WORKER_SHM_HANDLE = shm
    _W4_WORKER_X = np.ndarray(shape, dtype=np.dtype(dt_str), buffer=shm.buf)


def _w4_fold_worker_run(task: Mapping[str, Any], *, direct_X: np.ndarray | None = None) -> dict[str, Any]:
    x_mat = direct_X if direct_X is not None else _W4_WORKER_X
    if x_mat is None:
        raise RuntimeError("worker SharedMemory X 未初始化")
    tpw = int(task["threads_per_worker"]) if direct_X is not None else _W4_WORKER_TPW
    idx_core = task["idx_core"]
    idx_val = task["idx_val"]
    idx_test = task["idx_test"]
    t_c = build_dual_anchor_horizon_targets(
        market=task["market"],
        side=task["side"],
        pre_bid1=task["c_pb"],
        pre_ask1=task["c_pa"],
        entry_next_bid1=task["c_enb"],
        entry_next_ask1=task["c_ena"],
        entry_buy_sweep_extra_bp=task["c_esb"],
        entry_sell_sweep_extra_bp=task["c_ess"],
        entry_1m_vwap=task["c_v1m"],
        spread_bp=task["c_sp"],
        limit_down_px=task["c_ld"],
        limit_up_px=task["c_lu"],
        exit_by_horizon=task["ex_c"],
        horizon_source_types=task["h_src"],
        day_idx=task["c_day"],
        f5_settle_day_idx=task["c_f5"],
        is_f5_locked=task["c_lck"],
        cutoff_limit_ret_bp=task["c_cut"],
        realized_f5_ret_bp=task["c_cut"],
        markets=task["c_mkt"],
        boards=task["c_brd"],
        boundary_day_idx=int(task["val_start"]),
        purge_days=int(task["purge_d"]),
        r7_by_market_board=task["r7_mb"],
        split_name="D_core",
    )
    t_v = build_dual_anchor_horizon_targets(
        market=task["market"],
        side=task["side"],
        pre_bid1=task["v_pb"],
        pre_ask1=task["v_pa"],
        entry_next_bid1=task["v_enb"],
        entry_next_ask1=task["v_ena"],
        entry_buy_sweep_extra_bp=task["v_esb"],
        entry_sell_sweep_extra_bp=task["v_ess"],
        entry_1m_vwap=task["v_v1m"],
        spread_bp=task["v_sp"],
        limit_down_px=task["v_ld"],
        limit_up_px=task["v_lu"],
        exit_by_horizon=task["ex_v"],
        horizon_source_types=task["h_src"],
        day_idx=task["v_day"],
        f5_settle_day_idx=task["v_f5"],
        is_f5_locked=task["v_lck"],
        cutoff_limit_ret_bp=task["v_cut"],
        realized_f5_ret_bp=task["v_cut"],
        markets=task["v_mkt"],
        boards=task["v_brd"],
        boundary_day_idx=int(task["b_test"]),
        purge_days=int(task["purge_d"]),
        r7_by_market_board=task["r7_mb"],
        split_name="D_val",
        km_prior=t_c["km_prior"],
    )
    res = fit_predict_wave4_asymmetric_fold(
        market=task["market"],
        regime=task["regime"],
        side=task["side"],
        feature_names=task["feature_names"],
        X_core=x_mat[idx_core],
        X_val=x_mat[idx_val],
        X_test=x_mat[idx_test],
        targets_core=t_c,
        targets_val=t_v,
        val_dates=task["val_dates"],
        threads_per_worker=tpw,
        num_boost_round=int(task["num_boost_round"]),
        early_stopping_rounds=25,
        ensemble_specs=task["ensemble_specs"],
        max_bin=255,
    )
    fa = dict(res["fold_audit"])
    fa["fold_start"] = str(task["fold_start"])
    p_out = Path(task["pkl_path"])
    tmp_p = p_out.with_suffix(".pkl.tmp")
    tmp_p.write_bytes(
        pickle.dumps(
            {
                "fold_audit": fa,
                "calibration": res["calibration"],
                "n_test_rows": int(len(idx_test)),
            },
            protocol=pickle.HIGHEST_PROTOCOL,
        )
    )
    tmp_p.replace(p_out)
    return {
        "order_idx": int(task["order_idx"]),
        "market": task["market"],
        "regime": task["regime"],
        "side": task["side"],
        "fold_start": str(task["fold_start"]),
        "idx_test": idx_test,
        "fold_audit": fa,
        "pred_entry_lcb_test": res["pred_entry_lcb_test"],
        "pred_hazard_test": res["pred_hazard_test"],
        "pkl_path": str(p_out),
    }


def _run_real_panel_continuous_engine(
    *,
    stage: str,
    load_dates: Sequence[str],
    eval_dates: Sequence[str],
    fold_starts: Sequence[str],
    inputs_dir: Path,
    w3_adm: Mapping[str, Sequence[str]],
    r7_mb: Mapping[str, Mapping[str, Any]],
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    workers: int,
    threads_per_worker: int,
    ckpt_dir: Path,
    git_revision: str,
    config_obj: Mapping[str, Any],
    ensemble_specs: Sequence[tuple[int, int, int]],
    max_core_rows: int = 120_000,
    max_val_rows: int = 60_000,
    max_test_rows: int = 40_000,
) -> dict[str, Any]:
    """在真实 wenjie 面板（含 Track 2 w4_s1..s10、W3、W2/L2/Snap）上串行双市运行连续化引擎。"""
    unlock_p = inputs_dir / "column_unlock_manifest.json"
    unlock_map, _ = load_authoritative_unlock_manifest(
        unlock_p, expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION
    )
    registry = build_authoritative_plugin_registry(unlock_map, strict=True)

    load_total_s = 0.0
    fit_s_by_mkt: dict[str, float] = {}
    train_rows_by_mkt: dict[str, int] = {}
    fold_audits: list[dict[str, Any]] = []
    pkl_paths: list[Path] = []
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    total_ds_reused = 0
    attach_audits: dict[str, Any] = {}
    all_signals: list[CandidateSignal] = []
    all_close_marks: dict[str, dict[str, float]] = {}
    all_code_boards: dict[str, str] = {}
    marg_cap_all: list[float] = []
    phi_used = DEFAULT_PHI_SYNTHETIC

    for mkt, load_hs in (("XSHE", _XSHE_LOAD_HORIZONS), ("XSHG", _XSHG_LOAD_HORIZONS)):
        t_l0 = time.monotonic()
        bundle = load_market_panel_compact(
            market=mkt,
            dates=load_dates,
            admitted_track_a_cols=w3_adm[mkt],
            registry=registry,
            s3=s3,
            catalog=catalog,
            horizons=load_hs,
            prefetch_workers=min(4, max(1, workers)),
            spot_check_minute_align=False,
        )
        w4_att = attach_wave4_track2_features_to_panel(
            bundle, s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE
        )
        load_s_m = time.monotonic() - t_l0
        load_total_s += load_s_m
        attach_audits[mkt] = {"load_and_attach_seconds": round(load_s_m, 2), **w4_att}

        for d, mp in bundle.daily_close_marks.items():
            all_close_marks.setdefault(d, {}).update(mp)
        for ci, code_s in enumerate(bundle.codes_vocab):
            all_code_boards[code_s] = infer_board(code_s)
        lim_up_m, lim_dn_m = build_daily_limit_maps(
            dates=bundle.dates,
            combined_close_marks=bundle.daily_close_marks,
            code_meta={c: {"board": all_code_boards[c]} for c in bundle.codes_vocab},
        )

        # 构建物理涨跌停价与分方向截止涨跌停收益（仅锁死跨日腿 f5_settle=day+1，普通日内平仓腿当日结算）
        n_rows = int(bundle.X.shape[0])
        day_arr = bundle.day_idx.astype(np.int64, copy=False)
        n_d = len(bundle.dates)
        mkt_arr = np.full(n_rows, mkt, dtype=object)
        board_str_arr = np.array([_board_id_to_str(int(b)) for b in bundle.board_code], dtype=object)
        ld_arr = np.full(n_rows, np.nan, dtype=np.float64)
        lu_arr = np.full(n_rows, np.nan, dtype=np.float64)
        codes_vocab = bundle.codes_vocab
        pre_mid_arr = 0.5 * (bundle.pre_bid1.astype(np.float64) + bundle.pre_ask1.astype(np.float64))
        for ri in range(n_rows):
            ds = bundle.dates[int(day_arr[ri])]
            cd = codes_vocab[int(bundle.code_id[ri])]
            mid_r = float(pre_mid_arr[ri])
            b_r = str(board_str_arr[ri])
            ld_arr[ri] = float(lim_dn_m.get(ds, {}).get(cd, mid_r * (0.80 if b_r in ("300", "688") else 0.90)))
            lu_arr[ri] = float(lim_up_m.get(ds, {}).get(cd, mid_r * (1.20 if b_r in ("300", "688") else 1.10)))
        ok_mid = np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0)
        safe_mid = np.where(ok_mid, pre_mid_arr, 1.0)
        cutoff_ret_buy = np.where(ok_mid, np.clip((ld_arr / safe_mid - 1.0) * 1e4, -2500.0, 0.0), -250.0)
        cutoff_ret_sell = np.where(ok_mid, np.clip((1.0 - lu_arr / safe_mid) * 1e4, -2500.0, 0.0), -250.0)
        long_h_key = "60m" if "60m" in bundle.exit_data_by_horizon else load_hs[-1]
        is_f5_lock_buy = np.asarray(bundle.exit_data_by_horizon[long_h_key]["buy_locked"], dtype=bool)
        is_f5_lock_sell = np.asarray(bundle.exit_data_by_horizon[long_h_key]["sell_locked"], dtype=bool)
        f5_settle_buy = np.where(is_f5_lock_buy, np.minimum(n_d - 1, day_arr + 1), day_arr)
        f5_settle_sell = np.where(is_f5_lock_sell, np.minimum(n_d - 1, day_arr + 1), day_arr)

        t_f0 = time.monotonic()
        mkt_train_rows = 0
        d_to_i = {d: i for i, d in enumerate(bundle.dates)}
        tasks: list[dict[str, Any]] = []
        n_boost = 80 if stage == "phase-a-speed-gate" else 160
        for f_idx, f_start in enumerate(fold_starts):
            b_test = d_to_i.get(f_start)
            if b_test is None or b_test < 6:
                continue
            f_end = (
                d_to_i.get(fold_starts[f_idx + 1], n_d)
                if f_idx + 1 < len(fold_starts)
                else n_d
            )
            val_start = max(2, int(b_test * 0.75))
            purge_d = 1
            for reg in ("grid18", "confirmed_wakeup"):
                reg_mask = (bundle.trigger_kind == 0) if reg == "grid18" else (bundle.trigger_kind != 0)
                idx_core = _subsample_indices(
                    np.flatnonzero(reg_mask & (day_arr < max(1, val_start - purge_d))), max_core_rows
                )
                idx_val = _subsample_indices(
                    np.flatnonzero(reg_mask & (day_arr >= val_start) & (day_arr < max(val_start + 1, b_test - purge_d))),
                    max_val_rows,
                )
                idx_test = _subsample_indices(
                    np.flatnonzero(reg_mask & (day_arr >= b_test) & (day_arr < f_end)),
                    max_test_rows,
                )
                mkt_train_rows += len(idx_core)
                for side in ("buy", "sell"):
                    if len(idx_core) < 40 or len(idx_val) < 10:
                        fold_audits.append({
                            "skipped": True,
                            "skip_reason": "insufficient_rows_or_horizons",
                            "market": mkt,
                            "regime": reg,
                            "side": side,
                            "fold_start": f_start,
                            "admitted_count": 0,
                            "pava_calibration_source": "skipped_empty_admitted",
                            "pava_uses_insample_tr_pred": False,
                            "dataset_reused_count": 0,
                        })
                        continue
                    is_lck = is_f5_lock_buy if side == "buy" else is_f5_lock_sell
                    f5_s = f5_settle_buy if side == "buy" else f5_settle_sell
                    cut_s = cutoff_ret_buy if side == "buy" else cutoff_ret_sell
                    ex_c, h_src = _normalize_exit_map_for_bundle(mkt, bundle.exit_data_by_horizon, idx_core, side)
                    ex_v, _ = _normalize_exit_map_for_bundle(mkt, bundle.exit_data_by_horizon, idx_val, side)
                    tasks.append({
                        "order_idx": len(tasks),
                        "market": mkt,
                        "regime": reg,
                        "side": side,
                        "fold_start": f_start,
                        "feature_names": tuple(bundle.feature_names),
                        "idx_core": idx_core,
                        "idx_val": idx_val,
                        "idx_test": idx_test,
                        "val_start": val_start,
                        "b_test": b_test,
                        "purge_d": purge_d,
                        "val_dates": [bundle.dates[int(di)] for di in day_arr[idx_val]],
                        "h_src": h_src,
                        "ex_c": ex_c,
                        "ex_v": ex_v,
                        "r7_mb": r7_mb,
                        "threads_per_worker": threads_per_worker,
                        "num_boost_round": n_boost,
                        "ensemble_specs": tuple(ensemble_specs),
                        "pkl_path": str(ckpt_dir / f"w4_{mkt.lower()}_{f_start}_{reg}_{side}.pkl"),
                        "c_pb": bundle.pre_bid1[idx_core],
                        "c_pa": bundle.pre_ask1[idx_core],
                        "c_enb": bundle.entry_next_snap_bid1[idx_core],
                        "c_ena": bundle.entry_next_snap_ask1[idx_core],
                        "c_esb": bundle.entry_buy_sweep_extra_bp[idx_core],
                        "c_ess": bundle.entry_sell_sweep_extra_bp[idx_core],
                        "c_v1m": bundle.entry_1m_vwap[idx_core],
                        "c_sp": bundle.spread_bp[idx_core],
                        "c_ld": ld_arr[idx_core],
                        "c_lu": lu_arr[idx_core],
                        "c_day": day_arr[idx_core],
                        "c_f5": f5_s[idx_core],
                        "c_lck": is_lck[idx_core],
                        "c_cut": cut_s[idx_core],
                        "c_mkt": mkt_arr[idx_core],
                        "c_brd": board_str_arr[idx_core],
                        "v_pb": bundle.pre_bid1[idx_val],
                        "v_pa": bundle.pre_ask1[idx_val],
                        "v_enb": bundle.entry_next_snap_bid1[idx_val],
                        "v_ena": bundle.entry_next_snap_ask1[idx_val],
                        "v_esb": bundle.entry_buy_sweep_extra_bp[idx_val],
                        "v_ess": bundle.entry_sell_sweep_extra_bp[idx_val],
                        "v_v1m": bundle.entry_1m_vwap[idx_val],
                        "v_sp": bundle.spread_bp[idx_val],
                        "v_ld": ld_arr[idx_val],
                        "v_lu": lu_arr[idx_val],
                        "v_day": day_arr[idx_val],
                        "v_f5": f5_s[idx_val],
                        "v_lck": is_lck[idx_val],
                        "v_cut": cut_s[idx_val],
                        "v_mkt": mkt_arr[idx_val],
                        "v_brd": board_str_arr[idx_val],
                    })

        # 16 核弹性预算并行执行：workers * threads_per_worker <= 16，经安全 forkserver/spawn 上下文共享只读 X
        eff_pool_w = min(max(1, int(workers)), max(1, len(tasks)))
        task_results: list[dict[str, Any]] = []
        if eff_pool_w > 1 and tasks:
            with _SharedArrayPool() as shm_pool:
                x_spec = shm_pool.put("X", bundle.X)
                mp_ctx = get_safe_fold_mp_context()
                with ProcessPoolExecutor(
                    max_workers=eff_pool_w,
                    mp_context=mp_ctx,
                    initializer=_w4_fold_worker_init,
                    initargs=(int(threads_per_worker), x_spec),
                ) as ex:
                    task_results = list(ex.map(_w4_fold_worker_run, tasks))
        else:
            for tk in tasks:
                task_results.append(_w4_fold_worker_run(tk, direct_X=bundle.X))

        task_results.sort(key=lambda r: r["order_idx"])
        for tr in task_results:
            fa = tr["fold_audit"]
            fold_audits.append(fa)
            total_ds_reused += int(fa.get("dataset_reused_count", 0))
            pkl_paths.append(Path(tr["pkl_path"]))
            idx_test = tr["idx_test"]
            if len(idx_test) > 0 and tr["pred_entry_lcb_test"]:
                sigs, s_info = _build_signals_from_predictions(
                    market=tr["market"],
                    side=tr["side"],
                    regime=tr["regime"],
                    test_rows=idx_test,
                    bundle=bundle,
                    pred_entry_lcb_by_h=tr["pred_entry_lcb_test"],
                    pred_haz_by_h=tr["pred_hazard_test"],
                    r7_by_market_board=r7_mb,
                    lim_up=lim_up_m,
                    lim_dn=lim_dn_m,
                    phi_val=phi_used,
                )
                all_signals.extend(sigs)
                marg_cap_all.extend(s_info["marginal_cap_samples"])

        fit_s_by_mkt[mkt] = time.monotonic() - t_f0
        train_rows_by_mkt[mkt] = int(mkt_train_rows)
        del bundle, mkt_arr, board_str_arr, ld_arr, lu_arr, cutoff_ret_buy, cutoff_ret_sell, f5_settle_buy, f5_settle_sell, tasks, task_results
        gc.collect()
        _malloc_trim_os()

    # 账簿回放 PURE_SPOT_100_0（严格预热期 <= 2024-06-28）
    t_led0 = time.monotonic()
    lim_up_all, lim_dn_all = build_daily_limit_maps(
        dates=eval_dates,
        combined_close_marks=all_close_marks,
        code_meta={c: {"board": all_code_boards[c]} for c in all_code_boards},
    )
    ledger_res = _replay_pure_spot_ledger(
        eval_dates=eval_dates,
        signals=all_signals,
        close_marks=all_close_marks,
        lim_up=lim_up_all,
        lim_dn=lim_dn_all,
        code_boards=all_code_boards,
    )
    ledger_s = time.monotonic() - t_led0

    p14_summary = aggregate_w4_p14_fold_audits(fold_audits)
    ckpt_manifest_path = ckpt_dir / "checkpoint_manifest.json"
    ckpt_manifest = write_checkpoint_manifest(
        ckpt_manifest_path,
        git_revision=git_revision,
        config_obj=config_obj,
        pkl_paths=pkl_paths,
        stage=stage,
    )
    ckpt_verify = verify_checkpoint_manifest(
        ckpt_manifest_path, pkl_dir=ckpt_dir, expected_git_revision=git_revision
    )
    corrupt_rejected = False
    if pkl_paths:
        with tempfile.TemporaryDirectory() as td:
            tmp_p = Path(td)
            sample_pkl = pkl_paths[0]
            (tmp_p / sample_pkl.name).write_bytes(sample_pkl.read_bytes() + b"X")
            try:
                verify_checkpoint_manifest(ckpt_manifest_path, pkl_dir=tmp_p)
            except CheckpointIntegrityError:
                corrupt_rejected = True
    if pkl_paths and not corrupt_rejected:
        raise RuntimeError("W4-P15 篡改断点文件未被 SHA-256 校验拦截")

    phi_cal = calibrate_phi_by_signal_tercile(
        dates=eval_dates,
        signal_strength=[float(s.net_edge_lcb_bp) for s in all_signals] or [1.0, 2.0, 3.0],
        depth_retention_ratio=None,
        warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )
    stress_res = _run_w4_p15_extreme_stress_suite(warmup_end_date=eval_dates[-1])
    stop_smoke = evaluate_continuation_decision(
        now_ns=10 * 3600 * 1_000_000_000,
        clock_source="grid18",
        mu_mid_lcb_by_horizon_bp={"5m": 4.0, "15m": 6.5, "60m": 3.0},
        sigma_delta_v_bp=2.0,
        p_hazard_adverse=0.01,
        consecutive_neg_checks=0,
        cfg=StoppingAndReplacementConfig(),
    )
    rep_smoke = evaluate_rmb_replacement(
        free_rmb=10_000.0,
        challenger_side="buy", challenger_qty_desired=5_000,
        challenger_base_px=10.0, challenger_board="00",
        challenger_ld_px=9.0, challenger_lu_px=11.0,
        challenger_net_edge_lcb_after_ack_bp=25.0,
        incumbent_side="sell", incumbent_notional_rmb=50_000.0,
        incumbent_filled_shares=5_000, incumbent_expected_exit_px=10.0,
        incumbent_limit_up_px=11.0, incumbent_is_limit_locked=False,
        incumbent_rem_hold_bp=2.0, incumbent_exit_cost_ucb_bp=3.0,
    )
    l_sum = ledger_res["summary"]
    w4_p19_telemetry = {
        "inventory_insufficient_rejects": int(l_sum["inventory_insufficient_rejects"]),
        "cash_insufficient_rejects": int(l_sum["cash_insufficient_rejects"]),
        "odd_lot_residual_shares": int(l_sum["odd_lot_residual_shares"]),
        "regime_breakdown": {
            "PURE_SPOT_100_0": {
                "n_days": len(eval_dates),
                "mean_pure_t0_net_bp": float(np.mean(ledger_res["daily_pure_t0_net_bp"])) if ledger_res["daily_pure_t0_net_bp"] else 0.0,
                "sum_pure_t0_net_bp": float(l_sum["pure_t0_net_bp"]),
                "filled_entries": int(l_sum.get("filled_entries", 0)),
                "max_conservation_err_rmb": float(l_sum["max_conservation_err_rmb"]),
            }
        },
        "daily_pure_t0_net_bp": ledger_res["daily_pure_t0_net_bp"],
        "daily_dates": ledger_res["daily_dates"],
        "marginal_t0_capacity_bp_per_rmb_summary": (
            {
                "count": len(marg_cap_all),
                "p50": float(np.percentile(marg_cap_all, 50)),
                "p90": float(np.percentile(marg_cap_all, 90)),
                "mean": float(np.mean(marg_cap_all)),
            }
            if marg_cap_all
            else {"count": 0, "p50": 0.0, "p90": 0.0, "mean": 0.0}
        ),
    }

    return {
        "load_total_seconds": round(load_total_s, 3),
        "fit_seconds_by_market": {k: round(v, 3) for k, v in fit_s_by_mkt.items()},
        "train_rows_by_market": train_rows_by_mkt,
        "ledger_replay_seconds": round(ledger_s, 3),
        "attach_audits": attach_audits,
        "signals_total": len(all_signals),
        "w4_p14_summary": p14_summary,
        "dataset_reused_total": int(total_ds_reused),
        "checkpoint_manifest": ckpt_manifest,
        "checkpoint_verify": ckpt_verify,
        "checkpoint_corrupt_rejected": corrupt_rejected,
        "phi_calibration": phi_cal,
        "stopping_smoke": stop_smoke,
        "replacement_smoke": rep_smoke,
        "w4_p15_stress_suite": stress_res,
        "ledger_summary": l_sum,
        "w4_p19_telemetry": w4_p19_telemetry,
    }


def execute_wave4_stage(
    *,
    stage: str,
    inputs_dir: Path,
    out_dir: Path,
    workers: int = DEFAULT_WORKERS,
    threads_per_worker: int = DEFAULT_THREADS_PER_WORKER,
    git_revision: str = "unknown",
    authorize_step4b_exam: bool = False,
    watch_max_hours: float | None = None,
    prefetch_workers: int = 8,
) -> dict[str, Any]:
    """统一执行入口：严格隔离阶段 A（真实面板 0 OOF / 0 SQL）与受门控 Step 4.B 终考。"""
    t0 = time.monotonic()
    eff_w, eff_tpw = validate_core_budget(workers, threads_per_worker)
    configure_worker_thread_env(eff_tpw)
    out_dir.mkdir(parents=True, exist_ok=True)

    contract_receipt = verify_wave4_joint_contracts(
        contracts_json_path=inputs_dir / "wave4_continuous_contracts.json",
        w4_unlock_manifest_path=inputs_dir / "wave4_column_unlock_manifest.json",
        wenjie_import_receipt_path=inputs_dir / "wenjie_import_receipt.json",
        track_b_cost_table_path=inputs_dir / "asymmetric_exec_cost_table_warmup117d.json",
        book_json_path=inputs_dir / "book.json",
        trial_ledger_xshe_path=inputs_dir / "trial_ledger_xshe_wave3.json",
        trial_ledger_xshg_path=inputs_dir / "trial_ledger_xshg_wave3.json",
        expected_pre_xshe=8,
        expected_pre_xshg=3,
    )
    if stage == "validate-contracts":
        return contract_receipt

    if stage == "step4-b-joint-oof":
        if not authorize_step4b_exam:
            raise PermissionError(
                "Step 4.B 308d 联合 OOF 未获授权（缺少 --authorize-step4b-exam）；阶段 A 严禁运行 OOF"
            )
        if watch_max_hours is None or float(watch_max_hours) < MIN_STEP4B_WATCH_MAX_HOURS:
            raise ValueError(f"Step 4.B watch_max_hours 必须 >= {MIN_STEP4B_WATCH_MAX_HOURS}")
        ready_p = out_dir / "wenjie_w4_phase_a_readiness_receipt.json"
        if not ready_p.is_file():
            raise FileNotFoundError(f"Step 4.B 缺少阶段 A 预热就绪回执: {ready_p}")
        ready_doc = json.loads(ready_p.read_text(encoding="utf-8"))
        if not ready_doc.get("passed", False) or int(ready_doc.get("oof_days_touched", -1)) != 0:
            raise ValueError("阶段 A 预热就绪回执未通过验收")
        raise RuntimeError(
            "Step 4.B 308d 终考需在净室盲审合龙与显式终考指令下独立执行（本分支阶段 A 已锁死 OOF=0）"
        )

    w3_adm = _load_w3_admitted_cols(inputs_dir)
    tb_doc = json.loads((inputs_dir / "asymmetric_exec_cost_table_warmup117d.json").read_text(encoding="utf-8"))
    r7_mb = tb_doc.get("r7_by_market_board", {})

    s3 = LargeObjectNativeS3("wenjie", max_bytes=256 * 1024 * 1024)
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
    all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
    warmup_all = [d for d in all_dates if WARMUP_START_DATE <= d <= WARMUP_END_DATE]
    if not warmup_all or max(warmup_all) > WARMUP_CUTOFF_DATE:
        raise CausalLeakageError("预热期日历越过 2024-06-28")

    if stage == "phase-a-speed-gate":
        load_days = warmup_all[-31:-1]  # 30 real warmup days <= 2024-06-27
        gate_days = warmup_all[-5:-1]   # 4 real eval days (2024-06-24..2024-06-27)
        t_mount0 = time.monotonic()
        manifest = mount_and_screen_wenjie_track2_warmup(
            s3_get_large=s3.get_large,
            warmup_dates=gate_days,
            w4_unlock_manifest_path=inputs_dir / "wave4_column_unlock_manifest.json",
            w3_admitted_by_market=w3_adm,
            max_date=DEV_MAX_DATE,
            warmup_cutoff_date=WARMUP_CUTOFF_DATE,
            prefetch_workers=prefetch_workers,
            min_corr_overlap=10,
        )
        mount_s = time.monotonic() - t_mount0
        eng_res = _run_real_panel_continuous_engine(
            stage=stage,
            load_dates=load_days,
            eval_dates=gate_days,
            fold_starts=[gate_days[0]],
            inputs_dir=inputs_dir,
            w3_adm=w3_adm,
            r7_mb=r7_mb,
            s3=s3,
            catalog=catalog,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            ckpt_dir=out_dir / "ckpt_speed_gate",
            git_revision=git_revision,
            config_obj={"stage": stage, "load_days": len(load_days), "eval_days": gate_days, "w": eff_w, "tpw": eff_tpw},
            ensemble_specs=((0, 15, 4),),
            max_core_rows=80_000,
            max_val_rows=40_000,
            max_test_rows=20_000,
        )
        nl_proj = compute_nonlinear_308d_oof_projection(
            load_seconds=float(eng_res["load_total_seconds"]),
            ledger_replay_seconds=float(eng_res["ledger_replay_seconds"]),
            fit_seconds_by_market=eng_res["fit_seconds_by_market"],
            gate_train_rows_by_market=eng_res["train_rows_by_market"],
            n_gate_load_days=len(load_days),
            n_gate_eval_days=len(gate_days),
            n_gate_mature_days=max(1, len(load_days) - len(gate_days)),
            oof_fold_mature_days=[117 + 21 * k for k in range(15)],
            n_full_load_days=425,
            n_oof_days=308,
            gate_horizons_by_market={"XSHE": 6, "XSHG": 4},
            full_horizons_by_market={"XSHE": 6, "XSHG": 4},
        )
        wall_s = time.monotonic() - t0
        proj_117d_s = mount_s * (117.0 / float(len(gate_days))) + float(eng_res["load_total_seconds"]) * (117.0 / float(len(load_days))) + sum(eng_res["fit_seconds_by_market"].values()) * 4.0 + float(eng_res["ledger_replay_seconds"]) * 10.0
        receipt = {
            "schema": "t0fp.wave4.phase_a_speed_gate_receipt.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": stage,
            "load_days_count": len(load_days),
            "gate_days": gate_days,
            "oof_days_touched": 0,
            "database_queries": 0,
            "s3fs_used": False,
            "workers": eff_w,
            "threads_per_worker": eff_tpw,
            "wall_seconds": round(wall_s, 3),
            "mount_seconds": round(mount_s, 3),
            "panel_load_seconds": eng_res["load_total_seconds"],
            "fit_seconds_by_market": eng_res["fit_seconds_by_market"],
            "ledger_replay_seconds": eng_res["ledger_replay_seconds"],
            "projected_117d_warmup_seconds": round(proj_117d_s, 1),
            "nonlinear_projection_308d": nl_proj,
            "nonlinear_projected_308d_oof_seconds": nl_proj["nonlinear_projected_308d_oof_seconds"],
            "peak_rss_gib": round(_peak_rss_gib(), 3),
            "w4_p11_all_7_passed_both_markets": bool(manifest["w4_p11_all_7_passed_both_markets"]),
            "w4_p14_passed": bool(eng_res["w4_p14_summary"]["passed"]),
            "w4_p15_passed": bool(eng_res["w4_p15_stress_suite"]["passed"]),
            "max_conservation_err_rmb": float(eng_res["ledger_summary"]["max_conservation_err_rmb"]),
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "passed": bool(
                manifest["w4_p11_all_7_passed_both_markets"]
                and eng_res["w4_p14_summary"]["passed"]
                and eng_res["w4_p15_stress_suite"]["passed"]
                and float(eng_res["ledger_summary"]["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and _peak_rss_gib() <= 85.0
                and proj_117d_s <= 1500.0
                and float(nl_proj["nonlinear_projected_308d_oof_seconds"]) <= 7200.0
            ),
        }
        _write_clean_json(out_dir / "wenjie_w4_phase_a_speed_gate_receipt.json", receipt)
        return receipt

    if stage in ("mount-track2-warmup", "phase-a-warmup-readiness"):
        t_mount0 = time.monotonic()
        manifest = mount_and_screen_wenjie_track2_warmup(
            s3_get_large=s3.get_large,
            warmup_dates=warmup_all,
            w4_unlock_manifest_path=inputs_dir / "wave4_column_unlock_manifest.json",
            w3_admitted_by_market=w3_adm,
            max_date=DEV_MAX_DATE,
            warmup_cutoff_date=WARMUP_CUTOFF_DATE,
            prefetch_workers=prefetch_workers,
        )
        mount_s = time.monotonic() - t_mount0
        manifest_sha = _write_clean_json(out_dir / "wenjie_w4_merged_feature_manifest.json", manifest)
        if stage == "mount-track2-warmup":
            return {
                "stage": stage,
                "oof_days_touched": 0,
                "database_queries": 0,
                "warmup_day_count": len(warmup_all),
                "mount_seconds": round(mount_s, 3),
                "manifest_sha256": manifest_sha,
                "w4_p11_all_7_passed_both_markets": bool(manifest["w4_p11_all_7_passed_both_markets"]),
                "passed": bool(manifest["w4_p11_all_7_passed_both_markets"]),
            }

        gc.collect()
        _malloc_trim_os()
        fold_starts = _biweekly_warmup_fold_starts(warmup_all, seed_days=35, step_days=20)
        t_eng0 = time.monotonic()
        eng_res = _run_real_panel_continuous_engine(
            stage=stage,
            load_dates=warmup_all,
            eval_dates=warmup_all,
            fold_starts=fold_starts,
            inputs_dir=inputs_dir,
            w3_adm=w3_adm,
            r7_mb=r7_mb,
            s3=s3,
            catalog=catalog,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            ckpt_dir=out_dir / "ckpt_phase_a",
            git_revision=git_revision,
            config_obj={
                "stage": stage,
                "warmup_days": len(warmup_all),
                "fold_starts": fold_starts,
                "w": eff_w,
                "tpw": eff_tpw,
                "merged_manifest_sha256": manifest_sha,
            },
            ensemble_specs=DEFAULT_ENSEMBLE_SPECS,
            max_core_rows=100_000,
            max_val_rows=50_000,
            max_test_rows=30_000,
        )
        eng_s = time.monotonic() - t_eng0
        ckpt_sha = _write_clean_json(
            out_dir / "wenjie_w4_phase_a_checkpoint_manifest.json",
            eng_res["checkpoint_manifest"],
        )
        w3_replay = replay_frozen_wave3_60m_baseline(
            dry_run=True,
            wave3_summary_path=inputs_dir / "wave3_joint_oof_308d_summary.json",
        )
        wall_s = time.monotonic() - t0
        readiness = {
            "schema": "t0fp.wave4.phase_a_readiness_receipt.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": stage,
            "data_source": "wenjie_real_warmup_panels_and_track2_s3",
            "oof_days_touched": 0,
            "database_queries": 0,
            "s3fs_used": False,
            "max_warmup_date": warmup_all[-1],
            "warmup_day_count": len(warmup_all),
            "fold_starts": fold_starts,
            "metric_solely_bound": "pure_t0_net_bp",
            "global_consecutive_nonpositive_waves_entering": ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "workers": eff_w,
            "threads_per_worker": eff_tpw,
            "wall_seconds": round(wall_s, 3),
            "mount_seconds": round(mount_s, 3),
            "engine_seconds": round(eng_s, 3),
            "panel_load_seconds": eng_res["load_total_seconds"],
            "fit_seconds_by_market": eng_res["fit_seconds_by_market"],
            "ledger_replay_seconds": eng_res["ledger_replay_seconds"],
            "attach_audits": eng_res["attach_audits"],
            "peak_rss_gib": round(_peak_rss_gib(), 3),
            "contract_check": contract_receipt,
            "merged_feature_manifest_sha256": manifest_sha,
            "w4_p11_all_7_passed_both_markets": bool(manifest["w4_p11_all_7_passed_both_markets"]),
            "w4_p12_summary": {
                mkt: {
                    "input_count": manifest["markets"][mkt]["feature_count_before_dedup"],
                    "kept_count": manifest["markets"][mkt]["w4_p12_dedup"]["kept_feature_count"],
                    "dropped_clone_count": manifest["markets"][mkt]["w4_p12_dedup"]["dropped_clone_count"],
                    "hard_pruned_non_clones": 0,
                }
                for mkt in ("XSHE", "XSHG")
            },
            "w4_p13_wave3_baseline_replayer": w3_replay,
            "w4_p14_summary": eng_res["w4_p14_summary"],
            "w4_p15_checkpoint_manifest_sha256": ckpt_sha,
            "w4_p15_checkpoint_verify": eng_res["checkpoint_verify"],
            "w4_p15_checkpoint_corrupt_rejected": bool(eng_res["checkpoint_corrupt_rejected"]),
            "w4_p15_stress_suite": eng_res["w4_p15_stress_suite"],
            "w4_p16_xshg_latency_ruler_enabled": True,
            "w4_p17_cffex_limit_lock_guard_enabled": True,
            "w4_p18_metric_lock": "pure_t0_net_bp",
            "w4_p19_telemetry": eng_res["w4_p19_telemetry"],
            "ledger_summary": eng_res["ledger_summary"],
            "signals_total": int(eng_res["signals_total"]),
            "phi_calibration": eng_res["phi_calibration"],
            "dataset_reused_total": int(eng_res["dataset_reused_total"]),
            "stopping_smoke": eng_res["stopping_smoke"],
            "replacement_smoke": eng_res["replacement_smoke"],
            "passed": bool(
                manifest["w4_p11_all_7_passed_both_markets"]
                and eng_res["w4_p14_summary"]["passed"]
                and eng_res["checkpoint_verify"]["verified"]
                and eng_res["checkpoint_corrupt_rejected"]
                and eng_res["w4_p15_stress_suite"]["passed"]
                and float(eng_res["ledger_summary"]["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and _peak_rss_gib() <= 85.0
                and wall_s <= 1500.0
            ),
        }
        _write_clean_json(out_dir / "wenjie_w4_phase_a_readiness_receipt.json", readiness)
        return readiness

    raise ValueError(f"未知阶段 stage={stage!r}")
