"""回归测试：沪深 T0 推倒重来早盘锚点与底层物理硬伤修复。"""
from __future__ import annotations

from hashlib import sha256
import inspect
import json
import math
from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    DynamicT1RelayLedger,
)
from research.t0_relay_ledger.portfolio_templates import (
    build_t0_capacity_concentrated_weights,
    scan_warmup_capital_curves,
)
from research.t0_track_b.panel_v2_schema import (
    FLAG_BOOK_VALID,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_L1_HALTED,
)
from research.t0_track_b.panel_v4_schema import FLAG_OPEN5M_RCLOCK_TIMELY
from research.t0_wave3_joint_oof.data_loader import MarketPanelBundle
from research.t0_wave4_joint_oof.continuous_sizing import (
    DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
    build_stock_ex_ante_sweep_curve,
)
from research.t0_wave4_joint_oof.decay_curve_engine import (
    build_dual_anchor_horizon_targets,
    fit_predict_wave4_asymmetric_fold,
)
from research.t0_wave4_joint_oof.feature_mount import (
    S3_SZSE344_DEV425_PREFIX,
    S3_W4_TRACK2,
    W4_DAILY_COLS,
    W4_MINUTE_COLS,
    attach_wave4_track2_features_to_panel,
    filter_szse344_collection_before_open,
)
from research.t0_wave4_joint_oof.orchestrator import (
    _W4IntradayPanelIndex,
    _is_resting_book_unlocked,
    _resolve_w4_f5_settlement_per_horizon,
)
from research.t0_wave4_joint_oof.physics_probes import (
    FinancialPhysicsInvariantError,
    assert_financial_physics_invariants,
    assert_fold_balance_and_activity,
    assert_formal_trial_ledger_burn_guard,
    assert_legacy_factor_coverage,
    assert_phi_calibration_nonempty,
    assert_prediction_amplitude_sane,
    assert_true_lock_and_tail_prior_physics,
)
from research.t0_wave4_joint_oof.stopping_and_replacement import (
    StoppingAndReplacementConfig,
    evaluate_bellman_continuation_rmb,
)


def test_resting_book_unlocked_distinguishes_quiet_book_from_true_lock() -> None:
    ok_flag = int(FLAG_BOOK_VALID)
    assert _is_resting_book_unlocked(
        state_flag=ok_flag,
        side="buy",
        pre_bid1=10.0,
        pre_ask1=10.01,
        ld_px=9.0,
        lu_px=11.0,
        pre_d10_opp_rmb=150_000.0,
    )
    # 涨停封板
    assert not _is_resting_book_unlocked(
        state_flag=ok_flag,
        side="buy",
        pre_bid1=10.99,
        pre_ask1=11.0,
        ld_px=9.0,
        lu_px=11.0,
        pre_d10_opp_rmb=150_000.0,
    )
    # 停牌
    assert not _is_resting_book_unlocked(
        state_flag=ok_flag | int(FLAG_L1_HALTED),
        side="sell",
        pre_bid1=10.0,
        pre_ask1=10.01,
        ld_px=9.0,
        lu_px=11.0,
        pre_d10_opp_rmb=150_000.0,
    )
    # 对手盘深度为 0
    assert not _is_resting_book_unlocked(
        state_flag=ok_flag,
        side="sell",
        pre_bid1=10.0,
        pre_ask1=10.01,
        ld_px=9.0,
        lu_px=11.0,
        pre_d10_opp_rmb=0.0,
    )


