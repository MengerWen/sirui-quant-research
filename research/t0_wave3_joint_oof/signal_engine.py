"""波次 3 联合 OOF 单市场物理独立信号引擎（4 项 Track C 修复 + 轨 B 480 格成本零重复计费 + t0+3s 成交尺）。"""
from __future__ import annotations

import gc
import math
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.execution import FEE_BP
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    TICK_SIZE_RMB,
    classify_price_bucket,
    size_sliced_t0_order,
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
from research.t0_wave3_synth.market_drift_guard import (
    BENCHMARK_IC_500,
    BENCHMARK_IF_300,
    BENCHMARK_IM_1000_2000,
    MarketDriftHead,
    compute_symmetric_gross_edge_lcb,
    resolve_matched_benchmark,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
    DEFAULT_LGBM_NUM_BOOST_ROUND,
    DEFAULT_LGBM_VAL_FRAC,
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    FeaturePluginRegistry,
    SplitRegimeSynthPipeline,
    configure_worker_thread_env,
    filter_confirmed_wakeups,
    validate_core_budget,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
)

from .data_loader import (
    MINUTE_NS,
    MarketPanelBundle,
    SECOND_NS,
    _board_id_to_str,
    _latest_before,
    resolve_native_pool_for_date,
)

BM_TO_FUT_FAM: dict[str, str] = {
    BENCHMARK_IF_300: "IF",
    BENCHMARK_IC_500: "IC",
    BENCHMARK_IM_1000_2000: "IM",
}
FUT_LAG_AVAIL_NS = 5 * SECOND_NS  # 期指 1m bar 收盘后 +5s 交付延迟


def build_ex_fee_entry_exit_prices(
    *,
    market: str,
    side: str,
    pre_bid1: float,
    pre_ask1: float,
    entry_next_bid1: float,
    entry_next_ask1: float,
    entry_buy_sweep_extra_bp: float,
    entry_sell_sweep_extra_bp: float,
    entry_1m_vwap: float,
    exit_ref_px: float,
    book_entry_30k_bp: float,
    book_entry_100k_bp: float,
    exit_expected_cost_bp: float,
    limit_down_px: float,
    limit_up_px: float,
) -> tuple[float, float]:
    """构建严格不含 FEE_BP (6.8 bp) 的入场 (t0+3s R-clock) 与平仓 (m_T 锚定) 成交价。

    DynamicT1RelayLedger 会在 FillEvent 上按 buy_fee_rate=0.9bp / sell_fee_rate=5.9bp 自动扣费一次，
    因此此处严禁再把 FEE_BP 计入成交价，杜绝双倍扣费。
    """
    pre_mid = 0.5 * (pre_bid1 + pre_ask1)
    half_spread_bp = max(0.0, (pre_ask1 - pre_bid1) / max(pre_mid, 1e-6) * 0.5e4)

    if market == "XSHE" and math.isfinite(entry_next_bid1) and math.isfinite(entry_next_ask1) and entry_next_bid1 > 0.0 and entry_next_ask1 > 0.0:
        ratio = min(1.0, max(0.0, book_entry_30k_bp / max(book_entry_100k_bp, 1e-6))) if book_entry_100k_bp > 0.0 else 0.5
        if side == "buy":
            extra = max(0.0, entry_buy_sweep_extra_bp) * ratio if math.isfinite(entry_buy_sweep_extra_bp) else 0.0
            in_px = entry_next_ask1 * (1.0 + extra * 1e-4)
        else:
            extra = max(0.0, entry_sell_sweep_extra_bp) * ratio if math.isfinite(entry_sell_sweep_extra_bp) else 0.0
            in_px = entry_next_bid1 * (1.0 - extra * 1e-4)
    else:
        # XSHG Snap v1 缺乏 entry_next_snap_* 字段：按 pre_ask1/bid1 叠加 book 超额扫单冲击与 0.25x 逆向 1m VWAP 漂移
        extra_book = max(0.0, float(book_entry_30k_bp) - half_spread_bp)
        vwap_adv = 0.0
        if math.isfinite(entry_1m_vwap) and entry_1m_vwap > 0.0:
            if side == "buy":
                vwap_adv = max(0.0, (entry_1m_vwap / max(pre_ask1, 1e-6) - 1.0) * 1e4)
            else:
                vwap_adv = max(0.0, (1.0 - entry_1m_vwap / max(pre_bid1, 1e-6)) * 1e4)
        tot_extra = extra_book + 0.25 * vwap_adv
        if side == "buy":
            in_px = pre_ask1 * (1.0 + tot_extra * 1e-4)
        else:
            in_px = pre_bid1 * (1.0 - tot_extra * 1e-4)

    exit_cost = max(0.0, float(exit_expected_cost_bp))
    if side == "buy":
        out_px = exit_ref_px * (1.0 - exit_cost * 1e-4)
    else:
        out_px = exit_ref_px * (1.0 + exit_cost * 1e-4)

    in_px = float(min(limit_up_px, max(limit_down_px, in_px)))
    out_px = float(min(limit_up_px, max(limit_down_px, out_px)))
    return max(TICK_SIZE_RMB, in_px), max(TICK_SIZE_RMB, out_px)


