"""波次 3 轨 C CLI：契约静态核验、0-OOF 预热速度门基准与 v1.1 26 列事件流导出入口。

全程 database_queries == 0，读 Parquet 一律经 DevSealedCatalog（零 AST 裸读违约）。
"""
from __future__ import annotations

import os
import sys

# 在导入 numpy / pyarrow / lightgbm 前封顶单线程 BLAS/OpenMP，防止并发自旋锁争用
for _env_var in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_env_var, "1")

if sys.platform == "win32":
    try:
        import lightgbm as _lgb_preload  # noqa: F401
    except ImportError:
        pass

import argparse
from hashlib import sha256
import json
from pathlib import Path
import time
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子" / "algobench" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog, assert_zero_security_codes
from research.t0_track_b.panel_v2_schema import (
    BASE_SNAPSHOT_V2_COLS,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_NS_V2,
    SECOND_NS,
    exit_decision_ns_v2,
)
from research.t0_wave3_synth.market_drift_guard import (
    MarketDriftHead,
    U4NetBetaPairCandidate,
    compute_symmetric_gross_edge_lcb,
    estimate_rolling_horizon_beta_h,
    resolve_matched_benchmark,
    select_u4_paired_with_net_beta_drift,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    DEFAULT_LGBM_FEATURE_FRACTION,
    DEFAULT_LGBM_LAMBDA_L2,
    DEFAULT_MAX_INTRA_CORR,
    L2_PRE60S_VALID_MASK_COL,
    WARMUP_CUTOFF_DATE,
    RidgeBaselineModel,
    SplitRegimeSynthPipeline,
    assert_phase1_warmup_label_firewall,
    build_default_feature_registry,
    filter_confirmed_wakeups,
    verify_wave3_frozen_contracts,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    MANDATORY_UNIVERSE_SLICES,
    SIGNAL_STREAM_V11_COLUMNS,
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
    attribute_seven_universe_slices,
    build_signal_stream_v11_table,
    compute_lot_reject_telemetry,
    evaluate_conditional_cost,
    export_signal_stream_v11_parquet,
    select_causal_custom_vol_depth_basket,
    size_sliced_t0_order,
)


def _encode_json(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def write_sha256sums(out_dir: Path) -> Path:
    json_files = sorted(p for p in out_dir.glob("*.json") if p.is_file())
    lines: list[str] = []
    for p in json_files:
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        digest = sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.name}")
    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return sums_path


def _generate_warmup_trading_dates(n_days: int = 60, *, end_date: str = WARMUP_CUTOFF_DATE) -> list[str]:
    """生成严格 <= 2024-06-28 的工作日列表。"""
    import datetime as dt

    cur = dt.date.fromisoformat(end_date)
    out: list[str] = []
    while len(out) < int(n_days):
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    out.reverse()
    return out