def test_resolve_f5_settlement_supports_4tuple_and_8tuple_quiet_book() -> None:
    dates = ["2024-06-03", "2024-06-04"]
    lim_up = {d: {"000001": 11.0} for d in dates}
    lim_dn = {d: {"000001": 9.0} for d in dates}
    t0 = 10 * 3600 * 1_000_000_000
    t1 = t0 + 60 * 1_000_000_000

    # 8 元组：无新快照但静止盘口仍未封板，应立即按静止买一价开板
    idx8 = _W4IntradayPanelIndex(
        dates=dates,
        codes_vocab=["000001"],
        by_dc={
            (0, 0): (
                np.array([t1], dtype=np.int64),
                np.array([np.nan], dtype=np.float32),
                np.array([np.nan], dtype=np.float32),
                np.array([FLAG_BOOK_VALID | FLAG_ENTRY_NEXT_SELL_LOCKED], dtype=np.uint8),
                np.array([10.02], dtype=np.float32),
                np.array([10.03], dtype=np.float32),
                np.array([200_000.0], dtype=np.float32),
                np.array([200_000.0], dtype=np.float32),
            ),
        },
    )
    s_di, s_d, _s_clk, s_px = _resolve_w4_f5_settlement_per_horizon(
        di=0,
        ci=0,
        exit_at_ns=t0,
        dates=dates,
        code="000001",
        side="buy",
        panel_index=idx8,
        daily_limit_ups=lim_up,
        daily_limit_downs=lim_dn,
    )
    assert s_di == 0 and s_d == "2024-06-03"
    assert abs(s_px - 10.02) < 1e-4

    # 8 元组：买一触及跌停则仍判真封死（窗口末右删失）
    idx8_lock = _W4IntradayPanelIndex(
        dates=dates,
        codes_vocab=["000001"],
        by_dc={
            (0, 0): (
                np.array([t1], dtype=np.int64),
                np.array([np.nan], dtype=np.float32),
                np.array([np.nan], dtype=np.float32),
                np.array([FLAG_BOOK_VALID | FLAG_ENTRY_NEXT_SELL_LOCKED], dtype=np.uint8),
                np.array([9.00], dtype=np.float32),
                np.array([9.01], dtype=np.float32),
                np.array([200_000.0], dtype=np.float32),
                np.array([0.0], dtype=np.float32),
            ),
        },
    )
    s_di_l, s_d_l, _s_clk_l, s_px_l = _resolve_w4_f5_settlement_per_horizon(
        di=0,
        ci=0,
        exit_at_ns=t0,
        dates=dates,
        code="000001",
        side="buy",
        panel_index=idx8_lock,
        daily_limit_ups=lim_up,
        daily_limit_downs=lim_dn,
    )
    assert s_di_l == len(dates) and s_d_l is None and math.isnan(s_px_l)

    # 4 元组向后兼容：遇到锁死位仍跳过并返回右删失
    idx4 = _W4IntradayPanelIndex(
        dates=dates,
        codes_vocab=["000001"],
        by_dc={
            (0, 0): (
                np.array([t1], dtype=np.int64),
                np.array([10.02], dtype=np.float32),
                np.array([10.03], dtype=np.float32),
                np.array([FLAG_BOOK_VALID | FLAG_ENTRY_NEXT_BUY_LOCKED], dtype=np.uint8),
            ),
        },
    )
    s_di_4, s_d_4, _s_clk_4, s_px_4 = _resolve_w4_f5_settlement_per_horizon(
        di=0,
        ci=0,
        exit_at_ns=t0,
        dates=dates,
        code="000001",
        side="sell",
        panel_index=idx4,
        daily_limit_ups=lim_up,
        daily_limit_downs=lim_dn,
    )
    assert s_di_4 == len(dates) and s_d_4 is None and math.isnan(s_px_4)


def test_continuous_sizing_default_cap_and_convex_penalty_above_100k() -> None:
    assert DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB == 100_000.0
    xs, ys = build_stock_ex_ante_sweep_curve(
        pre_sweep_25k_bp=2.0,
        pre_sweep_100k_bp=5.0,
        pre_d10_rmb=300_000.0,
        base_half_spread_bp=1.5,
    )
    assert xs is not None and ys is not None
    assert list(xs) == [0.0, 25_000.0, 100_000.0, 300_000.0]
    linear_at_300k = 1.5 + 5.0 + (5.0 - 2.0) / 75_000.0 * 200_000.0
    assert float(ys[3]) > linear_at_300k + 1.0