def _compute_causal_prior_20d_3m_turnover(
    dates: Sequence[str],
    daily_turnover_3m: Mapping[str, Mapping[str, float]],
    codes_vocab: Sequence[str],
) -> np.ndarray:
    """严格用 [max(0, di-20), di-1] 计算因果 20 日 3m 成交额中位数矩阵 (n_days, n_codes)。"""
    n_d = len(dates)
    n_c = len(codes_vocab)
    raw = np.full((n_d, n_c), np.nan, dtype=np.float32)
    c_to_id = {c: i for i, c in enumerate(codes_vocab)}
    for di, d in enumerate(dates):
        mp = daily_turnover_3m.get(d, {})
        for c, v in mp.items():
            ci = c_to_id.get(c)
            if ci is not None and v > 0.0:
                raw[di, ci] = float(v)
    out = np.full((n_d, n_c), 0.0, dtype=np.float32)
    for di in range(n_d):
        if di == 0:
            # 首日无历史，保留 0.0（不泄漏当日 T 成交额）
            continue
        lo = max(0, di - 20)
        win = raw[lo:di]
        fin_cnt = np.sum(np.isfinite(win), axis=0)
        ok = fin_cnt > 0
        if np.any(ok):
            out[di, ok] = np.nanmedian(win[:, ok], axis=0).astype(np.float32)
    return out


