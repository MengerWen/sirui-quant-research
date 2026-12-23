"""波次 4 编排器：阶段 A（轨 2 全量挂载 + 4 日速度门 + 117 日预热拐点锁定与压测）与完整受门控 Step 4.B。

严格隔离：
- 阶段 A（`mount-track2-warmup` / `phase-a-speed-gate` / `phase-a-warmup-readiness`）：
  严锁 `<= 2024-06-28`，`oof_days_touched == 0`，`database_queries == 0`，
  `TrialLedger` 保持 `XSHE == 8`, `XSHG == 3`, `global_consecutive_nonpositive_waves == 1` 零修改；
- Step 4.B（`step4-b-joint-oof`）：
  强制通过四道前置门（`--authorize-step4b-exam`、`watch_max_hours >= 6.0`、
  已通过阶段 A 就绪回执 + 117 日预热拐点文件、`trial_ledger_{xshe,xshg}_wave4.json` 尚未存在），
  输出原尺与 W4-P16 保守同尺双口径 `paired_daily_hac`、6 段体制拆解（含 `PURE_SPOT_100_0`）、
  完整 W4-P19 遥测并原子递增 `TrialLedger`（`XSHE 8->9`, `XSHG 3->4`）。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import date as _dt_date, datetime, timedelta as _td, timezone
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
import shutil
import tempfile
import time
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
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
from research.t0_relay_ledger.portfolio_templates import (
    BookSliceImpactModel,
    DIAGNOSTIC_FLOOR_ARM_NAME,
    FORMAL_OOF_ARCHETYPES,
    MANDATORY_PORTFOLIO_SLICES,
    PRIMARY_SELECTION_HORIZON,
    WAVE2_LEGACY_ARM_NAME,
    _summarize_daily_series_hac,
    build_portfolio_template,
    record_wave3_joint_oof_trial_ledgers,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
)
from research.t0_track_b.panel_v2_schema import (
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
)
from research.t0_wave3_joint_oof.data_loader import (
    LargeObjectNativeS3,
    OOF_START_DATE,
    WARMUP_END_DATE,
    WARMUP_START_DATE,
    _board_id_to_str,
    _latest_before,
    build_authoritative_plugin_registry,
    build_daily_limit_maps,
    compute_chained_spot_index_marks,
    list_trading_dates_from_s3,
    load_dominant_futures_and_intraday,
    load_market_panel_compact,
    load_pit_index_memberships,
)
from research.t0_wave3_joint_oof.orchestrator import (
    MARKET_REGIMES_308D,
    _biweekly_warmup_fold_starts,
    _build_universe_and_reference,
    _enrich_arm_metrics,
    _max_drawdown_bp,
    _merge_market_dicts,
    _monthly_fold_starts,
    compute_nonlinear_308d_oof_projection,
    validate_step4b_watch_max_hours,
)
from research.t0_wave3_joint_oof.signal_engine import (
    _compute_causal_prior_20d_3m_turnover,
    _resolve_f5_settlement_day_and_px,
    generate_market_signals_for_schedule,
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
    filter_confirmed_wakeups,
    get_safe_fold_mp_context,
    load_authoritative_unlock_manifest,
    validate_core_budget,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
)

from .continuous_sizing import (
    DEFAULT_PHI_SYNTHETIC,
    calibrate_phi_by_signal_tercile,
    compute_xshg_conservative_entry_px,
    extract_book_impact_curve,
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
    CLOSE_CUTOFF_NS_145657,
    StoppingAndReplacementConfig,
    evaluate_continuation_decision,
    evaluate_rmb_replacement,
)

SPEED_GATE_DAYS = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27")
MIN_STEP4B_WATCH_MAX_HOURS = 6.0
WARMUP_CURVES_FILENAME = "real_warmup117d_w4_capital_curves.json"
DEFAULT_DEADBAND_CANDIDATES_RMB: tuple[float, ...] = (0.0, 100_000.0, 250_000.0, 500_000.0)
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


def _compute_causal_prior_depth_proxy(
    dates: Sequence[str],
    daily_depth_proxy: Mapping[str, Mapping[str, float]],
    daily_turnover_3m: Mapping[str, Mapping[str, float]],
    codes_vocab: Sequence[str],
) -> np.ndarray:
    """严格用 <= T-1 ([max(0, di-20), di-1]) 计算因果盘口深度代理矩阵 (n_days, n_codes)。

    优先使用 `bundle.daily_depth_proxy_rmb`（其定义 `min(400k, max(20k, 0.5 * t3m))`）；缺失时由 `daily_turnover_3m` 推导。
    """
    n_d = len(dates)
    n_c = len(codes_vocab)
    raw = np.full((n_d, n_c), np.nan, dtype=np.float32)
    c_to_id = {c: i for i, c in enumerate(codes_vocab)}
    for di, d in enumerate(dates):
        mp_d = daily_depth_proxy.get(d, {})
        mp_t = daily_turnover_3m.get(d, {})
        for c, ci in c_to_id.items():
            dv = mp_d.get(c)
            if dv is not None and math.isfinite(float(dv)) and float(dv) > 0.0:
                raw[di, ci] = float(min(400_000.0, max(20_000.0, float(dv))))
            else:
                tv = mp_t.get(c)
                if tv is not None and math.isfinite(float(tv)) and float(tv) > 0.0:
                    raw[di, ci] = float(min(400_000.0, max(20_000.0, 0.5 * float(tv))))
    out = np.full((n_d, n_c), 20_000.0, dtype=np.float32)
    for di in range(1, n_d):
        lo = max(0, di - 20)
        win = raw[lo:di]
        fin_cnt = np.sum(np.isfinite(win), axis=0)
        ok = fin_cnt > 0
        if np.any(ok):
            out[di, ok] = np.clip(np.nanmedian(win[:, ok], axis=0), 20_000.0, 400_000.0).astype(np.float32)
    return out


def _build_row_native_pool_array(
    dates: Sequence[str],
    day_idx: np.ndarray,
    code_id: np.ndarray,
    codes_vocab: Sequence[str],
    pit_members: Mapping[str, Any] | None,
) -> np.ndarray:
    """向量化按 <= T-1 PIT 指数成分归属每行原生 pool_slice。"""
    n_rows = len(day_idx)
    if pit_members is None or n_rows == 0:
        return np.full(n_rows, "NON_INDEX_LIQUID", dtype=object)
    _pool_names = ("CSI300", "CSI500", "CSI1000", "CSI2000", "NON_INDEX_LIQUID")
    n_d = len(dates)
    n_c = len(codes_vocab)
    pool_id_mat = np.full((n_d, n_c), 4, dtype=np.int8)
    c_to_ci = {c: ci for ci, c in enumerate(codes_vocab)}
    for di, d_str in enumerate(dates):
        _, s300 = _latest_before(pit_members["csi300_by_snap"], d_str)
        _, s500 = _latest_before(pit_members["csi500_by_snap"], d_str)
        _, s1000 = _latest_before(pit_members["csi1000_by_snap"], d_str)
        _, s2000 = _latest_before(pit_members["csi2000_by_snap"], d_str)
        for pid, ss in ((3, s2000), (2, s1000), (1, s500), (0, s300)):
            if not ss:
                continue
            for c_s in ss:
                ci = c_to_ci.get(c_s)
                if ci is not None:
                    pool_id_mat[di, ci] = pid
    row_pid = pool_id_mat[day_idx, code_id]
    return np.asarray(_pool_names, dtype=object)[row_pid]


def _run_w4_p15_extreme_stress_suite(*, warmup_end_date: str = WARMUP_END_DATE) -> dict[str, Any]:
    """W4-P15 / W4-P17 / W4-P9：极端零股残余挂账、中金所期指涨跌停不可强平顺延 T+1 与守恒压测。"""
    d1 = str(warmup_end_date)[:10]
    d0 = (_dt_date.fromisoformat(d1) - _td(days=1)).isoformat()
    if d0 >= d1:
        raise ValueError(f"W4-P15 压测日期非法: d0={d0} >= d1={d1}")
    t_base = (10 * 3600) * 1_000_000_000
    marks0 = {"000001": 10.0}
    lu0 = {"000001": 11.0}
    ld0 = {"000001": 9.0}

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
        order_id="rb_o1", leg_id="rb_l1", code="000001", qty=200,
        order_limit_px=10.20, t_decision_ns=t_base, t_order_send_ns=t_base + 1_000_000,
    )
    if not ok_b:
        raise RuntimeError(f"W4-P15 零股压测开仓失败: {rsn_b}")
    l_odd.on_buy_first_entry_fill(
        FillEvent(
            order_id="rb_o1", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t_base + 1_000_000, t_fill_exch_ns=t_base + 2_000_000,
            t_ack_ns=t_base + 52_000_000, filled_shares=137, fill_px=10.0, fee_rmb=137 * 10.0 * 0.9e-4,
        )
    )
    l_odd.on_buy_first_entry_ack("rb_o1", t_base + 52_000_000)
    lc = legal_close_quantity(market="XSHE", board="00", side="sell", filled_shares=137, sellable_shares=100_000)
    if lc.close_shares != 100 or lc.residual_shares != 37:
        raise RuntimeError(f"W4-P9 LegalClose 137 股结果异常: {lc}")
    ok_x, rsn_x = l_odd.submit_buy_first_exit(
        order_id="rb_o1_x", leg_id="rb_l1", qty=lc.close_shares, t_order_send_ns=t_base + 60_000_000_000,
    )
    if not ok_x:
        raise RuntimeError(f"W4-P15 零股压测平仓失败: {rsn_x}")
    l_odd.on_buy_first_exit_fill(
        FillEvent(
            order_id="rb_o1_x", leg_role="buy_first_exit", code="000001", side="sell",
            t_order_send_ns=t_base + 60_000_000_000, t_fill_exch_ns=t_base + 60_001_000_000,
            t_ack_ns=t_base + 60_051_000_000, filled_shares=100, fill_px=10.05, fee_rmb=100 * 10.05 * 5.9e-4,
        )
    )
    l_odd.on_buy_first_exit_ack("rb_o1_x", t_base + 60_051_000_000)
    l_odd.route_odd_lot_residual_to_rebalance_pending("rb_l1", lc.residual_shares, t_base + 60_051_000_000)
    l_odd.mark_stock_price("000001", 10.50, t_base + 60_052_000_000)
    err_odd_cons = float(l_odd.snapshot().conservation_err_rmb)
    err_odd_mv = float(l_odd.assert_exact_spot_mv_audit())
    if err_odd_cons >= EQUITY_CONSERVATION_TOL_RMB or err_odd_mv >= EQUITY_CONSERVATION_TOL_RMB:
        raise RuntimeError(f"W4-P15 零股压测守恒超差: cons={err_odd_cons}, mv={err_odd_mv}")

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
        order_id="cf_o1", leg_id="cf_l1", code="000001", qty=500_000,
        order_limit_px=10.20, t_decision_ns=t_base, t_order_send_ns=t_base + 1_000_000, beta_h=1.0,
    )
    if not ok_h:
        raise RuntimeError(f"W4-P17 压测股票腿开仓失败: {rsn_h}")
    l_cf.on_buy_first_entry_fill(
        FillEvent(
            order_id="cf_o1", leg_role="buy_first_entry", code="000001", side="buy",
            t_order_send_ns=t_base + 1_000_000, t_fill_exch_ns=t_base + 2_000_000,
            t_ack_ns=t_base + 52_000_000, filled_shares=500_000, fill_px=10.0, fee_rmb=500_000 * 10.0 * 0.9e-4,
        )
    )
    l_cf.on_buy_first_entry_ack("cf_o1", t_base + 52_000_000)
    l_cf.rebalance_dynamic_hedge(
        t_base + 53_000_000,
        futures_marks={"IF": 3500.0},
        futures_limit_states={"IF": {"limit_up_locked": False, "limit_down_locked": False}},
    )
    l_cf.mark_dynamic_hedge_futures(
        {"IF": 3850.0},
        t_base + 60_000_000_000,
        futures_limit_states={"IF": {"limit_up_locked": True, "limit_down_locked": False}},
    )
    err_cf_cons = float(l_cf.snapshot().conservation_err_rmb)
    err_cf_mv = float(l_cf.assert_exact_spot_mv_audit())
    l_cf.end_of_day_rollover(d1, next_limit_ups=lu0, next_limit_downs=ld0)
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


def _subsample_indices(idx: np.ndarray, max_rows: int | None) -> np.ndarray:
    if max_rows is None or len(idx) <= int(max_rows):
        return idx
    step = max(1, len(idx) // int(max_rows))
    return idx[::step][: int(max_rows)]


def _normalize_exit_map_for_bundle(
    market: str,
    bundle_exit: Mapping[str, Mapping[str, np.ndarray]],
    row_mask: np.ndarray,
    side: str,
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, str]]:
    """按交易平仓方向提取锁死位（G2 修复）：buy-first 卖平查 sell_locked，sell-first 买平查 buy_locked。"""
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    h_src: dict[str, str] = {}
    out_exit: dict[str, dict[str, np.ndarray]] = {}
    lock_key = "sell_locked" if side == "buy" else "buy_locked"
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


def _compute_real_f5_settlement_arrays(
    *,
    bundle: Any,
    side: str,
    is_f5_locked: np.ndarray,
    pre_mid_arr: np.ndarray,
    lim_up_m: Mapping[str, Mapping[str, float]],
    lim_dn_m: Mapping[str, Mapping[str, float]],
) -> tuple[np.ndarray, np.ndarray]:
    """复用波次 3 _resolve_f5_settlement_day_and_px 计算真实多日开板日 f5_settle_day_idx 与 realized_f5_ret_bp。

    仅对锁死行查询并缓存 `(di, ci)`；未锁死日内平仓腿结算日仍为 `day_idx`、`realized_f5_ret_bp=np.nan`。
    """
    n_rows = len(is_f5_locked)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    code_id_arr = bundle.code_id.astype(np.int64, copy=False)
    f5_settle_idx = day_arr.copy()
    real_f5_ret = np.full(n_rows, np.nan, dtype=np.float64)
    locked_pos = np.flatnonzero(is_f5_locked)
    if len(locked_pos) == 0:
        return f5_settle_idx, real_f5_ret

    dates = bundle.dates
    codes_vocab = bundle.codes_vocab
    close_marks = bundle.daily_close_marks
    cache: dict[tuple[int, int], tuple[int, float]] = {}
    for ri in locked_pos.tolist():
        di = int(day_arr[ri])
        ci = int(code_id_arr[ri])
        mid_r = float(pre_mid_arr[ri])
        key = (di, ci)
        hit = cache.get(key)
        if hit is None:
            fb_px = mid_r if (math.isfinite(mid_r) and mid_r > 0.0) else 10.0
            s_di, _s_d, _s_clk, s_px = _resolve_f5_settlement_day_and_px(
                di=di,
                dates=dates,
                code=codes_vocab[ci],
                combined_close_marks=close_marks,
                daily_limit_ups=lim_up_m,
                daily_limit_downs=lim_dn_m,
                side=side,
                fallback_px=fb_px,
            )
            hit = (int(s_di), float(s_px))
            cache[key] = hit
        f5_settle_idx[ri] = hit[0]
        if math.isfinite(mid_r) and mid_r > 0.0 and math.isfinite(hit[1]) and hit[1] > 0.0:
            if side == "buy":
                real_f5_ret[ri] = (hit[1] / mid_r - 1.0) * 1e4
            else:
                real_f5_ret[ri] = (1.0 - hit[1] / mid_r) * 1e4
    return f5_settle_idx, real_f5_ret


def _is_entry_locked_flag(state_flag: int, market: str, side: str) -> bool:
    if side == "buy":
        if (state_flag & FLAG_ENTRY_1M_BUY_LOCKED) != 0:
            return True
        return market == "XSHE" and (state_flag & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
    if (state_flag & FLAG_ENTRY_1M_SELL_LOCKED) != 0:
        return True
    return market == "XSHE" and (state_flag & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0


def _causal_sweep_exit_px(
    *,
    market: str,
    side: str,
    board: str,
    bundle: Any,
    row_idx: int,
    ld_px: float,
    lu_px: float,
    r7_by_market_board: Mapping[str, Mapping[str, Any]],
) -> float | None:
    """AC2 提前平仓因果扫单尺（ex-fee）：buy-first 卖平、sell-first 买平，严禁含 FEE_BP。"""
    close_side = "sell" if side == "buy" else "buy"
    pb = float(bundle.pre_bid1[row_idx])
    pa_q = float(bundle.pre_ask1[row_idx])
    if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
        return None
    if market == "XSHG":
        px, _ = compute_xshg_conservative_entry_px(
            board=board,
            side=close_side,
            pre_bid1=pb,
            pre_ask1=pa_q,
            entry_1m_vwap=float(bundle.entry_1m_vwap[row_idx]),
            limit_down_px=ld_px,
            limit_up_px=lu_px,
            r7_by_market_board=r7_by_market_board,
        )
        return float(px)
    en_b = float(bundle.entry_next_snap_bid1[row_idx])
    en_a = float(bundle.entry_next_snap_ask1[row_idx])
    if not (math.isfinite(en_b) and math.isfinite(en_a) and en_b > 0.0 and en_a > 0.0):
        return None
    if close_side == "sell":
        ex_s = float(bundle.entry_sell_sweep_extra_bp[row_idx])
        ex_s = max(0.0, ex_s) if math.isfinite(ex_s) else 0.0
        px = en_b * (1.0 - ex_s * 1e-4)
    else:
        ex_b = float(bundle.entry_buy_sweep_extra_bp[row_idx])
        ex_b = max(0.0, ex_b) if math.isfinite(ex_b) else 0.0
        px = en_a * (1.0 + ex_b * 1e-4)
    return float(min(lu_px, max(ld_px, px)))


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
    base_valid_mask: np.ndarray | None = None,
    allow_wake_mask: np.ndarray | None = None,
    row_pool_arr: np.ndarray | None = None,
    prior_t3m_row: np.ndarray | None = None,
    prior_depth_row: np.ndarray | None = None,
    book_model: BookSliceImpactModel | None = None,
    stopping_cfg: StoppingAndReplacementConfig | None = None,
    traj_index_by_dc: Mapping[tuple[int, int], list[tuple[int, str, dict[str, float], float]]] | None = None,
    max_signals_per_fold: int | None = None,
) -> tuple[list[CandidateSignal], dict[str, Any]]:
    """G2/G3/G4：全量测试集信号生成（取消 2000 截断）、正确 F5 方向、Book 连续 q* 定仓与 AC2 停时/逃生轨迹。"""
    avail_hs = [h for h in WAVE4_HORIZONS if h in pred_entry_lcb_by_h]
    empty_info = {
        "signals_emitted": 0,
        "q_star_evaluated": 0,
        "marginal_cap_samples": [],
        "entry_locked_skipped": 0,
        "base_invalid_skipped": 0,
        "wakeup_unconfirmed_skipped": 0,
        "hazard_entry_blocked": 0,
        "f5_locked_signals": 0,
        "hazard_escape_count": 0,
        "hysteresis_stopping_exit_count": 0,
        "close_cutoff_145657_count": 0,
        "stopping_blocked_by_limit_lock": 0,
        "q_star_notional_sum": 0.0,
        "q_star_high_px_gt100_emitted": 0,
    }
    if not avail_hs or len(test_rows) == 0:
        return [], empty_info

    cfg = stopping_cfg if stopping_cfg is not None else StoppingAndReplacementConfig()
    lcb_mat = np.column_stack([np.asarray(pred_entry_lcb_by_h[h], dtype=np.float64) for h in avail_hs])
    lcb_safe = np.where(np.isfinite(lcb_mat), lcb_mat, -np.inf)
    best_k = np.argmax(lcb_safe, axis=1)
    best_lcb = lcb_safe[np.arange(len(test_rows)), best_k]
    cand_pos = np.flatnonzero(best_lcb > 0.0)
    if max_signals_per_fold is not None and len(cand_pos) > int(max_signals_per_fold):
        top_ord = np.argsort(-best_lcb[cand_pos])[: int(max_signals_per_fold)]
        cand_pos = cand_pos[top_ord]

    signals: list[CandidateSignal] = []
    marg_caps: list[float] = []
    q_eval = 0
    n_entry_lck = 0
    n_base_inv = 0
    n_wake_blk = 0
    n_haz_blk = 0
    n_f5_lck = 0
    n_haz_esc = 0
    n_hyst_exit = 0
    n_cut_exit = 0
    n_stop_blk_lck = 0
    q_not_sum = 0.0
    q_gt100 = 0
    codes_vocab = bundle.codes_vocab
    f5_cache: dict[tuple[int, int, str], tuple[str, int, float]] = {}

    for pos in cand_pos.tolist():
        ri = int(test_rows[pos])
        if base_valid_mask is not None and not bool(base_valid_mask[ri]):
            n_base_inv += 1
            continue
        is_grid = int(bundle.trigger_kind[ri]) == 0
        if (not is_grid) and allow_wake_mask is not None and not bool(allow_wake_mask[ri]):
            n_wake_blk += 1
            continue
        sf_i = int(bundle.state_flags[ri])
        if _is_entry_locked_flag(sf_i, market, side):
            n_entry_lck += 1
            continue

        di = int(bundle.day_idx[ri])
        ci = int(bundle.code_id[ri])
        d_str = bundle.dates[di]
        code = codes_vocab[ci]
        board = _board_id_to_str(int(bundle.board_code[ri]))
        pool_s = str(row_pool_arr[ri]) if row_pool_arr is not None else "NON_INDEX_LIQUID"
        native_pool = "other" if pool_s == "NON_INDEX_LIQUID" else pool_s.lower()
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
        if prior_t3m_row is not None and math.isfinite(float(prior_t3m_row[ri])) and float(prior_t3m_row[ri]) > 0.0:
            adv_3m = float(prior_t3m_row[ri])
        else:
            adv_3m = max(1.0, float(bundle.turnover_3m_rmb[ri])) if math.isfinite(float(bundle.turnover_3m_rmb[ri])) else 1_000_000.0
        if prior_depth_row is not None and math.isfinite(float(prior_depth_row[ri])) and float(prior_depth_row[ri]) > 0.0:
            d10_proxy = float(prior_depth_row[ri])
        else:
            d10_proxy = float(min(400_000.0, max(20_000.0, 0.5 * adv_3m)))

        haz_p = float(pred_haz_by_h.get(h_name, np.zeros(len(test_rows)))[pos])
        if not math.isfinite(haz_p):
            haz_p = 0.0
        if haz_p >= float(cfg.theta_hazard_escape):
            n_haz_blk += 1
            continue

        # 提取真实 BookSliceImpactModel 冲击曲线用于 q* 求解
        ent_curve = extract_book_impact_curve(
            book_model, market=market, board=board, native_pool=native_pool,
            clock_ns=t_dec, side=side, ref_price=ref_px, slice_name=pool_s,
        )
        ex_curve = extract_book_impact_curve(
            book_model, market=market, board=board, native_pool=native_pool,
            clock_ns=t_exit, side=("sell" if side == "buy" else "buy"), ref_price=ref_px, slice_name=pool_s,
        )
        sp_bp = float(bundle.spread_bp[ri]) if math.isfinite(float(bundle.spread_bp[ri])) else 10.0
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
            base_half_spread_bp=max(0.5, 0.5 * sp_bp),
            book_entry_curve=ent_curve,
            book_exit_curve=ex_curve,
        )
        q_eval += 1
        if q_res.q_star <= 0:
            continue
        marg_caps.append(float(q_res.marginal_t0_capacity_bp_per_rmb))

        # 严格不含 FEE_BP 的入场成交价（由 DynamicT1RelayLedger FillEvent 统一扣费一次）
        if market == "XSHG":
            in_px, _ = compute_xshg_conservative_entry_px(
                board=board, side=side, pre_bid1=pb, pre_ask1=pa_q,
                entry_1m_vwap=float(bundle.entry_1m_vwap[ri]),
                limit_down_px=ld_px, limit_up_px=lu_px, r7_by_market_board=r7_by_market_board,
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

        # 默认计划平仓与 G2 正确 F5 锁死方向（buy-first 卖平查 sell_locked，sell-first 买平查 buy_locked）
        ex_px = float(hd["bid1"][ri] if side == "buy" else hd["ask1"][ri])
        if not (math.isfinite(ex_px) and ex_px > 0.0):
            continue
        ex_px = float(min(lu_px, max(ld_px, ex_px)))
        is_f5 = bool(hd["sell_locked"][ri]) if side == "buy" else bool(hd["buy_locked"][ri])
        early_stopped = False

        # AC2：按同日同股 (day_idx, code_id) 真实因果 Grid18/ConfirmedWakeup 轨迹执行最优停时 / p_hazard 逃生 / 14:56:57 截断
        if traj_index_by_dc is not None:
            traj_rows = traj_index_by_dc.get((di, ci))
            if traj_rows:
                consec_neg = 0
                for sub_ri, sub_t_ns, sub_reg, sub_cont_map, sub_haz_max in traj_rows:
                    if sub_t_ns <= t_dec:
                        continue
                    if sub_t_ns >= t_exit:
                        break
                    sig_dv_bp = max(1.0, float(bundle.spread_bp[sub_ri]) * 0.5) if math.isfinite(float(bundle.spread_bp[sub_ri])) else 5.0
                    dec_res = evaluate_continuation_decision(
                        now_ns=sub_t_ns,
                        clock_source=sub_reg,
                        mu_mid_lcb_by_horizon_bp=sub_cont_map,
                        sigma_delta_v_bp=sig_dv_bp,
                        p_hazard_adverse=sub_haz_max,
                        consecutive_neg_checks=consec_neg,
                        cfg=cfg,
                    )
                    consec_neg = int(dec_res["new_consecutive_neg_checks"])
                    if dec_res["action"] == "exit":
                        # 提前平仓前核验 t_sub 反方向是否封板
                        sub_sf = int(bundle.state_flags[sub_ri])
                        close_side = "sell" if side == "buy" else "buy"
                        if _is_entry_locked_flag(sub_sf, market, close_side):
                            n_stop_blk_lck += 1
                            continue
                        sub_px = _causal_sweep_exit_px(
                            market=market, side=side, board=board, bundle=bundle,
                            row_idx=sub_ri, ld_px=ld_px, lu_px=lu_px, r7_by_market_board=r7_by_market_board,
                        )
                        if sub_px is None:
                            continue
                        t_exit = int(sub_t_ns)
                        ex_px = float(sub_px)
                        is_f5 = False
                        early_stopped = True
                        rsn = str(dec_res["reason"])
                        if rsn == "hazard_escape":
                            n_haz_esc += 1
                        elif rsn == "hysteresis_stopping_exit":
                            n_hyst_exit += 1
                        elif rsn == "close_cutoff_145657":
                            n_cut_exit += 1
                        break

        f5_d: str | None = None
        f5_clk: int | None = None
        f5_px: float | None = None
        if is_f5 and not early_stopped:
            n_f5_lck += 1
            ck = (di, ci, side)
            f5_hit = f5_cache.get(ck)
            if f5_hit is None:
                _s_di, f5_d_v, f5_clk_v, f5_px_v = _resolve_f5_settlement_day_and_px(
                    di=di, dates=bundle.dates, code=code,
                    combined_close_marks=bundle.daily_close_marks,
                    daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
                    side=side, fallback_px=ex_px,
                )
                f5_hit = (str(f5_d_v), int(f5_clk_v), float(f5_px_v))
                f5_cache[ck] = f5_hit
            f5_d, f5_clk, f5_px = f5_hit

        planned_rmb = min(100_000.0, float(q_res.planned_notional_rmb))
        q_not_sum += planned_rmb
        if ref_px > 100.0:
            q_gt100 += 1

        signals.append(
            CandidateSignal(
                date=d_str,
                decision_at_ns=t_dec,
                info_available_at_ns=max(0, t_dec - 1_000_000_000),
                exit_at_ns=t_exit,
                horizon_tag=h_name,
                code=code,
                market=market,
                board=board,
                pool_slice=pool_s,
                regime_source=("grid18" if is_grid else "confirmed_wakeup"),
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
                suggested_order_rmb=planned_rmb,
                ref_price=ref_px,
                entry_exec_px=in_px,
                exit_exec_px=ex_px,
                exit_ref_price=ex_px,
                order_limit_px=q_res.price_cage_limit_px,
                entry_snap_ns=t_dec + 3_000_000_000,
                is_exit_f5_locked=bool(is_f5 and not early_stopped),
                f5_settle_date=f5_d,
                f5_settle_clock_ns=f5_clk,
                f5_settle_px=f5_px,
            )
        )
    return signals, {
        "signals_emitted": len(signals),
        "q_star_evaluated": int(q_eval),
        "marginal_cap_samples": marg_caps,
        "entry_locked_skipped": int(n_entry_lck),
        "base_invalid_skipped": int(n_base_inv),
        "wakeup_unconfirmed_skipped": int(n_wake_blk),
        "hazard_entry_blocked": int(n_haz_blk),
        "f5_locked_signals": int(n_f5_lck),
        "hazard_escape_count": int(n_haz_esc),
        "hysteresis_stopping_exit_count": int(n_hyst_exit),
        "close_cutoff_145657_count": int(n_cut_exit),
        "stopping_blocked_by_limit_lock": int(n_stop_blk_lck),
        "q_star_notional_sum": float(q_not_sum),
        "q_star_high_px_gt100_emitted": int(q_gt100),
    }


def _replay_pure_spot_ledger(
    *,
    eval_dates: Sequence[str],
    signals: Sequence[CandidateSignal],
    close_marks: Mapping[str, Mapping[str, float]],
    lim_up: Mapping[str, Mapping[str, float]],
    lim_dn: Mapping[str, Mapping[str, float]],
    code_boards: Mapping[str, str],
    enable_w4_rmb_replacement: bool = True,
    switch_hysteresis_rmb: float = 50.0,
) -> dict[str, Any]:
    first_d = eval_dates[0]
    ref_marks = close_marks.get(first_d, {})
    if not ref_marks:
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
                "w4_rmb_replacement_enabled": bool(enable_w4_rmb_replacement),
                "w4_rmb_replacement_evals": 0,
                "w4_rmb_replacement_triggered_count": 0,
                "w4_rmb_replacement_executed_count": 0,
                "w4_rmb_replacement_blocked_limit_lock_count": 0,
                "w4_rmb_replacement_rejected_hysteresis_count": 0,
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
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=enable_w4_rmb_replacement,
        w4_switch_hysteresis_rmb=switch_hysteresis_rmb,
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
            "sellable_inventory_insufficiency_rate": float(s["sellable_inventory_insufficiency_rate"]),
            "odd_lot_residual_shares": int(s["odd_lot_residual_shares"]),
            "max_conservation_err_rmb": float(s["max_conservation_err_rmb"]),
            "four_column_reconciliation_err_rmb": float(s["four_column_reconciliation_err_rmb"]),
            "w4_rmb_replacement_enabled": bool(s["w4_rmb_replacement_enabled"]),
            "w4_rmb_replacement_evals": int(s["w4_rmb_replacement_evals"]),
            "w4_rmb_replacement_triggered_count": int(s["w4_rmb_replacement_triggered_count"]),
            "w4_rmb_replacement_executed_count": int(s["w4_rmb_replacement_executed_count"]),
            "w4_rmb_replacement_blocked_limit_lock_count": int(s["w4_rmb_replacement_blocked_limit_lock_count"]),
            "w4_rmb_replacement_rejected_hysteresis_count": int(s["w4_rmb_replacement_rejected_hysteresis_count"]),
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
    purge_d = int(task["purge_d"])
    val_start = int(task["val_start"])
    b_test = int(task["b_test"])

    # G2 双保险：worker 内再次校验未成熟样本 realized_f5_ret_bp 已物理置 np.nan
    c_real_f5 = np.asarray(task["c_real_f5"], dtype=np.float64)
    v_real_f5 = np.asarray(task["v_real_f5"], dtype=np.float64)
    if np.any(np.isfinite(c_real_f5[np.asarray(task["c_f5"], dtype=np.int64) >= val_start - purge_d])):
        raise CausalLeakageError("D_core 存在越界未置 NaN 的 realized_f5_ret_bp")
    if np.any(np.isfinite(v_real_f5[np.asarray(task["v_f5"], dtype=np.int64) >= b_test - purge_d])):
        raise CausalLeakageError("D_val 存在越界未置 NaN 的 realized_f5_ret_bp")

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
        realized_f5_ret_bp=c_real_f5,
        markets=task["c_mkt"],
        boards=task["c_brd"],
        boundary_day_idx=val_start,
        purge_days=purge_d,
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
        realized_f5_ret_bp=v_real_f5,
        markets=task["v_mkt"],
        boards=task["v_brd"],
        boundary_day_idx=b_test,
        purge_days=purge_d,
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
    km_p = t_c["km_prior"]
    fa = dict(res["fold_audit"])
    fa["fold_start"] = str(task["fold_start"])
    fa["km_prior_by_stratum_bp"] = {k: round(float(v), 4) for k, v in sorted(km_p.prior_by_stratum_bp.items())}
    fa["km_counts_by_stratum"] = {k: int(v) for k, v in sorted(km_p.counts_by_stratum.items())}
    fa["km_censored_rows_core"] = int(sum(int(a.get("censored_rows_count", 0)) for a in t_c["km_audits"].values()))
    fa["km_censored_rows_val"] = int(sum(int(a.get("censored_rows_count", 0)) for a in t_v["km_audits"].values()))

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
        "pred_cont_mid_lcb_test": res["pred_cont_mid_lcb_test"],
        "pred_hazard_test": res["pred_hazard_test"],
        "pkl_path": str(p_out),
    }


def _collect_active_dc_keys_for_side(
    task_results_side: Sequence[Mapping[str, Any]],
    bundle: Any,
    base_valid: np.ndarray,
    n_codes: int,
) -> np.ndarray:
    """收集该方向存在任意 base_valid 且 best_lcb > 0 候选入场行的 (day_idx, code_id) 打包键。"""
    parts: list[np.ndarray] = []
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    cid_arr = bundle.code_id.astype(np.int64, copy=False)
    for tr in task_results_side:
        idx_te = tr["idx_test"]
        lcb_map = tr.get("pred_entry_lcb_test") or {}
        avail_hs = [h for h in WAVE4_HORIZONS if h in lcb_map]
        if len(idx_te) == 0 or not avail_hs:
            continue
        lcb_mat = np.column_stack([np.asarray(lcb_map[h], dtype=np.float64) for h in avail_hs])
        lcb_safe = np.where(np.isfinite(lcb_mat), lcb_mat, -np.inf)
        best_lcb = np.max(lcb_safe, axis=1)
        cand = idx_te[best_lcb > 0.0]
        if len(cand) == 0:
            continue
        cand = cand[base_valid[cand]]
        if len(cand) == 0:
            continue
        parts.append(day_arr[cand] * int(n_codes) + cid_arr[cand])
    if not parts:
        return np.empty(0, dtype=np.int64)
    return np.unique(np.concatenate(parts))


def _build_trajectory_index_for_side(
    task_results_side: Sequence[Mapping[str, Any]],
    bundle: Any,
    *,
    active_dc_keys: np.ndarray | None = None,
    n_codes: int | None = None,
) -> dict[tuple[int, int], list[tuple[int, int, str, dict[str, float], float]]]:
    """按 (day_idx, code_id) 升序聚合该方向全部 Grid18/ConfirmedWakeup 因果预测轨迹。"""
    if active_dc_keys is not None and len(active_dc_keys) == 0:
        return {}
    traj: dict[tuple[int, int], list[tuple[int, int, str, dict[str, float], float]]] = {}
    day_arr = bundle.day_idx
    cid_arr = bundle.code_id
    dec_arr = bundle.decision_at_ns
    nc = int(n_codes) if n_codes is not None else len(bundle.codes_vocab)
    for tr in task_results_side:
        idx_te = tr["idx_test"]
        cont_map = tr.get("pred_cont_mid_lcb_test") or {}
        haz_map = tr.get("pred_hazard_test") or {}
        if len(idx_te) == 0 or not cont_map:
            continue
        if active_dc_keys is not None:
            dc_te = day_arr[idx_te].astype(np.int64, copy=False) * nc + cid_arr[idx_te].astype(np.int64, copy=False)
            keep_pos = np.flatnonzero(np.isin(dc_te, active_dc_keys, assume_unique=False))
            if len(keep_pos) == 0:
                continue
        else:
            keep_pos = np.arange(len(idx_te), dtype=np.int64)
        reg = str(tr["regime"])
        cont_hs = list(cont_map.keys())
        haz_hs = list(haz_map.keys())
        cont_cols = {h: np.asarray(cont_map[h], dtype=np.float64)[keep_pos] for h in cont_hs}
        if haz_hs:
            haz_mat = np.column_stack([np.asarray(haz_map[h], dtype=np.float64)[keep_pos] for h in haz_hs])
            has_fin = np.any(np.isfinite(haz_mat), axis=1)
            h_max_arr = np.zeros(len(keep_pos), dtype=np.float64)
            if np.any(has_fin):
                h_max_arr[has_fin] = np.nanmax(haz_mat[has_fin], axis=1)
        else:
            h_max_arr = np.zeros(len(keep_pos), dtype=np.float64)
        sub_ri_arr = idx_te[keep_pos]
        sub_day = day_arr[sub_ri_arr].tolist()
        sub_cid = cid_arr[sub_ri_arr].tolist()
        sub_dec = dec_arr[sub_ri_arr].tolist()
        sub_ri_l = sub_ri_arr.tolist()
        h_max_l = h_max_arr.tolist()
        cont_lists = {h: cont_cols[h].tolist() for h in cont_hs}
        for i_k in range(len(sub_ri_l)):
            key = (int(sub_day[i_k]), int(sub_cid[i_k]))
            mu_d = {
                h: v
                for h in cont_hs
                if math.isfinite(v := cont_lists[h][i_k])
            }
            traj.setdefault(key, []).append((int(sub_ri_l[i_k]), int(sub_dec[i_k]), reg, mu_d, float(h_max_l[i_k])))
    for v_list in traj.values():
        v_list.sort(key=lambda t: (t[1], t[0]))
    return traj


def _run_market_wave4_engine(
    *,
    mkt: str,
    bundle: Any,
    fold_starts: Sequence[str],
    eval_dates_set: set[str],
    stage: str,
    r7_mb: Mapping[str, Mapping[str, Any]],
    pit_members: Mapping[str, Any] | None,
    book_model: BookSliceImpactModel | None,
    workers: int,
    threads_per_worker: int,
    ckpt_dir: Path,
    ensemble_specs: Sequence[tuple[int, int, int]],
    stopping_cfg: StoppingAndReplacementConfig,
    phi_val: float,
    max_core_rows: int = 100_000,
    max_val_rows: int = 50_000,
    max_test_rows: int | None = None,
    max_signals_per_fold: int | None = None,
) -> dict[str, Any]:
    """在单市场已完成 G1 挂载的 `bundle` 上运行 G2/G3/G4 连续化引擎（100% 全量 idx_test，无 2000 截断）。"""
    t_f0 = time.monotonic()
    n_rows = int(bundle.X.shape[0])
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    n_d = len(bundle.dates)
    mkt_arr = np.full(n_rows, mkt, dtype=object)
    board_str_arr = np.array([_board_id_to_str(int(b)) for b in bundle.board_code], dtype=object)
    codes_vocab = bundle.codes_vocab

    code_boards_m = {c: infer_board(c) for c in codes_vocab}
    lim_up_m, lim_dn_m = build_daily_limit_maps(
        dates=bundle.dates,
        combined_close_marks=bundle.daily_close_marks,
        code_meta={c: {"board": code_boards_m[c]} for c in codes_vocab},
    )
    # 向量化构造每行物理涨跌停价
    ld_arr = np.full(n_rows, np.nan, dtype=np.float64)
    lu_arr = np.full(n_rows, np.nan, dtype=np.float64)
    pre_mid_arr = 0.5 * (bundle.pre_bid1.astype(np.float64) + bundle.pre_ask1.astype(np.float64))
    is_20_arr = (bundle.board_code == 1) | (bundle.board_code == 3)
    ld_fallback = pre_mid_arr * np.where(is_20_arr, 0.80, 0.90)
    lu_fallback = pre_mid_arr * np.where(is_20_arr, 1.20, 1.10)
    for di, ds in enumerate(bundle.dates):
        rows_d = np.flatnonzero(day_arr == di)
        if len(rows_d) == 0:
            continue
        ld_map = lim_dn_m.get(ds, {})
        lu_map = lim_up_m.get(ds, {})
        cid_d = bundle.code_id[rows_d]
        u_c, u_inv = np.unique(cid_d, return_inverse=True)
        ld_u = np.array([float(ld_map.get(codes_vocab[int(ci)], np.nan)) for ci in u_c], dtype=np.float64)
        lu_u = np.array([float(lu_map.get(codes_vocab[int(ci)], np.nan)) for ci in u_c], dtype=np.float64)
        ld_v = ld_u[u_inv]
        lu_v = lu_u[u_inv]
        ld_arr[rows_d] = np.where(np.isfinite(ld_v), ld_v, ld_fallback[rows_d])
        lu_arr[rows_d] = np.where(np.isfinite(lu_v), lu_v, lu_fallback[rows_d])

    ok_mid = np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0)
    safe_mid = np.where(ok_mid, pre_mid_arr, 1.0)
    cutoff_ret_buy = np.where(ok_mid, np.clip((ld_arr / safe_mid - 1.0) * 1e4, -2500.0, 0.0), -250.0)
    cutoff_ret_sell = np.where(ok_mid, np.clip((1.0 - lu_arr / safe_mid) * 1e4, -2500.0, 0.0), -250.0)

    # G2 修正：buy-first 卖平查 sell_locked，sell-first 买平查 buy_locked
    load_hs = _XSHE_LOAD_HORIZONS if mkt == "XSHE" else _XSHG_LOAD_HORIZONS
    long_h_key = "60m" if "60m" in bundle.exit_data_by_horizon else load_hs[-1]
    is_f5_lock_buy = np.asarray(bundle.exit_data_by_horizon[long_h_key]["sell_locked"], dtype=bool)
    is_f5_lock_sell = np.asarray(bundle.exit_data_by_horizon[long_h_key]["buy_locked"], dtype=bool)
    f5_settle_buy, real_f5_buy = _compute_real_f5_settlement_arrays(
        bundle=bundle, side="buy", is_f5_locked=is_f5_lock_buy,
        pre_mid_arr=pre_mid_arr, lim_up_m=lim_up_m, lim_dn_m=lim_dn_m,
    )
    f5_settle_sell, real_f5_sell = _compute_real_f5_settlement_arrays(
        bundle=bundle, side="sell", is_f5_locked=is_f5_lock_sell,
        pre_mid_arr=pre_mid_arr, lim_up_m=lim_up_m, lim_dn_m=lim_dn_m,
    )

    # 对齐 signal_engine.py：行合法掩码 + 确认唤醒过滤 + 原生 pool_slice + 因果 20d 深度/成交额代理
    prior_t3m_mat = _compute_causal_prior_20d_3m_turnover(bundle.dates, bundle.daily_turnover_3m, codes_vocab)
    prior_t3m_row = prior_t3m_mat[bundle.day_idx, bundle.code_id].astype(np.float64)
    prior_depth_mat = _compute_causal_prior_depth_proxy(
        bundle.dates, bundle.daily_depth_proxy_rmb, bundle.daily_turnover_3m, codes_vocab
    )
    prior_depth_row = prior_depth_mat[bundle.day_idx, bundle.code_id].astype(np.float64)
    row_pool_arr = _build_row_native_pool_array(bundle.dates, bundle.day_idx, bundle.code_id, codes_vocab, pit_members)

    base_valid = (
        ((bundle.state_flags & FLAG_BOOK_VALID) != 0)
        & ((bundle.state_flags & FLAG_L1_HALTED) == 0)
        & ((bundle.state_flags & FLAG_IS_ST) == 0)
        & ok_mid
    )
    if mkt == "XSHE":
        esb_w = np.nan_to_num(bundle.entry_buy_sweep_extra_bp.astype(np.float64), nan=5.0)
        ess_w = np.nan_to_num(bundle.entry_sell_sweep_extra_bp.astype(np.float64), nan=5.0)
    else:
        esb_w = np.full(n_rows, 5.0, dtype=np.float64)
        ess_w = np.full(n_rows, 5.0, dtype=np.float64)
    confirmed_mask, allow_buy_wake, allow_sell_wake, wake_stats = filter_confirmed_wakeups(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=np.nan_to_num(bundle.spread_bp.astype(np.float64), nan=100.0),
        max_spread_cap=np.full(n_rows, 60.0, dtype=np.float64),
        snap_l10_imb=np.nan_to_num(bundle.snap_l10_imb.astype(np.float64), nan=0.0),
        snap_flow_signed_15s=np.nan_to_num(bundle.snap_flow_signed_15s.astype(np.float64), nan=0.0),
        snap_book_slope_buy=np.nan_to_num(bundle.snap_book_slope_buy.astype(np.float64), nan=0.0),
        snap_book_slope_sell=np.nan_to_num(bundle.snap_book_slope_sell.astype(np.float64), nan=0.0),
        dist_to_limit_up_bp=np.nan_to_num(bundle.dist_to_limit_up_bp.astype(np.float64), nan=0.0),
        dist_to_limit_down_bp=np.nan_to_num(bundle.dist_to_limit_down_bp.astype(np.float64), nan=0.0),
        ex_ante_entry_sweep_buy_bp=esb_w,
        ex_ante_entry_sweep_sell_bp=ess_w,
        prior_liq_rmb=prior_t3m_row,
        min_prior_liq_rmb=40_000.0,
    )

    d_to_i = {d: i for i, d in enumerate(bundle.dates)}
    tasks: list[dict[str, Any]] = []
    fold_audits: list[dict[str, Any]] = []
    mkt_train_rows = 0
    n_boost = 80 if stage == "phase-a-speed-gate" else 160

    for f_idx, f_start in enumerate(fold_starts):
        b_test = d_to_i.get(f_start)
        if b_test is None or b_test < 6:
            continue
        f_end = d_to_i.get(fold_starts[f_idx + 1], n_d) if f_idx + 1 < len(fold_starts) else n_d
        val_start = max(2, int(b_test * 0.75))
        purge_d = 1
        for reg in ("grid18", "confirmed_wakeup"):
            reg_mask = (bundle.trigger_kind == 0) if reg == "grid18" else ((bundle.trigger_kind != 0) & confirmed_mask)
            idx_core = _subsample_indices(
                np.flatnonzero(base_valid & reg_mask & (day_arr < max(1, val_start - purge_d))), max_core_rows
            )
            idx_val = _subsample_indices(
                np.flatnonzero(base_valid & reg_mask & (day_arr >= val_start) & (day_arr < max(val_start + 1, b_test - purge_d))),
                max_val_rows,
            )
            # G3：严禁对 idx_test 降采样（max_test_rows 默认 None -> 100% 全量评估）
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
                rf5_s = real_f5_buy if side == "buy" else real_f5_sell
                ex_c, h_src = _normalize_exit_map_for_bundle(mkt, bundle.exit_data_by_horizon, idx_core, side)
                ex_v, _ = _normalize_exit_map_for_bundle(mkt, bundle.exit_data_by_horizon, idx_val, side)

                # G2：送入折 worker 前对未成熟样本物理将 realized_f5_ret_bp 置 np.nan 防跨界泄漏
                c_f5 = f5_s[idx_core]
                v_f5 = f5_s[idx_val]
                c_real_f5 = np.where(c_f5 < (val_start - purge_d), rf5_s[idx_core], np.nan)
                v_real_f5 = np.where(v_f5 < (b_test - purge_d), rf5_s[idx_val], np.nan)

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
                    "c_f5": c_f5,
                    "c_lck": is_lck[idx_core],
                    "c_cut": cut_s[idx_core],
                    "c_real_f5": c_real_f5,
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
                    "v_f5": v_f5,
                    "v_lck": is_lck[idx_val],
                    "v_cut": cut_s[idx_val],
                    "v_real_f5": v_real_f5,
                    "v_mkt": mkt_arr[idx_val],
                    "v_brd": board_str_arr[idx_val],
                })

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
    pkl_paths: list[Path] = []
    total_ds_reused = 0
    for tr in task_results:
        fa = tr["fold_audit"]
        fold_audits.append(fa)
        total_ds_reused += int(fa.get("dataset_reused_count", 0))
        pkl_paths.append(Path(tr["pkl_path"]))

    # 按买卖方向预筛有候选入场行的 (day_idx, code_id) 再聚合 Grid18 + ConfirmedWakeup 因果轨迹
    tr_buy = [r for r in task_results if r["side"] == "buy"]
    tr_sell = [r for r in task_results if r["side"] == "sell"]
    n_codes_m = len(bundle.codes_vocab)
    active_buy_dc = _collect_active_dc_keys_for_side(tr_buy, bundle, base_valid, n_codes_m)
    active_sell_dc = _collect_active_dc_keys_for_side(tr_sell, bundle, base_valid, n_codes_m)
    traj_buy = _build_trajectory_index_for_side(tr_buy, bundle, active_dc_keys=active_buy_dc, n_codes=n_codes_m)
    traj_sell = _build_trajectory_index_for_side(tr_sell, bundle, active_dc_keys=active_sell_dc, n_codes=n_codes_m)

    sigs_mkt: list[CandidateSignal] = []
    marg_caps_mkt: list[float] = []
    stop_agg = {
        "q_star_evaluated": 0,
        "entry_locked_skipped": 0,
        "base_invalid_skipped": 0,
        "wakeup_unconfirmed_skipped": 0,
        "hazard_entry_blocked": 0,
        "f5_locked_signals": 0,
        "hazard_escape_count": 0,
        "hysteresis_stopping_exit_count": 0,
        "close_cutoff_145657_count": 0,
        "stopping_blocked_by_limit_lock": 0,
        "q_star_notional_sum": 0.0,
        "q_star_high_px_gt100_emitted": 0,
    }
    for tr in task_results:
        idx_te = tr["idx_test"]
        if len(idx_te) == 0 or not tr["pred_entry_lcb_test"]:
            continue
        sd_t = str(tr["side"])
        sigs, s_info = _build_signals_from_predictions(
            market=mkt,
            side=sd_t,
            regime=str(tr["regime"]),
            test_rows=idx_te,
            bundle=bundle,
            pred_entry_lcb_by_h=tr["pred_entry_lcb_test"],
            pred_haz_by_h=tr["pred_hazard_test"],
            r7_by_market_board=r7_mb,
            lim_up=lim_up_m,
            lim_dn=lim_dn_m,
            phi_val=phi_val,
            base_valid_mask=base_valid,
            allow_wake_mask=(allow_buy_wake if sd_t == "buy" else allow_sell_wake),
            row_pool_arr=row_pool_arr,
            prior_t3m_row=prior_t3m_row,
            prior_depth_row=prior_depth_row,
            book_model=book_model,
            stopping_cfg=stopping_cfg,
            traj_index_by_dc=(traj_buy if sd_t == "buy" else traj_sell),
            max_signals_per_fold=max_signals_per_fold,
        )
        sigs_mkt.extend(s for s in sigs if s.date in eval_dates_set)
        marg_caps_mkt.extend(s_info["marginal_cap_samples"])
        for k_s in stop_agg:
            stop_agg[k_s] += s_info[k_s]

    # 汇总真实 KM 额外尾损先验审计
    km_priors_seen: dict[str, list[float]] = {}
    km_counts_max: dict[str, int] = {}
    km_cens_core = 0
    km_cens_val = 0
    for fa in fold_audits:
        if fa.get("skipped"):
            continue
        km_cens_core += int(fa.get("km_censored_rows_core", 0))
        km_cens_val += int(fa.get("km_censored_rows_val", 0))
        for sk, pv in (fa.get("km_prior_by_stratum_bp") or {}).items():
            km_priors_seen.setdefault(sk, []).append(float(pv))
        for sk, cv in (fa.get("km_counts_by_stratum") or {}).items():
            km_counts_max[sk] = max(km_counts_max.get(sk, 0), int(cv))

    real_f5_finite_buy = int(np.count_nonzero(np.isfinite(real_f5_buy)))
    real_f5_finite_sell = int(np.count_nonzero(np.isfinite(real_f5_sell)))
    fit_s = time.monotonic() - t_f0
    del traj_buy, traj_sell, task_results, tasks
    del mkt_arr, board_str_arr, ld_arr, lu_arr, cutoff_ret_buy, cutoff_ret_sell
    del f5_settle_buy, f5_settle_sell, real_f5_buy, real_f5_sell
    gc.collect()
    return {
        "fit_seconds": float(fit_s),
        "train_rows": int(mkt_train_rows),
        "fold_audits": fold_audits,
        "pkl_paths": pkl_paths,
        "dataset_reused_total": int(total_ds_reused),
        "signals": sigs_mkt,
        "marginal_cap_samples": marg_caps_mkt,
        "stop_and_q_telemetry": stop_agg,
        "wake_stats": wake_stats,
        "km_audit": {
            "censored_rows_core_total": int(km_cens_core),
            "censored_rows_val_total": int(km_cens_val),
            "locked_rows_buy": int(np.count_nonzero(is_f5_lock_buy)),
            "locked_rows_sell": int(np.count_nonzero(is_f5_lock_sell)),
            "real_f5_finite_buy": real_f5_finite_buy,
            "real_f5_finite_sell": real_f5_finite_sell,
            "mean_km_prior_by_stratum_bp": {sk: round(float(np.mean(vs)), 4) for sk, vs in sorted(km_priors_seen.items())},
            "max_mature_locked_counts_by_stratum": dict(sorted(km_counts_max.items())),
        },
        "code_boards": code_boards_m,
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
    merged_feature_manifest: Mapping[str, Any] | None = None,
    pit_members: Mapping[str, Any] | None = None,
    book_model: BookSliceImpactModel | None = None,
    stopping_cfg: StoppingAndReplacementConfig | None = None,
    max_core_rows: int = 120_000,
    max_val_rows: int = 60_000,
    max_test_rows: int | None = None,
    max_signals_per_fold: int | None = None,
    prefetch_workers: int = 8,
) -> dict[str, Any]:
    """在真实 wenjie 面板（含 W4 10 列 + Barra17 + 去重后 SSE340 257 列）上串行双市运行连续化引擎。"""
    unlock_p = inputs_dir / "column_unlock_manifest.json"
    unlock_map, _ = load_authoritative_unlock_manifest(
        unlock_p, expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION
    )
    registry = build_authoritative_plugin_registry(unlock_map, strict=True)
    eff_stop_cfg = stopping_cfg if stopping_cfg is not None else StoppingAndReplacementConfig()

    load_total_s = 0.0
    fit_s_by_mkt: dict[str, float] = {}
    train_rows_by_mkt: dict[str, int] = {}
    fold_audits: list[dict[str, Any]] = []
    pkl_paths: list[Path] = []
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    total_ds_reused = 0
    attach_audits: dict[str, Any] = {}
    km_audits_by_mkt: dict[str, Any] = {}
    stop_telemetry_by_mkt: dict[str, Any] = {}
    all_signals: list[CandidateSignal] = []
    all_close_marks: dict[str, dict[str, float]] = {}
    all_turnover_3m: dict[str, dict[str, float]] = {}
    all_vol_bp: dict[str, dict[str, float]] = {}
    all_depth_rmb: dict[str, dict[str, float]] = {}
    all_code_market: dict[str, str] = {}
    all_code_boards: dict[str, str] = {}
    all_code_beta20: dict[str, float] = {}
    marg_cap_all: list[float] = []
    phi_used = DEFAULT_PHI_SYNTHETIC
    eval_set = set(eval_dates)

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
            x_shm_pool=None,
        )
        w4_att = attach_wave4_track2_features_to_panel(
            bundle,
            s3=s3,
            catalog=catalog,
            max_date=WARMUP_CUTOFF_DATE,
            merged_feature_manifest=merged_feature_manifest,
            attach_barra17=True,
            attach_sse340=(mkt == "XSHG"),
            keep_existing_base_causal_cols=True,
            prefetch_workers=prefetch_workers,
        )
        load_s_m = time.monotonic() - t_l0
        load_total_s += load_s_m
        attach_audits[mkt] = {"load_and_attach_seconds": round(load_s_m, 2), **w4_att}

        _merge_market_dicts(all_close_marks, bundle.daily_close_marks)
        _merge_market_dicts(all_turnover_3m, bundle.daily_turnover_3m)
        _merge_market_dicts(all_vol_bp, bundle.daily_vol_bp)
        _merge_market_dicts(all_depth_rmb, bundle.daily_depth_proxy_rmb)
        for ci, code_s in enumerate(bundle.codes_vocab):
            all_code_market[code_s] = mkt
            all_code_boards[code_s] = infer_board(code_s)
            m_c = bundle.code_id == ci
            if np.any(m_c):
                bv = float(np.nanmedian(bundle.beta_20d_mkt[m_c]))
                all_code_beta20[code_s] = bv if math.isfinite(bv) else 1.0

        m_res = _run_market_wave4_engine(
            mkt=mkt,
            bundle=bundle,
            fold_starts=fold_starts,
            eval_dates_set=eval_set,
            stage=stage,
            r7_mb=r7_mb,
            pit_members=pit_members,
            book_model=book_model,
            workers=workers,
            threads_per_worker=threads_per_worker,
            ckpt_dir=ckpt_dir,
            ensemble_specs=ensemble_specs,
            stopping_cfg=eff_stop_cfg,
            phi_val=phi_used,
            max_core_rows=max_core_rows,
            max_val_rows=max_val_rows,
            max_test_rows=max_test_rows,
            max_signals_per_fold=max_signals_per_fold,
        )
        fit_s_by_mkt[mkt] = m_res["fit_seconds"]
        train_rows_by_mkt[mkt] = m_res["train_rows"]
        fold_audits.extend(m_res["fold_audits"])
        pkl_paths.extend(m_res["pkl_paths"])
        total_ds_reused += int(m_res["dataset_reused_total"])
        all_signals.extend(m_res["signals"])
        marg_cap_all.extend(m_res["marginal_cap_samples"])
        km_audits_by_mkt[mkt] = m_res["km_audit"]
        stop_telemetry_by_mkt[mkt] = m_res["stop_and_q_telemetry"]
        del bundle, m_res
        gc.collect()
        _malloc_trim_os()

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
        enable_w4_rmb_replacement=True,
        switch_hysteresis_rmb=eff_stop_cfg.switch_hysteresis_rmb,
    )
    ledger_s = time.monotonic() - t_led0

    p14_summary = aggregate_w4_p14_fold_audits(fold_audits)
    ckpt_manifest_path = ckpt_dir / "checkpoint_manifest.json"
    ckpt_manifest = write_checkpoint_manifest(
        ckpt_manifest_path, git_revision=git_revision, config_obj=config_obj, pkl_paths=pkl_paths, stage=stage,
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
        cfg=eff_stop_cfg,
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

    # 汇总跨双市 AC2 停时/逃生 与 AC3 q* 遥测
    ac2_stop_total: dict[str, int] = {
        "hazard_escape_count": sum(int(v["hazard_escape_count"]) for v in stop_telemetry_by_mkt.values()),
        "hysteresis_stopping_exit_count": sum(int(v["hysteresis_stopping_exit_count"]) for v in stop_telemetry_by_mkt.values()),
        "close_cutoff_145657_count": sum(int(v["close_cutoff_145657_count"]) for v in stop_telemetry_by_mkt.values()),
        "stopping_blocked_by_limit_lock": sum(int(v["stopping_blocked_by_limit_lock"]) for v in stop_telemetry_by_mkt.values()),
        "hazard_entry_blocked": sum(int(v["hazard_entry_blocked"]) for v in stop_telemetry_by_mkt.values()),
    }
    q_eval_tot = sum(int(v["q_star_evaluated"]) for v in stop_telemetry_by_mkt.values())
    q_not_tot = sum(float(v["q_star_notional_sum"]) for v in stop_telemetry_by_mkt.values())
    ac3_q_total = {
        "q_star_evaluated": int(q_eval_tot),
        "signals_emitted": len(all_signals),
        "mean_planned_notional_rmb": (q_not_tot / float(len(all_signals))) if all_signals else 0.0,
        "high_px_gt100_emitted": sum(int(v["q_star_high_px_gt100_emitted"]) for v in stop_telemetry_by_mkt.values()),
        "f5_locked_signals": sum(int(v["f5_locked_signals"]) for v in stop_telemetry_by_mkt.values()),
        "entry_locked_skipped": sum(int(v["entry_locked_skipped"]) for v in stop_telemetry_by_mkt.values()),
        "wakeup_unconfirmed_skipped": sum(int(v["wakeup_unconfirmed_skipped"]) for v in stop_telemetry_by_mkt.values()),
        "base_invalid_skipped": sum(int(v["base_invalid_skipped"]) for v in stop_telemetry_by_mkt.values()),
    }

    l_sum = ledger_res["summary"]
    w4_p19_telemetry = {
        "inventory_insufficient_rejects": int(l_sum["inventory_insufficient_rejects"]),
        "cash_insufficient_rejects": int(l_sum["cash_insufficient_rejects"]),
        "sellable_inventory_insufficiency_rate": float(l_sum["sellable_inventory_insufficiency_rate"]),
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
        "km_tail_loss_audit": km_audits_by_mkt,
        "ac2_stopping_telemetry": ac2_stop_total,
        "ac2_stopping_by_market": stop_telemetry_by_mkt,
        "ac2_rmb_replacement_telemetry": {
            "enabled": bool(l_sum["w4_rmb_replacement_enabled"]),
            "evals": int(l_sum["w4_rmb_replacement_evals"]),
            "triggered_count": int(l_sum["w4_rmb_replacement_triggered_count"]),
            "executed_count": int(l_sum["w4_rmb_replacement_executed_count"]),
            "blocked_limit_lock_count": int(l_sum["w4_rmb_replacement_blocked_limit_lock_count"]),
            "rejected_hysteresis_count": int(l_sum["w4_rmb_replacement_rejected_hysteresis_count"]),
        },
        "ac3_q_star_telemetry": ac3_q_total,
        "signals_total": len(all_signals),
        "all_signals": all_signals,
        "all_close_marks": all_close_marks,
        "all_turnover_3m": all_turnover_3m,
        "all_vol_bp": all_vol_bp,
        "all_depth_rmb": all_depth_rmb,
        "all_code_market": all_code_market,
        "all_code_boards": all_code_boards,
        "all_code_beta20": all_code_beta20,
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


_DEADBAND_WORKER_CTX: dict[str, Any] = {}


def _init_deadband_worker(ctx: dict[str, Any]) -> None:
    global _DEADBAND_WORKER_CTX
    _DEADBAND_WORKER_CTX = ctx


def _eval_deadband_candidate(ctx: Mapping[str, Any], idx: int, db_f: float) -> tuple[int, dict[str, Any]]:
    from research.t0_relay_ledger.portfolio_templates import CapitalStructureConfig

    warmup_dates = ctx["warmup_dates"]
    cfg = CapitalStructureConfig.dynamic_futures_etf_hedge(dynamic_hedge_min_deadband_rmb=float(db_f))
    tpl = build_portfolio_template(
        slice_name=str(ctx["s_name"]),
        cash_regime=cfg.name,
        as_of_date=warmup_dates[0],
        weights=ctx["s_w"],
        prev_close_prices=ctx["init_px"],
        constituent_meta=ctx["code_meta"],
        futures_marks=ctx["init_fut"],
        capital_config=cfg,
    )
    ld = tpl.make_ledger()
    res = ld.run_signal_stream(
        trading_dates=warmup_dates,
        signals=ctx["s_sigs"],
        daily_close_marks=ctx["close_marks"],
        daily_limit_ups=ctx["daily_lu"],
        daily_limit_downs=ctx["daily_ld"],
        daily_futures_marks=ctx["daily_fut_marks"],
        daily_spot_index_marks=ctx["spot_idx_marks"],
        initial_spot_index_marks=ctx["init_spot"],
        intraday_futures_marks=ctx["intraday_fut_marks"],
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=float(ctx["switch_hysteresis_rmb"]),
    )
    sm = res["summary"]
    return idx, {
        "dynamic_hedge_min_deadband_rmb": float(db_f),
        "pure_t0_net_bp": float(sm["pure_t0_net_bp"]),
        "dynamic_hedge_trades_count": int(sm["dynamic_hedge_trades_count"]),
        "dynamic_hedge_deadband_skips": int(sm["dynamic_hedge_deadband_skips"]),
        "dynamic_hedge_fees_rmb": float(sm["dynamic_hedge_fees_rmb"]),
        "max_conservation_err_rmb": float(sm["max_conservation_err_rmb"]),
    }


def _run_deadband_candidate_task(task: tuple[int, float]) -> tuple[int, dict[str, Any]]:
    idx, db_f = task
    return _eval_deadband_candidate(_DEADBAND_WORKER_CTX, idx, db_f)


def _lock_arch4_deadband_on_warmup(
    *,
    warmup_dates: Sequence[str],
    code_meta: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    signals: Sequence[CandidateSignal],
    close_marks: Mapping[str, Mapping[str, float]],
    daily_lu: Mapping[str, Mapping[str, float]],
    daily_ld: Mapping[str, Mapping[str, float]],
    daily_fut_marks: Mapping[str, Mapping[str, float]] | None,
    spot_idx_marks: Mapping[str, Mapping[str, float]] | None,
    intraday_fut_marks: Mapping[tuple[str, int], Mapping[str, float]] | None,
    switch_hysteresis_rmb: float,
    candidates_rmb: Sequence[float] = DEFAULT_DEADBAND_CANDIDATES_RMB,
    max_workers: int = 1,
) -> dict[str, Any]:
    """在 117 日预热期（<= 2024-06-28, 0 OOF）按 pure_t0_net_bp 唯一锁定 ARCH4 动态对冲最小死区。"""
    s_name = "CSI1800" if "CSI1800" in slice_weights else next(iter(slice_weights))
    s_w = slice_weights[s_name]
    s_codes = set(s_w)
    s_sigs = [s for s in signals if s.code in s_codes]
    init_px = {str(c): float(info["init_px"]) for c, info in code_meta.items()}
    init_fut = dict(daily_fut_marks[warmup_dates[0]]) if (daily_fut_marks and warmup_dates[0] in daily_fut_marks) else {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}
    init_spot = dict(spot_idx_marks[warmup_dates[0]]) if (spot_idx_marks and warmup_dates[0] in spot_idx_marks) else None

    ctx: dict[str, Any] = {
        "warmup_dates": list(warmup_dates),
        "s_name": s_name,
        "s_w": s_w,
        "s_sigs": s_sigs,
        "init_px": init_px,
        "code_meta": code_meta,
        "init_fut": init_fut,
        "close_marks": close_marks,
        "daily_lu": daily_lu,
        "daily_ld": daily_ld,
        "daily_fut_marks": daily_fut_marks,
        "spot_idx_marks": spot_idx_marks,
        "init_spot": init_spot,
        "intraday_fut_marks": intraday_fut_marks,
        "switch_hysteresis_rmb": float(switch_hysteresis_rmb),
    }
    tasks = [(i, float(db)) for i, db in enumerate(candidates_rmb)]
    if int(max_workers) > 1 and len(tasks) > 1:
        eff_dw = min(4, max(1, int(max_workers)), len(tasks))
        mp_ctx = get_safe_fold_mp_context()
        with ProcessPoolExecutor(
            max_workers=eff_dw,
            mp_context=mp_ctx,
            initializer=_init_deadband_worker,
            initargs=(ctx,),
        ) as ex:
            results = list(ex.map(_run_deadband_candidate_task, tasks))
    else:
        results = [_eval_deadband_candidate(ctx, i, db_f) for i, db_f in tasks]

    results.sort(key=lambda r: r[0])
    rows: list[dict[str, Any]] = []
    best_row: dict[str, Any] | None = None
    for _i, row in results:
        rows.append(row)
        if best_row is None or (
            row["pure_t0_net_bp"] > best_row["pure_t0_net_bp"] + 1e-12
            or (
                abs(row["pure_t0_net_bp"] - best_row["pure_t0_net_bp"]) <= 1e-12
                and row["dynamic_hedge_fees_rmb"] < best_row["dynamic_hedge_fees_rmb"]
            )
        ):
            best_row = row
    assert best_row is not None
    return {
        "slice_used": s_name,
        "metric_solely_bound": "pure_t0_net_bp",
        "locked_deadband_rmb": float(best_row["dynamic_hedge_min_deadband_rmb"]),
        "candidates": rows,
    }


def _compute_w4_regime_breakdown(
    dates: Sequence[str],
    arms: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """按 6 段 MARKET_REGIMES_308D 拆解全部臂（W4-P19：显式包含 PURE_SPOT_100_0！）。"""
    out: dict[str, dict[str, Any]] = {}
    covered = 0
    for reg_name, d_lo, d_hi in MARKET_REGIMES_308D:
        idxs = [i for i, d in enumerate(dates) if d_lo <= d <= d_hi]
        if not idxs:
            continue
        covered += len(idxs)
        arm_reg: dict[str, Any] = {}
        for arm_key, arm in arms.items():
            p_arr = [float(arm["daily_pure_t0_net_bp"][i]) for i in idxs]
            f_arr = [float(arm["daily_four_col_excess_net_bp"][i]) for i in idxs]
            b_arr = [float(arm["daily_futures_overlay_basis_bp"][i]) for i in idxs]
            h_arr = [float(arm["daily_dynamic_hedge_net_bp"][i]) for i in idxs]
            m_arr = [float(arm["daily_margin_interest_bp"][i]) for i in idxs]
            t_arr = [float(arm["daily_total_pnl_bp"][i]) for i in idxs]
            arm_reg[arm_key] = {
                "n_days": len(idxs),
                "mean_pure_t0_net_bp": float(np.mean(p_arr)),
                "sum_pure_t0_net_bp": float(np.sum(p_arr)),
                "mean_four_col_excess_net_bp": float(np.mean(f_arr)),
                "sum_futures_overlay_basis_bp": float(np.sum(b_arr)),
                "sum_dynamic_hedge_net_bp": float(np.sum(h_arr)),
                "sum_margin_interest_bp": float(np.sum(m_arr)),
                "sum_total_pnl_bp": float(np.sum(t_arr)),
                "max_dd_pure_t0_bp": _max_drawdown_bp(p_arr),
            }
        out[reg_name] = {
            "start_date": d_lo,
            "end_date": d_hi,
            "n_days": len(idxs),
            "arms": arm_reg,
        }
    if covered != len(dates):
        raise RuntimeError(f"市场体制分段未完全覆盖 OOF 日期: covered={covered} != {len(dates)}")
    return out


def _enrich_w4_arm_metrics(arm: Mapping[str, Any], n_days: int) -> dict[str, Any]:
    """扩展波次 3 指标汇总，强制序列化 W4-P19 全字段与 308 日 daily_pure_t0_net_bp。"""
    base = _enrich_arm_metrics(arm, n_days)
    sm = arm["summary"]
    base.update({
        "sellable_inventory_insufficiency_rate": float(sm.get("sellable_inventory_insufficiency_rate", 0.0)),
        "inventory_insufficient_rejects": int(sm.get("inventory_insufficient_rejects", 0)),
        "cash_insufficient_rejects": int(sm.get("cash_insufficient_rejects", 0)),
        "odd_lot_residual_shares": int(sm.get("odd_lot_residual_shares", 0)),
        "w4_rmb_replacement_enabled": bool(sm.get("w4_rmb_replacement_enabled", False)),
        "w4_rmb_replacement_evals": int(sm.get("w4_rmb_replacement_evals", 0)),
        "w4_rmb_replacement_triggered_count": int(sm.get("w4_rmb_replacement_triggered_count", 0)),
        "w4_rmb_replacement_executed_count": int(sm.get("w4_rmb_replacement_executed_count", 0)),
        "w4_rmb_replacement_blocked_limit_lock_count": int(sm.get("w4_rmb_replacement_blocked_limit_lock_count", 0)),
        "w4_rmb_replacement_rejected_hysteresis_count": int(sm.get("w4_rmb_replacement_rejected_hysteresis_count", 0)),
        "marginal_t0_capacity_bp_per_rmb_summary": sm.get("marginal_t0_capacity_bp_per_rmb_summary", {"count": 0, "p50": 0.0, "p90": 0.0, "mean": 0.0}),
        "daily_pure_t0_net_bp": [float(x) for x in arm["daily_pure_t0_net_bp"]],
    })
    return base


def _apply_w4_p16_xshg_ruler_to_wave3_signals(
    w3_signals: Sequence[CandidateSignal],
    *,
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    r7_mb: Mapping[str, Mapping[str, Any]],
) -> list[CandidateSignal]:
    """将冻结波次 3 60m 信号流中的沪市入场成交价切换为 W4-P16 保守事后时延尺（ex-fee）。"""
    out: list[CandidateSignal] = []
    for sig in w3_signals:
        if sig.market != "XSHG":
            out.append(sig)
            continue
        ref_px = float(sig.ref_price if sig.ref_price is not None else sig.entry_exec_px or 10.0)
        in_prev = float(sig.entry_exec_px if sig.entry_exec_px is not None else ref_px)
        half_sp = max(0.0, abs(in_prev - ref_px))
        pb = max(0.01, ref_px - half_sp)
        pa_q = max(pb, ref_px + half_sp)
        lu = float(daily_limit_ups.get(sig.date, {}).get(sig.code, ref_px * (1.20 if sig.board in ("688", "300") else 1.10)))
        ld = float(daily_limit_downs.get(sig.date, {}).get(sig.code, ref_px * (0.80 if sig.board in ("688", "300") else 0.90)))
        new_in_px, _ = compute_xshg_conservative_entry_px(
            board=sig.board, side=sig.side, pre_bid1=pb, pre_ask1=pa_q,
            entry_1m_vwap=in_prev, limit_down_px=ld, limit_up_px=lu, r7_by_market_board=r7_mb,
        )
        # 取原尺与 W4-P16 更保守一侧（买入取较高、卖出取较低）
        eff_in_px = max(in_prev, new_in_px) if sig.side == "buy" else min(in_prev, new_in_px)
        eff_in_px = float(min(lu, max(ld, eff_in_px)))
        d_sig = asdict(sig)
        d_sig["entry_exec_px"] = eff_in_px
        out.append(CandidateSignal(**d_sig))
    return out


def _run_standalone_market_w4_hac(
    *,
    market_tag: str,
    dates: Sequence[str],
    signals: Sequence[CandidateSignal],
    universe: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    daily_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    daily_futures_marks: Mapping[str, Mapping[str, float]] | None,
    daily_spot_index_marks: Mapping[str, Mapping[str, float]] | None,
    intraday_futures_marks: Mapping[tuple[str, int], Mapping[str, float]] | None,
    switch_hysteresis_rmb: float = 50.0,
) -> dict[str, Any]:
    """单市场（XSHE 或 XSHG）独立波次 4 连续化 308d OOF HAC，供 TrialLedger 原子递增（8->9, 3->4）。"""
    mkt_sigs = [s for s in signals if s.market == market_tag]
    mkt_codes = sorted({
        c
        for s_n in ("CSI300", "CSI500", "CSI1000", "CSI2000")
        for c in slice_weights.get(s_n, {})
        if universe.get(c, {}).get("market") == market_tag
    })
    if not mkt_codes:
        hac = _summarize_daily_series_hac(dates, [0.0] * len(dates))
        return {
            "market": market_tag,
            "n_codes": 0,
            "n_signals": len(mkt_sigs),
            "filled_entries": 0,
            "pure_t0_net_bp_total": 0.0,
            "max_conservation_err_rmb": 0.0,
            "four_column_reconciliation_err_rmb": 0.0,
            "hac": hac,
            "neutral_hac_for_ledger": {
                "n_days": int(hac["n_days"]),
                "mean_delta_bp": float(hac["mean_bp"]),
                "se_bp": float(hac["se_bp"]),
                "t_stat": hac["t_stat"],
                "ci95_low_bp": float(hac["ci95_low_bp"]),
                "ci95_high_bp": float(hac["ci95_high_bp"]),
            },
        }
    w = 1.0 / float(len(mkt_codes))
    w_map = {c: w for c in mkt_codes}
    init_px = {c: float(universe[c]["init_px"]) for c in mkt_codes if c in universe}
    init_fut = dict(daily_futures_marks[dates[0]]) if (daily_futures_marks and dates[0] in daily_futures_marks) else {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}
    tpl = build_portfolio_template(
        slice_name="CSI1800",
        cash_regime="PURE_SPOT_95_5",
        as_of_date=dates[0],
        weights=w_map,
        prev_close_prices=init_px,
        constituent_meta=universe,
        futures_marks=init_fut,
    )
    ld = tpl.make_ledger(charge_full_unpaid_margin_interest=True)
    res = ld.run_signal_stream(
        trading_dates=dates,
        signals=mkt_sigs,
        daily_close_marks=daily_close_marks,
        daily_limit_ups=daily_limit_ups,
        daily_limit_downs=daily_limit_downs,
        daily_futures_marks=daily_futures_marks,
        daily_spot_index_marks=daily_spot_index_marks,
        intraday_futures_marks=intraday_futures_marks,
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=switch_hysteresis_rmb,
    )
    series_bp = [float(r["day_pure_t0_net_bp"]) for r in res["daily_records"]]
    hac = _summarize_daily_series_hac(dates, series_bp)
    sm = res["summary"]
    return {
        "market": market_tag,
        "n_codes": len(mkt_codes),
        "n_signals": len(mkt_sigs),
        "filled_entries": int(sm["filled_entries"]),
        "pure_t0_net_bp_total": float(sm["pure_t0_net_bp"]),
        "max_conservation_err_rmb": float(sm["max_conservation_err_rmb"]),
        "four_column_reconciliation_err_rmb": float(sm["four_column_reconciliation_err_rmb"]),
        "hac": hac,
        "neutral_hac_for_ledger": {
            "n_days": int(hac["n_days"]),
            "mean_delta_bp": float(hac["mean_bp"]),
            "se_bp": float(hac["se_bp"]),
            "t_stat": hac["t_stat"],
            "ci95_low_bp": float(hac["ci95_low_bp"]),
            "ci95_high_bp": float(hac["ci95_high_bp"]),
        },
    }


def _execute_step4b_joint_oof(
    *,
    inputs_dir: Path,
    out_dir: Path,
    eff_w: int,
    eff_tpw: int,
    git_revision: str,
    authorize_step4b_exam: bool,
    watch_max_hours: float | None,
    prefetch_workers: int,
    contract_receipt: Mapping[str, Any],
    w3_adm: Mapping[str, Sequence[str]] | None,
    r7_mb: Mapping[str, Mapping[str, Any]] | None,
    t0: float,
    step4b_deps: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """G5：完整受四道硬门保护的波次 4 308 日联合 OOF 终考流水线（含双尺波次 3 对拍与 W4-P13..P19）。"""
    # 前置门 1：显式终考授权
    if not authorize_step4b_exam:
        raise PermissionError(
            "Step 4.B 308d 联合 OOF 未获授权（缺少 --authorize-step4b-exam）；阶段 A 严禁运行 OOF"
        )
    # 前置门 2：远端 watch_max_hours 合规下界
    if watch_max_hours is None:
        raise ValueError(f"Step 4.B watch_max_hours 必须 >= {MIN_STEP4B_WATCH_MAX_HOURS}")
    validate_step4b_watch_max_hours(float(watch_max_hours), min_hours=MIN_STEP4B_WATCH_MAX_HOURS)
    # 前置门 3：阶段 A 预热就绪回执 + 117 日预热拐点锁定文件
    ready_p = out_dir / "wenjie_w4_phase_a_readiness_receipt.json"
    curves_p = out_dir / WARMUP_CURVES_FILENAME
    manifest_p = out_dir / "wenjie_w4_merged_feature_manifest.json"
    if not ready_p.is_file():
        raise FileNotFoundError(f"Step 4.B 缺少阶段 A 预热就绪回执: {ready_p}")
    ready_doc = json.loads(ready_p.read_text(encoding="utf-8"))
    if not ready_doc.get("passed", False) or int(ready_doc.get("oof_days_touched", -1)) != 0:
        raise ValueError("阶段 A 预热就绪回执未通过验收")
    if not curves_p.is_file():
        raise FileNotFoundError(f"Step 4.B 缺少 117 日预热拐点锁定文件: {curves_p}")
    curves_doc = json.loads(curves_p.read_text(encoding="utf-8"))
    if (
        not curves_doc.get("passed", False)
        or int(curves_doc.get("oof_days_touched", -1)) != 0
        or int(curves_doc.get("n_days", -1)) != 117
    ):
        raise ValueError("117 日预热拐点锁定文件未通过防火墙校验")
    # 前置门 4：TrialLedger 尚未递增（确保唯一一次 308d OOF）
    tl_xshe_out = out_dir / "trial_ledger_xshe_wave4.json"
    tl_xshg_out = out_dir / "trial_ledger_xshg_wave4.json"
    if tl_xshe_out.exists() or tl_xshg_out.exists():
        raise RuntimeError("Step 4.B TrialLedger 输出已存在；波次 4 308 日联合 OOF 严禁重复运行！")

    if w3_adm is None:
        w3_adm = _load_w3_admitted_cols(inputs_dir)
    if r7_mb is None:
        tb_doc = json.loads((inputs_dir / "asymmetric_exec_cost_table_warmup117d.json").read_text(encoding="utf-8"))
        r7_mb = tb_doc.get("r7_by_market_board", {})

    stop_cfg_raw = curves_doc.get("locked_stopping_and_replacement_config") or ready_doc.get("locked_stopping_and_replacement_config") or {}
    locked_stop_cfg = StoppingAndReplacementConfig(
        kappa=float(stop_cfg_raw.get("kappa", 0.75)),
        hysteresis_checks_m=int(stop_cfg_raw.get("hysteresis_checks_m", 2)),
        theta_hazard_escape=float(stop_cfg_raw.get("theta_hazard_escape", 0.15)),
        switch_hysteresis_rmb=float(stop_cfg_raw.get("switch_hysteresis_rmb", 50.0)),
    )
    locked_deadband = float(
        curves_doc.get(
            "locked_arch4_dynamic_hedge_min_deadband_rmb",
            ready_doc.get("locked_arch4_dynamic_hedge_min_deadband_rmb", 0.0),
        )
    )

    deps = step4b_deps or {}
    w3_summary_p = inputs_dir / "wave3_joint_oof_308d_summary.json"
    w3_summary_doc = json.loads(w3_summary_p.read_text(encoding="utf-8"))
    book_p = inputs_dir / "book.json"
    book_doc = json.loads(book_p.read_text(encoding="utf-8"))
    book_slice_model = deps.get("book_slice_model") or BookSliceImpactModel(book_doc)
    book_entry_model = deps.get("book_entry_model") or LegacyV2FlatTakerCostModel.from_book_json_path(book_p)
    cost_adapter = deps.get("cost_adapter") or TrackBConditionalCostAdapter.from_calibration_json(
        inputs_dir / "asymmetric_exec_cost_table_warmup117d.json",
        entry_cost_model=book_entry_model,
        enforce_warmup_firewall=True,
        warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )

    if "all_dates" in deps and "oof_dates" in deps:
        all_dates = list(deps["all_dates"])
        oof_dates = list(deps["oof_dates"])
        pit_members = deps["pit_members"]
        fut_bundle = deps["fut_bundle"]
        market_bundles = deps["market_bundles"]
        s3 = deps.get("s3")
        catalog = deps.get("catalog")
        manifest_doc = deps.get("merged_feature_manifest") or (json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.is_file() else None)
        registry = deps.get("registry")
        w3_signal_gen_fn = deps.get("w3_signal_gen_fn") or generate_market_signals_for_schedule
        w4_market_runner_fn = deps.get("w4_market_runner_fn") or _run_market_wave4_engine
        attach_fn = deps.get("attach_fn") or attach_wave4_track2_features_to_panel
        expected_w3_oof_days = int(deps.get("expected_w3_oof_days", 308))
        enforce_w3_parity = bool(deps.get("enforce_w3_parity", True))
        ensemble_specs_use = tuple(deps.get("ensemble_specs", DEFAULT_ENSEMBLE_SPECS))
    else:
        s3 = LargeObjectNativeS3("wenjie", max_bytes=256 * 1024 * 1024)
        catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
        all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
        oof_dates = [d for d in all_dates if OOF_START_DATE <= d <= DEV_MAX_DATE]
        if len(oof_dates) != 308:
            raise RuntimeError(f"wenjie 真实 OOF 日历日数异常: {len(oof_dates)} != 308")
        if not manifest_p.is_file():
            raise FileNotFoundError(f"Step 4.B 缺少合并特征清单: {manifest_p}")
        manifest_doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        if not manifest_doc.get("w4_p11_all_7_passed_both_markets", False):
            raise ValueError("wenjie_w4_merged_feature_manifest.json 未通过 W4-P11 七重断言")
        unlock_map, _ = load_authoritative_unlock_manifest(
            inputs_dir / "column_unlock_manifest.json",
            expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
        )
        registry = build_authoritative_plugin_registry(unlock_map, strict=True)
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=DEV_MAX_DATE)
        fut_bundle = load_dominant_futures_and_intraday(
            s3=s3, catalog=catalog, cache_dir=out_dir / "cache_step4b", dates=all_dates, max_date=DEV_MAX_DATE,
        )
        market_bundles = None
        w3_signal_gen_fn = generate_market_signals_for_schedule
        w4_market_runner_fn = _run_market_wave4_engine
        attach_fn = attach_wave4_track2_features_to_panel
        expected_w3_oof_days = 308
        enforce_w3_parity = True
        ensemble_specs_use = DEFAULT_ENSEMBLE_SPECS

    oof_fold_starts = _monthly_fold_starts(all_dates, oof_dates[0], oof_dates[-1])
    eval_set = set(oof_dates)
    ckpt_dir = out_dir / "ckpt_step4b"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    w3_sigs_orig: list[CandidateSignal] = []
    w3_sigs_p16: list[CandidateSignal] = []
    w4_sigs: list[CandidateSignal] = []
    w4_fold_audits: list[dict[str, Any]] = []
    w4_pkl_paths: list[Path] = []
    attach_audits: dict[str, Any] = {}
    km_audits_by_mkt: dict[str, Any] = {}
    stop_telemetry_by_mkt: dict[str, Any] = {}
    close_marks: dict[str, dict[str, float]] = {}
    turnover_3m: dict[str, dict[str, float]] = {}
    vol_bp: dict[str, dict[str, float]] = {}
    depth_rmb: dict[str, dict[str, float]] = {}
    code_market_map: dict[str, str] = {}
    code_board_map: dict[str, str] = {}
    code_beta20_map: dict[str, float] = {}
    total_ds_reused = 0
    marg_cap_all: list[float] = []

    for mkt, load_hs in (("XSHE", _XSHE_LOAD_HORIZONS), ("XSHG", _XSHG_LOAD_HORIZONS)):
        if market_bundles is not None:
            bundle = market_bundles[mkt]
        else:
            bundle = load_market_panel_compact(
                market=mkt,
                dates=all_dates,
                admitted_track_a_cols=w3_adm[mkt],
                registry=registry,
                s3=s3,
                catalog=catalog,
                horizons=load_hs,
                prefetch_workers=min(4, max(1, eff_w)),
                spot_check_minute_align=True,
                x_shm_pool=None,
            )
        _merge_market_dicts(close_marks, bundle.daily_close_marks)
        _merge_market_dicts(turnover_3m, bundle.daily_turnover_3m)
        _merge_market_dicts(vol_bp, bundle.daily_vol_bp)
        _merge_market_dicts(depth_rmb, bundle.daily_depth_proxy_rmb)
        for ci, c_s in enumerate(bundle.codes_vocab):
            code_market_map[c_s] = mkt
            code_board_map[c_s] = infer_board(c_s)
            mc = bundle.code_id == ci
            if np.any(mc):
                bv = float(np.nanmedian(bundle.beta_20d_mkt[mc]))
                code_beta20_map[c_s] = bv if math.isfinite(bv) else 1.0

        tmp_lu, tmp_ld = build_daily_limit_maps(
            dates=bundle.dates,
            combined_close_marks=bundle.daily_close_marks,
            code_meta={c: {"board": code_board_map[c]} for c in bundle.codes_vocab},
        )

        # (1) 附加波次 4 特征前，复用内存中同一 bundle 运行冻结波次 3 60m 信号流（原尺 + W4-P16 保守尺）
        w3_m_sigs, _w3_aud = w3_signal_gen_fn(
            bundle=bundle,
            horizon=PRIMARY_SELECTION_HORIZON,
            fold_first_dates=oof_fold_starts,
            eval_dates_filter=eval_set,
            phase1_warmup_only=False,
            registry=registry,
            cost_adapter=cost_adapter,
            book_entry_model=book_entry_model,
            pit_members=pit_members,
            intraday_1m_series=fut_bundle["intraday_1m_series"],
            combined_close_marks=bundle.daily_close_marks,
            daily_limit_ups=tmp_lu,
            daily_limit_downs=tmp_ld,
            workers=eff_w,
            threads_per_worker=eff_tpw,
        )
        w3_sigs_orig.extend(w3_m_sigs)
        w3_sigs_p16.extend(
            _apply_w4_p16_xshg_ruler_to_wave3_signals(
                w3_m_sigs, daily_limit_ups=tmp_lu, daily_limit_downs=tmp_ld, r7_mb=r7_mb,
            )
        )

        # (2) 原地挂载波次 4 特征 + Barra17 + 沪市去重后 257 列 SSE340
        w4_att = attach_fn(
            bundle,
            s3=s3,
            catalog=catalog,
            max_date=DEV_MAX_DATE,
            merged_feature_manifest=manifest_doc,
            attach_barra17=True,
            attach_sse340=(mkt == "XSHG"),
            keep_existing_base_causal_cols=True,
            prefetch_workers=prefetch_workers,
        )
        attach_audits[mkt] = w4_att

        # (3) 运行波次 4 15 月度扩展折（100% 全量 idx_test，逐折写 .pkl）
        m_res = w4_market_runner_fn(
            mkt=mkt,
            bundle=bundle,
            fold_starts=oof_fold_starts,
            eval_dates_set=eval_set,
            stage="step4-b-joint-oof",
            r7_mb=r7_mb,
            pit_members=pit_members,
            book_model=book_slice_model,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            ckpt_dir=ckpt_dir,
            ensemble_specs=ensemble_specs_use,
            stopping_cfg=locked_stop_cfg,
            phi_val=DEFAULT_PHI_SYNTHETIC,
            max_core_rows=300_000,
            max_val_rows=150_000,
            max_test_rows=None,
            max_signals_per_fold=None,
        )
        w4_sigs.extend(m_res["signals"])
        w4_fold_audits.extend(m_res["fold_audits"])
        w4_pkl_paths.extend(m_res["pkl_paths"])
        total_ds_reused += int(m_res["dataset_reused_total"])
        km_audits_by_mkt[mkt] = m_res["km_audit"]
        stop_telemetry_by_mkt[mkt] = m_res["stop_and_q_telemetry"]
        marg_cap_all.extend(m_res["marginal_cap_samples"])
        del bundle, tmp_lu, tmp_ld, m_res
        gc.collect()
        _malloc_trim_os()

    # 构建全市场 7 大切片权重与连续现货指数基准
    code_meta, slice_weights, daily_lu, daily_ld = _build_universe_and_reference(
        all_dates=all_dates,
        eval_first_date=oof_dates[0],
        close_marks=close_marks,
        turnover_3m=turnover_3m,
        vol_bp=vol_bp,
        depth_rmb=depth_rmb,
        pit_members=pit_members,
        code_market_map=code_market_map,
        code_board_map=code_board_map,
        code_beta20_map=code_beta20_map,
    )
    spot_idx_marks = compute_chained_spot_index_marks(
        dates=all_dates, combined_close_marks=close_marks, pit_members=pit_members,
    )
    daily_fut_marks = fut_bundle["daily_futures_marks"]
    intraday_fut_marks = fut_bundle["intraday_futures_marks"]

    slices_use = tuple(deps.get("slices", MANDATORY_PORTFOLIO_SLICES))
    w3_knees = w3_summary_doc.get("locked_knees_used")
    mat_w3_orig = run_formal_oof_evaluation_matrix(
        dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w3_sigs_orig,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks, locked_knees_by_slice=w3_knees,
        slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
        target_ticket_rmb=30_000.0, min_notional_mode="sliced_20k_30k",
        enable_w4_rmb_replacement=False,
        expected_post_xshe_trials=8, expected_post_xshg_trials=3,
    )
    mat_w3_p16 = run_formal_oof_evaluation_matrix(
        dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w3_sigs_p16,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks, locked_knees_by_slice=w3_knees,
        slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
        target_ticket_rmb=30_000.0, min_notional_mode="sliced_20k_30k",
        enable_w4_rmb_replacement=False,
        expected_post_xshe_trials=8, expected_post_xshg_trials=3,
    )
    mat_w4 = run_formal_oof_evaluation_matrix(
        dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w4_sigs,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks, warmup_curves_receipt=curves_doc,
        slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
        dynamic_hedge_min_deadband_rmb=locked_deadband,
        expected_post_xshe_trials=9, expected_post_xshg_trials=4,
    )

    # 核验波次 3 原尺重放均值与冻结 wave3_joint_oof_308d_summary.json 一致性 (< 1e-4 bp)
    w3_ref_arms = w3_summary_doc.get("arms", {})
    w3_parity_diffs: dict[str, float] = {}
    for ak, a_doc in mat_w3_orig["arms"].items():
        if ak in w3_ref_arms:
            got_m = float(np.mean(a_doc["daily_pure_t0_net_bp"]))
            ref_m = float(w3_ref_arms[ak].get("daily_mean_pure_t0_net_bp", 0.0))
            w3_parity_diffs[ak] = abs(got_m - ref_m)
    max_w3_parity_err_bp = max(w3_parity_diffs.values()) if w3_parity_diffs else 0.0
    if enforce_w3_parity and w3_parity_diffs and max_w3_parity_err_bp >= 1e-4:
        raise RuntimeError(
            f"冻结波次 3 原尺重放均值偏离 summary.json >= 1e-4 bp: max_diff={max_w3_parity_err_bp:.6e}"
        )

    # 双口径 paired_daily_hac 与 W4-P13 跨假设族不重置熔断判定（严格 pure_t0_net_bp）
    w4_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w4["arms"].items()}
    w3_orig_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w3_orig["arms"].items()}
    w3_p16_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w3_p16["arms"].items()}

    replayer_orig = replay_frozen_wave3_60m_baseline(
        dry_run=False,
        wave3_summary_path=w3_summary_p,
        expected_oof_days=expected_w3_oof_days,
        authorize_step4b_exam=True,
        dates=oof_dates,
        wave4_pure_t0_daily_bp_by_arm=w4_daily_by_arm,
        wave3_pure_t0_daily_bp_by_arm=w3_orig_daily_by_arm,
        global_consecutive_nonpositive_entering=ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    )
    replayer_p16 = replay_frozen_wave3_60m_baseline(
        dry_run=False,
        wave3_summary_path=w3_summary_p,
        expected_oof_days=expected_w3_oof_days,
        authorize_step4b_exam=True,
        dates=oof_dates,
        wave4_pure_t0_daily_bp_by_arm=w4_daily_by_arm,
        wave3_pure_t0_daily_bp_by_arm=w3_p16_daily_by_arm,
        global_consecutive_nonpositive_entering=ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    )

    # 双市独立 standalone_market_oof HAC 与 TrialLedger 原子递增（XSHE 8->9, XSHG 3->4）
    standalone_xshe = _run_standalone_market_w4_hac(
        market_tag="XSHE", dates=oof_dates, signals=w4_sigs, universe=code_meta,
        slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=daily_lu,
        daily_limit_downs=daily_ld, daily_futures_marks=daily_fut_marks,
        daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
        switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
    )
    standalone_xshg = _run_standalone_market_w4_hac(
        market_tag="XSHG", dates=oof_dates, signals=w4_sigs, universe=code_meta,
        slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=daily_lu,
        daily_limit_downs=daily_ld, daily_futures_marks=daily_fut_marks,
        daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
        switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
    )
    shutil.copy2(inputs_dir / "trial_ledger_xshe_wave3.json", tl_xshe_out)
    shutil.copy2(inputs_dir / "trial_ledger_xshg_wave3.json", tl_xshg_out)
    tl_res = record_wave3_joint_oof_trial_ledgers(
        xshe_ledger_path=tl_xshe_out,
        xshg_ledger_path=tl_xshg_out,
        wave_id="t0_wave4_joint_oof_308d_continuous",
        hypothesis_family="wave4_continuous_anti_cage",
        oof_dates=oof_dates,
        xshe_neutral_hac=standalone_xshe["neutral_hac_for_ledger"],
        xshg_neutral_hac=standalone_xshg["neutral_hac_for_ledger"],
        primary_horizon=PRIMARY_SELECTION_HORIZON,
        expected_pre_xshe=8,
        expected_pre_xshg=3,
        dry_run=False,
    )

    p14_summary = aggregate_w4_p14_fold_audits(w4_fold_audits)
    ckpt_manifest_p = ckpt_dir / "checkpoint_manifest.json"
    ckpt_manifest = write_checkpoint_manifest(
        ckpt_manifest_p,
        git_revision=git_revision,
        config_obj={
            "stage": "step4-b-joint-oof",
            "oof_dates": [oof_dates[0], oof_dates[-1], len(oof_dates)],
            "fold_starts": oof_fold_starts,
            "w": eff_w,
            "tpw": eff_tpw,
            "locked_deadband_rmb": locked_deadband,
            "locked_stopping_cfg": asdict(locked_stop_cfg),
        },
        pkl_paths=w4_pkl_paths,
        stage="step4-b-joint-oof",
    )
    ckpt_verify = verify_checkpoint_manifest(
        ckpt_manifest_p, pkl_dir=ckpt_dir, expected_git_revision=git_revision,
    )
    ckpt_out_sha = _write_clean_json(out_dir / "wave4_joint_oof_checkpoint_manifest.json", ckpt_manifest)

    regime_breakdown = _compute_w4_regime_breakdown(oof_dates, mat_w4["arms"])
    arms_enriched = {k: _enrich_w4_arm_metrics(v, len(oof_dates)) for k, v in mat_w4["arms"].items()}
    summary_308d: dict[str, Any] = {
        "schema": "t0fp.wave4.joint_oof_308d_summary.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "n_oof_days": len(oof_dates),
        "metric_solely_bound": "pure_t0_net_bp",
        "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
        "database_queries": 0,
        "s3fs_used": False,
        "oof_days_touched": len(oof_dates),
        "locked_knees_used": mat_w4["locked_knees_used"],
        "locked_stopping_and_replacement_config": asdict(locked_stop_cfg),
        "locked_arch4_dynamic_hedge_min_deadband_rmb": locked_deadband,
        "arm_names": mat_w4["arm_names"],
        "total_arms": int(mat_w4["total_arms"]),
        "total_signals_w4": len(w4_sigs),
        "total_signals_w3_orig": len(w3_sigs_orig),
        "total_signals_w3_p16": len(w3_sigs_p16),
        "wave3_orig_parity_max_diff_bp": float(max_w3_parity_err_bp),
        "w4_p13_dual_ruler_comparison": {
            "original_wave3_ruler": replayer_orig,
            "w4_p16_conservative_xshg_ruler": replayer_p16,
        },
        "w4_p14_summary": p14_summary,
        "w4_p15_checkpoint_manifest_sha256": ckpt_out_sha,
        "w4_p15_checkpoint_verify": ckpt_verify,
        "attach_audits": attach_audits,
        "km_tail_loss_audit": km_audits_by_mkt,
        "ac2_stopping_by_market": stop_telemetry_by_mkt,
        "dataset_reused_total": int(total_ds_reused),
        "max_conservation_err_rmb": float(mat_w4["max_conservation_err_rmb"]),
        "max_four_col_reconciliation_err_rmb": float(mat_w4["max_four_col_reconciliation_err_rmb"]),
        "arms": arms_enriched,
        "statistics": mat_w4["statistics"],
        "market_regime_breakdown": regime_breakdown,
        "standalone_market_oof": {
            "XSHE": standalone_xshe,
            "XSHG": standalone_xshg,
        },
        "trial_ledger_update": tl_res,
        "wall_seconds": round(time.monotonic() - t0, 3),
        "peak_rss_gib": round(_peak_rss_gib(), 3),
    }
    _write_clean_json(out_dir / "wave4_joint_oof_308d_summary.json", summary_308d)

    readiness_exam: dict[str, Any] = {
        "schema": "t0fp.wave4.joint_oof_readiness_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "status": "evidence_delivered_pending_owner_and_opus_audit",
        "contract_check": contract_receipt,
        "oof_n_days": len(oof_dates),
        "database_queries": 0,
        "s3fs_used": False,
        "metric_solely_bound": "pure_t0_net_bp",
        "wave3_orig_parity_max_diff_bp": float(max_w3_parity_err_bp),
        "w4_p14_passed": bool(p14_summary["passed"]),
        "w4_p15_checkpoint_verified": bool(ckpt_verify["verified"]),
        "max_conservation_err_rmb": float(mat_w4["max_conservation_err_rmb"]),
        "max_four_col_reconciliation_err_rmb": float(mat_w4["max_four_col_reconciliation_err_rmb"]),
        "trial_counts_pre": {"XSHE": 8, "XSHG": 3},
        "trial_counts_post": tl_res["post_trial_counts"],
        "w4_p13_stagnation_breaker_orig": bool(replayer_orig["stagnation_gate"]["stagnation_circuit_breaker"]),
        "w4_p13_stagnation_breaker_p16": bool(replayer_p16["stagnation_gate"]["stagnation_circuit_breaker"]),
        "passed": bool(
            mat_w4["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
            and mat_w4["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
            and p14_summary["passed"]
            and ckpt_verify["verified"]
            and tl_res["post_trial_counts"] == {"XSHE": 9, "XSHG": 4}
        ),
    }
    _write_clean_json(out_dir / "wave4_joint_oof_readiness_receipt.json", readiness_exam)

    sum_files = [
        "wenjie_w4_merged_feature_manifest.json",
        WARMUP_CURVES_FILENAME,
        "wave4_joint_oof_checkpoint_manifest.json",
        "wave4_joint_oof_308d_summary.json",
        "trial_ledger_xshe_wave4.json",
        "trial_ledger_xshg_wave4.json",
        "wave4_joint_oof_readiness_receipt.json",
    ]
    lines = [f"{file_sha256(out_dir / fn)}  {fn}" for fn in sum_files if (out_dir / fn).is_file()]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return readiness_exam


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
    step4b_deps: Mapping[str, Any] | None = None,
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
        return _execute_step4b_joint_oof(
            inputs_dir=inputs_dir,
            out_dir=out_dir,
            eff_w=eff_w,
            eff_tpw=eff_tpw,
            git_revision=git_revision,
            authorize_step4b_exam=authorize_step4b_exam,
            watch_max_hours=watch_max_hours,
            prefetch_workers=prefetch_workers,
            contract_receipt=contract_receipt,
            w3_adm=None,
            r7_mb=None,
            t0=t0,
            step4b_deps=step4b_deps,
        )

    w3_adm = _load_w3_admitted_cols(inputs_dir)
    tb_doc = json.loads((inputs_dir / "asymmetric_exec_cost_table_warmup117d.json").read_text(encoding="utf-8"))
    r7_mb = tb_doc.get("r7_by_market_board", {})

    book_doc = json.loads((inputs_dir / "book.json").read_text(encoding="utf-8"))
    book_slice_model = BookSliceImpactModel(book_doc)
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
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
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
            merged_feature_manifest=manifest,
            pit_members=pit_members,
            book_model=book_slice_model,
            max_core_rows=80_000,
            max_val_rows=40_000,
            max_test_rows=None,
            max_signals_per_fold=None,
            prefetch_workers=prefetch_workers,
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
        proj_117d_s = (
            mount_s * (117.0 / float(len(gate_days)))
            + float(eng_res["load_total_seconds"]) * (117.0 / float(len(load_days)))
            + sum(eng_res["fit_seconds_by_market"].values()) * 4.0
            + float(eng_res["ledger_replay_seconds"]) * 10.0
        )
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
            "idx_test_downsampled": False,
            "max_signals_per_fold": None,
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
            "attach_audits": eng_res["attach_audits"],
            "km_tail_loss_audit": eng_res["km_tail_loss_audit"],
            "ac2_stopping_telemetry": eng_res["ac2_stopping_telemetry"],
            "ac2_rmb_replacement_telemetry": eng_res["ac2_rmb_replacement_telemetry"],
            "ac3_q_star_telemetry": eng_res["ac3_q_star_telemetry"],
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
                and proj_117d_s <= 1800.0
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
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
        fut_bundle = load_dominant_futures_and_intraday(
            s3=s3, catalog=catalog, cache_dir=out_dir / "cache_phase_a", dates=warmup_all, max_date=WARMUP_CUTOFF_DATE,
        )
        fold_starts = _biweekly_warmup_fold_starts(warmup_all, seed_days=35, step_days=20)
        locked_stop_cfg = StoppingAndReplacementConfig()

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
            merged_feature_manifest=manifest,
            pit_members=pit_members,
            book_model=book_slice_model,
            stopping_cfg=locked_stop_cfg,
            max_core_rows=100_000,
            max_val_rows=50_000,
            max_test_rows=None,
            max_signals_per_fold=None,
            prefetch_workers=prefetch_workers,
        )
        eng_s = time.monotonic() - t_eng0

        # G5：在 117 日预热期（<= 2024-06-28, 0 OOF）唯一按 pure_t0_net_bp 锁定 7 切片资金拐点与 ARCH4 死区
        t_cur0 = time.monotonic()
        code_meta, slice_weights, daily_lu, daily_ld = _build_universe_and_reference(
            all_dates=warmup_all,
            eval_first_date=warmup_all[0],
            close_marks=eng_res["all_close_marks"],
            turnover_3m=eng_res["all_turnover_3m"],
            vol_bp=eng_res["all_vol_bp"],
            depth_rmb=eng_res["all_depth_rmb"],
            pit_members=pit_members,
            code_market_map=eng_res["all_code_market"],
            code_board_map=eng_res["all_code_boards"],
            code_beta20_map=eng_res["all_code_beta20"],
        )
        spot_idx_marks = compute_chained_spot_index_marks(
            dates=warmup_all, combined_close_marks=eng_res["all_close_marks"], pit_members=pit_members,
        )
        curves = scan_warmup_capital_curves(
            dates=warmup_all,
            universe=code_meta,
            slice_weights=slice_weights,
            signals=eng_res["all_signals"],
            daily_close_marks=eng_res["all_close_marks"],
            daily_limit_ups=daily_lu,
            daily_limit_downs=daily_ld,
            daily_futures_marks=fut_bundle["daily_futures_marks"],
            daily_spot_index_marks=spot_idx_marks,
            slices=MANDATORY_PORTFOLIO_SLICES,
            target_ticket_rmb=None,
            min_notional_mode="continuous_q_star",
            data_source="wenjie_real_warmup_117d",
            require_real_117d_warmup=True,
            curve_b_objective="pure_t0_net_bp",
            enable_w4_rmb_replacement=True,
            w4_switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
            max_workers=min(12, eff_w * eff_tpw),
        )
        deadband_lock = _lock_arch4_deadband_on_warmup(
            warmup_dates=warmup_all,
            code_meta=code_meta,
            slice_weights=slice_weights,
            signals=eng_res["all_signals"],
            close_marks=eng_res["all_close_marks"],
            daily_lu=daily_lu,
            daily_ld=daily_ld,
            daily_fut_marks=fut_bundle["daily_futures_marks"],
            spot_idx_marks=spot_idx_marks,
            intraday_fut_marks=fut_bundle["intraday_futures_marks"],
            switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
            max_workers=min(4, eff_w * eff_tpw),
        )
        curves["git_revision"] = git_revision
        curves["database_queries"] = 0
        curves["s3fs_used"] = False
        curves["metric_solely_bound"] = "pure_t0_net_bp"
        curves["locked_stopping_and_replacement_config"] = asdict(locked_stop_cfg)
        curves["locked_arch4_dynamic_hedge_min_deadband_rmb"] = float(deadband_lock["locked_deadband_rmb"])
        curves["arch4_deadband_scan"] = deadband_lock
        curves["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
        curves_sha = _write_clean_json(out_dir / WARMUP_CURVES_FILENAME, curves)
        curves_s = time.monotonic() - t_cur0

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
            "idx_test_downsampled": False,
            "max_signals_per_fold": None,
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
            "warmup_curves_seconds": round(curves_s, 3),
            "panel_load_seconds": eng_res["load_total_seconds"],
            "fit_seconds_by_market": eng_res["fit_seconds_by_market"],
            "ledger_replay_seconds": eng_res["ledger_replay_seconds"],
            "attach_audits": eng_res["attach_audits"],
            "km_tail_loss_audit": eng_res["km_tail_loss_audit"],
            "ac2_stopping_telemetry": eng_res["ac2_stopping_telemetry"],
            "ac2_stopping_by_market": eng_res["ac2_stopping_by_market"],
            "ac2_rmb_replacement_telemetry": eng_res["ac2_rmb_replacement_telemetry"],
            "ac3_q_star_telemetry": eng_res["ac3_q_star_telemetry"],
            "locked_stopping_and_replacement_config": asdict(locked_stop_cfg),
            "locked_arch4_dynamic_hedge_min_deadband_rmb": float(deadband_lock["locked_deadband_rmb"]),
            "warmup_capital_curves_filename": WARMUP_CURVES_FILENAME,
            "warmup_capital_curves_sha256": curves_sha,
            "warmup_capital_curves_passed": bool(curves["passed"]),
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
                and curves["passed"]
                and eng_res["w4_p14_summary"]["passed"]
                and eng_res["checkpoint_verify"]["verified"]
                and eng_res["checkpoint_corrupt_rejected"]
                and eng_res["w4_p15_stress_suite"]["passed"]
                and float(eng_res["ledger_summary"]["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and float(curves["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and _peak_rss_gib() <= 85.0
                and wall_s <= 1800.0
            ),
        }
        _write_clean_json(out_dir / "wenjie_w4_phase_a_readiness_receipt.json", readiness)
        return readiness

    raise ValueError(f"未知阶段 stage={stage!r}")