def test_stopping_spread_buffer_hysteresis_and_urgent_defensive_escape() -> None:
    cfg = StoppingAndReplacementConfig()
    assert cfg.bellman_hysteresis_checks_m == 2
    t0 = 10 * 3600 * 1_000_000_000

    # 点差 20 bp -> 缓冲下限至少 10 bp；微亏 -5 bp 不触发退出
    res_buf = evaluate_bellman_continuation_rmb(
        now_ns=t0,
        clock_source="grid18",
        qty=1000,
        mark_price=10.0,
        board="00",
        mu_mid_lcb_by_horizon_bp={"15m": -5.0},
        p_lock_by_horizon=0.0,
        c_sweep_now_bp=0.0,
        c_maker_by_horizon_bp=0.0,
        spread_bp=20.0,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert res_buf["action"] == "hold"

    # 深度负延续价值：第 1 次仅等待，第 2 次退出；紧急防守 1 次即退出
    res_1 = evaluate_bellman_continuation_rmb(
        now_ns=t0,
        clock_source="grid18",
        qty=1000,
        mark_price=10.0,
        board="00",
        mu_mid_lcb_by_horizon_bp={"15m": -40.0},
        p_lock_by_horizon=0.0,
        c_sweep_now_bp=0.0,
        c_maker_by_horizon_bp=0.0,
        spread_bp=10.0,
        consecutive_neg_checks=0,
        cfg=cfg,
    )
    assert res_1["action"] == "hold" and res_1["new_consecutive_neg_checks"] == 1

    res_2 = evaluate_bellman_continuation_rmb(
        now_ns=t0,
        clock_source="grid18",
        qty=1000,
        mark_price=10.0,
        board="00",
        mu_mid_lcb_by_horizon_bp={"15m": -40.0},
        p_lock_by_horizon=0.0,
        c_sweep_now_bp=0.0,
        c_maker_by_horizon_bp=0.0,
        spread_bp=10.0,
        consecutive_neg_checks=1,
        cfg=cfg,
    )
    assert res_2["action"] == "exit"

    res_urg = evaluate_bellman_continuation_rmb(
        now_ns=t0,
        clock_source="defensive_wakeup",
        qty=1000,
        mark_price=10.0,
        board="00",
        mu_mid_lcb_by_horizon_bp={"15m": -40.0},
        p_lock_by_horizon=0.0,
        c_sweep_now_bp=0.0,
        c_maker_by_horizon_bp=0.0,
        spread_bp=10.0,
        consecutive_neg_checks=0,
        cfg=cfg,
        is_urgent_defensive=True,
    )
    assert res_urg["action"] == "exit"


def test_ledger_rebalance_prefers_prev_close_and_clears_stale_f5_meta() -> None:
    sig_src = inspect.getsource(DynamicT1RelayLedger.run_signal_stream)
    assert "**self.last_mark_px,\n" in sig_src
    assert "**raw_prev_close,\n" in sig_src
    assert sig_src.index("**self.last_mark_px") < sig_src.index("**raw_prev_close")
    assert 'if mk in ("f5_settle_date", "f5_settle_clock_ns", "f5_settle_px") and not is_h_f5_locked:' in sig_src
    assert "upd_kw[mk] = None" in sig_src


def test_concentrated_weights_causality_and_arch2_default_zero() -> None:
    dates = ["2024-05-01", "2024-05-02", "2024-05-03", "2024-05-04"]
    codes = [f"0000{i:02d}" for i in range(1, 21)]
    vol_bp = {d: {c: 100.0 + i * 10.0 for i, c in enumerate(codes)} for d in dates}
    dep_rmb = {d: {c: 1_000_000.0 + i * 50_000.0 for i, c in enumerate(codes)} for d in dates}

    w1, a1 = build_t0_capacity_concentrated_weights(
        as_of_date="2024-05-03",
        dates_all=dates,
        candidate_codes=codes,
        combined_vol_bp=vol_bp,
        combined_depth_rmb=dep_rmb,
        top_k=5,
        lookback_days=2,
        max_weight_per_stock=0.25,
    )
    # 篡改 >= as_of_date 数据不得改变权重
    vol_bp_mut = {d: dict(v) for d, v in vol_bp.items()}
    vol_bp_mut["2024-05-03"][codes[0]] = 999_999.0
    vol_bp_mut["2024-05-04"][codes[1]] = 999_999.0
    w2, _ = build_t0_capacity_concentrated_weights(
        as_of_date="2024-05-03",
        dates_all=dates,
        candidate_codes=codes,
        combined_vol_bp=vol_bp_mut,
        combined_depth_rmb=dep_rmb,
        top_k=5,
        lookback_days=2,
        max_weight_per_stock=0.25,
    )
    assert w1 == w2
    assert len(w1) == 5 and a1["hist_days"] == 2
    assert abs(sum(w1.values()) - 1.0) < 1e-9
    assert max(w1.values()) <= 0.25 + 1e-9

    sig = inspect.signature(scan_warmup_capital_curves)
    assert sig.parameters["arch2_min_f_fut"].default == 0.0


def test_opening_anchor_disables_24col_cap_and_bounds_vol_std_predictions() -> None:
    rng = np.random.default_rng(42)
    n_core, n_val, n_test = 160, 80, 40
    n_static = 32
    f_names = [f"fc__static_{i:02d}__win_0930_0935" for i in range(n_static)] + ["l2_live_imb"]

    def _mk_x(n: int) -> np.ndarray:
        base = rng.normal(0.0, 1.0, size=(n, len(f_names))).astype(np.float32)
        base[:, 1] = base[:, 0] * 0.999 + rng.normal(0.0, 0.01, size=n).astype(np.float32)
        base[:, 2] = base[:, 0] * 0.998 + rng.normal(0.0, 0.015, size=n).astype(np.float32)
        return base

    X_c, X_v, X_t = _mk_x(n_core), _mk_x(n_val), _mk_x(n_test)

    def _mk_tgt(n: int, day_start: int, scale: float) -> dict[str, object]:
        days = np.repeat(np.arange(day_start, day_start + 20, dtype=np.int64), max(1, n // 20))[:n]
        pb = np.full(n, 10.00, dtype=np.float64)
        pa = np.full(n, 10.01, dtype=np.float64)
        ret = rng.normal(0.0, scale, size=n)
        ex_b = 10.005 * (1.0 + ret * 1e-4)
        ex_a = ex_b + 0.01
        return build_dual_anchor_horizon_targets(
            market="XSHE",
            side="buy",
            pre_bid1=pb,
            pre_ask1=pa,
            entry_next_bid1=pb,
            entry_next_ask1=pa,
            entry_buy_sweep_extra_bp=np.zeros(n),
            entry_sell_sweep_extra_bp=np.zeros(n),
            entry_1m_vwap=np.full(n, 10.005),
            spread_bp=np.full(n, 10.0),
            limit_down_px=np.full(n, 9.0),
            limit_up_px=np.full(n, 11.0),
            exit_by_horizon={
                "15m": {
                    "bid1": ex_b,
                    "ask1": ex_a,
                    "locked": np.zeros(n, dtype=bool),
                    "f5_settle_day_idx": days,
                    "realized_f5_ret_bp": np.full(n, np.nan),
                }
            },
            horizon_source_types={"15m": "r_clock_l10"},
            day_idx=days,
            f5_settle_day_idx=days,
            is_f5_locked=np.zeros(n, dtype=bool),
            cutoff_limit_ret_bp=np.full(n, -1000.0),
            realized_f5_ret_bp=np.full(n, np.nan),
            markets=np.full(n, "XSHE", dtype=object),
            boards=np.full(n, "00", dtype=object),
            boundary_day_idx=day_start + 25,
            purge_days=1,
            r7_by_market_board={},
            split_name="synth",
        )

    t_c = _mk_tgt(n_core, 0, scale=25.0)
    t_v = _mk_tgt(n_val, 30, scale=25.0)
    val_dates = [f"2024-03-{(i % 20) + 1:02d}" for i in range(n_val)]
    sc = {"15m": np.full(n_core, 25.0)}
    sv = {"15m": np.full(n_val, 25.0)}
    st = {"15m": np.full(n_test, 25.0)}

    res = fit_predict_wave4_asymmetric_fold(
        market="XSHE",
        regime="opening_anchor",
        side="buy",
        feature_names=f_names,
        X_core=X_c,
        X_val=X_v,
        X_test=X_t,
        targets_core=t_c,
        targets_val=t_v,
        val_dates=val_dates,
        threads_per_worker=1,
        num_boost_round=10,
        early_stopping_rounds=5,
        ensemble_specs=((31, 10, 7),),
        max_morning_static_reps=24,  # opening_anchor 内部必须强制忽略 24 列截断
        use_vol_standardization=True,
        sigma_core_by_h=sc,
        sigma_val_by_h=sv,
        sigma_test_by_h=st,
        test_spread_bp=np.full(n_test, 6.0, dtype=np.float64),
    )
    fa = res["fold_audit"]
    assert fa["max_morning_static_reps_used"] is None
    assert fa["clone_threshold_used"] > 1.0
    assert fa["vol_standardized_mode"] is True
    assert fa["mid_alpha_per_stock_spread_deduction"] is True
    assert fa["d_val_split_mode"] == "specialist_ridge_residual_full_dval_cal"
    assert fa["early_stopping_enabled"] is False
    assert fa["admission_audit"]["morning_static_capped_count"] == 0
    assert fa["admission_audit"]["admitted_count"] == len(f_names)
    assert fa["admission_audit"]["morning_static_kept"] == n_static
    preds = np.asarray(res["pred_entry_lcb_test"]["15m"], dtype=np.float64)
    fin = preds[np.isfinite(preds)]
    assert len(fin) == n_test
    assert np.max(np.abs(fin)) <= 6.0 * 25.0 + 1e-6
    np.testing.assert_allclose(
        res["pred_entry_lcb_test"]["15m"],
        res["pred_cont_mid_lcb_test"]["15m"] - 6.0,
        atol=1e-5,
        rtol=1e-5,
        equal_nan=True,
    )

    res_stream = fit_predict_wave4_asymmetric_fold(
        market="XSHE",
        regime="opening_anchor",
        side="buy",
        feature_names=f_names,
        X_core=X_c,
        X_val=X_v,
        X_test=np.empty((0, len(f_names)), dtype=np.float32),
        X_test_src=X_t,
        idx_test=np.arange(n_test, dtype=np.int64),
        test_chunk_rows=13,
        targets_core=t_c,
        targets_val=t_v,
        val_dates=val_dates,
        threads_per_worker=1,
        num_boost_round=10,
        early_stopping_rounds=5,
        ensemble_specs=((31, 10, 7),),
        max_morning_static_reps=24,
        use_vol_standardization=True,
        sigma_core_by_h=sc,
        sigma_val_by_h=sv,
        sigma_test_by_h=st,
        test_spread_bp=np.full(n_test, 6.0, dtype=np.float64),
    )
    np.testing.assert_allclose(
        res_stream["pred_entry_test"]["15m"],
        res["pred_entry_test"]["15m"],
        atol=1e-5,
        rtol=1e-5,
        equal_nan=True,
    )
    np.testing.assert_allclose(
        res_stream["pred_entry_lcb_test"]["15m"],
        res["pred_entry_lcb_test"]["15m"],
        atol=1e-5,
        rtol=1e-5,
        equal_nan=True,
    )


def test_szse344_preopen_filter_and_attach_gate_without_decay() -> None:
    cols = [f"sz344__f_{i:03d}" for i in range(344)]
    dates = ["2024-06-03", "2025-10-10"]
    arrs = [pa.array(["2024-06-03", "2024-06-03"]), pa.array(["000001", "000002"])]
    fields = [pa.field("date", pa.string()), pa.field("code", pa.string())]
    for j, c in enumerate(cols):
        arrs.append(pa.array([float(j + 1), float(j + 2)], type=pa.float32()))
        fields.append(pa.field(c, pa.float32()))
    tbl = pa.Table.from_arrays(arrs, schema=pa.schema(fields))
    sink = pa.BufferOutputStream()
    pq.write_table(tbl, sink)
    pq_bytes = sink.getvalue().to_pybytes()
    pq_sha = sha256(pq_bytes).hexdigest()

    coll_doc = {
        "exchange": "XSHE",
        "columns": cols,
        "dates": dates,
        "unlock_clock_ns": ((9 * 60 + 35) * 60 + 5) * 1_000_000_000,
        "day_to_rel_shard_path": {"2024-06-03": "shards/2024-06-03.parquet", "2025-10-10": "shards/2025-10-10.parquet"},
        "day_to_sha256": {"2024-06-03": pq_sha, "2025-10-10": "0" * 64},
    }
    raw_coll = json.dumps(coll_doc).encode("utf-8")
    filt, audit = filter_szse344_collection_before_open(raw_coll, max_date="2025-09-30")
    assert filt["dates"] == ["2024-06-03"]
    assert audit["excluded_post_max_date_count"] == 1

    w4_d_arrs = [pa.array(["2024-06-03"]), pa.array(["000001"])]
    w4_d_fields = [pa.field("date", pa.string()), pa.field("code", pa.string())]
    for c_w4 in W4_DAILY_COLS:
        w4_d_arrs.append(pa.array([0.5], type=pa.float32()))
        w4_d_fields.append(pa.field(c_w4, pa.float32()))
    w4_d_sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_arrays(w4_d_arrs, schema=pa.schema(w4_d_fields)), w4_d_sink)
    w4_m_arrs = [
        pa.array(["000001"]),
        pa.array([((9 * 60 + 39) * 60) * 1_000_000_000], type=pa.int64()),
        pa.array([((9 * 60 + 39) * 60) * 1_000_000_000], type=pa.int64()),
    ]
    w4_m_fields = [
        pa.field("code", pa.string()),
        pa.field("bar_end_ns", pa.int64()),
        pa.field("fut_avail_ns", pa.int64()),
    ]
    for c_wm in W4_MINUTE_COLS:
        w4_m_arrs.append(pa.array([0.25], type=pa.float32()))
        w4_m_fields.append(pa.field(c_wm, pa.float32()))
    w4_m_sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_arrays(w4_m_arrs, schema=pa.schema(w4_m_fields)), w4_m_sink)
    store = {
        f"{S3_SZSE344_DEV425_PREFIX}/collection.json": raw_coll,
        f"{S3_SZSE344_DEV425_PREFIX}/shards/2024-06-03.parquet": pq_bytes,
        f"{S3_W4_TRACK2}/daily_priors_w4_xshe.parquet": w4_d_sink.getvalue().to_pybytes(),
        f"{S3_W4_TRACK2}/minute_features_w4_xshe/2024-06-03.parquet": w4_m_sink.getvalue().to_pybytes(),
    }

    class _FakeS3:
        def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
            return store.get(key)

    t_before = ((9 * 60 + 35) * 60) * 1_000_000_000  # 09:35:00 < 09:35:05
    t_after = ((9 * 60 + 40) * 60) * 1_000_000_000   # 09:40:00 >= 09:35:05
    bundle = MarketPanelBundle(
        market="XSHE",
        dates=("2024-06-03",),
        codes_vocab=("000001",),
        feature_names=("base_f0",),
        X=np.array([[1.0], [1.0]], dtype=np.float32),
        l2_valid_mask=np.ones(2, dtype=np.float32),
        day_idx=np.array([0, 0], dtype=np.int32),
        code_id=np.array([0, 0], dtype=np.int32),
        slot_id=np.array([1, 2], dtype=np.uint8),
        board_code=np.array([2, 2], dtype=np.uint8),
        decision_at_ns=np.array([t_before, t_after], dtype=np.int64),
        trigger_kind=np.array([0, 0], dtype=np.uint8),
        state_flags=np.array([FLAG_BOOK_VALID | FLAG_OPEN5M_RCLOCK_TIMELY] * 2, dtype=np.uint8),
        pre_bid1=np.array([10.0, 10.0], dtype=np.float32),
        pre_ask1=np.array([10.01, 10.01], dtype=np.float32),
        last_price=np.full(2, 10.0, dtype=np.float32),
        turnover_1m_rmb=np.full(2, 1e6, dtype=np.float32),
        turnover_3m_rmb=np.full(2, 5e6, dtype=np.float32),
        entry_1m_vwap=np.full(2, 10.005, dtype=np.float32),
        entry_1m_volume=np.full(2, 1e5, dtype=np.float32),
        entry_next_snap_bid1=np.array([10.0, 10.0], dtype=np.float32),
        entry_next_snap_ask1=np.array([10.01, 10.01], dtype=np.float32),
        entry_buy_sweep_extra_bp=np.zeros(2, dtype=np.float32),
        entry_sell_sweep_extra_bp=np.zeros(2, dtype=np.float32),
        spread_bp=np.full(2, 10.0, dtype=np.float32),
        snap_l10_imb=np.zeros(2, dtype=np.float32),
        snap_flow_signed_15s=np.zeros(2, dtype=np.float32),
        snap_flow_signed_60s=np.zeros(2, dtype=np.float32),
        snap_book_slope_buy=np.zeros(2, dtype=np.float32),
        snap_book_slope_sell=np.zeros(2, dtype=np.float32),
        dist_to_limit_up_bp=np.full(2, 900.0, dtype=np.float32),
        dist_to_limit_down_bp=np.full(2, 900.0, dtype=np.float32),
        beta_20d_mkt=np.ones(2, dtype=np.float32),
        beta_h_by_horizon={},
        exit_data_by_horizon={},
        daily_close_marks={},
        daily_turnover_3m={},
        daily_vol_bp={},
        daily_depth_proxy_rmb={},
        has_open5m_rclock_timely_flag=True,
        is_snap_v4=True,
    )
    att = attach_wave4_track2_features_to_panel(
        bundle,
        s3=_FakeS3(),  # type: ignore[arg-type]
        catalog=DevSealedCatalog(max_date="2025-09-30"),
        max_date="2025-09-30",
        attach_barra17=False,
        attach_sse340=False,
        attach_szse344=True,
        apply_morning_static_decay=False,
    )
    assert att["szse344_total_present"] == 344
    assert len(att["szse344_present_cols"]) == 344
    j0 = bundle.feature_names.index("sz344__f_000")
    assert math.isnan(float(bundle.X[0, j0]))       # < 09:35:05 masked
    assert abs(float(bundle.X[1, j0]) - 1.0) < 1e-6  # 09:40:00 raw value preserved without decay


def test_all_six_financial_physics_probes_pass_and_catch_failures() -> None:
    sz_cols = [f"sz344__f_{i:03d}" for i in range(344)]
    ok = assert_financial_physics_invariants(
        market="XSHE",
        regime_mode="opening_anchor_only",
        feature_names=sz_cols,
        total_rows=1000,
        locked_rows=12,
        phi_calibration={"source": "warmup_d10", "n_obs": 500, "global_phi": 0.65},
        signals_by_fold={"f1": 100, "f2": 120, "f3": 110, "f4": 95},
        buy_count=220,
        sell_count=205,
        preds_bp=np.array([5.0, -8.0, 12.0, 18.0]),
        prior_vol_iqr_bp=45.0,
        km_prior_by_stratum_bp={"XSHE.20pct": 48.0},
        km_counts_by_stratum={"XSHE.20pct": 120},
        allow_synthetic_phi_fallback=False,
        allow_formal_trial_ledger_burn=False,
    )
    assert ok["all_passed"] is True

    # 探针 1：0 老因子
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_legacy_factor_coverage(market="XSHE", feature_names=["w4_s1"], regime_mode="opening_anchor_only")
    # 探针 2：30% 假锁死 / 20% 板尾损被 0 bp 稀释至 2.34 bp
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_true_lock_and_tail_prior_physics(market="XSHG", total_rows=1000, locked_rows=300)
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_true_lock_and_tail_prior_physics(
            market="XSHG",
            total_rows=1000,
            locked_rows=10,
            km_prior_by_stratum_bp={"XSHG.20pct": 2.34},
            km_counts_by_stratum={"XSHG.20pct": 6521},
        )
    # 探针 3：phi n_obs=0
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_phi_calibration_nonempty({"n_obs": 0, "source": "conservative_default_fallback"})
    # 探针 4：+335.92 bp 预测虚高
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_prediction_amplitude_sane(label="XSHE", preds_bp=[226.7, 335.92, 198.4], prior_vol_iqr_bp=40.0)
    # 探针 5：3/5 折零信号 / 721:1 单边失衡
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_fold_balance_and_activity(
            market="XSHE",
            signals_by_fold={"f1": 0, "f2": 0, "f3": 0, "f4": 100, "f5": 50},
            buy_count=80,
            sell_count=70,
        )
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_fold_balance_and_activity(
            market="XSHE",
            signals_by_fold={"f1": 722},
            buy_count=721,
            sell_count=1,
        )
    # 探针 6：未授权正式台账递增
    with pytest.raises(FinancialPhysicsInvariantError):
        assert_formal_trial_ledger_burn_guard(allow_formal_trial_ledger_burn=False, context="step4-b-joint-oof")


def test_limit_lock_zero_quote_midprice_and_xshe_quiet_entry_fallback() -> None:
    n = 2
    days = np.array([0, 0], dtype=np.int64)
    t_out = build_dual_anchor_horizon_targets(
        market="XSHE",
        side="buy",
        pre_bid1=np.array([10.00, 10.00], dtype=np.float64),
        pre_ask1=np.array([10.00, 10.01], dtype=np.float64),
        entry_next_bid1=np.array([10.00, np.nan], dtype=np.float64),
        entry_next_ask1=np.array([10.00, np.nan], dtype=np.float64),
        entry_buy_sweep_extra_bp=np.zeros(n),
        entry_sell_sweep_extra_bp=np.zeros(n),
        entry_1m_vwap=np.array([10.00, 10.005], dtype=np.float64),
        spread_bp=np.array([0.0, 10.0], dtype=np.float64),
        limit_down_px=np.array([9.0, 9.0], dtype=np.float64),
        limit_up_px=np.array([11.0, 11.0], dtype=np.float64),
        exit_by_horizon={
            "15m": {
                "bid1": np.array([11.0, 10.05], dtype=np.float64),
                "ask1": np.array([0.0, 10.06], dtype=np.float64),  # 行 0 涨停单边空卖一 0.0
                "locked": np.array([False, False], dtype=bool),
                "f5_settle_day_idx": days,
                "realized_f5_ret_bp": np.full(n, np.nan),
            }
        },
        horizon_source_types={"15m": "r_clock_l10"},
        day_idx=days,
        f5_settle_day_idx=days,
        is_f5_locked=np.zeros(n, dtype=bool),
        cutoff_limit_ret_bp=np.full(n, -1000.0),
        realized_f5_ret_bp=np.full(n, np.nan),
        markets=np.array(["XSHE", "XSHE"], dtype=object),
        boards=np.array(["00", "00"], dtype=object),
        boundary_day_idx=5,
        purge_days=1,
        r7_by_market_board={},
        split_name="synth_lock_mid",
    )
    assert math.isclose(float(t_out["cont_mid_targets"]["15m"][0]), 1000.0, abs_tol=1e-6)
    assert math.isfinite(float(t_out["entry_targets"]["15m"][1]))
    assert math.isclose(float(t_out["entry_targets"]["15m"][1]), (10.05 / 10.01 - 1.0) * 1e4, abs_tol=1e-6)