def _compute_futures_features_and_targets(
    *,
    dates: Sequence[str],
    day_idx: np.ndarray,
    decision_at_ns: np.ndarray,
    exit_at_ns: np.ndarray,
    benchmark_ids: np.ndarray,
    intraday_1m_series: Mapping[str, Mapping[str, tuple[np.ndarray, np.ndarray]]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """构建因果 +5s 期指 1m/3m/5m 收益特征与同窗口 [t0, exit_t] 期指收益目标。

    硬断言：mkt_feat_avail_ns <= decision_at_ns（若某 bar_end_ns + 5s > dec_ns，则严格向前退一根 bar）。
    """
    n = len(day_idx)
    mkt_X = np.zeros((n, 3), dtype=np.float64)
    mkt_avail = decision_at_ns.copy().astype(np.int64)
    mkt_ret_h = np.zeros(n, dtype=np.float64)

    for di, d_str in enumerate(dates):
        day_series = intraday_1m_series.get(d_str)
        if not day_series:
            continue
        d_rows = np.flatnonzero(day_idx == di)
        if len(d_rows) == 0:
            continue
        for bm, fam in BM_TO_FUT_FAM.items():
            pair = day_series.get(fam)
            if pair is None:
                continue
            bm_rows = d_rows[benchmark_ids[d_rows] == bm]
            if len(bm_rows) == 0:
                continue
            b_ns, cl = pair
            dec = decision_at_ns[bm_rows]
            ext = exit_at_ns[bm_rows]
            # 严格取 bar_end_ns + 5s <= dec 的最新已交付期指 bar
            pos = np.searchsorted(b_ns + FUT_LAG_AVAIL_NS, dec, side="right") - 1
            hit = pos >= 0
            if np.any(hit):
                hp = pos[hit]
                rows_h = bm_rows[hit]
                p_now = cl[hp]
                mkt_avail[rows_h] = b_ns[hp] + FUT_LAG_AVAIL_NS
                for k_i, lag_m in enumerate((1, 3, 5)):
                    p_prev = cl[np.maximum(0, hp - lag_m)]
                    mkt_X[rows_h, k_i] = np.where(p_prev > 0.0, (p_now / p_prev - 1.0) * 1e4, 0.0)
                # 目标窗口期指收益（标签仅在 maturity_day_idx < first_day_k - purge 折内使用）
                pos_e = np.clip(np.searchsorted(b_ns, ext, side="right") - 1, 0, len(cl) - 1)
                p_ext = cl[pos_e[hit]]
                mkt_ret_h[rows_h] = np.where(p_now > 0.0, (p_ext / p_now - 1.0) * 1e4, 0.0)
    return mkt_X, mkt_avail, mkt_ret_h


def _resolve_f5_settlement_day_and_px(
    *,
    di: int,
    dates: Sequence[str],
    code: str,
    combined_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    side: str,
    fallback_px: float,
) -> tuple[int, str, int, float]:
    """在 <= 2025-09-30 范围内定位下一未涨跌停封死交易日作为真实 F5 清算日与价格。"""
    n_d = len(dates)
    for d2 in range(di + 1, n_d):
        ds2 = dates[d2]
        px2 = combined_close_marks.get(ds2, {}).get(code)
        if px2 is None or not (math.isfinite(px2) and px2 > 0.0):
            continue
        lu2 = daily_limit_ups.get(ds2, {}).get(code, float("inf"))
        ld2 = daily_limit_downs.get(ds2, {}).get(code, 0.0)
        # buy-first 平仓是卖出，惧跌停；sell-first 平仓是买回，惧涨停
        if side == "buy" and px2 > ld2 + 1e-4:
            return d2, ds2, (9 * 60 + 35) * MINUTE_NS, float(px2)
        if side == "sell" and px2 < lu2 - 1e-4:
            return d2, ds2, (9 * 60 + 35) * MINUTE_NS, float(px2)
    last_i = min(di + 1, n_d - 1)
    last_d = dates[last_i]
    last_px = combined_close_marks.get(last_d, {}).get(code, fallback_px)
    return last_i, last_d, (14 * 60 + 55) * MINUTE_NS, float(last_px)


def _summarize_fold_audits(fold_audits: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总各折 4 项修复的关键机读审计指标（验证 0 样本内 tr_pred PAVA）。"""
    records = []
    any_insample_pava = False
    for fa in fold_audits:
        for reg in ("grid18", "confirmed_wakeup"):
            r = fa.get(reg)
            if not isinstance(r, Mapping) or r.get("skipped"):
                continue
            if r.get("pava_uses_insample_tr_pred", True):
                any_insample_pava = True
            records.append({
                "fold_idx": fa.get("fold_idx"),
                "regime": reg,
                "n_train_rows": r.get("n_train_rows"),
                "n_core_rows": r.get("n_core_rows"),
                "n_val_rows": r.get("n_val_rows"),
                "n_val_days": r.get("n_val_days"),
                "effective_min_data_in_leaf": r.get("effective_min_data_in_leaf"),
                "effective_lambda_l2": r.get("effective_lambda_l2"),
                "effective_max_bin": r.get("effective_max_bin"),
                "objective": r.get("objective"),
                "huber_alpha_core_bp": r.get("huber_alpha_core_bp"),
                "ensemble_size": r.get("ensemble_size"),
                "ensemble_best_iterations": r.get("ensemble_best_iterations"),
                "pava_calibration_source": r.get("pava_calibration_source"),
                "pava_uses_insample_tr_pred": r.get("pava_uses_insample_tr_pred"),
                "unmodeled_ind_style_se_bp": r.get("unmodeled_ind_style_se_bp"),
                "residual_se_bp": r.get("residual_se_bp"),
                "admitted_count": len(r.get("admitted_cols", ())),
            })
    return {
        "n_fitted_regime_folds": len(records),
        "any_pava_uses_insample_tr_pred": any_insample_pava,
        "all_pava_ooc_d_val": bool(
            records and all(x["pava_calibration_source"] == "purged_out_of_core_d_val" for x in records)
        ),
        "fold_details": records,
    }


def generate_market_signals_for_schedule(
    *,
    bundle: MarketPanelBundle,
    horizon: str,
    fold_first_dates: Sequence[str],
    eval_dates_filter: set[str] | None,
    phase1_warmup_only: bool,
    registry: FeaturePluginRegistry,
    cost_adapter: TrackBConditionalCostAdapter,
    book_entry_model: LegacyV2FlatTakerCostModel,
    pit_members: Mapping[str, Any],
    intraday_1m_series: Mapping[str, Mapping[str, tuple[np.ndarray, np.ndarray]]],
    combined_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    target_ticket_rmb: float = 30_000.0,
    workers: int = DEFAULT_WORKERS,
    threads_per_worker: int = DEFAULT_THREADS_PER_WORKER,
    loco_max_core_rows: int | None = 300_000,
    loco_max_val_rows: int | None = 150_000,
    x_shm_spec: tuple[str, tuple[int, ...], str] | None = None,
    seed: int = 20261223,
) -> tuple[list[CandidateSignal], dict[str, Any]]:
    """对单一市场 (XSHE 或 XSHG) 执行严格因果滚动训练、D_val 早停与 PAVA 校准并产出 v1.1 候选信号流。"""
    eff_workers, eff_tpw = validate_core_budget(workers, threads_per_worker)
    configure_worker_thread_env(eff_tpw)
    mkt = bundle.market
    dates = bundle.dates
    date_to_idx = {d: i for i, d in enumerate(dates)}
    if horizon not in bundle.exit_data_by_horizon:
        raise ValueError(f"{mkt} 面板包不含期限 {horizon!r}")
    ex = bundle.exit_data_by_horizon[horizon]

    n = len(bundle.day_idx)
    pre_mid = np.where(
        (bundle.pre_bid1 > 0.0) & (bundle.pre_ask1 > 0.0),
        0.5 * (bundle.pre_bid1 + bundle.pre_ask1),
        np.nan,
    ).astype(np.float64)
    exit_mid = np.where(
        (ex["bid1"] > 0.0) & (ex["ask1"] > 0.0),
        0.5 * (ex["bid1"] + ex["ask1"]),
        np.where(ex["vwap_1m"] > 0.0, ex["vwap_1m"], np.nan),
    ).astype(np.float64)
    raw_ret_h_bp = np.where(
        (pre_mid > 0.0) & (exit_mid > 0.0),
        (exit_mid / pre_mid - 1.0) * 1e4,
        np.nan,
    )

    # 向量化构建每行原生 pool_slice 与 benchmark_id（严格 <= T-1 PIT 归属）
    n_d = len(dates)
    n_c = len(bundle.codes_vocab)
    _pool_names = ("CSI300", "CSI500", "CSI1000", "CSI2000", "NON_INDEX_LIQUID")
    _bm_names = (BENCHMARK_IF_300, BENCHMARK_IC_500, BENCHMARK_IM_1000_2000, BENCHMARK_IM_1000_2000, BENCHMARK_IM_1000_2000)
    pool_id_mat = np.full((n_d, n_c), 4, dtype=np.int8)
    c_to_ci = {c: ci for ci, c in enumerate(bundle.codes_vocab)}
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
    row_pid = pool_id_mat[bundle.day_idx, bundle.code_id]
    pool_arr = np.asarray(_pool_names, dtype=object)[row_pid]
    bm_arr = np.asarray(_bm_names, dtype=object)[row_pid]

    # 期指因果特征 (+5s) 与同窗口目标收益
    mkt_X, mkt_avail, mkt_ret_h = _compute_futures_features_and_targets(
        dates=dates,
        day_idx=bundle.day_idx,
        decision_at_ns=bundle.decision_at_ns,
        exit_at_ns=ex["exit_at_ns"],
        benchmark_ids=bm_arr,
        intraday_1m_series=intraday_1m_series,
    )
    beta_h = np.clip(bundle.beta_h_by_horizon[horizon].astype(np.float64), 0.10, 3.50)
    y_resid_bp = raw_ret_h_bp - beta_h * mkt_ret_h

    # 因果 20 日 3m 成交额中位数
    prior_t3m_mat = _compute_causal_prior_20d_3m_turnover(dates, bundle.daily_turnover_3m, bundle.codes_vocab)
    prior_t3m_row = prior_t3m_mat[bundle.day_idx, bundle.code_id].astype(np.float64)
    # 盘口对侧深度保守代理（无原生 RMB L10 列，取 min(400k, max(20k, 0.5 * prior_t3m))）
    opp_depth_row = np.minimum(400_000.0, np.maximum(20_000.0, 0.5 * prior_t3m_row))

    # 盘口确认唤醒过滤（废弃无方向裸成交额唤醒）
    base_valid = (
        ((bundle.state_flags & FLAG_BOOK_VALID) != 0)
        & ((bundle.state_flags & FLAG_L1_HALTED) == 0)
        & ((bundle.state_flags & FLAG_IS_ST) == 0)
        & np.isfinite(pre_mid)
        & (pre_mid > 0.0)
        & np.isfinite(exit_mid)
        & (exit_mid > 0.0)
        & np.isfinite(y_resid_bp)
    )
    # 对 XSHE 过滤掉 entry_next_snap 缺失行，对全部市场过滤掉无因果历史成交额行
    if mkt == "XSHE":
        entry_sweep_b = np.nan_to_num(bundle.entry_buy_sweep_extra_bp.astype(np.float64), nan=5.0)
        entry_sweep_s = np.nan_to_num(bundle.entry_sell_sweep_extra_bp.astype(np.float64), nan=5.0)
    else:
        entry_sweep_b = np.full(n, 5.0, dtype=np.float64)
        entry_sweep_s = np.full(n, 5.0, dtype=np.float64)

    max_spread_cap = np.full(n, 60.0, dtype=np.float64)
    confirmed_mask, allow_buy_wake, allow_sell_wake, wake_stats = filter_confirmed_wakeups(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=np.nan_to_num(bundle.spread_bp.astype(np.float64), nan=100.0),
        max_spread_cap=max_spread_cap,
        snap_l10_imb=np.nan_to_num(bundle.snap_l10_imb.astype(np.float64), nan=0.0),
        snap_flow_signed_15s=np.nan_to_num(bundle.snap_flow_signed_15s.astype(np.float64), nan=0.0),
        snap_book_slope_buy=np.nan_to_num(bundle.snap_book_slope_buy.astype(np.float64), nan=0.0),
        snap_book_slope_sell=np.nan_to_num(bundle.snap_book_slope_sell.astype(np.float64), nan=0.0),
        dist_to_limit_up_bp=np.nan_to_num(bundle.dist_to_limit_up_bp.astype(np.float64), nan=0.0),
        dist_to_limit_down_bp=np.nan_to_num(bundle.dist_to_limit_down_bp.astype(np.float64), nan=0.0),
        ex_ante_entry_sweep_buy_bp=entry_sweep_b,
        ex_ante_entry_sweep_sell_bp=entry_sweep_s,
        prior_liq_rmb=prior_t3m_row,
        min_prior_liq_rmb=40_000.0,
    )

    # 仅保留合法行（grid 或已确认 wakeup）进入模型训练与预测
    keep_rows = base_valid & ((bundle.trigger_kind == 0) | confirmed_mask)
    if not np.any(keep_rows):
        return [], {"market": mkt, "horizon": horizon, "n_valid_rows": 0, "wake_stats": wake_stats, "signals_emitted": 0}

    row_idx_orig = np.flatnonzero(keep_rows)
    y_sub = y_resid_bp[row_idx_orig]
    d_sub = bundle.day_idx[row_idx_orig].astype(np.int64)
    # 成熟日：对任一方向平仓锁死的样本保守设为 di+1（严禁在锁死未结算期间泄漏入下一折训练集）
    any_exit_lock = ex["buy_locked"][row_idx_orig] | ex["sell_locked"][row_idx_orig]
    m_sub = np.where(any_exit_lock, np.minimum(d_sub + 1, n_d - 1), d_sub)
    tk_sub = bundle.trigger_kind[row_idx_orig]
    cw_sub = confirmed_mask[row_idx_orig]
    dec_sub = bundle.decision_at_ns[row_idx_orig]
    vm_sub = bundle.l2_valid_mask[row_idx_orig]
    date_strs_sub = np.asarray([dates[int(x)] for x in d_sub], dtype=object)

    fold_day_indices = sorted({date_to_idx[d] for d in fold_first_dates if d in date_to_idx})
    if not fold_day_indices:
        raise ValueError(f"{mkt}/{horizon} 无有效 fold_first_dates")

    pipe = SplitRegimeSynthPipeline(
        registry=registry,
        purge_days=1,
        phase1_warmup_only=phase1_warmup_only,
        num_boost_round=DEFAULT_LGBM_NUM_BOOST_ROUND,
        early_stopping_rounds=DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
        val_frac=DEFAULT_LGBM_VAL_FRAC,
        use_huber_loss=True,
        pava_min_history=200,
        loco_max_core_rows=loco_max_core_rows,
        loco_max_val_rows=loco_max_val_rows,
        workers=eff_workers,
        threads_per_worker=eff_tpw,
        seed=seed + (0 if mkt == "XSHE" else 5000),
    )
    res_pipe = pipe.fit_predict_expanding_folds(
        X=bundle.X,
        y_resid_bp=y_sub,
        feature_names=bundle.feature_names,
        dates=date_strs_sub,
        day_idx=d_sub,
        maturity_day_idx=m_sub,
        trigger_kind=tk_sub,
        confirmed_wakeup_mask=cw_sub,
        fold_first_day_indices=fold_day_indices,
        decision_at_ns=dec_sub,
        l2_pre60s_valid_mask=vm_sub,
        x_shm_spec=x_shm_spec,
        x_row_map=row_idx_orig,
    )
    gc.collect()

    # 因果 +5s 大盘漂移头按相同折滚动预测
    n_sub = len(row_idx_orig)
    mkt_mu = np.zeros(n_sub, dtype=np.float64)
    mkt_lcb = np.zeros(n_sub, dtype=np.float64)
    mkt_ucb = np.zeros(n_sub, dtype=np.float64)
    mkt_se = np.zeros(n_sub, dtype=np.float64)
    mkt_X_sub = mkt_X[row_idx_orig]
    mkt_av_sub = mkt_avail[row_idx_orig]
    mkt_y_sub = mkt_ret_h[row_idx_orig]
    bm_sub = bm_arr[row_idx_orig]

    bm_to_int = {BENCHMARK_IF_300: 0, BENCHMARK_IC_500: 1, BENCHMARK_IM_1000_2000: 2}
    bm_int_sub = np.fromiter((bm_to_int[str(x)] for x in bm_sub), dtype=np.int8, count=len(bm_sub))
    for f_i, fd in enumerate(fold_day_indices):
        fd_next = fold_day_indices[f_i + 1] if (f_i + 1) < len(fold_day_indices) else (n_d + 1)
        strict_lim = fd - 1
        tr_m = (d_sub < strict_lim) & (m_sub < strict_lim)
        te_m = (d_sub >= fd) & (d_sub < fd_next)
        if not np.any(te_m):
            continue
        # 按唯一 (day_idx, decision_at_ns, benchmark_id) 市场 bar 去重后再拟合，防止 2500x 股票克隆压垮 Ridge 正则
        tr_idx = np.flatnonzero(tr_m)
        if len(tr_idx) == 0:
            continue
        bar_keys = np.rec.fromarrays([d_sub[tr_idx], dec_sub[tr_idx], bm_int_sub[tr_idx]])
        _, uniq_pos = np.unique(bar_keys, return_index=True)
        tr_u = tr_idx[uniq_pos]
        if len(tr_u) < 15:
            continue
        mdh = MarketDriftHead(purge_days=1, ridge_alpha=5.0, default_se_bp=5.0)
        mdh.fit(
            mkt_X=mkt_X_sub[tr_u],
            mkt_ret_h_bp=mkt_y_sub[tr_u],
            benchmark_id=bm_sub[tr_u],
            day_idx=d_sub[tr_u],
            maturity_day_idx=m_sub[tr_u],
            first_day_k=fd,
            mkt_feat_avail_ns=mkt_av_sub[tr_u],
            decision_at_ns=dec_sub[tr_u],
        )
        pr = mdh.predict(
            mkt_X=mkt_X_sub[te_m],
            benchmark_id=bm_sub[te_m],
            mkt_feat_avail_ns=mkt_av_sub[te_m],
            decision_at_ns=dec_sub[te_m],
        )
        mkt_mu[te_m] = pr.mkt_drift_bp
        mkt_lcb[te_m] = pr.mkt_drift_lcb_bp
        mkt_ucb[te_m] = pr.mkt_drift_ucb_bp
        mkt_se[te_m] = pr.mkt_drift_se_bp

    # 计算双侧对称 gross_edge_lcb_bp
    ev_mask = res_pipe["evaluated_mask"]
    pb = res_pipe["resid_edge_buy_bp"]
    pbl = res_pipe["resid_edge_buy_lcb_bp"]
    ps = res_pipe["resid_edge_sell_bp"]
    psl = res_pipe["resid_edge_sell_lcb_bp"]
    bh_sub = beta_h[row_idx_orig]

    gross_buy_lcb = np.full(n_sub, -np.inf, dtype=np.float64)
    gross_sell_lcb = np.full(n_sub, -np.inf, dtype=np.float64)
    if np.any(ev_mask):
        gross_buy_lcb[ev_mask] = compute_symmetric_gross_edge_lcb(
            resid_edge_lcb_bp=pbl[ev_mask],
            beta_h=bh_sub[ev_mask],
            mkt_drift_lcb_bp=mkt_lcb[ev_mask],
            mkt_drift_ucb_bp=mkt_ucb[ev_mask],
            side=np.full(int(np.count_nonzero(ev_mask)), "buy", dtype=object),
        )
        gross_sell_lcb[ev_mask] = compute_symmetric_gross_edge_lcb(
            resid_edge_lcb_bp=psl[ev_mask],
            beta_h=bh_sub[ev_mask],
            mkt_drift_lcb_bp=mkt_lcb[ev_mask],
            mkt_drift_ucb_bp=mkt_ucb[ev_mask],
            side=np.full(int(np.count_nonzero(ev_mask)), "sell", dtype=object),
        )

    # 筛选目标评估日且理论可能过 6.8bp 费用地板的候选行进入轨 B 480 格条件成本查表
    signals: list[CandidateSignal] = []
    lot_telemetry: dict[str, dict[str, dict[str, int]]] = {}
    n_cost_evaluated = 0
    n_fee_floor_skipped = 0
    n_nonpos_resid_skipped = 0
    n_entry_locked_skipped = 0

    for side_tag, raw_pred_arr, raw_lcb_arr, g_lcb_arr, wake_ok_arr in (
        ("buy", pb, pbl, gross_buy_lcb, allow_buy_wake[row_idx_orig]),
        ("sell", ps, psl, gross_sell_lcb, allow_sell_wake[row_idx_orig]),
    ):
        pos_resid_ok = np.isfinite(raw_lcb_arr) & (raw_lcb_arr > 0.0)
        cand_pos = np.flatnonzero(
            ev_mask & pos_resid_ok & np.isfinite(g_lcb_arr) & (g_lcb_arr > FEE_BP)
        )
        n_nonpos_resid_skipped += int(np.count_nonzero(ev_mask & (~pos_resid_ok)))
        n_fee_floor_skipped += int(np.count_nonzero(ev_mask & ((~pos_resid_ok) | (g_lcb_arr <= FEE_BP))))
        for k_pos in cand_pos.tolist():
            orig_i = int(row_idx_orig[k_pos])
            di = int(d_sub[k_pos])
            d_str = dates[di]
            if eval_dates_filter is not None and d_str not in eval_dates_filter:
                continue
            is_grid_row = int(tk_sub[k_pos]) == 0
            if (not is_grid_row) and (not bool(wake_ok_arr[k_pos])):
                continue

            sf_i = int(bundle.state_flags[orig_i])
            if side_tag == "buy":
                if (sf_i & FLAG_ENTRY_1M_BUY_LOCKED) != 0 or (mkt == "XSHE" and (sf_i & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0):
                    n_entry_locked_skipped += 1
                    continue
            else:
                if (sf_i & FLAG_ENTRY_1M_SELL_LOCKED) != 0 or (mkt == "XSHE" and (sf_i & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0):
                    n_entry_locked_skipped += 1
                    continue

            c_str = bundle.codes_vocab[int(bundle.code_id[orig_i])]
            b_str = _board_id_to_str(int(bundle.board_code[orig_i]))
            pool_s = str(pool_arr[orig_i])
            pre_b = float(bundle.pre_bid1[orig_i])
            pre_a = float(bundle.pre_ask1[orig_i])
            ref_px = 0.5 * (pre_b + pre_a)
            sp_bp = float(bundle.spread_bp[orig_i]) if math.isfinite(float(bundle.spread_bp[orig_i])) else max(0.0, (pre_a - pre_b) / max(ref_px, 1e-6) * 1e4)
            t3m_med = float(prior_t3m_row[orig_i])
            opp_dep = float(opp_depth_row[orig_i])
            exit_ref_p = float(exit_mid[orig_i])
            dec_ns_i = int(dec_sub[k_pos])
            exit_ns_i = int(ex["exit_at_ns"][orig_i])
            lu_i = float(daily_limit_ups.get(d_str, {}).get(c_str, ref_px * 1.2))
            ld_i = float(daily_limit_downs.get(d_str, {}).get(c_str, max(0.01, ref_px * 0.8)))

            tick_floor_sp = 0.01 / max(ref_px, 0.1) * 1e4
            sp_ticks = max(1.0, sp_bp / max(tick_floor_sp, 1e-6))
            ofi_60 = float(bundle.snap_flow_signed_60s[orig_i])
            if not math.isfinite(ofi_60):
                ofi_60 = 0.0
            pred_drift_cond = float(bh_sub[k_pos] * mkt_mu[k_pos])
            if not math.isfinite(pred_drift_cond):
                pred_drift_cond = 0.0

            resp = cost_adapter.estimate(
                market=mkt,
                board=b_str,
                pool_slice=pool_s,
                slot_idx=int(bundle.slot_id[orig_i]),
                side=side_tag,
                order_rmb=float(target_ticket_rmb),
                pre_mid=ref_px,
                spread_bp=max(0.0, sp_bp),
                l2_depth_rmb=opp_dep,
                horizon=horizon,
                cond_state={
                    "pred_drift_bp": pred_drift_cond,
                    "queue_ahead_ratio": 0.50,
                    "ofi_60s": ofi_60,
                    "spread_ticks": sp_ticks,
                },
            )
            n_cost_evaluated += 1
            cost_est_bp = float(resp["total_roundtrip_cost_bp"])
            cost_ucb_bp = float(resp["total_roundtrip_cost_ucb_bp"])
            net_lcb_bp = float(g_lcb_arr[k_pos]) - cost_ucb_bp
            if net_lcb_bp <= 0.0:
                continue

            # 统计整手拒单遥测（pool_slice x 5 price bucket）
            pb_lbl = classify_price_bucket(ref_px)
            cell_lt = lot_telemetry.setdefault(pool_s, {}).setdefault(
                pb_lbl, {"total": 0, "lot_rejected": 0, "accepted": 0}
            )
            cell_lt["total"] += 1
            sized_chk = size_sliced_t0_order(
                board=b_str,
                side=side_tag,
                ref_price=ref_px,
                target_ticket_rmb=float(target_ticket_rmb),
                prior_20d_3m_turnover_med_rmb=max(t3m_med, 1.0),
                pre_opp_l2_depth_rmb=opp_dep,
                inv_cap_rmb=float(target_ticket_rmb),
                min_notional_mode="sliced_20k_30k",
            )
            if sized_chk.lot_rejected:
                cell_lt["lot_rejected"] += 1
            elif sized_chk.shares > 0:
                cell_lt["accepted"] += 1

            # 查 100k vs 30k book 冲击比，用于 XSHE t0+3s sweep_extra 保守缩放
            bk_30k = float(resp["entry_cost_bp"])
            bk_100k_resp = book_entry_model.estimate(
                market=mkt, board=b_str, pool_slice=pool_s,
                slot_idx=int(bundle.slot_id[orig_i]), side=side_tag,
                order_rmb=100_000.0, pre_mid=ref_px,
                spread_bp=max(0.0, sp_bp), l2_depth_rmb=opp_dep,
                horizon=horizon,
                cond_state={
                    "pred_drift_bp": pred_drift_cond,
                    "queue_ahead_ratio": 0.50,
                    "ofi_60s": ofi_60,
                    "spread_ticks": sp_ticks,
                },
            )
            bk_100k = float(bk_100k_resp["entry_cost_bp"])

            in_px, out_px = build_ex_fee_entry_exit_prices(
                market=mkt,
                side=side_tag,
                pre_bid1=pre_b,
                pre_ask1=pre_a,
                entry_next_bid1=float(bundle.entry_next_snap_bid1[orig_i]),
                entry_next_ask1=float(bundle.entry_next_snap_ask1[orig_i]),
                entry_buy_sweep_extra_bp=float(bundle.entry_buy_sweep_extra_bp[orig_i]),
                entry_sell_sweep_extra_bp=float(bundle.entry_sell_sweep_extra_bp[orig_i]),
                entry_1m_vwap=float(bundle.entry_1m_vwap[orig_i]),
                exit_ref_px=exit_ref_p,
                book_entry_30k_bp=bk_30k,
                book_entry_100k_bp=bk_100k,
                exit_expected_cost_bp=float(resp["exit_expected_cost_bp"]),
                limit_down_px=ld_i,
                limit_up_px=lu_i,
            )

            # F5 锁死结算（buy-first 卖平怕跌停，sell-first 买平怕涨停）
            is_f5 = bool(ex["sell_locked"][orig_i]) if side_tag == "buy" else bool(ex["buy_locked"][orig_i])
            f5_d: str | None = None
            f5_clk: int | None = None
            f5_px: float | None = None
            if is_f5:
                _di2, f5_d, f5_clk, f5_px = _resolve_f5_settlement_day_and_px(
                    di=di,
                    dates=dates,
                    code=c_str,
                    combined_close_marks=combined_close_marks,
                    daily_limit_ups=daily_limit_ups,
                    daily_limit_downs=daily_limit_downs,
                    side=side_tag,
                    fallback_px=exit_ref_p,
                )

            signals.append(
                CandidateSignal(
                    date=d_str,
                    decision_at_ns=dec_ns_i,
                    info_available_at_ns=max(0, dec_ns_i - SECOND_NS),
                    exit_at_ns=exit_ns_i,
                    horizon_tag=horizon,
                    code=c_str,
                    market=mkt,
                    board=b_str,
                    pool_slice=pool_s,
                    regime_source=("grid18" if is_grid_row else "confirmed_wakeup"),
                    side=side_tag,
                    resid_edge_bp=float(raw_pred_arr[k_pos]),
                    resid_edge_lcb_bp=float(raw_lcb_arr[k_pos]),
                    beta_h=float(bh_sub[k_pos]),
                    beta_20d_mkt=float(bundle.beta_20d_mkt[orig_i]),
                    mkt_drift_bp=float(mkt_mu[k_pos]),
                    mkt_drift_lcb_bp=float(mkt_lcb[k_pos]),
                    mkt_drift_ucb_bp=float(mkt_ucb[k_pos]),
                    gross_edge_lcb_bp=float(g_lcb_arr[k_pos]),
                    exec_mode=str(resp["recommended_exit_mode"]),
                    cost_est_bp=cost_est_bp,
                    cost_ucb_bp=cost_ucb_bp,
                    net_edge_lcb_bp=net_lcb_bp,
                    prior_20d_3m_turnover_med_rmb=max(t3m_med, 1.0),
                    pre_opp_l2_depth_rmb=opp_dep,
                    suggested_order_rmb=float(target_ticket_rmb),
                    ref_price=ref_px,
                    entry_exec_px=in_px,
                    exit_exec_px=out_px,
                    exit_ref_price=exit_ref_p,
                    entry_snap_ns=dec_ns_i + 3 * SECOND_NS,
                    is_exit_f5_locked=is_f5,
                    f5_settle_date=f5_d,
                    f5_settle_clock_ns=f5_clk,
                    f5_settle_px=f5_px,
                )
            )

    # 归一化 lot_reject_rate
    lot_rates: dict[str, dict[str, dict[str, Any]]] = {}
    for ps, buckets in sorted(lot_telemetry.items()):
        lot_rates[ps] = {}
        for pb_l, st in sorted(buckets.items()):
            tot = int(st["total"])
            lot_rates[ps][pb_l] = {
                **st,
                "lot_reject_rate": float(st["lot_rejected"]) / float(tot) if tot > 0 else 0.0,
            }

    fold_summary = _summarize_fold_audits(res_pipe["fold_audits"])
    total_mature_train_rows = int(
        sum(int(r.get("n_train_rows") or 0) for r in fold_summary["fold_details"])
    )
    parallel_audit = res_pipe.get("parallel_audit", {})
    audit = {
        "market": mkt,
        "horizon": horizon,
        "phase1_warmup_only": bool(phase1_warmup_only),
        "n_total_rows": int(n),
        "n_valid_rows": int(len(row_idx_orig)),
        "n_evaluated_rows": int(np.count_nonzero(ev_mask)),
        "n_cost_evaluated_candidates": int(n_cost_evaluated),
        "n_nonpos_resid_skipped": int(n_nonpos_resid_skipped),
        "n_fee_floor_skipped": int(n_fee_floor_skipped),
        "n_entry_locked_skipped": int(n_entry_locked_skipped),
        "signals_emitted": len(signals),
        "signals_buy_first": sum(1 for s in signals if s.side == "buy"),
        "signals_sell_first": sum(1 for s in signals if s.side == "sell"),
        "signals_grid18": sum(1 for s in signals if s.regime_source == "grid18"),
        "signals_confirmed_wakeup": sum(1 for s in signals if s.regime_source == "confirmed_wakeup"),
        "signals_f5_locked": sum(1 for s in signals if s.is_exit_f5_locked),
        "wake_stats": wake_stats,
        "fold_summary": fold_summary,
        "total_mature_train_rows": total_mature_train_rows,
        "parallel_config": {
            "workers": eff_workers,
            "threads_per_worker": eff_tpw,
            "total_cores": eff_workers * eff_tpw,
            "mp_start_method": parallel_audit.get("mp_start_method"),
            "parallel_audit": parallel_audit,
        },
        "mkt_drift_se_bp_max": (float(np.max(mkt_se[ev_mask])) if np.any(ev_mask) else 0.0),
        "mkt_drift_mu_range": (
            [float(np.min(mkt_mu[ev_mask])), float(np.max(mkt_mu[ev_mask]))] if np.any(ev_mask) else [0.0, 0.0]
        ),
        "firewall_audit": res_pipe["firewall_audit"],
        "lot_reject_telemetry_signal_level": lot_rates,
        "entry_ruler": ("t0+3s_rclock_next_snap_sweep_ex_fee" if mkt == "XSHE" else "snap_v1_pre_quote_plus_book_extra_and_0.25x_vwap_drift_ex_fee"),
        "exit_ruler": "m_T_anchored_track_b_480cell_conditional_ex_fee",
        "fee_bp_single_charge_enforced": True,
        "database_queries": 0,
    }
    return signals, audit