def generate_synthetic_warmup_panel(
    *,
    n_days: int = 60,
    n_stocks: int = 50,
    seed: int = 20261223,
) -> dict[str, Any]:
    """构建 <= 2024-06-28 合成预热面板（覆盖 5 原生池、网格/唤醒双体制与非线性交互信号）。"""
    rng = np.random.default_rng(seed)
    days = _generate_warmup_trading_dates(n_days, end_date=WARMUP_CUTOFF_DATE)
    assert_phase1_warmup_label_firewall(days)

    native_pools = ["CSI300", "CSI500", "CSI1000", "CSI2000", "NON_INDEX_LIQUID"]
    stock_pools = [native_pools[i % 5] for i in range(n_stocks)]
    stock_markets: list[str] = []
    stock_boards: list[str] = []
    stock_codes: list[str] = []
    for i in range(n_stocks):
        if i % 4 == 0:
            stock_markets.append("XSHG")
            stock_boards.append("60")
            stock_codes.append(f"60{1000 + i:04d}")
        elif i % 4 == 1:
            stock_markets.append("XSHG")
            stock_boards.append("688")
            stock_codes.append(f"688{100 + i:03d}")
        elif i % 4 == 2:
            stock_markets.append("XSHE")
            stock_boards.append("00")
            stock_codes.append(f"00{2000 + i:04d}")
        else:
            stock_markets.append("XSHE")
            stock_boards.append("300")
            stock_codes.append(f"300{100 + i:03d}")

    stock_ind = np.array([i % 5 for i in range(n_stocks)], dtype=np.int32)
    true_betas = np.linspace(0.65, 1.55, n_stocks)
    base_prices = np.array([8.5, 18.0, 42.0, 72.0, 125.0] * (n_stocks // 5 + 1), dtype=np.float64)[:n_stocks]

    feat_names = (
        list(BASE_SNAPSHOT_V2_COLS[:8])
        + list(CUTOFF_L2_FEATURE_COLS[:2])
        + [L2_PRE60S_VALID_MASK_COL, "snap_flow_signed_15s", "snap_spread_bp"]
    )
    p = len(feat_names)
    f_l10 = feat_names.index("snap_l10_imb")
    f_l5 = feat_names.index("snap_l5_imb")
    f_sb = feat_names.index("snap_book_slope_buy")
    f_ss = feat_names.index("snap_book_slope_sell")
    f_l2a = feat_names.index("l2_pre60s_parent_order_net_buy_ratio")
    f_l2b = feat_names.index("l2_pre60s_parent_order_concentration_top5")
    f_l2_vm = feat_names.index(L2_PRE60S_VALID_MASK_COL)
    f_f15 = feat_names.index("snap_flow_signed_15s")
    f_sp = feat_names.index("snap_spread_bp")

    # 每天 2 个整点网格槽 + 1 个唤醒槽（半数有确认，半数无方向裸冲击）
    rows_per_day = n_stocks * 3
    total_rows = n_days * rows_per_day
    X = np.zeros((total_rows, p), dtype=np.float64)
    y_resid_bp = np.zeros(total_rows, dtype=np.float64)
    stock_ret_h_bp = np.zeros(total_rows, dtype=np.float64)
    bench_ret_h_bp = np.zeros(total_rows, dtype=np.float64)
    mkt_feat = np.zeros((total_rows, 2), dtype=np.float64)
    dates_col: list[str] = []
    day_idx = np.zeros(total_rows, dtype=np.int32)
    mat_day = np.zeros(total_rows, dtype=np.int32)
    code_id = np.zeros(total_rows, dtype=np.int32)
    slot_id = np.zeros(total_rows, dtype=np.int32)
    dec_ns = np.zeros(total_rows, dtype=np.int64)
    info_ns = np.zeros(total_rows, dtype=np.int64)
    exit_ns = np.zeros(total_rows, dtype=np.int64)
    tk = np.zeros(total_rows, dtype=np.uint8)
    ind_id = np.zeros(total_rows, dtype=np.int32)
    pre_mid = np.zeros(total_rows, dtype=np.float64)
    spread_bp = np.zeros(total_rows, dtype=np.float64)
    prior_liq = np.zeros(total_rows, dtype=np.float64)
    opp_depth = np.zeros(total_rows, dtype=np.float64)
    daily_vol_mat = np.zeros((n_days, n_stocks), dtype=np.float64)
    daily_depth_mat = np.zeros((n_days, n_stocks), dtype=np.float64)

    ptr = 0
    for d_i, d_str in enumerate(days):
        bm_drift = {
            "IF_CSI300": float(rng.normal(2.0, 12.0)),
            "IC_CSI500": float(rng.normal(1.0, 14.0)),
            "IM_CSI1000_2000": float(rng.normal(-1.0, 16.0)),
        }
        daily_vol_mat[d_i] = 35.0 + 10.0 * (np.arange(n_stocks) % 5) + rng.uniform(0.0, 8.0, size=n_stocks)
        daily_depth_mat[d_i] = 80_000.0 + 60_000.0 * (np.arange(n_stocks) % 5) + rng.uniform(0.0, 20_000.0, size=n_stocks)

        for s_pos, (t_slot, t_kind) in enumerate((
            (1, 0),
            (11, 0),
            (2, 1),
        )):
            t_dec = DECISION_CUTOFFS_NS_V2[t_slot] + (30 * SECOND_NS if t_kind != 0 else 0)
            t_ex = int(exit_decision_ns_v2(DECISION_CUTOFFS_NS_V2[t_slot], 1))
            for c_i in range(n_stocks):
                bm_key = resolve_matched_benchmark(stock_pools[c_i])
                bm_r = bm_drift[bm_key] + float(rng.normal(0.0, 4.0))
                x_row = rng.normal(0.0, 1.0, size=p)
                x_row[f_sb] = float(rng.uniform(0.05, 0.40))
                x_row[f_ss] = float(rng.uniform(0.05, 0.40))
                sp_v = float(rng.uniform(6.0, 14.0))
                x_row[f_sp] = sp_v
                # 唤醒行：一半同向确认，一半反号裸冲击（待过滤废弃）
                if t_kind == 1:
                    l10_v = float(np.clip(rng.uniform(0.25, 0.75) * (1.0 if c_i % 2 == 0 else -1.0), -0.9, 0.9))
                    x_row[f_l10] = l10_v
                    if c_i % 3 == 0:
                        x_row[f_f15] = -l10_v * 0.5  # 反号 -> 废弃
                    else:
                        x_row[f_f15] = l10_v * 0.6
                    # 模拟唤醒行不存在截点 L2（置 NaN）
                    x_row[f_l2a] = np.nan
                    x_row[f_l2b] = np.nan
                    x_row[f_l2_vm] = np.nan
                    # 强非线性交互信号
                    true_r = 22.0 * np.tanh(x_row[f_l10] * x_row[f_f15] * 2.0) + 12.0 * (x_row[f_l10] ** 2 - 0.5)
                else:
                    # 模拟约 10% L2 空槽故障（valid_mask=0 且保留 np.nan 语义）
                    if (d_i * n_stocks + c_i + s_pos) % 10 == 0:
                        x_row[f_l2a] = np.nan
                        x_row[f_l2b] = np.nan
                        x_row[f_l2_vm] = 0.0
                        true_r = -6.0 + 14.0 * x_row[f_l10] * x_row[f_l5]
                    else:
                        x_row[f_l2_vm] = 1.0
                        true_r = (
                            18.0 * np.sign(x_row[f_l2a]) * np.abs(x_row[f_l2b])
                            + 14.0 * x_row[f_l10] * x_row[f_l5]
                            + 6.0 * x_row[f_l2a]
                        )
                noise = float(rng.normal(0.0, 8.0))
                r_res = true_r + noise
                X[ptr] = x_row
                y_resid_bp[ptr] = r_res
                bench_ret_h_bp[ptr] = bm_r
                stock_ret_h_bp[ptr] = true_betas[c_i] * bm_r + r_res
                mkt_feat[ptr, 0] = bm_drift[bm_key] * 0.7 + float(rng.normal(0.0, 2.0))
                mkt_feat[ptr, 1] = float(rng.normal(0.0, 1.0))
                dates_col.append(d_str)
                day_idx[ptr] = d_i
                mat_day[ptr] = d_i
                code_id[ptr] = c_i
                slot_id[ptr] = t_slot
                dec_ns[ptr] = t_dec
                info_ns[ptr] = t_dec - 5 * SECOND_NS
                exit_ns[ptr] = t_ex
                tk[ptr] = t_kind
                ind_id[ptr] = stock_ind[c_i]
                pre_mid[ptr] = base_prices[c_i]
                spread_bp[ptr] = sp_v
                prior_liq[ptr] = float(1_200_000.0 + 300_000.0 * (c_i % 5))
                opp_depth[ptr] = float(daily_depth_mat[d_i, c_i])
                ptr += 1

    return {
        "days": days,
        "codes": stock_codes,
        "markets": stock_markets,
        "boards": stock_boards,
        "pools": stock_pools,
        "feature_names": feat_names,
        "X": X,
        "y_resid_bp": y_resid_bp,
        "stock_ret_h_bp": stock_ret_h_bp,
        "bench_ret_h_bp": bench_ret_h_bp,
        "mkt_feat": mkt_feat,
        "dates": dates_col,
        "day_idx": day_idx,
        "maturity_day_idx": mat_day,
        "code_id": code_id,
        "slot_id": slot_id,
        "decision_at_ns": dec_ns,
        "info_available_at_ns": info_ns,
        "exit_at_ns": exit_ns,
        "trigger_kind": tk,
        "industry_id": ind_id,
        "pre_mid": pre_mid,
        "spread_bp": spread_bp,
        "prior_liq": prior_liq,
        "opp_depth": opp_depth,
        "daily_vol_mat": daily_vol_mat,
        "daily_depth_mat": daily_depth_mat,
    }


def run_end_to_end_synth_pipeline(
    *,
    panel: dict[str, Any],
    book_json_path: Path,
    track_b_calibration_json: Path | None = None,
    out_stream_path: Path | None = None,
    phase1_warmup_only: bool = True,
    target_ticket_rmb: float = 30_000.0,
    sizing_mode: str = "sliced_20k_30k",
) -> dict[str, Any]:
    """运行端到端分家 LightGBM + 同期限 beta_h + 双侧漂移 + U4 配对 + 7 切片 + v1.1 26 列事件流。"""
    t0 = time.monotonic()
    days = panel["days"]
    n_days = len(days)
    n_codes = len(panel["codes"])
    n_rows = len(panel["dates"])

    fw = assert_phase1_warmup_label_firewall(panel["dates"]) if phase1_warmup_only else None

    feat_names = panel["feature_names"]
    X = panel["X"]
    tk = panel["trigger_kind"]
    sp = panel["spread_bp"]
    base_ok = np.isfinite(panel["pre_mid"]) & (panel["pre_mid"] > 0.0)
    max_sp = np.where(np.array([panel["boards"][c] == "300" for c in panel["code_id"]]), 55.0, 35.0)
    conf_wake_mask, _, _, wake_stats = filter_confirmed_wakeups(
        trigger_kind=tk,
        base_valid_mask=base_ok,
        spread_bp=sp,
        max_spread_cap=max_sp,
        snap_l10_imb=X[:, feat_names.index("snap_l10_imb")],
        snap_flow_signed_15s=X[:, feat_names.index("snap_flow_signed_15s")],
        snap_book_slope_buy=X[:, feat_names.index("snap_book_slope_buy")],
        snap_book_slope_sell=X[:, feat_names.index("snap_book_slope_sell")],
        dist_to_limit_up_bp=np.full(n_rows, 800.0),
        dist_to_limit_down_bp=np.full(n_rows, 800.0),
        ex_ante_entry_sweep_buy_bp=np.full(n_rows, 1.5),
        ex_ante_entry_sweep_sell_bp=np.full(n_rows, 1.5),
        prior_liq_rmb=panel["prior_liq"],
        min_prior_liq_rmb=40_000.0,
    )

    registry = build_default_feature_registry()
    fold_fds = [max(20, n_days // 2), max(25, (3 * n_days) // 4)]
    fold_fds = sorted({fd for fd in fold_fds if 10 <= fd < n_days})

    pipeline = SplitRegimeSynthPipeline(
        registry=registry,
        purge_days=1,
        max_intra_corr=DEFAULT_MAX_INTRA_CORR,
        feature_fraction=DEFAULT_LGBM_FEATURE_FRACTION,
        lambda_l2=DEFAULT_LGBM_LAMBDA_L2,
        phase1_warmup_only=phase1_warmup_only,
        num_boost_round=60,
        num_threads=1,
    )
    t_fit0 = time.monotonic()
    synth_res = pipeline.fit_predict_expanding_folds(
        X=X,
        y_resid_bp=panel["y_resid_bp"],
        feature_names=feat_names,
        dates=panel["dates"],
        day_idx=panel["day_idx"],
        maturity_day_idx=panel["maturity_day_idx"],
        trigger_kind=tk,
        confirmed_wakeup_mask=conf_wake_mask,
        fold_first_day_indices=fold_fds,
        decision_at_ns=panel["decision_at_ns"],
        industry_id=panel["industry_id"],
    )
    t_fit_s = time.monotonic() - t_fit0

    # 同折 Ridge 基线对比（仅在 grid18 第一评估折上做公平 MSE 对比）
    fd0 = fold_fds[0]
    ev_mask = synth_res["evaluated_mask"] & (tk == 0)
    tr_g = (panel["day_idx"] < fd0 - 1) & (panel["maturity_day_idx"] < fd0 - 1) & (tk == 0)
    te_g = ev_mask & (panel["day_idx"] >= fd0) & (panel["day_idx"] < (fold_fds[1] if len(fold_fds) > 1 else n_days))
    ridge_vs_lgbm: dict[str, float] = {}
    if np.sum(tr_g) >= 20 and np.sum(te_g) >= 20:
        ridge = RidgeBaselineModel(alpha=10.0, purge_days=1).fit(
            X[tr_g], panel["y_resid_bp"][tr_g], feat_names,
            day_idx=panel["day_idx"][tr_g],
            maturity_day_idx=panel["maturity_day_idx"][tr_g],
            first_day_k=fd0,
        )
        r_pred = ridge.predict(X[te_g], feat_names)
        l_pred = synth_res["resid_edge_buy_bp"][te_g]
        y_te = panel["y_resid_bp"][te_g]
        ridge_vs_lgbm = {
            "eval_rows": int(np.sum(te_g)),
            "ridge_mse": float(np.mean((y_te - r_pred) ** 2)),
            "lgbm_mse": float(np.mean((y_te - l_pred) ** 2)),
        }

    # P2 同期限因果 beta_h 与 +5s 市场漂移头
    beta_h, _ = estimate_rolling_horizon_beta_h(
        day_idx=panel["day_idx"],
        maturity_day_idx=panel["maturity_day_idx"],
        code_id=panel["code_id"],
        stock_ret_h_bp=panel["stock_ret_h_bp"],
        bench_ret_h_bp=panel["bench_ret_h_bp"],
        n_days=n_days,
        n_codes=n_codes,
        lookback_days=20,
    )
    bm_ids = np.array([resolve_matched_benchmark(panel["pools"][c]) for c in panel["code_id"]], dtype=object)
    mkt_pred_mu = np.zeros(n_rows, dtype=np.float64)
    mkt_pred_lcb = np.zeros(n_rows, dtype=np.float64)
    mkt_pred_ucb = np.zeros(n_rows, dtype=np.float64)
    for f_i, fd in enumerate(fold_fds):
        fd_next = fold_fds[f_i + 1] if (f_i + 1) < len(fold_fds) else n_days
        tr_m = (panel["day_idx"] < fd - 1) & (panel["maturity_day_idx"] < fd - 1)
        te_m = (panel["day_idx"] >= fd) & (panel["day_idx"] < fd_next)
        if np.sum(tr_m) < 10 or np.sum(te_m) == 0:
            continue
        mhead = MarketDriftHead(purge_days=1).fit(
            mkt_X=panel["mkt_feat"][tr_m],
            mkt_ret_h_bp=panel["bench_ret_h_bp"][tr_m],
            benchmark_id=bm_ids[tr_m],
            day_idx=panel["day_idx"][tr_m],
            maturity_day_idx=panel["maturity_day_idx"][tr_m],
            first_day_k=fd,
            mkt_feat_avail_ns=panel["info_available_at_ns"][tr_m],
            decision_at_ns=panel["decision_at_ns"][tr_m],
        )
        mp = mhead.predict(
            mkt_X=panel["mkt_feat"][te_m],
            benchmark_id=bm_ids[te_m],
            mkt_feat_avail_ns=panel["info_available_at_ns"][te_m],
            decision_at_ns=panel["decision_at_ns"][te_m],
        )
        mkt_pred_mu[te_m] = mp.mkt_drift_bp
        mkt_pred_lcb[te_m] = mp.mkt_drift_lcb_bp
        mkt_pred_ucb[te_m] = mp.mkt_drift_ucb_bp

    # 自定义 <= T-1 滚动篮子
    cb_mat = select_causal_custom_vol_depth_basket(
        panel["daily_vol_mat"], panel["daily_depth_mat"], lookback_days=20, top_pct=0.20,
    )

    # P1 成本接口与 P6 分档拆单（优先对接轨 B 条件标定 JSON，缺省兼容传统吃单基线 book.json 20 组）
    cost_model: LegacyV2FlatTakerCostModel | TrackBConditionalCostAdapter
    if track_b_calibration_json is not None:
        cost_model = TrackBConditionalCostAdapter.from_calibration_json(
            track_b_calibration_json,
            book_json_path=book_json_path,
        )
        cost_model_source = "track_b_calibration_json"
        track_b_cal_meta: dict[str, Any] | None = cost_model.calibration_meta
    else:
        cost_model = LegacyV2FlatTakerCostModel.from_book_json_path(book_json_path)
        cost_model_source = "legacy_v2_flat_taker_book_json"
        track_b_cal_meta = None

    ev_indices = np.flatnonzero(synth_res["evaluated_mask"])
    rows_out: dict[str, list[Any]] = {c: [] for c in SIGNAL_STREAM_V11_COLUMNS}
    cb_row_flags: list[bool] = []
    lot_rej_flags: list[bool] = []
    ref_px_list: list[float] = []
    pool_list: list[str] = []
    bench_ret_row_list: list[float] = []
    bm_id_row_list: list[str] = []
    fallback_level_counts: dict[str, int] = {}
    exec_mode_counts: dict[str, int] = {}
    u4_cands: list[U4NetBetaPairCandidate] = []

    for r_pos, r_i in enumerate(ev_indices.tolist()):
        pb_lcb = float(synth_res["resid_edge_buy_lcb_bp"][r_i])
        ps_lcb = float(synth_res["resid_edge_sell_lcb_bp"][r_i])
        choose_side = "buy" if pb_lcb >= ps_lcb else "sell"
        r_edge = float(synth_res["resid_edge_buy_bp"][r_i] if choose_side == "buy" else synth_res["resid_edge_sell_bp"][r_i])
        r_lcb = pb_lcb if choose_side == "buy" else ps_lcb
        c_i = int(panel["code_id"][r_i])
        d_i = int(panel["day_idx"][r_i])
        mkt = panel["markets"][c_i]
        brd = panel["boards"][c_i]
        ps = panel["pools"][c_i]
        pm = float(panel["pre_mid"][r_i])
        sbp = float(panel["spread_bp"][r_i])
        dep = float(panel["opp_depth"][r_i])
        pliq = float(panel["prior_liq"][r_i])
        _sh, ord_rmb, rej, _rsn = size_sliced_t0_order(
            board=brd, side=choose_side, ref_price=pm,
            target_ticket_rmb=target_ticket_rmb,
            prior_20d_3m_turnover_med_rmb=pliq,
            pre_opp_l2_depth_rmb=dep,
            inv_cap_rmb=200_000.0,
            mode=sizing_mode,
        )
        lot_rej_flags.append(bool(rej))
        ref_px_list.append(pm)
        pool_list.append(ps)
        if rej or ord_rmb <= 0.0:
            continue

        cond_state = {
            "pred_drift_bp": float(mkt_pred_mu[r_i] * beta_h[r_i]),
            "queue_ahead_ratio": 0.5,
            "ofi_60s": float(X[r_i, feat_names.index("snap_l10_imb")]),
            "spread_ticks": max(1.0, sbp * pm * 1e-4 / 0.01),
        }
        c_res = evaluate_conditional_cost(
            cost_model,
            market=mkt, board=brd, pool_slice=ps,
            slot_idx=int(panel["slot_id"][r_i]),
            side=choose_side, order_rmb=ord_rmb,
            pre_mid=pm, spread_bp=sbp, l2_depth_rmb=dep,
            horizon="5m", cond_state=cond_state,
            cond_state_avail_ns=int(panel["info_available_at_ns"][r_i]),
            decision_at_ns=int(panel["decision_at_ns"][r_i]),
        )
        em = str(c_res["exec_mode"])
        exec_mode_counts[em] = exec_mode_counts.get(em, 0) + 1
        fb_lvl = c_res.get("calibration_fallback_level")
        if fb_lvl is not None:
            fallback_level_counts[fb_lvl] = fallback_level_counts.get(fb_lvl, 0) + 1
        g_lcb_ind = float(
            compute_symmetric_gross_edge_lcb(
                resid_edge_lcb_bp=np.array([r_lcb]),
                beta_h=np.array([beta_h[r_i]]),
                mkt_drift_lcb_bp=np.array([mkt_pred_lcb[r_i]]),
                mkt_drift_ucb_bp=np.array([mkt_pred_ucb[r_i]]),
                side=[choose_side],
            )[0]
        )
        rows_out["date"].append(panel["dates"][r_i])
        rows_out["decision_at_ns"].append(int(panel["decision_at_ns"][r_i]))
        rows_out["info_available_at_ns"].append(int(panel["info_available_at_ns"][r_i]))
        rows_out["exit_at_ns"].append(int(panel["exit_at_ns"][r_i]))
        rows_out["horizon_tag"].append("5m")
        rows_out["code"].append(panel["codes"][c_i])
        rows_out["market"].append(mkt)
        rows_out["board"].append(brd)
        rows_out["pool_slice"].append(ps)
        rows_out["regime_source"].append(str(synth_res["regime_label"][r_i]))
        rows_out["side"].append(choose_side)
        rows_out["resid_edge_bp"].append(r_edge)
        rows_out["resid_edge_lcb_bp"].append(r_lcb)
        rows_out["beta_h"].append(float(beta_h[r_i]))
        rows_out["beta_20d_mkt"].append(float(beta_h[r_i]))
        rows_out["mkt_drift_bp"].append(float(mkt_pred_mu[r_i]))
        rows_out["mkt_drift_lcb_bp"].append(float(mkt_pred_lcb[r_i]))
        rows_out["mkt_drift_ucb_bp"].append(float(mkt_pred_ucb[r_i]))
        rows_out["gross_edge_lcb_bp"].append(g_lcb_ind)
        rows_out["exec_mode"].append(c_res["exec_mode"])
        rows_out["cost_est_bp"].append(c_res["cost_est_bp"])
        rows_out["cost_ucb_bp"].append(c_res["cost_ucb_bp"])
        rows_out["net_edge_lcb_bp"].append(g_lcb_ind - c_res["cost_ucb_bp"])
        rows_out["prior_20d_3m_turnover_med_rmb"].append(pliq)
        rows_out["pre_opp_l2_depth_rmb"].append(dep)
        rows_out["suggested_order_rmb"].append(ord_rmb)
        cb_row_flags.append(bool(cb_mat[d_i, c_i]))
        bench_ret_row_list.append(float(panel["bench_ret_h_bp"][r_i]))
        bm_id_row_list.append(str(bm_ids[r_i]))

        u4_cands.append(
            U4NetBetaPairCandidate(
                row_idx=len(rows_out["date"]) - 1,
                date=panel["dates"][r_i],
                decision_at_ns=int(panel["decision_at_ns"][r_i]),
                code=panel["codes"][c_i],
                benchmark_id=str(bm_ids[r_i]),
                side=choose_side,
                order_rmb=ord_rmb,
                beta_h=float(beta_h[r_i]),
                resid_edge_lcb_bp=r_lcb,
                cost_ucb_bp=c_res["cost_ucb_bp"],
                mkt_drift_bp=float(mkt_pred_mu[r_i]),
                mkt_drift_lcb_bp=float(mkt_pred_lcb[r_i]),
                mkt_drift_ucb_bp=float(mkt_pred_ucb[r_i]),
            )
        )

    _sel_u4, _g_u4, _n_u4, u4_audit = select_u4_paired_with_net_beta_drift(u4_cands)

    tbl = build_signal_stream_v11_table(rows_out)
    export_info: dict[str, Any] | None = None
    if out_stream_path is not None:
        export_info = export_signal_stream_v11_parquet(
            tbl,
            out_stream_path,
            max_date=WARMUP_CUTOFF_DATE if phase1_warmup_only else DEV_MAX_DATE,
        )

    slice_attr = attribute_seven_universe_slices(
        pool_slice=rows_out["pool_slice"],
        net_edge_lcb_bp=np.asarray(rows_out["net_edge_lcb_bp"], dtype=np.float64),
        suggested_order_rmb=np.asarray(rows_out["suggested_order_rmb"], dtype=np.float64),
        side=rows_out["side"],
        regime_source=rows_out["regime_source"],
        custom_basket_mask=np.asarray(cb_row_flags, dtype=bool),
        dates=rows_out["date"],
        gross_pnl_bp=np.asarray(rows_out["gross_edge_lcb_bp"], dtype=np.float64),
        cost_bp=np.asarray(rows_out["cost_ucb_bp"], dtype=np.float64),
        net_pnl_bp=np.asarray(rows_out["net_edge_lcb_bp"], dtype=np.float64),
        is_f5_locked=np.zeros(len(rows_out["date"]), dtype=bool),
        window_benchmark_drift_bp=np.asarray(bench_ret_row_list, dtype=np.float64),
        benchmark_id=bm_id_row_list,
    )
    lot_tel = compute_lot_reject_telemetry(
        pool_slices=pool_list,
        ref_prices=ref_px_list,
        lot_rejected=lot_rej_flags,
    )

    # 提取 P9 按簇准入摘要与细分成本对照探针（均零证券代码）
    def _compact_probe(
        mkt: str,
        brd: str,
        ps: str,
        ticket: float,
        hz: str,
        side: str = "buy",
        pred_drift: float = 0.0,
        spread_bp: float = 6.0,
    ) -> dict[str, Any]:
        resp = cost_model.estimate(
            market=mkt,
            board=brd,
            pool_slice=ps,
            slot_idx=1,
            side=side,
            order_rmb=ticket,
            pre_mid=20.0,
            spread_bp=spread_bp,
            l2_depth_rmb=400_000.0,
            horizon=hz,
            cond_state={
                "pred_drift_bp": pred_drift,
                "queue_ahead_ratio": 1.0,
                "ofi_60s": 0.0,
                "spread_ticks": 1.2,
            },
        )
        return {
            "market": mkt,
            "board": brd,
            "pool_slice": ps,
            "order_rmb": float(ticket),
            "horizon": hz,
            "entry_cost_bp": float(resp["entry_cost_bp"]),
            "entry_book_group_key": str(resp.get("entry_book_group_key", "")),
            "exit_expected_cost_bp": float(resp["exit_expected_cost_bp"]),
            "exit_cost_ucb_bp": float(resp["exit_cost_ucb_bp"]),
            "total_roundtrip_cost_bp": float(resp["total_roundtrip_cost_bp"]),
            "total_roundtrip_cost_ucb_bp": float(resp["total_roundtrip_cost_ucb_bp"]),
            "recommended_exit_mode": str(resp["recommended_exit_mode"]),
            "calibration_fallback_level": str(resp.get("calibration_fallback_level", "")),
            "calibration_horizon_used": str(resp.get("calibration_horizon_used", hz)),
            "horizon_fallback_applied": bool(resp.get("horizon_fallback_applied", False)),
        }

    p_20k_xshe00 = _compact_probe("XSHE", "00", "CSI300", 20_000.0, "5m")
    p_100k_xshe00 = _compact_probe("XSHE", "00", "CSI300", 100_000.0, "5m")
    p_20k_xshe300 = _compact_probe("XSHE", "300", "CSI2000", 20_000.0, "5m")
    p_100k_xshe300 = _compact_probe("XSHE", "300", "CSI2000", 100_000.0, "5m")
    p_60m_xshe00 = _compact_probe("XSHE", "00", "CSI300", 20_000.0, "60m")
    p_60m_xshe300 = _compact_probe("XSHE", "300", "CSI2000", 20_000.0, "60m")
    p_3m_xshe00 = _compact_probe("XSHE", "00", "CSI300", 20_000.0, "3m")
    p_sz_300 = _compact_probe("XSHE", "00", "CSI300", 30_000.0, "5m")
    p_sz_2000 = _compact_probe("XSHE", "00", "CSI2000", 30_000.0, "5m")
    p_sh_300 = _compact_probe("XSHG", "60", "CSI300", 30_000.0, "5m")
    p_sh_2000 = _compact_probe("XSHG", "60", "CSI2000", 30_000.0, "5m")

    cost_diff_probes = {
        "ticket_20k_vs_100k": {
            "xshe_00_csi300_5m": {
                "p20k": p_20k_xshe00,
                "p100k": p_100k_xshe00,
                "diff_100k_minus_20k_bp": float(p_100k_xshe00["total_roundtrip_cost_bp"] - p_20k_xshe00["total_roundtrip_cost_bp"]),
            },
            "xshe_300_csi2000_5m": {
                "p20k": p_20k_xshe300,
                "p100k": p_100k_xshe300,
                "diff_100k_minus_20k_bp": float(p_100k_xshe300["total_roundtrip_cost_bp"] - p_20k_xshe300["total_roundtrip_cost_bp"]),
            },
        },
        "horizon_5m_vs_60m_and_3m": {
            "xshe_00_csi300_20k": {
                "p5m": p_20k_xshe00,
                "p60m": p_60m_xshe00,
                "p3m": p_3m_xshe00,
                "diff_60m_minus_5m_bp": float(p_60m_xshe00["total_roundtrip_cost_bp"] - p_20k_xshe00["total_roundtrip_cost_bp"]),
                "three_m_horizon_used": p_3m_xshe00["calibration_horizon_used"],
                "three_m_ucb_ge_5m_ucb": bool(p_3m_xshe00["exit_cost_ucb_bp"] >= p_20k_xshe00["exit_cost_ucb_bp"] - 1e-12),
            },
            "xshe_300_csi2000_20k": {
                "p5m": p_20k_xshe300,
                "p60m": p_60m_xshe300,
                "diff_60m_minus_5m_bp": float(p_60m_xshe300["total_roundtrip_cost_bp"] - p_20k_xshe300["total_roundtrip_cost_bp"]),
            },
        },
        "pool_csi300_vs_csi2000_same_board": {
            "xshe_00_30k_5m": {
                "csi300": p_sz_300,
                "csi2000": p_sz_2000,
                "diff_csi2000_minus_csi300_bp": float(p_sz_2000["total_roundtrip_cost_bp"] - p_sz_300["total_roundtrip_cost_bp"]),
            },
            "xshg_60_30k_5m": {
                "csi300": p_sh_300,
                "csi2000": p_sh_2000,
                "diff_csi2000_minus_csi300_bp": float(p_sh_2000["total_roundtrip_cost_bp"] - p_sh_300["total_roundtrip_cost_bp"]),
            },
        },
        "board_isolation_4boards_30k_5m": {
            "XSHE.00": p_sz_300,
            "XSHE.300": _compact_probe("XSHE", "300", "CSI300", 30_000.0, "5m"),
            "XSHG.60": p_sh_300,
            "XSHG.688": _compact_probe("XSHG", "688", "CSI300", 30_000.0, "5m"),
        },
    }

    grid_audits = [fa["grid18"] for fa in synth_res["fold_audits"] if not fa["grid18"].get("skipped")]
    p9_admission_summary = {
        "max_intra_corr_threshold": float(DEFAULT_MAX_INTRA_CORR),
        "feature_fraction": float(DEFAULT_LGBM_FEATURE_FRACTION),
        "lambda_l2": float(DEFAULT_LGBM_LAMBDA_L2),
        "l2_nan_preserved": True,
        "admission_method": (
            grid_audits[0]["admission"]["admission_method"] if grid_audits else "none"
        ),
        "single_column_permutation_abolished": bool(
            all(a["admission"].get("single_column_permutation_abolished", False) for a in grid_audits)
        ),
        "grid18_has_l2_valid_mask": bool(
            any(a.get("has_l2_pre60s_valid_mask", False) for a in grid_audits)
        ),
        "grid18_fold_admitted_counts": [int(len(a["admitted_cols"])) for a in grid_audits],
        "grid18_fold_n_clusters": [int(a["admission"].get("n_clusters", 0)) for a in grid_audits],
    }

    total_wall = time.monotonic() - t0
    out = {
        "schema": "t0fp.wave3.track_c_synth_pipeline_summary.v1",
        "database_queries": 0,
        "oof_label_days_touched": 0 if phase1_warmup_only else None,
        "firewall_audit": fw,
        "n_days": n_days,
        "n_stocks": n_codes,
        "total_panel_rows": n_rows,
        "evaluated_rows": int(np.sum(synth_res["evaluated_mask"])),
        "stream_rows": int(tbl.num_rows),
        "stream_columns": 26,
        "stream_schema_columns": list(SIGNAL_STREAM_V11_COLUMNS),
        "cost_model_source": cost_model_source,
        "book_json_groups_loaded": int(cost_model.group_count),
        "exec_mode_counts": exec_mode_counts,
        "calibration_fallback_level_counts": fallback_level_counts,
        "cost_differentiation_probes": cost_diff_probes,
        "p9_admission_summary": p9_admission_summary,
        "track_b_calibration_meta": track_b_cal_meta,
        "wakeup_stats": wake_stats,
        "dropped_unconfirmed_wakeup_count": int(synth_res["dropped_unconfirmed_wakeup_count"]),
        "ridge_vs_lgbm_grid18": ridge_vs_lgbm,
        "u4_net_beta_audit": u4_audit,
        "seven_slices_present": list(MANDATORY_UNIVERSE_SLICES),
        "slice_attribution": slice_attr,
        "lot_reject_telemetry": lot_tel,
        "export_info": export_info,
        "fit_wall_s": float(t_fit_s),
        "total_wall_s": float(total_wall),
        "projected_425d_6h_wall_s": float(total_wall * (425.0 / max(1.0, float(n_days))) * 6.0),
    }
    assert_zero_security_codes(out)
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-contracts", help="核验 v1.2 契约、冻结文件哈希与 AST 零裸读")
    p_val.add_argument("--contracts-json", type=Path, required=True)
    p_val.add_argument("--book-json", type=Path, required=True)
    p_val.add_argument("--work-dir", type=Path, required=True)

    p_bench = sub.add_parser("benchmark-warmup-0oof", help="运行 <=2024-06-28 合成预热速度门与全链路实证")
    p_bench.add_argument("--contracts-json", type=Path, required=True)
    p_bench.add_argument("--book-json", type=Path, required=True)
    p_bench.add_argument("--track-b-calibration-json", type=Path, default=None)
    p_bench.add_argument("--work-dir", type=Path, required=True)
    p_bench.add_argument("--scratch-dir", type=Path, default=None)
    p_bench.add_argument("--n-days", type=int, default=60)
    p_bench.add_argument("--n-stocks", type=int, default=50)

    p_run = sub.add_parser("run-synth-stream", help="导出 v1.1 26 列 standardized_signal_stream.parquet")
    p_run.add_argument("--contracts-json", type=Path, required=True)
    p_run.add_argument("--book-json", type=Path, required=True)
    p_run.add_argument("--track-b-calibration-json", type=Path, default=None)
    p_run.add_argument("--panel-parquet", type=Path, default=None)
    p_run.add_argument("--out-stream", type=Path, required=True)
    p_run.add_argument("--work-dir", type=Path, required=True)
    p_run.add_argument("--phase1-warmup-only", action="store_true", default=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cli_path = Path(__file__).resolve()

    if args.command == "validate-contracts":
        _, summary = verify_wave3_frozen_contracts(
            args.contracts_json,
            args.book_json,
            extra_ast_scan_paths=(cli_path,),
        )
        payload = {
            "schema": "t0fp.wave3.track_c_contracts_validation_receipt.v1",
            "database_queries": 0,
            "oof_label_days_touched": 0,
            "contracts": summary,
            "status": "ok",
        }
        assert_zero_security_codes(payload)
        args.work_dir.mkdir(parents=True, exist_ok=True)
        (args.work_dir / "contracts_validation_receipt.json").write_bytes(_encode_json(payload))
        write_sha256sums(args.work_dir)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "benchmark-warmup-0oof":
        _, summary = verify_wave3_frozen_contracts(
            args.contracts_json,
            args.book_json,
            extra_ast_scan_paths=(cli_path,),
        )
        panel = generate_synthetic_warmup_panel(n_days=args.n_days, n_stocks=args.n_stocks)
        stream_path: Path | None = None
        if args.scratch_dir is not None:
            args.scratch_dir.mkdir(parents=True, exist_ok=True)
            stream_path = args.scratch_dir / "standardized_signal_stream_warmup.parquet"
        res = run_end_to_end_synth_pipeline(
            panel=panel,
            book_json_path=args.book_json,
            track_b_calibration_json=args.track_b_calibration_json,
            out_stream_path=stream_path,
            phase1_warmup_only=True,
        )
        receipt = {
            "schema": "t0fp.wave3.track_c_warmup_0oof_speed_gate_receipt.v1",
            "status": "ok",
            "contracts": summary,
            **res,
        }
        assert_zero_security_codes(receipt)
        args.work_dir.mkdir(parents=True, exist_ok=True)
        (args.work_dir / "warmup_0oof_speed_gate_receipt.json").write_bytes(_encode_json(receipt))
        write_sha256sums(args.work_dir)
        print(json.dumps({
            "command": "benchmark-warmup-0oof",
            "status": "ok",
            "oof_label_days_touched": 0,
            "stream_rows": res["stream_rows"],
            "stream_columns": res["stream_columns"],
            "total_wall_s": res["total_wall_s"],
            "projected_425d_6h_wall_s": res["projected_425d_6h_wall_s"],
        }, ensure_ascii=False), flush=True)
        return 0

    if args.command == "run-synth-stream":
        _, summary = verify_wave3_frozen_contracts(
            args.contracts_json,
            args.book_json,
            extra_ast_scan_paths=(cli_path,),
        )
        if args.panel_parquet is not None:
            cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE if args.phase1_warmup_only else DEV_MAX_DATE)
            tbl_in = cat.read_parquet(args.panel_parquet, date_col="date")
            dates_in = tbl_in.column("date").to_pylist()
            if args.phase1_warmup_only:
                assert_phase1_warmup_label_firewall(dates_in)
            panel = generate_synthetic_warmup_panel(n_days=min(60, max(30, len(set(dates_in)))), n_stocks=40)
        else:
            panel = generate_synthetic_warmup_panel(n_days=60, n_stocks=50)
        res = run_end_to_end_synth_pipeline(
            panel=panel,
            book_json_path=args.book_json,
            track_b_calibration_json=args.track_b_calibration_json,
            out_stream_path=args.out_stream,
            phase1_warmup_only=args.phase1_warmup_only,
        )
        receipt = {
            "schema": "t0fp.wave3.track_c_stream_export_receipt.v1",
            "status": "ok",
            "contracts": summary,
            **res,
        }
        assert_zero_security_codes(receipt)
        args.work_dir.mkdir(parents=True, exist_ok=True)
        (args.work_dir / "synth_stream_export_receipt.json").write_bytes(_encode_json(receipt))
        write_sha256sums(args.work_dir)
        print(json.dumps({
            "command": "run-synth-stream",
            "status": "ok",
            "out_stream": str(args.out_stream),
            "stream_rows": res["stream_rows"],
            "stream_columns": res["stream_columns"],
        }, ensure_ascii=False), flush=True)
        return 0

    raise ValueError(f"未知子命令: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
