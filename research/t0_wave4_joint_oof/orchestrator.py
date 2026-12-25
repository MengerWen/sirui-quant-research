"""波次 4 编排器：阶段 A（轨 2 全量挂载 + 4 日速度门 + 117 日预热拐点锁定与压测）与完整受门控 Step 4.B。

严格隔离：
- 阶段 A（`mount-track2-warmup` / `phase-a-speed-gate` / `phase-a-mem-point-60d` / `phase-a-warmup-readiness` / `phase-a-w3-warmup-parity`）：
  严锁 `<= 2024-06-28`，`oof_days_touched == 0`，`database_queries == 0`，
  `TrialLedger` 保持 `XSHE == 8`, `XSHG == 3`, `global_consecutive_nonpositive_waves == 1` 零修改；
- Step 4.B（`step4-b-joint-oof`）：
  强制通过前置门（`--authorize-step4b-exam`、`watch_max_hours >= max(9.0, 2 * projected_total_step4b_hours)`、
  已通过阶段 A 就绪回执 + 117 日预热拐点文件、`trial_ledger_{xshe,xshg}_wave4.json` 尚未存在、原子启动锁匹配 `git_revision`），
  先跑双市冻结波次 3 60m 重放并通过 `< 0.05 bp` 硬对拍门禁再触碰任何波次 4 OOF 折，
  输出原尺 / W4-P16 保守尺 / 同出入场尺三口径 `paired_daily_hac`、6 段体制拆解（含 `PURE_SPOT_100_0`）、
  完整 W4-P19 遥测，全部产物经 `.tmp` 暂存与零代码检查后末步原子 `os.replace` 递增 `TrialLedger`（`XSHE 8->9`, `XSHG 3->4`）。
"""
from __future__ import annotations

from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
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
import subprocess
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
    W4ConcaveSizingSpec,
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
    build_t0_capacity_concentrated_weights,
    record_wave3_joint_oof_trial_ledgers,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
    verify_inherited_trial_ledgers,
)
from scripts.verify_guard_efficiency import (
    CgroupMemorySampler,
    evaluate_cgroup_component_memory_admission,
    read_linux_cgroup_memory_stat,
)
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
)
from research.t0_wave3_joint_oof.data_loader import (
    DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    FLAG_OPEN5M_RCLOCK_TIMELY,
    LargeObjectNativeS3,
    OOF_START_DATE,
    S3_XSHE_L2_V3,
    S3_XSHE_SNAP_V2,
    S3_XSHE_SNAP_V3,
    S3_XSHE_SNAP_V4,
    S3_XSHG_L2_V3,
    S3_XSHG_SNAP_V1,
    S3_XSHG_SNAP_V3,
    S3_XSHG_SNAP_V4,
    WARMUP_END_DATE,
    WARMUP_START_DATE,
    _board_id_to_str,
    _latest_before,
    build_authoritative_plugin_registry,
    build_daily_limit_maps,
    make_wave4_readonly_s3,
    build_pit_slice_weights,
    compute_chained_spot_index_marks,
    list_trading_dates_from_s3,
    load_authoritative_pit_daily_limits_and_adj,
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
    _compute_futures_features_and_targets,
    _resolve_f5_settlement_day_and_px,
    generate_market_signals_for_schedule,
)
from research.t0_wave3_synth.market_drift_guard import (
    BENCHMARK_IC_500,
    BENCHMARK_IF_300,
    BENCHMARK_IM_1000_2000,
    MarketDriftHead,
    compute_symmetric_gross_edge_lcb,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    AUTHORITATIVE_TRACK_A_GIT_REVISION,
    DEFAULT_ENSEMBLE_SPECS,
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    UNLOCK_093000_NS,
    UNLOCK_093505_NS,
    WARMUP_CUTOFF_DATE,
    _SharedArrayPool,
    _malloc_trim_os,
    _open_shm_readonly,
    configure_worker_thread_env,
    get_safe_fold_mp_context,
    load_authoritative_unlock_manifest,
    validate_core_budget,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
)

from .continuous_sizing import (
    DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB,
    DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
    DEFAULT_PHI_SYNTHETIC,
    MAX_ENTRY_SWEEP_NOTIONAL_RMB,
    StratifiedExecCostAndPhiTable,
    W4ConcaveSizingSpec,
    build_stock_ex_ante_sweep_curve,
    calibrate_phi_by_signal_tercile,
    classify_flow_regime,
    compute_xshg_conservative_entry_px,
    evaluate_bellman_ioc_stop_execution,
    evaluate_bellman_live_exit_costs_bp,
    evaluate_q_execution_and_objective,
    extract_book_impact_curve,
    legal_close_quantity,
    load_exec_cost_and_phi_table,
    solve_optimal_order_shares_q_star,
)
from .contracts import (
    CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING,
    CheckpointIntegrityError,
    DEFAULT_MBB_BLOCK_LENGTH_DAYS,
    DEFAULT_MBB_MIN_RESAMPLES,
    DEFAULT_MBB_SEED,
    ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    _is_non_selecting_diagnostic_arm,
    build_gate_g2_preregistration_spec,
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
    S3_SZSE344_DEV425_PREFIX,
    attach_wave4_track2_features_to_panel,
    estimate_wave4_attach_extra_cols,
    is_morning_0935_static_col,
    mount_and_screen_wenjie_track2_warmup,
)
from .physics_probes import (
    assert_financial_physics_invariants,
    assert_formal_trial_ledger_burn_guard,
    count_legacy_factor_columns,
)
from .stopping_and_replacement import (
    CLOSE_CUTOFF_NS_145657,
    StoppingAndReplacementConfig,
    _remaining_trading_minutes_to_cutoff,
    default_expected_f5_tail_loss_bp,
    evaluate_bellman_continuation_rmb,
    evaluate_continuation_decision,
    evaluate_rmb_replacement,
    is_defensive_only_wakeup,
)

SPEED_GATE_DAYS = ("2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27")
MIN_STEP4B_WATCH_MAX_HOURS = 9.0
WAVE3_STEP4B_60M_ML_BASELINE_SECONDS = 5601.0
WAVE3_FROZEN_LOCO_MAX_CORE_ROWS = 150_000
WAVE3_FROZEN_LOCO_MAX_VAL_ROWS = 75_000
CLOSE_PM_1500_NS = 54_000_000_000_000
STEP4B_START_LOCK_FILENAME = "step4b_exam_started_lock.json"
WARMUP_CURVES_FILENAME = "real_warmup117d_w4_capital_curves.json"
DEFAULT_DEADBAND_CANDIDATES_RMB: tuple[float, ...] = (0.0, 100_000.0, 250_000.0, 500_000.0)
_BOARD_LUT_OBJ = np.asarray(("60", "688", "00", "300"), dtype=object)


WAVE4_IN_MEMORY_UNLOCK_OVERRIDES: dict[str, int] = {
    "w3_raw130_var_regime_listingage_001_01": 0,
    "morning_szse344_prior_score_decayed": UNLOCK_093505_NS,
}
WAVE4_VERIFIED_PRE_0930_AUCTION_GAP_COLS: tuple[str, ...] = (
    "overnight_gap_barra_resid_bp",
    "w3_raw130_var_auction_imbalance_001_01",
    "w3_raw130_var_auction_imbalance_001_02",
    "w3_raw130_var_auction_imbalance_001_03",
    "w3_raw130_var_auction_imbalance_001_05",
    "w3_raw130_var_auction_imbalance_001_06",
    "w3_raw130_var_auction_imbalance_001_07",
    "w3_raw130_var_auction_revision_001_01",
    "w3_raw130_var_auction_revision_001_02",
    "w3_raw130_var_auction_revision_001_03",
    "w3_raw130_var_auction_revision_001_04",
    "w3_raw130_var_auction_revision_001_05",
    *AUCTION_TWO_SEG_COLS,
)
WAVE4_STRICT_0935_PLUS_5S_LOCKED_COLS: tuple[str, ...] = (
    "w3_d130_auction_imb_rev_0925",
    "w3_d130_regime_reopen_age_t1",
    "w3_raw130_var_event_age_001_01",
    "w3_raw130_var_regime_reopen_001_01",
    "w3_raw130_var_regime_reopen_001_02",
    "w3_raw130_var_gap_state_001_01",
    "w3_raw130_var_gap_state_001_02",
    "w3_raw130_var_gap_state_001_03",
    "morning_szse344_prior_score_decayed",
)
_W4_S6_PREV_LIMIT_GAP_COL = "w4_s6_limit_streak_prev_limit_gap_state"


def compute_w4_unbiased_wakeup_masks(
    *,
    trigger_kind: np.ndarray,
    base_valid_mask: np.ndarray,
    spread_bp: np.ndarray,
    max_spread_cap: np.ndarray | float,
    dist_to_limit_up_bp: np.ndarray,
    dist_to_limit_down_bp: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, int]]:
    """波次 4 严格事前无偏进攻唤醒准入掩码（零 t0+3s 扫盘字段、零 NaN 预填、零同号/成交额/斜率死门槛）。"""
    tk = np.asarray(trigger_kind, dtype=np.int64)
    base_valid = np.asarray(base_valid_mask, dtype=bool)
    sp = np.asarray(spread_bp, dtype=np.float64)
    sp_cap = np.asarray(max_spread_cap, dtype=np.float64)
    d_up = np.asarray(dist_to_limit_up_bp, dtype=np.float64)
    d_dn = np.asarray(dist_to_limit_down_bp, dtype=np.float64)
    if tk.ndim != 1 or base_valid.ndim != 1 or sp.ndim != 1 or d_up.ndim != 1 or d_dn.ndim != 1:
        raise ValueError("compute_w4_unbiased_wakeup_masks 输入必须为一维数组")
    n = tk.shape[0]
    if base_valid.shape[0] != n or sp.shape[0] != n or d_up.shape[0] != n or d_dn.shape[0] != n:
        raise ValueError("compute_w4_unbiased_wakeup_masks 输入数组长度不一致")
    if sp_cap.ndim == 0:
        sp_cap = np.full(n, float(sp_cap), dtype=np.float64)
    elif sp_cap.ndim != 1 or sp_cap.shape[0] != n:
        raise ValueError("max_spread_cap 必须为标量或与 trigger_kind 等长的一维数组")

    is_wake = tk != 0
    is_off_wake = is_wake & ((tk & 0x07) != 0)
    is_def_only = is_wake & ((tk & 0x07) == 0) & ((tk & 0x38) != 0)
    elig_common = (
        is_off_wake
        & base_valid
        & np.isfinite(sp)
        & np.isfinite(sp_cap)
        & (sp >= 0.0)
        & (sp <= sp_cap)
    )
    allow_buy_wake = elig_common & np.isfinite(d_up) & (d_up > 0.0)
    allow_sell_wake = elig_common & np.isfinite(d_dn) & (d_dn > 0.0)
    offensive_admitted = allow_buy_wake | allow_sell_wake

    raw_wake_cnt = int(np.count_nonzero(is_wake))
    off_wake_cnt = int(np.count_nonzero(is_off_wake))
    off_adm_cnt = int(np.count_nonzero(offensive_admitted))
    wake_stats = {
        "raw_wakeup_rows": raw_wake_cnt,
        "offensive_wakeup_rows": off_wake_cnt,
        "defensive_only_wakeup_rows": int(np.count_nonzero(is_def_only)),
        "offensive_admitted_rows": off_adm_cnt,
        "allow_buy_wake_rows": int(np.count_nonzero(allow_buy_wake)),
        "allow_sell_wake_rows": int(np.count_nonzero(allow_sell_wake)),
        "dropped_offensive_wakeup_count": off_wake_cnt - off_adm_cnt,
    }
    return offensive_admitted, allow_buy_wake, allow_sell_wake, wake_stats


def load_wave4_unlock_manifest_and_registry(
    manifest_path: str | Path,
    *,
    w4_unlock_manifest_path: str | Path | None = None,
    expected_git_revision: str = AUTHORITATIVE_TRACK_A_GIT_REVISION,
) -> tuple[dict[str, int], dict[str, Any], Any]:
    """构建波次 4 专属列级解锁时钟注册表：内存覆盖纯事前 listingage 为 0，并对竞价/09:35:05 列执行 fail-closed 断言。"""
    unlock_map, base_meta = load_authoritative_unlock_manifest(
        manifest_path,
        expected_git_revision=expected_git_revision,
        overrides=WAVE4_IN_MEMORY_UNLOCK_OVERRIDES,
    )
    registry = build_authoritative_plugin_registry(unlock_map, strict=True)

    # (a) w3_raw130_var_regime_listingage_001_01 生效解锁时钟必须严格为 0
    la_col = "w3_raw130_var_regime_listingage_001_01"
    la_map_ns = unlock_map.get(la_col)
    la_reg_ns = int(registry.unlock_clock_of(la_col))
    if la_map_ns != 0 or la_reg_ns != 0:
        raise CausalLeakageError(
            f"波次 4 listingage 解锁覆盖失效: map={la_map_ns}, registry={la_reg_ns} (预期 0)"
        )

    # (b) 纯 <= 09:25 竞价与隔夜跳空列生效解锁时钟均 <= 09:30:00 (34_200_000_000_000 ns)
    for col in WAVE4_VERIFIED_PRE_0930_AUCTION_GAP_COLS:
        eff_ns = int(registry.unlock_clock_of(col))
        if eff_ns > UNLOCK_093000_NS:
            raise CausalLeakageError(
                f"波次 4 纯事前竞价/跳空列解锁时钟超过 09:30:00: {col}={eff_ns} > {UNLOCK_093000_NS}"
            )

    w4_manifest_verified = False
    w4_s6_unlock_ns: int | None = None
    if w4_unlock_manifest_path is not None:
        w4_p = Path(w4_unlock_manifest_path)
        if not w4_p.is_file():
            raise FileNotFoundError(f"wave4_column_unlock_manifest.json 不存在: {w4_p}")
        w4_doc = json.loads(w4_p.read_text(encoding="utf-8"))
        d_map = w4_doc.get("daily_column_unlock_ns_map") or {}
        c_specs = w4_doc.get("columns") or {}
        raw_d = d_map.get(_W4_S6_PREV_LIMIT_GAP_COL)
        raw_c = (c_specs.get(_W4_S6_PREV_LIMIT_GAP_COL) or {}).get("unlock_clock_ns")
        if not isinstance(raw_d, int) or isinstance(raw_d, bool) or not isinstance(raw_c, int) or isinstance(raw_c, bool):
            raise CausalLeakageError(
                f"wave4_column_unlock_manifest.json 中 {_W4_S6_PREV_LIMIT_GAP_COL} 缺少合法整型 unlock_clock_ns: daily={raw_d!r}, col={raw_c!r}"
            )
        if raw_d != raw_c or raw_d < 0 or raw_d > UNLOCK_093000_NS:
            raise CausalLeakageError(
                f"波次 4 {_W4_S6_PREV_LIMIT_GAP_COL} 解锁时钟非法或超过 09:30:00: daily={raw_d}, col={raw_c}"
            )
        if registry.get(_W4_S6_PREV_LIMIT_GAP_COL) is None:
            registry.register_plugin_column(
                _W4_S6_PREV_LIMIT_GAP_COL,
                family="w4_track2_daily",
                regime_scope="both",
                unlock_clock_ns=int(raw_d),
                source_tag="wave4_track2_manifest",
            )
        reg_s6_ns = int(registry.unlock_clock_of(_W4_S6_PREV_LIMIT_GAP_COL))
        if reg_s6_ns > UNLOCK_093000_NS:
            raise CausalLeakageError(
                f"波次 4 {_W4_S6_PREV_LIMIT_GAP_COL} 注册表解锁时钟超过 09:30:00: {reg_s6_ns} > {UNLOCK_093000_NS}"
            )
        w4_s6_unlock_ns = reg_s6_ns
        w4_manifest_verified = True

    # (c) 真含 09:30-09:35 或无首笔时戳日线 open 列必须严格锁死在 09:35:05 (34_505_000_000_000 ns)
    for col in WAVE4_STRICT_0935_PLUS_5S_LOCKED_COLS:
        map_ns = unlock_map.get(col)
        reg_ns = int(registry.unlock_clock_of(col))
        if map_ns != UNLOCK_093505_NS or reg_ns != UNLOCK_093505_NS:
            raise CausalLeakageError(
                f"波次 4 严锁 09:35:05 列被异常放宽或缺失: {col} map={map_ns}, registry={reg_ns} (预期 {UNLOCK_093505_NS})"
            )

    meta_out = {
        **base_meta,
        "wave4_in_memory_overrides": dict(WAVE4_IN_MEMORY_UNLOCK_OVERRIDES),
        "w4_unlock_manifest_verified": w4_manifest_verified,
        "w4_s6_unlock_clock_ns": w4_s6_unlock_ns,
    }
    assert_zero_security_codes(meta_out)
    return unlock_map, meta_out, registry


def _build_data_boundary_disclosures(fold_starts: Sequence[str] | None = None) -> dict[str, Any]:
    """O7 / R3 / R9 / R1-P0-1：显式披露 Snap v4 双市面板、L2 v3 精确连接、236m 1m 侧车与波次 3 隔离基线。"""
    return {
        "panel_row_granularity": (
            "Grid18 + offensive/defensive wakeup decision rows from sealed PanelRowV4 (68-col, 448B) Snap v4 parquet "
            "(symmetric 6 horizons 3m..session_end, causal pre_d10_ask/bid_rmb, pre_*_sweep_{25k,100k}_bp, "
            "open_gap_rclock_bp, rclock_5m_*, FLAG_OPEN5M_RCLOCK_TIMELY=128, pm_wake_max_ns=14:55:00); "
            "exact (code, decision_at_ns) L2 v3 join across Grid18 U Wakeup; 236m 1m sidecar with 90s staleness and lunch firewall."
        ),
        "risk_escape_clock_boundary": (
            "Evaluated on unified_intraday Grid18 and wakeup timestamps (including 0x38 defensive-only wakeups excluded from "
            "training/new entries, carried into idx_test with full L2 features for Bellman escape)."
        ),
        "warmup_fold_partition_note": (
            "Warmup uses ~monthly expanding folds (step_days=20 trading days, seed_days=35 trading days), "
            "not biweekly folds."
        ),
        "warmup_fold_starts_example": list(fold_starts) if fold_starts is not None else None,
        "snap_v4_dual_market_prefixes": {
            "XSHG": S3_XSHG_SNAP_V4,
            "XSHE": S3_XSHE_SNAP_V4,
        },
        "l2_v3_dual_market_prefixes": {
            "XSHG": S3_XSHG_L2_V3,
            "XSHE": S3_XSHE_L2_V3,
        },
        "snap_v3_dual_market_prefixes": {
            "XSHG": S3_XSHG_SNAP_V3,
            "XSHE": S3_XSHE_SNAP_V3,
        },
        "wave3_baseline_isolated_prefixes": {
            "XSHG": S3_XSHG_SNAP_V1,
            "XSHE": S3_XSHE_SNAP_V2,
        },
        "xshg_snap_v4_and_w3_isolation_note": (
            "Wave 4 defaults to dual-market Snap v4 (448B/68-col PanelRowV4) + L2 v3 + 236m 1m sidecar + unified_intraday tree; "
            "Wave 3 warmup parity and Step 4.B Stage 1 replay stay isolated on XSHG Snap v1 + XSHE Snap v2 + L2 v2 with "
            "overrides=None, enforce_minute_same_half_day=False, max_minute_staleness_ns=None."
        ),
    }


MAX_CORE_TRAIN_ROWS = 300_000
MAX_VAL_CAL_ROWS = 150_000
FORMAL_OOF_FOLD_COUNT = 15


def compute_wave4_capped_308d_oof_projection(
    *,
    load_seconds: float,
    ledger_replay_seconds: float,
    fit_seconds_by_market: Mapping[str, float],
    gate_train_rows_by_market: Mapping[str, int],
    n_gate_load_days: int,
    n_gate_eval_days: int,
    n_gate_mature_days: int,
    oof_fold_mature_days: Sequence[int],
    n_gate_folds: int = 1,
    n_full_load_days: int = 425,
    n_oof_days: int = 308,
    gate_horizons_by_market: Mapping[str, int] | None = None,
    full_horizons_by_market: Mapping[str, int] | None = None,
    gate_max_core_rows: int = MAX_CORE_TRAIN_ROWS,
    full_max_core_rows: int = MAX_CORE_TRAIN_ROWS,
    gate_max_val_rows: int = MAX_VAL_CAL_ROWS,
    full_max_val_rows: int = MAX_VAL_CAL_ROWS,
) -> dict[str, Any]:
    """按单折行数封顶（MAX_CORE_TRAIN_ROWS/MAX_VAL_CAL_ROWS）实测拟合耗时 × 正式折数外推 308 日工期。

    杜绝在无上限天数倍率（如 152.3x）之上再叠乘 core_mult 的 10 倍双重计费。
    """
    gate_h_map = dict(gate_horizons_by_market or {"XSHE": 6, "XSHG": 6})
    full_h_map = dict(full_horizons_by_market or {"XSHE": 6, "XSHG": 6})
    mature_days_sum = int(sum(max(0, int(d)) for d in oof_fold_mature_days))
    eff_gate_mature_days = max(1, int(n_gate_mature_days))
    eff_gate_folds = max(1, int(n_gate_folds))
    n_oof_folds = max(1, len(oof_fold_mature_days))
    row_cap_ratio = max(1.0, float(max(1, int(full_max_core_rows))) / float(max(1, int(gate_max_core_rows))))

    proj_fit_total = 0.0
    total_gate_fit_s = 0.0
    by_market: dict[str, dict[str, Any]] = {}
    for mkt in sorted(set(fit_seconds_by_market) | set(gate_train_rows_by_market)):
        fit_s = max(0.0, float(fit_seconds_by_market.get(mkt, 0.0)))
        total_gate_fit_s += fit_s
        g_rows = max(0.0, float(gate_train_rows_by_market.get(mkt, 0)))
        g_h = max(1, int(gate_h_map.get(mkt, 1)))
        f_h = max(1, int(full_h_map.get(mkt, 1)))
        h_ratio = float(f_h) / float(g_h)
        per_fold_fit_s = fit_s / float(eff_gate_folds)
        capped_fold_mult = (float(n_oof_folds) / float(eff_gate_folds)) * h_ratio * row_cap_ratio
        p_fit_s = per_fold_fit_s * float(n_oof_folds) * h_ratio * row_cap_ratio
        uncapped_ref_mult = (float(mature_days_sum) / float(eff_gate_mature_days)) * h_ratio
        proj_fit_total += p_fit_s
        by_market[mkt] = {
            "gate_fit_seconds": round(fit_s, 3),
            "per_fold_fit_seconds": round(per_fold_fit_s, 3),
            "gate_train_rows": int(round(g_rows)),
            "gate_horizons": g_h,
            "full_horizons": f_h,
            "n_gate_folds": eff_gate_folds,
            "n_oof_folds": n_oof_folds,
            "row_cap_ratio": round(row_cap_ratio, 4),
            "workload_multiplier": round(capped_fold_mult, 4),
            "uncapped_days_multiplier_reference": round(uncapped_ref_mult, 4),
            "projected_fit_seconds": round(p_fit_s, 1),
        }

    proj_load_s = max(0.0, float(load_seconds)) * (float(n_full_load_days) / float(max(1, int(n_gate_load_days))))
    proj_ledger_s = max(0.0, float(ledger_replay_seconds)) * (float(n_oof_days) / float(max(1, int(n_gate_eval_days))))
    nl_proj_s = proj_load_s + proj_fit_total + proj_ledger_s
    rec_watch_h = max(
        MIN_STEP4B_WATCH_MAX_HOURS,
        math.ceil(2.0 * nl_proj_s / 3600.0 * 10.0) / 10.0,
    )
    eff_mult = (proj_fit_total / total_gate_fit_s) if total_gate_fit_s > 0.0 else (float(n_oof_folds) / float(eff_gate_folds))
    return {
        "schema": "t0fp.wave4.capped_308d_oof_projection.v1",
        "fit_projection_mode": "capped_per_fold_rows",
        "row_cap_applied": True,
        "core_mult_applied": True,
        "max_core_train_rows": int(full_max_core_rows),
        "max_val_cal_rows": int(full_max_val_rows),
        "gate_max_core_rows": int(gate_max_core_rows),
        "gate_max_val_rows": int(gate_max_val_rows),
        "n_gate_folds": eff_gate_folds,
        "nonlinear_projected_308d_oof_seconds": round(nl_proj_s, 1),
        "recommended_watch_max_hours": rec_watch_h,
        "projected_load_seconds": round(proj_load_s, 1),
        "projected_fit_seconds": round(proj_fit_total, 1),
        "projected_ledger_seconds": round(proj_ledger_s, 1),
        "oof_fold_count": n_oof_folds,
        "oof_fold_mature_days_sum": mature_days_sum,
        "gate_mature_days": eff_gate_mature_days,
        "workload_multiplier": round(eff_mult, 4),
        "full_horizons_by_market": full_h_map,
        "by_market": by_market,
    }


def compute_step4b_full_pipeline_projection(
    *,
    nl_proj: Mapping[str, Any],
    gate_ensemble_size: int = 3,
    full_ensemble_size: int = 3,
    gate_max_core_rows: int = MAX_CORE_TRAIN_ROWS,
    full_max_core_rows: int = MAX_CORE_TRAIN_ROWS,
    gate_max_val_rows: int = MAX_VAL_CAL_ROWS,
    full_max_val_rows: int = MAX_VAL_CAL_ROWS,
    gate_n_folds: int | None = None,
    full_n_folds: int = FORMAL_OOF_FOLD_COUNT,
    gate_fit_seconds_total: float | None = None,
    w3_60m_ml_seconds: float = WAVE3_STEP4B_60M_ML_BASELINE_SECONDS,
    load_pass_multiplier: float = 1.5,
    n_eval_matrices: int = 3,
    min_watch_hours: float = MIN_STEP4B_WATCH_MAX_HOURS,
) -> dict[str, Any]:
    """A2.3：全链路 Step 4.B 308 日工期外推（单折 300k/150k 封顶下按实测单折拟合 × 15 折外推，杜绝双重计费）。"""
    proj_load_s = float(nl_proj.get("projected_load_seconds", 0.0)) * float(load_pass_multiplier)
    ens_mult = float(max(1, int(full_ensemble_size))) / float(max(1, int(gate_ensemble_size)))
    core_mult = max(1.0, float(max(1, int(full_max_core_rows))) / float(max(1, int(gate_max_core_rows))))
    n_f_folds = max(1, int(nl_proj.get("oof_fold_count", full_n_folds) or full_n_folds))
    n_g_folds = max(1, int(gate_n_folds if gate_n_folds is not None else nl_proj.get("n_gate_folds", 1) or 1))

    if bool(nl_proj.get("row_cap_applied", False)):
        eff_core_mult = 1.0 if bool(nl_proj.get("core_mult_applied", False)) else core_mult
        proj_w4_fit_s = float(nl_proj.get("projected_fit_seconds", 0.0)) * ens_mult * eff_core_mult
        fit_mode = "capped_per_fold_rows"
    else:
        by_mkt = nl_proj.get("by_market")
        raw_gate_fit_s: float | None = None
        if gate_fit_seconds_total is not None:
            raw_gate_fit_s = max(0.0, float(gate_fit_seconds_total))
        elif isinstance(by_mkt, Mapping) and by_mkt:
            vals = [
                float(v["gate_fit_seconds"])
                for v in by_mkt.values()
                if isinstance(v, Mapping) and v.get("gate_fit_seconds") is not None
            ]
            if vals:
                raw_gate_fit_s = sum(max(0.0, x) for x in vals)
        wl_mult = float(nl_proj.get("workload_multiplier", 0.0) or 0.0)
        if raw_gate_fit_s is not None:
            per_fold_fit_s = raw_gate_fit_s / float(n_g_folds)
            proj_w4_fit_s = per_fold_fit_s * float(n_f_folds) * ens_mult * core_mult
            eff_core_mult = core_mult
            fit_mode = "capped_per_fold_from_gate_fit"
        elif wl_mult > float(n_f_folds) * 1.5:
            proj_w4_fit_s = float(nl_proj.get("projected_fit_seconds", 0.0)) * (float(n_f_folds) / wl_mult) * ens_mult * core_mult
            eff_core_mult = core_mult
            fit_mode = "capped_rescaled_from_uncapped_multiplier"
        else:
            proj_w4_fit_s = float(nl_proj.get("projected_fit_seconds", 0.0)) * ens_mult * core_mult
            eff_core_mult = core_mult
            fit_mode = "legacy_direct"

    proj_w3_ml_s = float(max(0.0, w3_60m_ml_seconds))
    proj_ledger_s = max(540.0, float(n_eval_matrices) * float(nl_proj.get("projected_ledger_seconds", 0.0)))
    total_s = proj_load_s + proj_w3_ml_s + proj_w4_fit_s + proj_ledger_s
    total_h = total_s / 3600.0
    rec_watch_h = max(float(min_watch_hours), math.ceil(2.0 * total_h * 10.0) / 10.0)
    return {
        "schema": "t0fp.wave4.step4b_full_pipeline_projection.v2",
        "fit_projection_mode": fit_mode,
        "max_core_train_rows": int(full_max_core_rows),
        "max_val_cal_rows": int(full_max_val_rows),
        "gate_max_val_rows": int(gate_max_val_rows),
        "formal_oof_fold_count": int(n_f_folds),
        "projected_panel_load_and_attach_seconds": round(proj_load_s, 1),
        "projected_w3_60m_ml_and_3ruler_seconds": round(proj_w3_ml_s, 1),
        "projected_w4_15fold_300k_150k_fit_seconds": round(proj_w4_fit_s, 1),
        "projected_eval_matrices_and_standalone_seconds": round(proj_ledger_s, 1),
        "ensemble_scale_factor": round(ens_mult, 4),
        "core_subsample_scale_factor": round(eff_core_mult, 4),
        "load_pass_multiplier": float(load_pass_multiplier),
        "n_eval_matrices": int(n_eval_matrices),
        "projected_total_step4b_seconds": round(total_s, 1),
        "projected_total_step4b_hours": round(total_h, 3),
        "min_watch_max_hours_floor": float(min_watch_hours),
        "recommended_watch_max_hours": float(rec_watch_h),
    }
_XSHE_LOAD_HORIZONS: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
_XSHG_LOAD_HORIZONS: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
_HORIZON_TO_MINUTES: dict[str, float] = {
    "3m": 3.0,
    "5m": 5.0,
    "15m": 15.0,
    "30m": 30.0,
    "60m": 60.0,
    "session_end": 120.0,
}


def _resolve_bundle_exit_key(
    market: str,
    horizon: str,
    exit_data_by_horizon: Mapping[str, Any],
) -> str | None:
    """解析面板退场字典键：兼容 Snap v3 对称 6 档与旧 XSHG Snap v1（session_end -> session，缺 3m/5m）。"""
    if horizon == "1m":
        return None
    if horizon in exit_data_by_horizon:
        return horizon
    if market == "XSHG" and horizon == "session_end" and "session" in exit_data_by_horizon:
        return "session"
    return None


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
    *,
    cap_at_400k: bool = False,
) -> np.ndarray:
    """严格用 <= T-1 ([max(0, di-20), di-1]) 计算因果盘口深度代理矩阵 (n_days, n_codes)。

    优先使用 `bundle.daily_depth_proxy_rmb`；默认不再硬封顶 400k（仅显式 `cap_at_400k=True` 时封顶）。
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
                v_d = max(20_000.0, float(dv))
                raw[di, ci] = float(min(400_000.0, v_d) if cap_at_400k else v_d)
            else:
                tv = mp_t.get(c)
                if tv is not None and math.isfinite(float(tv)) and float(tv) > 0.0:
                    v_t = max(20_000.0, 0.5 * float(tv))
                    raw[di, ci] = float(min(400_000.0, v_t) if cap_at_400k else v_t)
    out = np.full((n_d, n_c), 20_000.0, dtype=np.float32)
    for di in range(1, n_d):
        lo = max(0, di - 20)
        win = raw[lo:di]
        fin_cnt = np.sum(np.isfinite(win), axis=0)
        ok = fin_cnt > 0
        if np.any(ok):
            med = np.maximum(20_000.0, np.nanmedian(win[:, ok], axis=0))
            if cap_at_400k:
                med = np.minimum(400_000.0, med)
            out[di, ok] = med.astype(np.float32)
    return out


def _build_row_native_pool_and_benchmark_arrays(
    dates: Sequence[str],
    day_idx: np.ndarray,
    code_id: np.ndarray,
    codes_vocab: Sequence[str],
    pit_members: Mapping[str, Any] | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """向量化按 <= T-1 PIT 指数成分归属每行原生 pool_slice、benchmark_id 及整型 benchmark 编码。"""
    n_rows = len(day_idx)
    if pit_members is None or n_rows == 0:
        return (
            np.full(n_rows, "NON_INDEX_LIQUID", dtype=object),
            np.full(n_rows, BENCHMARK_IM_1000_2000, dtype=object),
            np.full(n_rows, 2, dtype=np.int8),
        )
    _pool_names = np.asarray(("CSI300", "CSI500", "CSI1000", "CSI2000", "NON_INDEX_LIQUID"), dtype=object)
    _bm_names = np.asarray(
        (BENCHMARK_IF_300, BENCHMARK_IC_500, BENCHMARK_IM_1000_2000, BENCHMARK_IM_1000_2000, BENCHMARK_IM_1000_2000),
        dtype=object,
    )
    _bm_ints = np.asarray((0, 1, 2, 2, 2), dtype=np.int8)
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
    return _pool_names[row_pid], _bm_names[row_pid], _bm_ints[row_pid]


def _build_row_native_pool_array(
    dates: Sequence[str],
    day_idx: np.ndarray,
    code_id: np.ndarray,
    codes_vocab: Sequence[str],
    pit_members: Mapping[str, Any] | None,
) -> np.ndarray:
    """向量化按 <= T-1 PIT 指数成分归属每行原生 pool_slice。"""
    return _build_row_native_pool_and_benchmark_arrays(dates, day_idx, code_id, codes_vocab, pit_members)[0]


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


OPENING_ANCHOR_SLOT_ID = 2  # decision_cutoffs[2] = 09:40:00 (earliest full-universe grid slot >= 09:35:05)
INTRADAY_ROLLING_START_NS = (9 * 60 + 45) * 60 * 1_000_000_000  # 09:45:00


def _subsample_indices_stratified_by_day(
    idx: np.ndarray,
    day_idx_all: np.ndarray,
    max_rows: int | None,
) -> np.ndarray:
    """按交易日分层均匀抽样，杜绝高波/高唤醒日垄断训练集。"""
    if max_rows is None or len(idx) <= int(max_rows):
        return idx
    cap = max(1, int(max_rows))
    d_sub = np.asarray(day_idx_all[idx], dtype=np.int64)
    uniq_d = np.unique(d_sub)
    if len(uniq_d) == 0:
        return idx[:0]
    per_day = max(1, cap // len(uniq_d))
    parts: list[np.ndarray] = []
    for dv in uniq_d.tolist():
        m = np.flatnonzero(d_sub == dv)
        rows_d = idx[m]
        if len(rows_d) > per_day:
            step = max(1, len(rows_d) // per_day)
            rows_d = rows_d[::step][:per_day]
        parts.append(rows_d)
    out = np.concatenate(parts) if parts else idx[:0]
    if len(out) > cap:
        step = max(1, len(out) // cap)
        out = out[::step][:cap]
    return np.sort(out)


def _compute_causal_prior_sigma_by_h(
    bundle: Any,
    avail_hs: Sequence[str],
    *,
    lookback_days: int = 20,
) -> tuple[dict[str, np.ndarray], float]:
    """用严格 < T 的 20 日波动率构造分期限因果事前尺度 sigma_h_bp（下界 8 bp，上界 500 bp）。"""
    n_rows = int(len(bundle.day_idx))
    n_d = len(bundle.dates)
    n_c = len(bundle.codes_vocab)
    is_20_b = (bundle.board_code == 1) | (bundle.board_code == 3)
    fallback_day_vol = np.where(is_20_b, 300.0, 180.0).astype(np.float64)
    prior_day_vol = fallback_day_vol.copy()
    if n_d > 0 and n_c > 0 and getattr(bundle, "daily_vol_bp", None):
        vol_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
        c_to_i = {str(c): i for i, c in enumerate(bundle.codes_vocab)}
        for di, ds in enumerate(bundle.dates):
            dv = bundle.daily_vol_bp.get(str(ds)[:10]) or {}
            for code_s, val in dv.items():
                ci = c_to_i.get(str(code_s))
                if ci is not None and val is not None and math.isfinite(float(val)) and float(val) > 0.0:
                    vol_mat[di, ci] = float(val)
        causal_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
        for di in range(1, n_d):
            lo = max(0, di - int(lookback_days))
            win = vol_mat[lo:di, :]
            if win.shape[0] > 0:
                valid_cnt = np.sum(np.isfinite(win), axis=0)
                has_v = valid_cnt > 0
                if np.any(has_v):
                    causal_mat[di, has_v] = np.nanmedian(win[:, has_v], axis=0)
        row_v = causal_mat[bundle.day_idx.astype(np.int64, copy=False), bundle.code_id.astype(np.int64, copy=False)]
        prior_day_vol = np.where(np.isfinite(row_v) & (row_v > 0.0), row_v, fallback_day_vol)

    out_by_h: dict[str, np.ndarray] = {}
    for h in avail_hs:
        h_min = float(_HORIZON_TO_MINUTES.get(h, 60.0))
        scale_h = math.sqrt(max(h_min, 1.0) / 240.0)
        out_by_h[h] = np.clip(prior_day_vol * scale_h, 8.0, 500.0).astype(np.float32, copy=False)
    ref_h = "60m" if "60m" in out_by_h else (avail_hs[-1] if avail_hs else "")
    if ref_h and n_rows > 0:
        arr_r = out_by_h[ref_h].astype(np.float64)
        iqr_bp = float(np.quantile(arr_r, 0.75) - np.quantile(arr_r, 0.25))
        if not math.isfinite(iqr_bp) or iqr_bp <= 0.0:
            iqr_bp = float(np.median(arr_r))
    else:
        iqr_bp = 40.0
    return out_by_h, iqr_bp


def _calibrate_phi_from_bundle_warmup(
    bundle: Any,
    *,
    warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
    quantile: float = 0.20,
) -> dict[str, Any]:
    """用预热期 (<= 2024-06-28) 真实十档前后深度比标定盘口留存系数 phi（严禁硬传 None）。"""
    d_arr = np.asarray(bundle.dates, dtype=object)[bundle.day_idx.astype(np.int64, copy=False)]
    in_wu = np.fromiter((str(d)[:10] <= warmup_cutoff_date for d in d_arr), dtype=bool, count=len(d_arr))
    en_b = np.asarray(bundle.entry_next_snap_bid1, dtype=np.float64)
    en_a = np.asarray(bundle.entry_next_snap_ask1, dtype=np.float64)
    has_fresh = np.isfinite(en_b) & np.isfinite(en_a) & (en_b > 0.0) & (en_a > 0.0)
    pre_ask = getattr(bundle, "pre_d10_ask_rmb", None)
    pre_bid = getattr(bundle, "pre_d10_bid_rmb", None)
    nxt_ask = getattr(bundle, "entry_next_d10_ask_rmb", None)
    nxt_bid = getattr(bundle, "entry_next_d10_bid_rmb", None)
    flow_15 = getattr(bundle, "snap_flow_signed_15s", None)
    if pre_ask is None or pre_bid is None or nxt_ask is None or nxt_bid is None:
        return calibrate_phi_by_signal_tercile(
            dates=[], signal_strength=[], depth_retention_ratio=None, warmup_cutoff_date=warmup_cutoff_date, quantile=quantile
        )
    pa = np.asarray(pre_ask, dtype=np.float64)
    pb = np.asarray(pre_bid, dtype=np.float64)
    na = np.asarray(nxt_ask, dtype=np.float64)
    nb = np.asarray(nxt_bid, dtype=np.float64)
    sig_s = np.abs(np.asarray(flow_15, dtype=np.float64)) if flow_15 is not None else np.ones(len(d_arr), dtype=np.float64)
    sig_s = np.where(np.isfinite(sig_s), sig_s, 0.0)
    # 合并买卖两侧有效深度留存样本（严禁越过预热期截止日）
    dates_parts: list[np.ndarray] = []
    sig_parts: list[np.ndarray] = []
    rat_parts: list[np.ndarray] = []
    for pre_d, nxt_d in ((pa, na), (pb, nb)):
        ok = in_wu & has_fresh & np.isfinite(pre_d) & np.isfinite(nxt_d) & (pre_d >= 10_000.0) & (nxt_d >= 0.0)
        if np.any(ok):
            dates_parts.append(d_arr[ok])
            sig_parts.append(sig_s[ok])
            rat_parts.append(np.clip(nxt_d[ok] / pre_d[ok], 0.0, 1.0))
    if not dates_parts:
        return calibrate_phi_by_signal_tercile(
            dates=[], signal_strength=[], depth_retention_ratio=None, warmup_cutoff_date=warmup_cutoff_date, quantile=quantile
        )
    all_d = np.concatenate(dates_parts)
    all_sig = np.concatenate(sig_parts)
    all_rat = np.concatenate(rat_parts)
    if len(all_d) > 200_000:
        step = max(1, len(all_d) // 200_000)
        all_d, all_sig, all_rat = all_d[::step], all_sig[::step], all_rat[::step]
    return calibrate_phi_by_signal_tercile(
        dates=all_d,
        signal_strength=all_sig,
        depth_retention_ratio=all_rat,
        warmup_cutoff_date=warmup_cutoff_date,
        quantile=quantile,
    )


def _is_resting_book_unlocked(
    *,
    state_flag: int,
    side: str,
    pre_bid1: float,
    pre_ask1: float,
    ld_px: float,
    lu_px: float,
    pre_d10_opp_rmb: float,
) -> bool:
    """15s 无新快照但决策刻静止盘口仍有效挂单（未停牌、未触及涨跌停、对手盘有深度）时视为可成交。"""
    if (int(state_flag) & FLAG_L1_HALTED) != 0:
        return False
    if (int(state_flag) & FLAG_BOOK_VALID) == 0:
        return False
    if not (math.isfinite(float(pre_d10_opp_rmb)) and float(pre_d10_opp_rmb) > 0.0):
        return False
    if side == "buy":
        return math.isfinite(pre_ask1) and pre_ask1 > 0.0 and pre_ask1 < float(lu_px) - 1e-3
    return math.isfinite(pre_bid1) and pre_bid1 > 0.0 and pre_bid1 > float(ld_px) + 1e-3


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
        # 严格禁止 1m K-bar VWAP 充当 R-clock L10；兼容 Snap v3 对称 6 档与旧 XSHG Snap v1
        src_k = _resolve_bundle_exit_key(market, h, bundle_exit)
        if src_k is None:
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


def derive_daily_futures_limit_states(
    fut_bundle: Mapping[str, Any] | None,
    dates: Sequence[str],
    *,
    limit_ratio_threshold: float = 0.098,
    families: Sequence[str] = ("IF", "IC", "IM"),
) -> dict[str, dict[str, dict[str, Any]]]:
    """从 fut_bundle 派生每日中金所期指涨跌停锁死状态与盘中首次封板纳秒时刻（O4 / W4-P17 因果）。

    优先从 `intraday_1m_series` 提取当日首次触及 ±9.8% 的 `first_limit_up_ns` / `first_limit_down_ns`；
    仅当日收盘兜底且无 1m 命中时设为 `54_000_000_000_000` (15:00 收盘)。
    """
    date_set = {str(d)[:10] for d in dates}
    out: dict[str, dict[str, dict[str, Any]]] = {
        d: {
            fam: {
                "limit_up_locked": False,
                "limit_down_locked": False,
                "first_limit_up_ns": None,
                "first_limit_down_ns": None,
            }
            for fam in families
        }
        for d in sorted(date_set)
    }
    if not fut_bundle:
        return out
    thr = float(limit_ratio_threshold)
    daily_marks = fut_bundle.get("daily_futures_marks") or {}
    intraday_1m = fut_bundle.get("intraday_1m_series") or {}
    intraday_marks = fut_bundle.get("intraday_futures_marks") or {}
    explicit_states = fut_bundle.get("daily_futures_limit_states") or {}

    fb_series: dict[tuple[str, str], list[tuple[int, float]]] = {}
    if not intraday_1m and intraday_marks:
        for (d_k, clk_k), mp in intraday_marks.items():
            ds = str(d_k)[:10]
            if ds not in date_set or not isinstance(mp, Mapping):
                continue
            for fam in families:
                pv = mp.get(fam)
                if pv is None or not (math.isfinite(float(pv)) and float(pv) > 0.0):
                    continue
                fb_series.setdefault((ds, fam), []).append((int(clk_k), float(pv)))

    all_days = sorted({str(d)[:10] for d in daily_marks.keys()} | date_set)
    prev_close: dict[str, float] = {}
    for ds in all_days:
        dm = daily_marks.get(ds) or {}
        d_1m = intraday_1m.get(ds) or {}
        if ds in out:
            for fam in families:
                prev_px = prev_close.get(fam)
                cur_px = dm.get(fam)
                up_lck = False
                dn_lck = False
                first_up_ns: int | None = None
                first_dn_ns: int | None = None
                if prev_px is not None and prev_px > 0.0:
                    pair_1m = d_1m.get(fam)
                    if pair_1m is not None and len(pair_1m) == 2:
                        arr_t = np.asarray(pair_1m[0], dtype=np.int64)
                        arr_c = np.asarray(pair_1m[1], dtype=np.float64)
                        ord_t = np.argsort(arr_t, kind="mergesort")
                        arr_t = arr_t[ord_t]
                        arr_c = arr_c[ord_t]
                        fin_m = np.isfinite(arr_c) & (arr_c > 0.0)
                        if np.any(fin_m):
                            ft = arr_t[fin_m]
                            rets = arr_c[fin_m] / prev_px - 1.0
                            up_hits = np.flatnonzero(rets >= thr)
                            dn_hits = np.flatnonzero(rets <= -thr)
                            if len(up_hits) > 0:
                                up_lck = True
                                first_up_ns = int(ft[int(up_hits[0])])
                            if len(dn_hits) > 0:
                                dn_lck = True
                                first_dn_ns = int(ft[int(dn_hits[0])])
                    elif (ds, fam) in fb_series:
                        pts = sorted(fb_series[(ds, fam)], key=lambda x: x[0])
                        for clk_p, px_p in pts:
                            r_p = px_p / prev_px - 1.0
                            if r_p >= thr:
                                up_lck = True
                                if first_up_ns is None:
                                    first_up_ns = int(clk_p)
                            if r_p <= -thr:
                                dn_lck = True
                                if first_dn_ns is None:
                                    first_dn_ns = int(clk_p)
                    if cur_px is not None and math.isfinite(float(cur_px)) and float(cur_px) > 0.0:
                        close_ret = float(cur_px) / prev_px - 1.0
                        if close_ret >= thr:
                            up_lck = True
                            if first_up_ns is None:
                                first_up_ns = CLOSE_PM_1500_NS
                        if close_ret <= -thr:
                            dn_lck = True
                            if first_dn_ns is None:
                                first_dn_ns = CLOSE_PM_1500_NS
                ex_fam = (explicit_states.get(ds) or {}).get(fam) or {}
                if bool(ex_fam.get("limit_up_locked", False)):
                    up_lck = True
                    if first_up_ns is None:
                        ex_t_u = ex_fam.get("first_limit_up_ns")
                        first_up_ns = int(ex_t_u) if ex_t_u is not None else CLOSE_PM_1500_NS
                if bool(ex_fam.get("limit_down_locked", False)):
                    dn_lck = True
                    if first_dn_ns is None:
                        ex_t_d = ex_fam.get("first_limit_down_ns")
                        first_dn_ns = int(ex_t_d) if ex_t_d is not None else CLOSE_PM_1500_NS
                out[ds][fam] = {
                    "limit_up_locked": bool(up_lck),
                    "limit_down_locked": bool(dn_lck),
                    "first_limit_up_ns": first_up_ns,
                    "first_limit_down_ns": first_dn_ns,
                }
        for fam in families:
            cur_px = dm.get(fam)
            if cur_px is not None and math.isfinite(float(cur_px)) and float(cur_px) > 0.0:
                prev_close[fam] = float(cur_px)
    return out


def _is_unlocked_f5_snap(
    *,
    sf_j: int,
    px_j: float,
    exit_side: str,
    lim_dn_px: float,
    lim_up_px: float,
) -> bool:
    if (sf_j & (1 << 2)) != 0:  # FLAG_L1_HALTED
        return False
    if exit_side == "sell":
        if (sf_j & (1 << 6)) != 0:  # FLAG_ENTRY_NEXT_SELL_LOCKED
            return False
        if not (math.isfinite(px_j) and px_j > 0.0):
            return False
        if lim_dn_px > 0.0 and px_j <= lim_dn_px + 1e-4:
            return False
        return True
    if (sf_j & (1 << 5)) != 0:  # FLAG_ENTRY_NEXT_BUY_LOCKED
        return False
    if not (math.isfinite(px_j) and px_j > 0.0):
        return False
    if math.isfinite(lim_up_px) and px_j >= lim_up_px - 1e-4:
        return False
    return True


def build_intraday_panel_quotes(
    bundle: Any,
    *,
    signals: Sequence[Any] | None = None,
    eval_dates_set: set[str] | frozenset[str] | None = None,
    daily_limit_ups: Mapping[str, Mapping[str, float]] | None = None,
    daily_limit_downs: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[tuple[str, str], dict[str, np.ndarray]]:
    """构建按 (date, code) 索引且按 decision_at_ns 升序排列的紧凑纯因果盘中行情表（P0-8）。

    当传入 `signals`（或 `eval_dates_set`）时，仅保留因果可达 `(date, code)` 子集并对切片 `.copy()`：
    每个信号日自身必留；若当日发生停牌/涨跌停锁死或 `is_exit_f5_locked=True`，向后推进保留至首个合法开板交易日（含当日），
    释放其余死内存并保持账簿 `_lookup_causal_panel_quote` / `_resolve_inline_f5_from_panel` 结果 0.0 RMB 逐比特恒等。
    """
    n = len(bundle.decision_at_ns)
    if n == 0:
        return {}
    if signals is not None and len(signals) == 0:
        return {}
    order = np.lexsort((bundle.decision_at_ns, bundle.code_id, bundle.day_idx))
    d_s = bundle.day_idx[order]
    c_s = bundle.code_id[order]
    dec_s = np.asarray(bundle.decision_at_ns[order], dtype=np.int64)
    pb_s = np.asarray(bundle.pre_bid1[order], dtype=np.float32)
    pa_s = np.asarray(bundle.pre_ask1[order], dtype=np.float32)
    enb_s = np.asarray(bundle.entry_next_snap_bid1[order], dtype=np.float32)
    ena_s = np.asarray(bundle.entry_next_snap_ask1[order], dtype=np.float32)
    bsw_s = np.asarray(bundle.entry_buy_sweep_extra_bp[order], dtype=np.float32)
    ssw_s = np.asarray(bundle.entry_sell_sweep_extra_bp[order], dtype=np.float32)
    sf_s = np.asarray(bundle.state_flags[order], dtype=np.uint8)
    pd10a_src = getattr(bundle, "pre_d10_ask_rmb", None)
    pd10b_src = getattr(bundle, "pre_d10_bid_rmb", None)
    pd10a_s = np.asarray(pd10a_src[order], dtype=np.float32) if pd10a_src is not None else np.full(n, np.nan, dtype=np.float32)
    pd10b_s = np.asarray(pd10b_src[order], dtype=np.float32) if pd10b_src is not None else np.full(n, np.nan, dtype=np.float32)
    n_c = max(1, len(bundle.codes_vocab))
    key = d_s.astype(np.int64) * n_c + c_s.astype(np.int64)
    chg = np.flatnonzero(np.diff(key) != 0) + 1
    starts = np.concatenate(([0], chg))
    ends = np.concatenate((chg, [n]))
    dates = bundle.dates
    vocab = bundle.codes_vocab

    do_copy = signals is not None or eval_dates_set is not None
    dc_ranges: dict[tuple[int, int], tuple[int, int]] = {}
    days_by_code: dict[int, list[int]] = {}
    if signals is not None:
        code_to_ci = {str(c): ci for ci, c in enumerate(vocab)}
        date_to_di = {str(d): di for di, d in enumerate(dates)}
        for st, en in zip(starts.tolist(), ends.tolist()):
            di = int(d_s[st])
            ci = int(c_s[st])
            dc_ranges[(di, ci)] = (st, en)
            days_by_code.setdefault(ci, []).append(di)

        def _day_has_unlock(di_chk: int, ci_chk: int, exit_side_chk: str, min_ts_exclusive: int | None = None) -> tuple[bool, bool]:
            rng = dc_ranges.get((di_chk, ci_chk))
            if rng is None:
                return False, False
            st_c, en_c = rng
            d_chk = str(dates[di_chk])
            c_chk = str(vocab[ci_chk])
            ld_px = float(daily_limit_downs.get(d_chk, {}).get(c_chk, 0.0)) if daily_limit_downs else 0.0
            lu_px = float(daily_limit_ups.get(d_chk, {}).get(c_chk, math.inf)) if daily_limit_ups else math.inf
            ts_slice = dec_s[st_c:en_c]
            sf_slice = sf_s[st_c:en_c]
            px_slice = enb_s[st_c:en_c] if exit_side_chk == "sell" else ena_s[st_c:en_c]
            j0 = int(np.searchsorted(ts_slice, int(min_ts_exclusive), side="right")) if min_ts_exclusive is not None else 0
            any_lock_or_halt = False
            any_unlock = False
            for j in range(j0, len(ts_slice)):
                sf_j = int(sf_slice[j])
                px_j = float(px_slice[j])
                ok_u = _is_unlocked_f5_snap(
                    sf_j=sf_j, px_j=px_j, exit_side=exit_side_chk, lim_dn_px=ld_px, lim_up_px=lu_px,
                )
                if ok_u:
                    any_unlock = True
                else:
                    any_lock_or_halt = True
            return any_unlock, any_lock_or_halt

        keep_di_ci: set[tuple[int, int]] = set()
        sig_needs: dict[tuple[int, int], tuple[bool, bool, bool, bool, int]] = {}
        for sig in signals:
            c_sig = str(sig.code)
            d_sig = str(sig.date)
            if eval_dates_set is not None and d_sig not in eval_dates_set:
                continue
            ci_sig = code_to_ci.get(c_sig)
            di_sig = date_to_di.get(d_sig)
            if ci_sig is None or di_sig is None:
                continue
            exit_sd = "sell" if str(sig.side) == "buy" else "buy"
            is_lck = bool(getattr(sig, "is_exit_f5_locked", False))
            t_dec_sig = int(getattr(sig, "decision_at_ns", 0))
            prev = sig_needs.get((di_sig, ci_sig))
            if prev is None:
                sig_needs[(di_sig, ci_sig)] = (
                    exit_sd == "sell",
                    exit_sd == "buy",
                    (exit_sd == "sell" and is_lck),
                    (exit_sd == "buy" and is_lck),
                    t_dec_sig,
                )
            else:
                sig_needs[(di_sig, ci_sig)] = (
                    prev[0] or exit_sd == "sell",
                    prev[1] or exit_sd == "buy",
                    prev[2] or (exit_sd == "sell" and is_lck),
                    prev[3] or (exit_sd == "buy" and is_lck),
                    min(prev[4], t_dec_sig),
                )

        for (di_sig, ci_sig), (has_sell_ex, has_buy_ex, lck_sell, lck_buy, min_dec) in sig_needs.items():
            if (di_sig, ci_sig) in dc_ranges:
                keep_di_ci.add((di_sig, ci_sig))
            need_fwd_sell = False
            need_fwd_buy = False
            if has_sell_ex:
                u_s, lh_s = _day_has_unlock(di_sig, ci_sig, "sell", min_ts_exclusive=min_dec)
                if lck_sell or lh_s or not u_s:
                    need_fwd_sell = True
            if has_buy_ex:
                u_b, lh_b = _day_has_unlock(di_sig, ci_sig, "buy", min_ts_exclusive=min_dec)
                if lck_buy or lh_b or not u_b:
                    need_fwd_buy = True
            if need_fwd_sell or need_fwd_buy:
                d_list = days_by_code.get(ci_sig, [])
                pos_d = bisect_right(d_list, di_sig)
                rem_sell = need_fwd_sell
                rem_buy = need_fwd_buy
                for di2 in d_list[pos_d:]:
                    keep_di_ci.add((di2, ci_sig))
                    if rem_sell:
                        u2_s, _lh2_s = _day_has_unlock(di2, ci_sig, "sell", min_ts_exclusive=None)
                        if u2_s:
                            rem_sell = False
                    if rem_buy:
                        u2_b, _lh2_b = _day_has_unlock(di2, ci_sig, "buy", min_ts_exclusive=None)
                        if u2_b:
                            rem_buy = False
                    if not rem_sell and not rem_buy:
                        break
    else:
        keep_di_ci = None

    out: dict[tuple[str, str], dict[str, np.ndarray]] = {}
    for st, en in zip(starts.tolist(), ends.tolist()):
        di = int(d_s[st])
        ci = int(c_s[st])
        d_str = str(dates[di])
        if keep_di_ci is not None:
            if (di, ci) not in keep_di_ci:
                continue
        elif eval_dates_set is not None and d_str not in eval_dates_set:
            continue
        def _sl(arr: np.ndarray) -> np.ndarray:
            return arr[st:en].copy() if do_copy else arr[st:en]

        out[(d_str, str(vocab[ci]))] = {
            "decision_at_ns": _sl(dec_s),
            "pre_bid1": _sl(pb_s),
            "pre_ask1": _sl(pa_s),
            "entry_next_bid1": _sl(enb_s),
            "entry_next_ask1": _sl(ena_s),
            "entry_buy_sweep_extra_bp": _sl(bsw_s),
            "entry_sell_sweep_extra_bp": _sl(ssw_s),
            "state_flags": _sl(sf_s),
            "pre_d10_ask_rmb": _sl(pd10a_s),
            "pre_d10_bid_rmb": _sl(pd10b_s),
        }
    return out


def estimate_ledger_shared_ctx_bytes(
    signals: Sequence[Any],
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None,
    *,
    matrix_workers: int = 8,
) -> int:
    """估算账簿评估矩阵 forkserver 进程池下 (1 + workers) 份 shared_ctx 结构性私有内存下界（字节）。"""
    q_bytes = 0
    if intraday_panel_quotes:
        for rec in intraday_panel_quotes.values():
            q_bytes += 1024
            for arr in rec.values():
                q_bytes += int(getattr(arr, "nbytes", 0))
    sig_bytes = len(signals) * 1536
    copies = 1 + min(12, max(1, int(matrix_workers)))
    return int((q_bytes + sig_bytes) * copies)


class _W4IntradayPanelIndex:
    """波次 4 紧凑盘中快照索引（按 (di, ci) 升序切片），供 F5 盘中开板扫描与右删失使用。"""

    def __init__(
        self,
        *,
        dates: Sequence[str],
        codes_vocab: Sequence[str],
        by_dc: Mapping[tuple[int, int], tuple[np.ndarray, ...]],
    ) -> None:
        self.dates = tuple(str(d) for d in dates)
        self.codes_vocab = tuple(str(c) for c in codes_vocab)
        self.by_dc = dict(by_dc)

    @classmethod
    def from_bundle(cls, bundle: Any) -> "_W4IntradayPanelIndex":
        n = len(bundle.decision_at_ns)
        if n == 0:
            return cls(dates=bundle.dates, codes_vocab=bundle.codes_vocab, by_dc={})
        order = np.lexsort((bundle.decision_at_ns, bundle.code_id, bundle.day_idx))
        d_s = bundle.day_idx[order]
        c_s = bundle.code_id[order]
        dec_s = np.asarray(bundle.decision_at_ns[order], dtype=np.int64)
        enb_s = np.asarray(bundle.entry_next_snap_bid1[order], dtype=np.float32)
        ena_s = np.asarray(bundle.entry_next_snap_ask1[order], dtype=np.float32)
        sf_s = np.asarray(bundle.state_flags[order], dtype=np.uint8)
        pb_s = np.asarray(bundle.pre_bid1[order], dtype=np.float32)
        pa_s = np.asarray(bundle.pre_ask1[order], dtype=np.float32)
        pd10a_raw = getattr(bundle, "pre_d10_ask_rmb", None)
        pd10b_raw = getattr(bundle, "pre_d10_bid_rmb", None)
        pd10a_s = (
            np.asarray(pd10a_raw[order], dtype=np.float32)
            if pd10a_raw is not None
            else np.full(n, np.float32(np.inf), dtype=np.float32)
        )
        pd10b_s = (
            np.asarray(pd10b_raw[order], dtype=np.float32)
            if pd10b_raw is not None
            else np.full(n, np.float32(np.inf), dtype=np.float32)
        )
        n_c = max(1, len(bundle.codes_vocab))
        key = d_s.astype(np.int64) * n_c + c_s.astype(np.int64)
        chg = np.flatnonzero(np.diff(key) != 0) + 1
        starts = np.concatenate(([0], chg))
        ends = np.concatenate((chg, [n]))
        by_dc: dict[tuple[int, int], tuple[np.ndarray, ...]] = {}
        for st, en in zip(starts.tolist(), ends.tolist()):
            by_dc[(int(d_s[st]), int(c_s[st]))] = (
                dec_s[st:en],
                enb_s[st:en],
                ena_s[st:en],
                sf_s[st:en],
                pb_s[st:en],
                pa_s[st:en],
                pd10a_s[st:en],
                pd10b_s[st:en],
            )
        return cls(dates=bundle.dates, codes_vocab=bundle.codes_vocab, by_dc=by_dc)


def _resolve_w4_f5_settlement_per_horizon(
    *,
    di: int,
    ci: int,
    exit_at_ns: int,
    dates: Sequence[str],
    code: str,
    side: str,
    panel_index: _W4IntradayPanelIndex,
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
) -> tuple[int, str | None, int | None, float]:
    """P0-10：波次 4 专属分期限 F5 盘中开板解析与严格窗口末右删失（未结返回 s_di = len(dates)，兼容 4/8 元组且 15s 安静盘口可凭静止挂单开板）。"""
    n_d = len(dates)
    close_side = "sell" if side == "buy" else "buy"
    for d2 in range(int(di), n_d):
        ds2 = str(dates[d2])
        rec = panel_index.by_dc.get((d2, int(ci)))
        if rec is None:
            continue
        if len(rec) >= 8:
            ts_arr, en_b_arr, en_a_arr, sf_arr, pb_arr, pa_arr, pd10a_arr, pd10b_arr = rec[:8]
            has_resting = True
        else:
            ts_arr, en_b_arr, en_a_arr, sf_arr = rec[:4]
            pb_arr = pa_arr = pd10a_arr = pd10b_arr = None
            has_resting = False
        if len(ts_arr) == 0:
            continue
        j0 = int(np.searchsorted(ts_arr, int(exit_at_ns), side="right")) if d2 == int(di) else 0
        ld_v = float(daily_limit_downs.get(ds2, {}).get(code, 0.0))
        lu_v = float(daily_limit_ups.get(ds2, {}).get(code, math.inf))
        for j in range(j0, len(ts_arr)):
            sf_j = int(sf_arr[j])
            if (sf_j & FLAG_L1_HALTED) != 0:
                continue
            px_raw = float(en_b_arr[j]) if close_side == "sell" else float(en_a_arr[j])
            lck_bit = FLAG_ENTRY_NEXT_SELL_LOCKED if close_side == "sell" else FLAG_ENTRY_NEXT_BUY_LOCKED
            fresh_ok = ((sf_j & lck_bit) == 0) and math.isfinite(px_raw) and (px_raw > 0.0)
            if fresh_ok:
                px_j = px_raw
            elif has_resting:
                pb_j = float(pb_arr[j])  # type: ignore[index]
                pa_j = float(pa_arr[j])  # type: ignore[index]
                d10_opp_j = float(pd10b_arr[j] if close_side == "sell" else pd10a_arr[j])  # type: ignore[index]
                if not _is_resting_book_unlocked(
                    state_flag=sf_j,
                    side=close_side,
                    pre_bid1=pb_j,
                    pre_ask1=pa_j,
                    ld_px=ld_v,
                    lu_px=lu_v,
                    pre_d10_opp_rmb=d10_opp_j,
                ):
                    continue
                px_j = pb_j if close_side == "sell" else pa_j
            else:
                continue
            if close_side == "sell" and ld_v > 0.0 and px_j <= ld_v + 1e-4:
                continue
            if close_side == "buy" and math.isfinite(lu_v) and px_j >= lu_v - 1e-4:
                continue
            return d2, ds2, min(CLOSE_PM_1500_NS, int(ts_arr[j]) + 3_000_000_000), float(px_j)
    # 严禁 min(di+1, n_d-1) 截断：窗口末仍封死/停牌返回 n_d 供 KM 100% 右删失
    return n_d, None, None, float("nan")


def _compute_w4_per_horizon_f5_arrays(
    *,
    market: str,
    bundle: Any,
    side: str,
    avail_hs: Sequence[str],
    pre_mid_arr: np.ndarray,
    lim_up_m: Mapping[str, Mapping[str, float]],
    lim_dn_m: Mapping[str, Mapping[str, float]],
    panel_index: _W4IntradayPanelIndex,
    cum_adj_factor: Mapping[str, Mapping[str, float]] | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """P0-10 / P0-11：按期限 h 独立计算盘中开板结算日 row_s_di[h] 与复权后 realized_f5_ret_bp[h]。"""
    lock_key = "sell_locked" if side == "buy" else "buy_locked"
    n_rows = len(pre_mid_arr)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    cid_arr = bundle.code_id.astype(np.int64, copy=False)
    dates = bundle.dates
    codes_vocab = bundle.codes_vocab
    n_d = len(dates)
    row_s_di_by_h: dict[str, np.ndarray] = {}
    row_ret_by_h: dict[str, np.ndarray] = {}
    for h in avail_hs:
        src_k = _resolve_bundle_exit_key(market, h, bundle.exit_data_by_horizon)
        if src_k is None:
            row_s_di_by_h[h] = day_arr.astype(np.int32, copy=True)
            row_ret_by_h[h] = np.full(n_rows, np.nan, dtype=np.float32)
            continue
        hd = bundle.exit_data_by_horizon[src_k]
        lck_h = np.asarray(hd[lock_key], dtype=bool)
        ex_at_h = np.asarray(hd["exit_at_ns"], dtype=np.int64)
        s_di_h = day_arr.astype(np.int32, copy=True)
        ret_h = np.full(n_rows, np.nan, dtype=np.float32)
        lck_pos = np.flatnonzero(lck_h)
        cache_h: dict[tuple[int, int, int], tuple[int, float]] = {}
        for ri in lck_pos.tolist():
            di = int(day_arr[ri])
            ci = int(cid_arr[ri])
            ex_ns = int(ex_at_h[ri])
            ck = (di, ci, ex_ns)
            hit = cache_h.get(ck)
            code_s = str(codes_vocab[ci])
            if hit is None:
                s_di_v, _s_d, _s_clk, s_px_v = _resolve_w4_f5_settlement_per_horizon(
                    di=di,
                    ci=ci,
                    exit_at_ns=ex_ns,
                    dates=dates,
                    code=code_s,
                    side=side,
                    panel_index=panel_index,
                    daily_limit_ups=lim_up_m,
                    daily_limit_downs=lim_dn_m,
                )
                hit = (int(s_di_v), float(s_px_v))
                cache_h[ck] = hit
            s_di_h[ri] = np.int32(hit[0])
            mid_r = float(pre_mid_arr[ri])
            if hit[0] < n_d and math.isfinite(hit[1]) and hit[1] > 0.0 and math.isfinite(mid_r) and mid_r > 0.0:
                adj_ratio = 1.0
                if cum_adj_factor is not None and hit[0] > di:
                    a0 = float(cum_adj_factor.get(str(dates[di]), {}).get(code_s, 1.0))
                    a1 = float(cum_adj_factor.get(str(dates[hit[0]]), {}).get(code_s, a0))
                    if math.isfinite(a0) and math.isfinite(a1) and a0 > 0.0 and a1 > 0.0:
                        adj_ratio = a1 / a0
                s_px_adj = hit[1] * adj_ratio
                ret_h[ri] = np.float32(
                    (s_px_adj / mid_r - 1.0) * 1e4 if side == "buy" else (1.0 - s_px_adj / mid_r) * 1e4
                )
        row_s_di_by_h[h] = s_di_h
        row_ret_by_h[h] = ret_h
    return row_s_di_by_h, row_ret_by_h


def _lookup_km_e_loss_bp(prior_obj: Any | None, market: str, board: str, cfg: StoppingAndReplacementConfig) -> float:
    if prior_obj is None:
        return default_expected_f5_tail_loss_bp(board, cfg)
    pct_b = "20pct" if str(board) in ("300", "688", "chinext", "star") else "10pct"
    sk = f"{str(market).upper()}.{pct_b}"
    p_map = getattr(prior_obj, "prior_by_stratum_bp", None)
    if isinstance(p_map, Mapping) and sk in p_map and math.isfinite(float(p_map[sk])):
        return max(0.0, float(p_map[sk]))
    fb = getattr(prior_obj, "global_fallback_bp", None)
    if fb is not None and math.isfinite(float(fb)):
        return max(0.0, float(fb))
    return default_expected_f5_tail_loss_bp(board, cfg)


def _build_monthly_slice_weights_by_date(
    *,
    dates_all: Sequence[str],
    eval_dates: Sequence[str],
    close_marks: Mapping[str, Mapping[str, float]],
    turnover_3m: Mapping[str, Mapping[str, float]],
    vol_bp: Mapping[str, Mapping[str, float]],
    depth_rmb: Mapping[str, Mapping[str, float]],
    pit_members: Mapping[str, Any] | None,
    code_meta: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, dict[str, float]]]:
    """P0-17(c)：为自然月首交易日构建严格 < T 的月度 PIT 切片权重映射。"""
    if not pit_members or not eval_dates:
        return {}
    out: dict[str, dict[str, dict[str, float]]] = {}
    prev_ym: str | None = None
    for d in eval_dates:
        ds = str(d)[:10]
        ym = ds[:7]
        if prev_ym is not None and ym != prev_ym:
            sw_d, _ = build_pit_slice_weights(
                as_of_date=ds,
                dates_all=dates_all,
                combined_close_marks=close_marks,
                combined_turnover_3m=turnover_3m,
                combined_vol_bp=vol_bp,
                combined_depth_rmb=depth_rmb,
                pit_members=pit_members,
                code_meta=code_meta,
            )
            out[ds] = sw_d
        prev_ym = ym
    return out


def _compute_compact_f5_settlement_arrays(
    *,
    market: str,
    bundle: Any,
    side: str,
    avail_hs: Sequence[str],
    pre_mid_arr: np.ndarray,
    lim_up_m: Mapping[str, Mapping[str, float]],
    lim_dn_m: Mapping[str, Mapping[str, float]],
) -> tuple[np.ndarray, np.ndarray]:
    """紧凑版 F5 结算数组：跨期限共享单份 (row_s_di int32, row_ret float32)，消除 6 期限冗余复制内存。"""
    lock_key = "sell_locked" if side == "buy" else "buy_locked"
    n_rows = len(pre_mid_arr)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    code_id_arr = bundle.code_id.astype(np.int64, copy=False)
    dates = bundle.dates
    codes_vocab = bundle.codes_vocab
    close_marks = bundle.daily_close_marks
    n_d = len(dates)
    n_c = len(codes_vocab)
    if not avail_hs or n_rows == 0 or n_c == 0:
        return bundle.day_idx.astype(np.int32, copy=True), np.full(n_rows, np.nan, dtype=np.float32)

    lock_list = [
        np.asarray(bundle.exit_data_by_horizon[src_k][lock_key], dtype=bool)
        for h in avail_hs
        if (src_k := _resolve_bundle_exit_key(market, h, bundle.exit_data_by_horizon)) is not None
    ]
    any_lck = np.logical_or.reduce(lock_list)
    locked_pos = np.flatnonzero(any_lck)
    if len(locked_pos) == 0:
        return bundle.day_idx.astype(np.int32, copy=True), np.full(n_rows, np.nan, dtype=np.float32)

    s_di_mat = np.broadcast_to(np.arange(n_d, dtype=np.int32)[:, None], (n_d, n_c)).copy()
    s_px_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
    dc_locked = day_arr[locked_pos] * n_c + code_id_arr[locked_pos]
    u_dc, u_first_pos = np.unique(dc_locked, return_index=True)
    for k_dc, first_k in zip(u_dc.tolist(), u_first_pos.tolist()):
        di = int(k_dc // n_c)
        ci = int(k_dc % n_c)
        mid_r = float(pre_mid_arr[int(locked_pos[first_k])])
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
        s_di_mat[di, ci] = np.int32(s_di)
        s_px_mat[di, ci] = float(s_px)

    row_s_di = s_di_mat[day_arr, code_id_arr]
    row_s_px = s_px_mat[day_arr, code_id_arr]
    ok_ret = any_lck & np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0) & np.isfinite(row_s_px) & (row_s_px > 0.0)
    safe_mid = np.where(ok_ret, pre_mid_arr, 1.0)
    row_ratio = np.where(ok_ret, row_s_px / safe_mid, 1.0)
    row_ret_f64 = np.where(
        ok_ret,
        (row_ratio - 1.0) * 1e4 if side == "buy" else (1.0 - row_ratio) * 1e4,
        np.nan,
    )
    return row_s_di.astype(np.int32, copy=False), row_ret_f64.astype(np.float32, copy=False)


def _compute_per_horizon_f5_settlement_arrays(
    *,
    market: str,
    bundle: Any,
    side: str,
    avail_hs: Sequence[str],
    pre_mid_arr: np.ndarray,
    lim_up_m: Mapping[str, Mapping[str, float]],
    lim_dn_m: Mapping[str, Mapping[str, float]],
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray]]:
    """向量化按期限 h 分别计算 lock 掩码、真实多日开板日 f5_settle_day_idx 与 realized_f5_ret_bp。"""
    lock_key = "sell_locked" if side == "buy" else "buy_locked"
    n_rows = len(pre_mid_arr)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    code_id_arr = bundle.code_id.astype(np.int64, copy=False)
    dates = bundle.dates
    codes_vocab = bundle.codes_vocab
    close_marks = bundle.daily_close_marks
    n_d = len(dates)
    n_c = len(codes_vocab)

    is_lck_by_h: dict[str, np.ndarray] = {}
    for h in avail_hs:
        src_k = _resolve_bundle_exit_key(market, h, bundle.exit_data_by_horizon)
        if src_k is None:
            continue
        is_lck_by_h[h] = np.asarray(bundle.exit_data_by_horizon[src_k][lock_key], dtype=bool)

    if not avail_hs or n_rows == 0 or n_c == 0:
        empty_idx = {h: day_arr.copy() for h in avail_hs}
        empty_ret = {h: np.full(n_rows, np.nan, dtype=np.float64) for h in avail_hs}
        return is_lck_by_h, empty_idx, empty_ret

    any_lck = np.logical_or.reduce(list(is_lck_by_h.values()))
    locked_pos = np.flatnonzero(any_lck)
    if len(locked_pos) == 0:
        empty_idx = {h: day_arr.copy() for h in avail_hs}
        empty_ret = {h: np.full(n_rows, np.nan, dtype=np.float64) for h in avail_hs}
        return is_lck_by_h, empty_idx, empty_ret

    s_di_mat = np.broadcast_to(np.arange(n_d, dtype=np.int64)[:, None], (n_d, n_c)).copy()
    s_px_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
    dc_locked = day_arr[locked_pos] * n_c + code_id_arr[locked_pos]
    u_dc, u_first_pos = np.unique(dc_locked, return_index=True)
    for k_dc, first_k in zip(u_dc.tolist(), u_first_pos.tolist()):
        di = int(k_dc // n_c)
        ci = int(k_dc % n_c)
        mid_r = float(pre_mid_arr[int(locked_pos[first_k])])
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
        s_di_mat[di, ci] = int(s_di)
        s_px_mat[di, ci] = float(s_px)

    row_s_di = s_di_mat[day_arr, code_id_arr]
    row_s_px = s_px_mat[day_arr, code_id_arr]
    ok_ret = np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0) & np.isfinite(row_s_px) & (row_s_px > 0.0)
    safe_mid = np.where(ok_ret, pre_mid_arr, 1.0)
    row_ratio = np.where(ok_ret, row_s_px / safe_mid, 1.0)
    row_ret = np.where(
        ok_ret,
        (row_ratio - 1.0) * 1e4 if side == "buy" else (1.0 - row_ratio) * 1e4,
        np.nan,
    )

    f5_idx_by_h: dict[str, np.ndarray] = {}
    real_f5_by_h: dict[str, np.ndarray] = {}
    for h in avail_hs:
        lck_h = is_lck_by_h[h]
        f5_idx_by_h[h] = np.where(lck_h, row_s_di, day_arr)
        real_f5_by_h[h] = np.where(lck_h, row_ret, np.nan)
    return is_lck_by_h, f5_idx_by_h, real_f5_by_h


def _compute_cross_sectional_mkt_mid_ret_bp(
    *,
    market: str,
    bundle: Any,
    avail_hs: Sequence[str],
    pre_mid_arr: np.ndarray,
    base_valid: np.ndarray,
    benchmark_ids: np.ndarray,
    intraday_1m_series: Mapping[str, Any] | None = None,
) -> dict[str, np.ndarray]:
    """计算各期限同期截面市场中价收益 mkt_mid_ret_bp(t -> t+h)（留一均值 + 稀疏时刻期指/零回退）。"""
    n_rows = len(pre_mid_arr)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    dec_arr = bundle.decision_at_ns.astype(np.int64, copy=False)
    min_cs = min(20, max(2, len(bundle.codes_vocab)))
    STRIDE = 100_000_000_000_000
    ts_key = day_arr * STRIDE + dec_arr
    _, ts_inv, ts_cnt = np.unique(ts_key, return_inverse=True, return_counts=True)
    n_ts = len(ts_cnt)
    ok_pre = base_valid & np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0)
    safe_pre = np.where(ok_pre, pre_mid_arr, 1.0)

    out: dict[str, np.ndarray] = {}
    for h in avail_hs:
        src_k = _resolve_bundle_exit_key(market, h, bundle.exit_data_by_horizon)
        if src_k is None:
            continue
        hd = bundle.exit_data_by_horizon[src_k]
        ex_b = np.asarray(hd["bid1"], dtype=np.float64)
        ex_a = np.asarray(hd["ask1"], dtype=np.float64)
        b_ok = np.isfinite(ex_b) & (ex_b > 0.0)
        a_ok = np.isfinite(ex_a) & (ex_a > 0.0)
        mid_h = np.where(
            b_ok & a_ok,
            0.5 * (ex_b + ex_a),
            np.where(b_ok, ex_b, np.where(a_ok, ex_a, np.nan)),
        )
        ok_r = ok_pre & np.isfinite(mid_h) & (mid_h > 0.0)
        ret_bp = np.zeros(n_rows, dtype=np.float64)
        np.divide(mid_h, safe_pre, out=ret_bp, where=ok_r)
        ret_bp = np.where(ok_r, np.clip((ret_bp - 1.0) * 1e4, -2000.0, 2000.0), np.nan)
        fin = np.isfinite(ret_bp)
        fin_cnt_ts = np.bincount(ts_inv, weights=fin.astype(np.float64), minlength=n_ts)
        sum_ts = np.bincount(ts_inv, weights=np.where(fin, ret_bp, 0.0), minlength=n_ts)
        row_cnt = fin_cnt_ts[ts_inv]
        row_sum = sum_ts[ts_inv]
        # 留一均值消除单票自减偏置；稀疏唤醒时刻改用匹配期指收益或 0.0
        loo_ok = row_cnt >= float(min_cs)
        mkt_h = np.zeros(n_rows, dtype=np.float64)
        if np.any(loo_ok):
            adj_sum = row_sum[loo_ok] - np.where(fin[loo_ok], ret_bp[loo_ok], 0.0)
            adj_den = row_cnt[loo_ok] - fin[loo_ok].astype(np.float64)
            mkt_h[loo_ok] = np.where(adj_den >= 1.0, adj_sum / np.maximum(adj_den, 1.0), 0.0)
        if intraday_1m_series and np.any(~loo_ok):
            sparse_rows = np.flatnonzero(~loo_ok)
            _, _, fut_ret_sp = _compute_futures_features_and_targets(
                dates=bundle.dates,
                day_idx=day_arr[sparse_rows],
                decision_at_ns=dec_arr[sparse_rows],
                exit_at_ns=np.asarray(hd["exit_at_ns"][sparse_rows], dtype=np.int64),
                benchmark_ids=benchmark_ids[sparse_rows],
                intraday_1m_series=intraday_1m_series,
            )
            mkt_h[sparse_rows] = np.where(np.isfinite(fut_ret_sp), np.clip(fut_ret_sp, -2000.0, 2000.0), 0.0)
        out[h] = mkt_h
    return out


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


def _is_entry_locked_flag(
    state_flag: int,
    market: str,
    side: str,
    *,
    is_snap_v4: bool = False,
) -> bool:
    """R1-P0-2: Snap v4 下双市对称仅核验停牌与物理空侧/封板标志，绝不拦截 <100k 正常薄盘口。"""
    if (state_flag & FLAG_L1_HALTED) != 0:
        return True
    if is_snap_v4:
        if side == "buy":
            return bool((state_flag & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0)
        return bool((state_flag & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0)
    if side == "buy":
        if (state_flag & FLAG_ENTRY_1M_BUY_LOCKED) != 0:
            return True
        return market == "XSHE" and (state_flag & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
    if (state_flag & FLAG_ENTRY_1M_SELL_LOCKED) != 0:
        return True
    return market == "XSHE" and (state_flag & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0


def _extra_book_impact_bp(
    curve: tuple[np.ndarray, np.ndarray] | None,
    eff_notional_rmb: float,
) -> float:
    """计算给定名义额超出基础半点差地板的边际扫单冲击 extra_book_bp。"""
    if curve is None:
        return 0.0
    xs, ys = curve
    q_eff = min(max(0.0, float(eff_notional_rmb)), float(xs[-1]))
    raw = float(np.interp(q_eff, xs, ys))
    return max(0.0, raw - float(ys[0]))


def _compute_xshe_q_sweep_scale(
    curve: tuple[np.ndarray, np.ndarray] | None,
    q_notional_rmb: float,
    phi_val: float,
) -> float:
    """O2 / B2：深市入场/提前平仓超额扫盘冲击按 q*/phi 经 ent_curve 缩放，严格裁剪于 [0.0, 2.0]。"""
    eff_phi = max(0.05, min(1.0, float(phi_val)))
    eff_q = max(0.0, float(q_notional_rmb)) / eff_phi
    ex_100k = _extra_book_impact_bp(curve, 100_000.0)
    if curve is not None and ex_100k > 1e-6:
        scale = _extra_book_impact_bp(curve, eff_q) / ex_100k
    else:
        scale = min(1.5, eff_q / 100_000.0)
    return float(min(2.0, max(0.0, scale)))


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
    q_notional_rmb: float | None = None,
    phi_val: float = DEFAULT_PHI_SYNTHETIC,
    exit_book_curve: tuple[np.ndarray, np.ndarray] | None = None,
) -> float | None:
    """AC2 / O2 提前平仓因果扫单尺（ex-fee）：按 q* 缩放超额冲击，严禁含 FEE_BP。"""
    close_side = "sell" if side == "buy" else "buy"
    pb = float(bundle.pre_bid1[row_idx])
    pa_q = float(bundle.pre_ask1[row_idx])
    if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
        return None
    eff_phi = max(0.05, min(1.0, float(phi_val)))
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
        if q_notional_rmb is not None:
            sh_extra = max(
                0.0,
                _extra_book_impact_bp(exit_book_curve, float(q_notional_rmb) / eff_phi)
                - _extra_book_impact_bp(exit_book_curve, 30_000.0),
            )
            px = (px * (1.0 - sh_extra * 1e-4)) if close_side == "sell" else (px * (1.0 + sh_extra * 1e-4))
        return float(min(lu_px, max(ld_px, px)))
    en_b = float(bundle.entry_next_snap_bid1[row_idx])
    en_a = float(bundle.entry_next_snap_ask1[row_idx])
    if not (math.isfinite(en_b) and math.isfinite(en_a) and en_b > 0.0 and en_a > 0.0):
        return None
    scale_q = (
        _compute_xshe_q_sweep_scale(exit_book_curve, float(q_notional_rmb), eff_phi)
        if q_notional_rmb is not None
        else 1.0
    )
    if close_side == "sell":
        ex_s = float(bundle.entry_sell_sweep_extra_bp[row_idx])
        ex_s = (max(0.0, ex_s) if math.isfinite(ex_s) else 0.0) * scale_q
        px = en_b * (1.0 - ex_s * 1e-4)
    else:
        ex_b = float(bundle.entry_buy_sweep_extra_bp[row_idx])
        ex_b = (max(0.0, ex_b) if math.isfinite(ex_b) else 0.0) * scale_q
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
    exec_cost_phi_table: StratifiedExecCostAndPhiTable | None = None,
    base_valid_mask: np.ndarray | None = None,
    allow_wake_mask: np.ndarray | None = None,
    row_pool_arr: np.ndarray | None = None,
    prior_t3m_row: np.ndarray | None = None,
    prior_depth_row: np.ndarray | None = None,
    book_model: BookSliceImpactModel | None = None,
    stopping_cfg: StoppingAndReplacementConfig | None = None,
    traj_index_by_dc: Mapping[tuple[int, int], list[tuple[int, int, str, dict[str, float], Any]]] | None = None,
    max_signals_per_fold: int | None = None,
    resid_lcb_by_h: Mapping[str, np.ndarray] | None = None,
    mkt_drift_by_h: Mapping[str, Mapping[str, np.ndarray]] | None = None,
    beta_c_arr: np.ndarray | None = None,
    beta_h_by_h: Mapping[str, np.ndarray] | None = None,
    km_prior_by_h: Mapping[str, Any] | None = None,
    intraday_panel_index: _W4IntradayPanelIndex | None = None,
    cum_adj_factor: Mapping[str, Mapping[str, float]] | None = None,
    max_entry_notional_rmb: float = DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
) -> tuple[list[CandidateSignal], dict[str, Any]]:
    """P0-1..P0-16：严格 <= t0 联合寻优 (h*, q*)、废除 haz>=0.15 悬崖、Bellman t+3s 对齐与分期限盘中 F5。"""
    avail_hs = [h for h in WAVE4_HORIZONS if h in pred_entry_lcb_by_h]
    empty_info = {
        "signals_emitted": 0,
        "q_star_evaluated": 0,
        "marginal_cap_samples": [],
        "entry_locked_skipped": 0,
        "base_invalid_skipped": 0,
        "wakeup_unconfirmed_skipped": 0,
        "defensive_only_entry_blocked": 0,
        "hazard_entry_blocked": 0,
        "f5_locked_signals": 0,
        "hazard_escape_count": 0,
        "hysteresis_stopping_exit_count": 0,
        "bellman_escape_count": 0,
        "defensive_wakeup_escape_count": 0,
        "close_cutoff_145657_count": 0,
        "stopping_blocked_by_limit_lock": 0,
        "q_star_notional_sum": 0.0,
        "q_star_high_px_gt100_emitted": 0,
    }
    if not avail_hs or len(test_rows) == 0:
        return [], empty_info

    cfg = stopping_cfg if stopping_cfg is not None else StoppingAndReplacementConfig()
    cal_maker_cap = (
        float(exec_cost_phi_table.max_calibrated_maker_exit_notional_rmb)
        if exec_cost_phi_table is not None
        else DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB
    )
    lcb_mat = np.column_stack([np.asarray(pred_entry_lcb_by_h[h], dtype=np.float64) for h in avail_hs])
    lcb_safe = np.where(np.isfinite(lcb_mat), lcb_mat, -np.inf)
    best_lcb = np.max(lcb_safe, axis=1)
    cand_pos = np.flatnonzero(best_lcb > 0.0)
    if max_signals_per_fold is not None and len(cand_pos) > int(max_signals_per_fold):
        top_ord = np.argsort(-best_lcb[cand_pos])[: int(max_signals_per_fold)]
        cand_pos = cand_pos[top_ord]

    # 因果按 (day_idx, pool_slice) 计算板块池 20 日 3 分钟成交额中位数，供 book.json 深度代理放缩
    pool_med_t3m_map: dict[tuple[int, str], float] = {}
    if book_model is not None and prior_t3m_row is not None and len(cand_pos) > 0:
        cand_days = sorted({int(bundle.day_idx[int(test_rows[pos])]) for pos in cand_pos.tolist()})
        for di_c in cand_days:
            rows_d = np.flatnonzero(bundle.day_idx == di_c)
            if len(rows_d) == 0:
                continue
            vals_d = np.asarray(prior_t3m_row[rows_d], dtype=np.float64)
            pools_d = row_pool_arr[rows_d] if row_pool_arr is not None else np.full(len(rows_d), "NON_INDEX_LIQUID", dtype=object)
            for p_u in np.unique(pools_d):
                p_str = str(p_u)
                pv = vals_d[(pools_d == p_u) & np.isfinite(vals_d) & (vals_d > 0.0)]
                if len(pv) > 0:
                    pool_med_t3m_map[(di_c, p_str)] = float(np.median(pv))

    signals: list[CandidateSignal] = []
    marg_caps: list[float] = []
    q_eval = 0
    n_entry_lck = 0
    n_base_inv = 0
    n_wake_blk = 0
    n_def_blk = 0
    n_haz_blk = 0
    n_f5_lck = 0
    n_haz_esc = 0
    n_hyst_exit = 0
    n_bellman_esc = 0
    n_def_wake_esc = 0
    n_cut_exit = 0
    n_stop_blk_lck = 0
    q_not_sum = 0.0
    q_gt100 = 0
    codes_vocab = bundle.codes_vocab
    f5_cache: dict[tuple[int, int, str, int], tuple[str | None, int | None, float | None]] = {}
    pre_d10_arr = bundle.pre_d10_ask_rmb if side == "buy" else bundle.pre_d10_bid_rmb
    real_d10_arr = getattr(bundle, "entry_next_d10_ask_rmb", None) if side == "buy" else getattr(bundle, "entry_next_d10_bid_rmb", None)
    pre_sw25_arr = getattr(bundle, "pre_buy_sweep_25k_bp", None) if side == "buy" else getattr(bundle, "pre_sell_sweep_25k_bp", None)
    pre_sw100_arr = getattr(bundle, "pre_buy_sweep_100k_bp", None) if side == "buy" else getattr(bundle, "pre_sell_sweep_100k_bp", None)
    close_side_all = "sell" if side == "buy" else "buy"
    close_pre_d10_arr = getattr(bundle, "pre_d10_bid_rmb", None) if close_side_all == "sell" else getattr(bundle, "pre_d10_ask_rmb", None)
    close_real_d10_arr = getattr(bundle, "entry_next_d10_bid_rmb", None) if close_side_all == "sell" else getattr(bundle, "entry_next_d10_ask_rmb", None)
    close_pre_sw25_arr = getattr(bundle, "pre_sell_sweep_25k_bp", None) if close_side_all == "sell" else getattr(bundle, "pre_buy_sweep_25k_bp", None)
    close_pre_sw100_arr = getattr(bundle, "pre_sell_sweep_100k_bp", None) if close_side_all == "sell" else getattr(bundle, "pre_buy_sweep_100k_bp", None)
    close_real_sw_arr = getattr(bundle, "entry_sell_sweep_extra_bp", None) if close_side_all == "sell" else getattr(bundle, "entry_buy_sweep_extra_bp", None)
    is_snap_v4_bundle = bool(getattr(bundle, "is_snap_v4", False))
    maker_curve_cache: dict[tuple[str, str], tuple[np.ndarray, np.ndarray] | None] = {}
    flow_arr = getattr(bundle, "snap_flow_signed_15s", None)
    eff_panel_idx = intraday_panel_index if intraday_panel_index is not None else _W4IntradayPanelIndex.from_bundle(bundle)
    n_dates_b = len(bundle.dates)

    for pos in cand_pos.tolist():
        ri = int(test_rows[pos])
        if base_valid_mask is not None and not bool(base_valid_mask[ri]):
            n_base_inv += 1
            continue
        tk_ri = int(bundle.trigger_kind[ri])
        if is_defensive_only_wakeup(tk_ri):
            n_def_blk += 1
            continue
        is_grid = tk_ri == 0
        if (not is_grid) and allow_wake_mask is not None and not bool(allow_wake_mask[ri]):
            n_wake_blk += 1
            continue

        di = int(bundle.day_idx[ri])
        ci = int(bundle.code_id[ri])
        d_str = bundle.dates[di]
        code = codes_vocab[ci]
        board = _board_id_to_str(int(bundle.board_code[ri]))
        pool_s = str(row_pool_arr[ri]) if row_pool_arr is not None else "NON_INDEX_LIQUID"
        native_pool = "other" if pool_s == "NON_INDEX_LIQUID" else pool_s.lower()
        t_dec = int(bundle.decision_at_ns[ri])
        pb = float(bundle.pre_bid1[ri])
        pa_q = float(bundle.pre_ask1[ri])
        if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
            continue
        ref_px = 0.5 * (pb + pa_q)
        last_px_ri = float(bundle.last_price[ri]) if math.isfinite(float(bundle.last_price[ri])) and float(bundle.last_price[ri]) > 0.0 else ref_px
        lu_px = float(lim_up.get(d_str, {}).get(code, ref_px * (1.20 if board in ("300", "688") else 1.10)))
        ld_px = float(lim_dn.get(d_str, {}).get(code, ref_px * (0.80 if board in ("300", "688") else 0.90)))
        if prior_t3m_row is not None and math.isfinite(float(prior_t3m_row[ri])) and float(prior_t3m_row[ri]) > 0.0:
            adv_3m = float(prior_t3m_row[ri])
        else:
            adv_3m = max(1.0, float(bundle.turnover_3m_rmb[ri])) if math.isfinite(float(bundle.turnover_3m_rmb[ri])) else 1_000_000.0

        snap_d10_v = (
            float(pre_d10_arr[ri])
            if (pre_d10_arr is not None and math.isfinite(float(pre_d10_arr[ri])))
            else 0.0
        )
        if snap_d10_v > 0.0:
            d10_proxy = snap_d10_v
        elif book_model is not None:
            grp_d10 = book_model.lookup_group_d10_depth_proxy_rmb(
                market=market, board=board, native_pool=native_pool,
                clock_ns=t_dec, side=side, slice_name=pool_s,
            )
            pool_med_t3m = pool_med_t3m_map.get((di, pool_s), adv_3m)
            scale_adv = min(20.0, max(0.05, adv_3m / max(pool_med_t3m, 1.0)))
            d10_proxy = float(max(20_000.0, grp_d10 * scale_adv))
        elif prior_depth_row is not None and math.isfinite(float(prior_depth_row[ri])) and float(prior_depth_row[ri]) > 0.0:
            d10_proxy = float(max(20_000.0, float(prior_depth_row[ri])))
        else:
            d10_proxy = float(max(20_000.0, 0.5 * adv_3m))

        sp_bp = float(bundle.spread_bp[ri]) if math.isfinite(float(bundle.spread_bp[ri])) else 10.0
        book_ent_curve = extract_book_impact_curve(
            book_model, market=market, board=board, native_pool=native_pool,
            clock_ns=t_dec, side=side, ref_price=ref_px, slice_name=pool_s,
        )
        # R1-P0-2: 优先使用 Snap v4 个股级事前 (<= t0) 扫单阶梯曲线，缺失回退 book.json
        sw25_v = (
            float(pre_sw25_arr[ri])
            if (pre_sw25_arr is not None and math.isfinite(float(pre_sw25_arr[ri])))
            else None
        )
        sw100_v = (
            float(pre_sw100_arr[ri])
            if (pre_sw100_arr is not None and math.isfinite(float(pre_sw100_arr[ri])))
            else None
        )
        ent_curve = build_stock_ex_ante_sweep_curve(
            sw25_v,
            sw100_v,
            d10_proxy,
            base_half_spread_bp=max(0.5, 0.5 * sp_bp),
            fallback_book_curve=book_ent_curve,
        )
        close_side_k = "sell" if side == "buy" else "buy"
        mk_key = (board, close_side_k)
        if exec_cost_phi_table is not None:
            if mk_key not in maker_curve_cache:
                maker_curve_cache[mk_key] = exec_cost_phi_table.lookup_maker_exit_curve(
                    market, board, close_side_k
                )
            maker_curve = maker_curve_cache[mk_key]
        else:
            maker_curve = None

        # P0-12(b) / P0-13 / P0-15 / R1-P0-4: 统一计算本折 fold_km E[L_F5(board, fold_km_h)] 并构造全部候选期限规格供账簿内联 (h*(lambda_t), q*(lambda_t))
        entry_base_ex_ante = float(pa_q if side == "buy" else pb)
        sf_i = int(bundle.state_flags[ri])
        entry_locked_t3 = _is_entry_locked_flag(sf_i, market, side, is_snap_v4=is_snap_v4_bundle)
        en_b = float(bundle.entry_next_snap_bid1[ri])
        en_a = float(bundle.entry_next_snap_ask1[ri])
        has_real_next_snap = math.isfinite(en_b) and math.isfinite(en_a) and en_b > 0.0 and en_a > 0.0
        real_d10_ri = (
            float(real_d10_arr[ri])
            if (real_d10_arr is not None and math.isfinite(float(real_d10_arr[ri])) and float(real_d10_arr[ri]) > 0.0)
            else None
        )
        entry_fill_ratio = 1.0
        real_entry_base_px = entry_base_ex_ante
        real_entry_sweep_bp: float | None = None
        xshg_base_fric_bp = 0.0
        resting_ok_entry = _is_resting_book_unlocked(
            state_flag=sf_i,
            side=side,
            pre_bid1=pb,
            pre_ask1=pa_q,
            ld_px=ld_px,
            lu_px=lu_px,
            pre_d10_opp_rmb=d10_proxy,
        )
        # 严格区分真锁死与 15s 无新快照静止盘口：仅无新快照且静止盘口无效/封板时才判 entry_locked_t3
        if (sf_i & FLAG_L1_HALTED) != 0:
            n_entry_lck += 1
            entry_fill_ratio = 0.0
        elif entry_locked_t3 and not (is_snap_v4_bundle and (not has_real_next_snap) and resting_ok_entry):
            n_entry_lck += 1
            entry_fill_ratio = 0.0
        elif has_real_next_snap:
            real_entry_base_px = float(en_a if side == "buy" else en_b)
            raw_sw = float(bundle.entry_buy_sweep_extra_bp[ri] if side == "buy" else bundle.entry_sell_sweep_extra_bp[ri])
            real_entry_sweep_bp = max(0.0, raw_sw) if math.isfinite(raw_sw) else None
        elif resting_ok_entry:
            # 15s 安静盘口：沿用决策刻静止对手一档价 + 事前扫单阶梯曲线，不误判为锁死
            real_entry_base_px = float(entry_base_ex_ante)
            real_entry_sweep_bp = None
        elif market == "XSHG":
            in_px_base, xshg_diag = compute_xshg_conservative_entry_px(
                board=board, side=side, pre_bid1=pb, pre_ask1=pa_q,
                entry_1m_vwap=float(bundle.entry_1m_vwap[ri]),
                limit_down_px=ld_px, limit_up_px=lu_px, r7_by_market_board=r7_by_market_board,
            )
            real_entry_base_px = float(in_px_base)
            xshg_base_fric_bp = float(xshg_diag["total_extra_friction_bp"])
        else:
            entry_fill_ratio = 0.0

        fold_km_e_loss_by_h: dict[str, float] = {}
        w4_horizon_specs: dict[str, W4ConcaveSizingSpec] = {}
        w4_horizon_exec_meta: dict[str, dict[str, Any]] = {}
        best_choice: tuple[str, str, int, Any, float, float, float, tuple[np.ndarray, np.ndarray] | None, float] | None = None
        for h_cand in avail_hs:
            src_k_c = _resolve_bundle_exit_key(market, h_cand, bundle.exit_data_by_horizon)
            if src_k_c is None:
                continue
            hd_c = bundle.exit_data_by_horizon[src_k_c]
            t_exit_c = int(hd_c["exit_at_ns"][ri])
            if t_exit_c <= t_dec:
                continue
            raw_gross_h = float(pred_entry_lcb_by_h[h_cand][pos])
            if not math.isfinite(raw_gross_h):
                continue
            haz_p_h = float(pred_haz_by_h.get(h_cand, np.zeros(len(test_rows)))[pos])
            haz_p_h = float(np.clip(haz_p_h, 0.0, 1.0)) if math.isfinite(haz_p_h) else 0.0
            e_loss_h = _lookup_km_e_loss_bp(
                (km_prior_by_h.get(h_cand) if km_prior_by_h is not None else None),
                market,
                board,
                cfg,
            )
            fold_km_e_loss_by_h[h_cand] = float(e_loss_h)
            risk_adj_gross_h = raw_gross_h - haz_p_h * e_loss_h
            if exec_cost_phi_table is not None:
                fl_v = float(flow_arr[ri]) if (flow_arr is not None and math.isfinite(float(flow_arr[ri]))) else 0.0
                flow_reg = classify_flow_regime(side, fl_v)
                eff_phi_h = exec_cost_phi_table.lookup_phi(
                    board, flow_reg, signal_strength_abs=abs(float(risk_adj_gross_h))
                )
            else:
                eff_phi_h = max(0.05, min(1.0, float(phi_val)))
            ex_curve_h = extract_book_impact_curve(
                book_model, market=market, board=board, native_pool=native_pool,
                clock_ns=t_exit_c, side=close_side_k, ref_price=ref_px, slice_name=pool_s,
            )
            h_min_c = float(_HORIZON_TO_MINUTES.get(h_cand, 15.0))
            q_res_c = solve_optimal_order_shares_q_star(
                board=board,
                side=side,
                ref_price=ref_px,
                limit_down_px=ld_px,
                limit_up_px=lu_px,
                gross_edge_lcb_bp=risk_adj_gross_h,
                horizon_minutes=h_min_c,
                lambda_t_bp_per_min=0.0,
                d10_opp_rmb=d10_proxy,
                prior_20d_3m_turnover_med_rmb=adv_3m,
                phi=eff_phi_h,
                free_cash_rmb=5_000_000.0,
                base_half_spread_bp=max(0.5, 0.5 * sp_bp),
                book_entry_curve=ent_curve,
                book_exit_curve=ex_curve_h,
                maker_exit_curve=maker_curve,
                max_entry_notional_rmb=float(max_entry_notional_rmb),
                calibrated_maker_cap_rmb=cal_maker_cap,
                edge_is_base_spread_net=True,
                entry_base_px=entry_base_ex_ante,
                clip_exec_prices_to_limits=True,
                bid1=pb,
                ask1=pa_q,
                last_px=last_px_ri,
            )
            q_eval += 1
            if q_res_c.q_star <= 0 or q_res_c.pi_rmb_star <= 0.0:
                continue
            ex_px_c_raw = float(hd_c["bid1"][ri] if side == "buy" else hd_c["ask1"][ri])
            ex_px_c_base = ex_px_c_raw if (math.isfinite(ex_px_c_raw) and ex_px_c_raw > 0.0) else entry_base_ex_ante
            is_f5_c = bool(hd_c["sell_locked"][ri]) if side == "buy" else bool(hd_c["buy_locked"][ri])
            w4_horizon_specs[h_cand] = W4ConcaveSizingSpec(
                board=board,
                side=side,
                ref_price=ref_px,
                limit_down_px=ld_px,
                limit_up_px=lu_px,
                gross_edge_lcb_bp=risk_adj_gross_h,
                horizon_minutes=h_min_c,
                d10_opp_rmb=d10_proxy,
                prior_20d_3m_turnover_med_rmb=adv_3m,
                phi=eff_phi_h,
                base_half_spread_bp=max(0.5, 0.5 * sp_bp),
                calibrated_maker_cap_rmb=cal_maker_cap,
                max_entry_notional_rmb=float(max_entry_notional_rmb),
                edge_is_base_spread_net=True,
                entry_base_px=entry_base_ex_ante,
                realized_exit_base_px=ex_px_c_base,
                book_entry_curve_xs=(tuple(float(x) for x in ent_curve[0]) if ent_curve is not None else None),
                book_entry_curve_ys=(tuple(float(y) for y in ent_curve[1]) if ent_curve is not None else None),
                book_exit_curve_xs=(tuple(float(x) for x in ex_curve_h[0]) if ex_curve_h is not None else None),
                book_exit_curve_ys=(tuple(float(y) for y in ex_curve_h[1]) if ex_curve_h is not None else None),
                maker_exit_curve_xs=(tuple(float(x) for x in maker_curve[0]) if maker_curve is not None else None),
                maker_exit_curve_ys=(tuple(float(y) for y in maker_curve[1]) if maker_curve is not None else None),
                lambda_t_bp_per_min=0.0,
                clip_exec_prices_to_limits=True,
                bid1=pb,
                ask1=pa_q,
                last_px=last_px_ri,
                realized_entry_base_px=real_entry_base_px,
                realized_entry_sweep_extra_bp=real_entry_sweep_bp,
                realized_entry_d10_rmb=real_d10_ri,
                horizon_tag=h_cand,
                expected_f5_tail_loss_bp=float(e_loss_h),
            )
            f5_d_c: str | None = None
            f5_clk_c: int | None = None
            f5_px_c: float | None = None
            if is_f5_c:
                ck_c = (di, ci, side, int(min(t_exit_c, cfg.close_cutoff_ns)))
                f5_hit_c = f5_cache.get(ck_c)
                if f5_hit_c is None:
                    s_di_c, f5_dc, f5_cc, f5_pc = _resolve_w4_f5_settlement_per_horizon(
                        di=di, ci=ci, exit_at_ns=int(min(t_exit_c, cfg.close_cutoff_ns)),
                        dates=bundle.dates, code=code, side=side, panel_index=eff_panel_idx,
                        daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
                    )
                    f5_hit_c = (
                        (str(f5_dc), int(f5_cc), float(f5_pc))
                        if (s_di_c < n_dates_b and f5_dc is not None and f5_cc is not None and math.isfinite(f5_pc))
                        else (None, None, None)
                    )
                    f5_cache[ck_c] = f5_hit_c
                f5_d_c, f5_clk_c, f5_px_c = f5_hit_c
            w4_horizon_exec_meta[h_cand] = {
                "exit_at_ns": int(min(t_exit_c, cfg.close_cutoff_ns)),
                "exit_snap_ns": int(min(t_exit_c, cfg.close_cutoff_ns)),
                "is_exit_f5_locked": bool(is_f5_c),
                "f5_settle_date": f5_d_c,
                "f5_settle_clock_ns": f5_clk_c,
                "f5_settle_px": f5_px_c,
                "entry_filled_ratio": float(entry_fill_ratio),
                "exec_mode": "ioc_sweep",
            }
            if best_choice is None or float(q_res_c.pi_rmb_star) > float(best_choice[3].pi_rmb_star):
                best_choice = (
                    h_cand,
                    src_k_c,
                    t_exit_c,
                    q_res_c,
                    raw_gross_h,
                    risk_adj_gross_h,
                    eff_phi_h,
                    ex_curve_h,
                    h_min_c,
                )

        if best_choice is None:
            continue

        h_name, src_k, t_exit, q_res, gross_lcb_raw, risk_adj_gross_lcb, eff_phi, ex_curve, h_min = best_choice
        hd = bundle.exit_data_by_horizon[src_k]
        marg_caps.append(float(q_res.marginal_t0_capacity_bp_per_rmb))

        sizing_spec_ex_ante = replace(
            w4_horizon_specs[h_name],
            realized_entry_base_px=None,
            realized_entry_sweep_extra_bp=None,
            realized_exit_base_px=None,
            realized_entry_d10_rmb=None,
        )
        ex_px_raw = float(hd["bid1"][ri] if side == "buy" else hd["ask1"][ri])
        ex_px_base = ex_px_raw if (math.isfinite(ex_px_raw) and ex_px_raw > 0.0) else entry_base_ex_ante
        sizing_spec = replace(
            sizing_spec_ex_ante,
            realized_entry_base_px=real_entry_base_px,
            realized_entry_sweep_extra_bp=real_entry_sweep_bp,
            realized_exit_base_px=ex_px_base,
            realized_entry_d10_rmb=real_d10_ri,
        )
        q_ev = evaluate_q_execution_and_objective(
            spec=sizing_spec, qty=q_res.q_star, exit_base_px=ex_px_base, use_realized_entry_sweep=True,
        )
        entry_fill_ratio = min(entry_fill_ratio, float(q_ev.entry_filled_ratio))
        q_notional = float(q_ev.notional_rmb)
        in_px = float(q_ev.entry_exec_px)
        ex_px = max(0.01, float(q_ev.exit_exec_px))
        entry_q_imp_bp = max(0.0, float(q_ev.entry_impact_rmb) / max(q_notional, 1e-6) * 1e4)
        exit_impact_extra_bp = max(0.0, float(q_ev.exit_impact_rmb) / max(q_notional, 1e-6) * 1e4)
        entry_actual_extra_bp = xshg_base_fric_bp + entry_q_imp_bp
        is_f5 = bool(hd["sell_locked"][ri]) if side == "buy" else bool(hd["buy_locked"][ri])
        early_stopped = False
        w4_bellman_ckpts: list[dict[str, Any]] = []

        # P0-3 / P0-9 / R1-P0-4 / B2：统一人民币 Bellman 逃生方程，物理分离 <= sub_t_ns 事前因果字段与 sub_t_ns + 3s 执行字段
        if traj_index_by_dc is not None:
            traj_rows = traj_index_by_dc.get((di, ci))
            if traj_rows:
                consec_neg = 0
                max_horizon_exit = max(
                    (int(m["exit_at_ns"]) for m in w4_horizon_exec_meta.values()),
                    default=int(t_exit),
                )
                for sub_ri, sub_t_ns, sub_reg, sub_cont_map, sub_haz_info in traj_rows:
                    if sub_t_ns <= t_dec:
                        continue
                    if sub_t_ns > max_horizon_exit:
                        break
                    if sub_t_ns == max_horizon_exit and sub_t_ns < cfg.close_cutoff_ns:
                        break
                    rem_hold_min_ck = _remaining_trading_minutes_to_cutoff(sub_t_ns, max_horizon_exit)
                    if isinstance(sub_haz_info, Mapping):
                        elig_haz_ck = {
                            hh: float(hv)
                            for hh, hv in sub_haz_info.items()
                            if math.isfinite(float(hv))
                            and (
                                (hh == "session_end" and "session_end" in w4_horizon_exec_meta)
                                or (hh != "session_end" and _HORIZON_TO_MINUTES.get(hh, 1e9) <= rem_hold_min_ck + 1e-9)
                            )
                        }
                        p_lock_ck: Mapping[str, float] | float = elig_haz_ck if elig_haz_ck else 0.0
                    else:
                        p_lock_ck = float(sub_haz_info)
                    # 严格 <= sub_t_ns 事前因果盘口字段
                    sub_pb = float(bundle.pre_bid1[sub_ri])
                    sub_pa = float(bundle.pre_ask1[sub_ri])
                    sub_pb_eff = sub_pb if (math.isfinite(sub_pb) and sub_pb > 0.0) else None
                    sub_pa_eff = sub_pa if (math.isfinite(sub_pa) and sub_pa > 0.0) else None
                    sub_mark_px = (
                        0.5 * (sub_pb_eff + sub_pa_eff)
                        if (sub_pb_eff is not None and sub_pa_eff is not None)
                        else ref_px
                    )
                    sub_sp_raw = float(bundle.spread_bp[sub_ri])
                    sub_sp_bp = sub_sp_raw if (math.isfinite(sub_sp_raw) and sub_sp_raw >= 0.0) else sp_bp
                    sub_d10_raw = (
                        float(close_pre_d10_arr[sub_ri])
                        if close_pre_d10_arr is not None
                        else math.nan
                    )
                    sub_d10_opp = sub_d10_raw if (math.isfinite(sub_d10_raw) and sub_d10_raw > 0.0) else d10_proxy
                    sub_sw25_raw = (
                        float(close_pre_sw25_arr[sub_ri])
                        if close_pre_sw25_arr is not None
                        else math.nan
                    )
                    sub_sw25_v = sub_sw25_raw if (math.isfinite(sub_sw25_raw) and sub_sw25_raw >= 0.0) else None
                    sub_sw100_raw = (
                        float(close_pre_sw100_arr[sub_ri])
                        if close_pre_sw100_arr is not None
                        else math.nan
                    )
                    sub_sw100_v = sub_sw100_raw if (math.isfinite(sub_sw100_raw) and sub_sw100_raw >= 0.0) else None
                    c_sweep_now_bp, c_maker_now_bp, sub_sweep_spec_ex_ante = evaluate_bellman_live_exit_costs_bp(
                        sizing_spec_ex_ante,
                        qty=q_res.q_star,
                        sub_pre_bid1=sub_pb_eff,
                        sub_pre_ask1=sub_pa_eff,
                        sub_spread_bp=sub_sp_bp,
                        sub_pre_d10_opp_rmb=sub_d10_opp,
                        sub_pre_sweep_25k_bp=sub_sw25_v,
                        sub_pre_sweep_100k_bp=sub_sw100_v,
                        ld_px=ld_px,
                        lu_px=lu_px,
                        mark_price=sub_mark_px,
                    )
                    # 严格决策后 sub_t_ns + 3s 执行字段（仅在退出裁决之后读取）
                    sub_sf = int(bundle.state_flags[sub_ri])
                    sub_t_exit = min(int(cfg.close_cutoff_ns), int(sub_t_ns) + 3_000_000_000)
                    sub_en_b = float(bundle.entry_next_snap_bid1[sub_ri])
                    sub_en_a = float(bundle.entry_next_snap_ask1[sub_ri])
                    sub_has_next = (
                        math.isfinite(sub_en_b) and math.isfinite(sub_en_a)
                        and sub_en_b > 0.0 and sub_en_a > 0.0
                    )
                    sub_touch_px = (sub_en_b if close_side_k == "sell" else sub_en_a) if sub_has_next else math.nan
                    sub_resting_ok = _is_resting_book_unlocked(
                        state_flag=sub_sf,
                        side=close_side_k,
                        pre_bid1=(sub_pb_eff if sub_pb_eff is not None else math.nan),
                        pre_ask1=(sub_pa_eff if sub_pa_eff is not None else math.nan),
                        ld_px=ld_px,
                        lu_px=lu_px,
                        pre_d10_opp_rmb=sub_d10_opp,
                    )
                    sub_lck_t3 = bool(
                        ((sub_sf & FLAG_L1_HALTED) != 0)
                        or (
                            (not sub_has_next)
                            and (not sub_resting_ok)
                            and (
                                (close_side_k == "sell" and (sub_sf & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0)
                                or (close_side_k == "buy" and (sub_sf & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0)
                            )
                        )
                        or (sub_has_next and close_side_k == "sell" and sub_touch_px <= ld_px + 1e-4)
                        or (sub_has_next and close_side_k == "buy" and sub_touch_px >= lu_px - 1e-4)
                    )
                    sub_px_base_ck: float | None = None
                    if not sub_lck_t3:
                        if market == "XSHG" and not sub_has_next and not sub_resting_ok:
                            if sub_pb_eff is not None and sub_pa_eff is not None:
                                sub_px_base_ck, _ = compute_xshg_conservative_entry_px(
                                    board=board, side=close_side_k, pre_bid1=sub_pb_eff, pre_ask1=sub_pa_eff,
                                    entry_1m_vwap=float(bundle.entry_1m_vwap[sub_ri]),
                                    limit_down_px=ld_px, limit_up_px=lu_px, r7_by_market_board=r7_by_market_board,
                                )
                        elif sub_has_next:
                            sub_px_base_ck = float(sub_touch_px)
                        elif sub_resting_ok:
                            sub_px_base_ck = float(sub_pb_eff if close_side_k == "sell" else sub_pa_eff)  # type: ignore[arg-type]
                    sub_exit_sw_raw = (
                        float(close_real_sw_arr[sub_ri])
                        if (close_real_sw_arr is not None and not sub_lck_t3 and sub_has_next)
                        else math.nan
                    )
                    sub_exit_sw_bp = max(0.0, sub_exit_sw_raw) if math.isfinite(sub_exit_sw_raw) else None
                    sub_exit_d10_raw = (
                        float(close_real_d10_arr[sub_ri])
                        if close_real_d10_arr is not None
                        else math.nan
                    )
                    sub_exit_d10_v = sub_exit_d10_raw if (math.isfinite(sub_exit_d10_raw) and sub_exit_d10_raw > 0.0) else None
                    ck_f5_d: str | None = None
                    ck_f5_clk: int | None = None
                    ck_f5_px: float | None = None
                    if sub_lck_t3:
                        ck_f5_key = (di, ci, side, int(sub_t_exit))
                        ck_f5_hit = f5_cache.get(ck_f5_key)
                        if ck_f5_hit is None:
                            s_di_ck, f5_d_ck, f5_c_ck, f5_p_ck = _resolve_w4_f5_settlement_per_horizon(
                                di=di, ci=ci, exit_at_ns=int(sub_t_exit),
                                dates=bundle.dates, code=code, side=side, panel_index=eff_panel_idx,
                                daily_limit_ups=lim_up, daily_limit_downs=lim_dn,
                            )
                            ck_f5_hit = (
                                (str(f5_d_ck), int(f5_c_ck), float(f5_p_ck))
                                if (s_di_ck < n_dates_b and f5_d_ck is not None and f5_c_ck is not None and math.isfinite(f5_p_ck))
                                else (None, None, None)
                            )
                            f5_cache[ck_f5_key] = ck_f5_hit
                        ck_f5_d, ck_f5_clk, ck_f5_px = ck_f5_hit
                    w4_bellman_ckpts.append({
                        # 严格 <= sub_t_ns 事前因果字段
                        "sub_t_ns": int(sub_t_ns),
                        "clock_source": str(sub_reg),
                        "mark_price": float(sub_mark_px),
                        "sub_pre_bid1": sub_pb_eff,
                        "sub_pre_ask1": sub_pa_eff,
                        "sub_spread_bp": float(sub_sp_bp),
                        "sub_pre_d10_opp_rmb": float(sub_d10_opp),
                        "sub_pre_sweep_25k_bp": sub_sw25_v,
                        "sub_pre_sweep_100k_bp": sub_sw100_v,
                        "ld_px": float(ld_px),
                        "lu_px": float(lu_px),
                        "sub_cont_map": dict(sub_cont_map),
                        "sub_haz_map": (dict(p_lock_ck) if isinstance(p_lock_ck, Mapping) else float(p_lock_ck)),
                        "c_sweep_now_bp": float(c_sweep_now_bp),
                        "c_maker_by_horizon_bp": float(c_maker_now_bp),
                        # 严格决策后 sub_t_ns + 3s 执行字段
                        "sub_exit_touch_px": (float(sub_px_base_ck) if sub_px_base_ck is not None else None),
                        "sub_exit_sweep_extra_bp": sub_exit_sw_bp,
                        "sub_exit_d10_rmb": sub_exit_d10_v,
                        "sub_exit_locked_t3": bool(sub_lck_t3),
                        "f5_settle_date": ck_f5_d,
                        "f5_settle_clock_ns": ck_f5_clk,
                        "f5_settle_px": ck_f5_px,
                    })
                    if early_stopped or sub_t_ns > t_exit or (sub_t_ns == t_exit and sub_t_ns < cfg.close_cutoff_ns):
                        continue
                    if isinstance(sub_haz_info, Mapping):
                        rem_hold_min = _remaining_trading_minutes_to_cutoff(sub_t_ns, t_exit)
                        elig_haz = {
                            hh: float(hv)
                            for hh, hv in sub_haz_info.items()
                            if math.isfinite(float(hv))
                            and (
                                (hh == "session_end" and h_name == "session_end")
                                or (hh != "session_end" and _HORIZON_TO_MINUTES.get(hh, 1e9) <= rem_hold_min + 1e-9)
                            )
                        }
                        p_lock_arg: Mapping[str, float] | float = elig_haz if elig_haz else 0.0
                    else:
                        p_lock_arg = float(sub_haz_info)
                    dec_res = evaluate_bellman_continuation_rmb(
                        now_ns=sub_t_ns,
                        clock_source=str(sub_reg),
                        qty=q_res.q_star,
                        mark_price=sub_mark_px,
                        board=board,
                        mu_mid_lcb_by_horizon_bp=sub_cont_map,
                        p_lock_by_horizon=p_lock_arg,
                        c_sweep_now_bp=c_sweep_now_bp,
                        c_maker_by_horizon_bp=c_maker_now_bp,
                        expected_f5_tail_loss_bp=(fold_km_e_loss_by_h if fold_km_e_loss_by_h else default_expected_f5_tail_loss_bp(board, cfg)),
                        lambda_t_bp_per_min=0.0,
                        consecutive_neg_checks=consec_neg,
                        cfg=cfg,
                        spread_bp=sub_sp_bp,
                        is_urgent_defensive=(str(sub_reg) == "defensive_wakeup"),
                    )
                    consec_neg = int(dec_res["new_consecutive_neg_checks"])
                    if dec_res["action"] == "exit":
                        if sub_lck_t3:
                            n_stop_blk_lck += 1
                            t_exit = sub_t_exit
                            is_f5 = True
                            early_stopped = True
                        else:
                            if sub_px_base_ck is None:
                                continue
                            stop_px_off, q_ev_stop = evaluate_bellman_ioc_stop_execution(
                                sub_sweep_spec_ex_ante,
                                qty=q_res.q_star,
                                sub_exit_touch_px=float(sub_px_base_ck),
                                sub_exit_sweep_extra_bp=sub_exit_sw_bp,
                                sub_exit_d10_rmb=sub_exit_d10_v,
                            )
                            t_exit = sub_t_exit
                            ex_px = max(0.01, stop_px_off)
                            exit_impact_extra_bp = max(0.0, float(q_ev_stop.exit_impact_rmb) / max(q_notional, 1e-6) * 1e4)
                            is_f5 = False
                            early_stopped = True
                        rsn = str(dec_res["reason"])
                        if rsn == "close_cutoff_145657":
                            n_cut_exit += 1
                        else:
                            n_bellman_esc += 1
                            if sub_reg == "defensive_wakeup":
                                n_def_wake_esc += 1
                            if bool(dec_res.get("is_hazard_dominated", False)):
                                n_haz_esc += 1
                            else:
                                n_hyst_exit += 1
        if (not early_stopped) and t_exit > cfg.close_cutoff_ns:
            t_exit = int(cfg.close_cutoff_ns)
            n_cut_exit += 1
        if t_exit <= t_dec:
            continue

        f5_d: str | None = None
        f5_clk: int | None = None
        f5_px: float | None = None
        if is_f5:
            n_f5_lck += 1
            ck = (di, ci, side, int(t_exit))
            f5_hit = f5_cache.get(ck)
            if f5_hit is None:
                s_di_v, f5_d_v, f5_clk_v, f5_px_v = _resolve_w4_f5_settlement_per_horizon(
                    di=di,
                    ci=ci,
                    exit_at_ns=int(t_exit),
                    dates=bundle.dates,
                    code=code,
                    side=side,
                    panel_index=eff_panel_idx,
                    daily_limit_ups=lim_up,
                    daily_limit_downs=lim_dn,
                )
                if s_di_v < n_dates_b and f5_d_v is not None and f5_clk_v is not None and math.isfinite(f5_px_v):
                    f5_hit = (str(f5_d_v), int(f5_clk_v), float(f5_px_v))
                else:
                    f5_hit = (None, None, None)
                f5_cache[ck] = f5_hit
            f5_d, f5_clk, f5_px = f5_hit

        planned_rmb = min(MAX_ENTRY_SWEEP_NOTIONAL_RMB, float(q_res.planned_notional_rmb))
        q_not_sum += planned_rmb
        if ref_px > 100.0:
            q_gt100 += 1

        resid_val_bp = risk_adj_gross_lcb
        if resid_lcb_by_h is not None and h_name in resid_lcb_by_h:
            rv = float(resid_lcb_by_h[h_name][pos])
            if math.isfinite(rv):
                resid_val_bp = rv
        beta_h_val = (
            float(beta_h_by_h[h_name][pos])
            if (beta_h_by_h is not None and h_name in beta_h_by_h and math.isfinite(float(beta_h_by_h[h_name][pos])))
            else (float(beta_c_arr[pos]) if (beta_c_arr is not None and math.isfinite(float(beta_c_arr[pos]))) else 1.0)
        )
        md_mu_val = 0.0
        md_lcb_val = 0.0
        md_ucb_val = 0.0
        if mkt_drift_by_h is not None and h_name in mkt_drift_by_h:
            md_h = mkt_drift_by_h[h_name]
            md_mu_val = float(md_h["mu"][pos])
            md_lcb_val = float(md_h["lcb"][pos])
            md_ucb_val = float(md_h["ucb"][pos])

        net_edge_ex_ante_bp = float(q_res.pi_rmb_star) / max(float(q_res.planned_notional_rmb), 1e-6) * 1e4
        cost_est_bp = max(0.0, sp_bp) + entry_actual_extra_bp + exit_impact_extra_bp + FEE_BP
        cost_ucb_bp = cost_est_bp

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
                resid_edge_bp=resid_val_bp,
                resid_edge_lcb_bp=resid_val_bp,
                beta_h=beta_h_val,
                beta_20d_mkt=float(bundle.beta_20d_mkt[ri]) if math.isfinite(float(bundle.beta_20d_mkt[ri])) else 1.0,
                mkt_drift_bp=md_mu_val,
                mkt_drift_lcb_bp=md_lcb_val,
                mkt_drift_ucb_bp=md_ucb_val,
                gross_edge_lcb_bp=risk_adj_gross_lcb,
                exec_mode="ioc_sweep",
                cost_est_bp=cost_est_bp,
                cost_ucb_bp=cost_ucb_bp,
                net_edge_lcb_bp=net_edge_ex_ante_bp,
                prior_20d_3m_turnover_med_rmb=adv_3m,
                pre_opp_l2_depth_rmb=d10_proxy,
                suggested_order_rmb=planned_rmb,
                ref_price=ref_px,
                entry_exec_px=in_px,
                exit_exec_px=ex_px,
                exit_ref_price=ex_px,
                order_limit_px=q_res.price_cage_limit_px,
                entry_snap_ns=t_dec + 3_000_000_000,
                exit_snap_ns=t_exit,
                is_exit_f5_locked=bool(is_f5),
                f5_settle_date=f5_d,
                f5_settle_clock_ns=f5_clk,
                f5_settle_px=f5_px,
                entry_filled_ratio=float(entry_fill_ratio),
                marginal_t0_capacity_bp_per_rmb=float(q_res.marginal_t0_capacity_bp_per_rmb),
                w4_sizing_spec=sizing_spec,
                w4_horizon_specs=(w4_horizon_specs if w4_horizon_specs else None),
                w4_horizon_exec_meta=(w4_horizon_exec_meta if w4_horizon_exec_meta else None),
                w4_bellman_checkpoints=(tuple(w4_bellman_ckpts) if w4_bellman_ckpts else None),
                w4_expected_f5_tail_loss_bp_by_h=(fold_km_e_loss_by_h if fold_km_e_loss_by_h else None),
            )
        )
    return signals, {
        "signals_emitted": len(signals),
        "q_star_evaluated": int(q_eval),
        "marginal_cap_samples": marg_caps,
        "entry_locked_skipped": int(n_entry_lck),
        "base_invalid_skipped": int(n_base_inv),
        "wakeup_unconfirmed_skipped": int(n_wake_blk),
        "defensive_only_entry_blocked": int(n_def_blk),
        "hazard_entry_blocked": int(n_haz_blk),
        "f5_locked_signals": int(n_f5_lck),
        "hazard_escape_count": int(n_haz_esc),
        "hysteresis_stopping_exit_count": int(n_hyst_exit),
        "bellman_escape_count": int(n_bellman_esc),
        "defensive_wakeup_escape_count": int(n_def_wake_esc),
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
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
    daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    monthly_pit_rebalance: bool = False,
    monthly_target_weights_by_date: Mapping[str, Mapping[str, float]] | None = None,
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
        enable_w4_waterfilling_q_star=bool(enable_w4_rmb_replacement),
        intraday_panel_quotes=intraday_panel_quotes,
        daily_corp_actions=daily_corp_actions,
        monthly_pit_rebalance=bool(monthly_pit_rebalance),
        monthly_target_weights_by_date=monthly_target_weights_by_date,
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


import atexit

_W4_WORKER_SHM_HANDLES: list[Any] = []
_W4_WORKER_X: np.ndarray | None = None
_W4_WORKER_VIEWS: dict[str, np.ndarray] = {}
_W4_WORKER_TPW: int = 1


def _w4_worker_cleanup() -> None:
    global _W4_WORKER_X
    _W4_WORKER_X = None
    _W4_WORKER_VIEWS.clear()
    for shm in _W4_WORKER_SHM_HANDLES:
        try:
            shm.close()
        except Exception:
            pass
    _W4_WORKER_SHM_HANDLES.clear()


atexit.register(_w4_worker_cleanup)


def _w4_fold_worker_init(
    threads_per_worker: int,
    x_spec: tuple[str, tuple[int, ...], str],
    x_n_cols: int | None = None,
    aux_specs: Mapping[str, tuple[str, tuple[int, ...], str]] | None = None,
) -> None:
    global _W4_WORKER_X, _W4_WORKER_TPW
    _w4_worker_cleanup()
    _W4_WORKER_TPW = int(threads_per_worker)
    configure_worker_thread_env(_W4_WORKER_TPW)
    name, shape, dt_str = x_spec
    shm = _open_shm_readonly(name)
    _W4_WORKER_SHM_HANDLES.append(shm)
    x_arr = np.ndarray(shape, dtype=np.dtype(dt_str), buffer=shm.buf)
    x_arr.flags.writeable = False
    _W4_WORKER_X = x_arr[:, : int(x_n_cols)] if (x_n_cols is not None and x_arr.ndim == 2 and x_arr.shape[1] > int(x_n_cols)) else x_arr
    if aux_specs:
        for k_s, (a_name, a_shape, a_dt) in aux_specs.items():
            a_shm = _open_shm_readonly(a_name)
            _W4_WORKER_SHM_HANDLES.append(a_shm)
            a_arr = np.ndarray(a_shape, dtype=np.dtype(a_dt), buffer=a_shm.buf)
            a_arr.flags.writeable = False
            _W4_WORKER_VIEWS[str(k_s)] = a_arr


def _w4_fold_worker_run(
    task: Mapping[str, Any],
    *,
    direct_X: np.ndarray | None = None,
    direct_views: Mapping[str, np.ndarray] | None = None,
) -> dict[str, Any]:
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

    if bool(task.get("zero_copy_shm", False)):
        mkt = str(task["market"])
        side = str(task["side"])
        views = direct_views if direct_views is not None else _W4_WORKER_VIEWS
        ic = np.asarray(idx_core, dtype=np.int32)
        iv = np.asarray(idx_val, dtype=np.int32)
        it = np.asarray(idx_test, dtype=np.int32)
        lock_key = "sell_locked" if side == "buy" else "buy_locked"
        has_per_h_sdi = f"row_s_di_{side}_{task['avail_model_hs'][0]}" in views if task["avail_model_hs"] else False
        s_di_all = None if has_per_h_sdi else views[f"row_s_di_{side}"]
        ret_all = None if has_per_h_sdi else views[f"row_ret_{side}"]
        c_day = np.asarray(views["day_idx"][ic], dtype=np.int64)
        v_day = np.asarray(views["day_idx"][iv], dtype=np.int64)

        ex_c: dict[str, dict[str, np.ndarray]] = {}
        ex_v: dict[str, dict[str, np.ndarray]] = {}
        c_mkt_ret: dict[str, np.ndarray] = {}
        v_mkt_ret: dict[str, np.ndarray] = {}
        c_beta_by_h: dict[str, np.ndarray] = {}
        v_beta_by_h: dict[str, np.ndarray] = {}
        for h_k in task["avail_model_hs"]:
            c_lck_h = np.asarray(views[f"ex_{h_k}_{lock_key}"][ic], dtype=bool)
            v_lck_h = np.asarray(views[f"ex_{h_k}_{lock_key}"][iv], dtype=bool)
            s_di_src = views[f"row_s_di_{side}_{h_k}"] if has_per_h_sdi else s_di_all
            ret_src = views[f"row_ret_{side}_{h_k}"] if has_per_h_sdi else ret_all
            c_s_di_h_raw = np.asarray(s_di_src[ic], dtype=np.int64)  # type: ignore[index]
            v_s_di_h_raw = np.asarray(s_di_src[iv], dtype=np.int64)  # type: ignore[index]
            c_ret_h_raw = np.asarray(ret_src[ic], dtype=np.float64)  # type: ignore[index]
            v_ret_h_raw = np.asarray(ret_src[iv], dtype=np.float64)  # type: ignore[index]
            cf_h = np.where(c_lck_h, c_s_di_h_raw, c_day)
            vf_h = np.where(v_lck_h, v_s_di_h_raw, v_day)
            crf5_h = np.where(c_lck_h & (cf_h < (val_start - purge_d)), c_ret_h_raw, np.nan)
            vrf5_h = np.where(v_lck_h & (vf_h < (b_test - purge_d)), v_ret_h_raw, np.nan)
            if np.any(np.isfinite(crf5_h[cf_h >= val_start - purge_d])):
                raise CausalLeakageError(f"D_core[{h_k}] 存在越界未置 NaN 的 realized_f5_ret_bp")
            if np.any(np.isfinite(vrf5_h[vf_h >= b_test - purge_d])):
                raise CausalLeakageError(f"D_val[{h_k}] 存在越界未置 NaN 的 realized_f5_ret_bp")
            ex_c[h_k] = {
                "bid1": np.asarray(views[f"ex_{h_k}_bid1"][ic], dtype=np.float64),
                "ask1": np.asarray(views[f"ex_{h_k}_ask1"][ic], dtype=np.float64),
                "locked": c_lck_h,
                "f5_settle_day_idx": cf_h,
                "realized_f5_ret_bp": crf5_h,
            }
            ex_v[h_k] = {
                "bid1": np.asarray(views[f"ex_{h_k}_bid1"][iv], dtype=np.float64),
                "ask1": np.asarray(views[f"ex_{h_k}_ask1"][iv], dtype=np.float64),
                "locked": v_lck_h,
                "f5_settle_day_idx": vf_h,
                "realized_f5_ret_bp": vrf5_h,
            }
            c_mkt_ret[h_k] = np.asarray(views[f"mkt_ret_{h_k}"][ic], dtype=np.float64)
            v_mkt_ret[h_k] = np.asarray(views[f"mkt_ret_{h_k}"][iv], dtype=np.float64)
            bh_key = f"beta_h_{h_k}"
            if bh_key in views:
                c_beta_by_h[h_k] = np.asarray(views[bh_key][ic], dtype=np.float64)
                v_beta_by_h[h_k] = np.asarray(views[bh_key][iv], dtype=np.float64)

        lh = str(task["long_w4_h"])
        c_lck = ex_c[lh]["locked"]
        v_lck = ex_v[lh]["locked"]
        c_f5 = ex_c[lh]["f5_settle_day_idx"]
        v_f5 = ex_v[lh]["f5_settle_day_idx"]
        c_real_f5 = ex_c[lh]["realized_f5_ret_bp"]
        v_real_f5 = ex_v[lh]["realized_f5_ret_bp"]
        c_pb = views["pre_bid1"][ic]
        c_pa = views["pre_ask1"][ic]
        c_enb = views["entry_next_snap_bid1"][ic]
        c_ena = views["entry_next_snap_ask1"][ic]
        c_esb = views["entry_buy_sweep_extra_bp"][ic]
        c_ess = views["entry_sell_sweep_extra_bp"][ic]
        c_v1m = views["entry_1m_vwap"][ic]
        c_sp = views["spread_bp"][ic]
        c_ld = views["ld_arr"][ic]
        c_lu = views["lu_arr"][ic]
        c_cut = views[f"cutoff_ret_{side}"][ic]
        c_beta = views["beta_c"][ic]
        c_mkt = np.full(len(ic), mkt, dtype=object)
        c_brd = _BOARD_LUT_OBJ[np.clip(views["board_code"][ic].astype(np.int64, copy=False), 0, 3)]

        v_pb = views["pre_bid1"][iv]
        v_pa = views["pre_ask1"][iv]
        v_enb = views["entry_next_snap_bid1"][iv]
        v_ena = views["entry_next_snap_ask1"][iv]
        v_esb = views["entry_buy_sweep_extra_bp"][iv]
        v_ess = views["entry_sell_sweep_extra_bp"][iv]
        v_v1m = views["entry_1m_vwap"][iv]
        v_sp = views["spread_bp"][iv]
        v_ld = views["ld_arr"][iv]
        v_lu = views["lu_arr"][iv]
        v_cut = views[f"cutoff_ret_{side}"][iv]
        v_beta = views["beta_c"][iv]
        v_mkt = np.full(len(iv), mkt, dtype=object)
        v_brd = _BOARD_LUT_OBJ[np.clip(views["board_code"][iv].astype(np.int64, copy=False), 0, 3)]
        val_dates = np.asarray(task["dates_tuple"], dtype=object)[v_day]
        idx_core = ic
        idx_val = iv
        idx_test = it
    else:
        # G2/F5 双保险：worker 内逐期限校验未成熟样本 realized_f5_ret_bp 已物理置 np.nan
        ex_c = task.get("ex_c")
        ex_v = task.get("ex_v")
        c_f5_by_h = task.get("c_f5_by_h")
        v_f5_by_h = task.get("v_f5_by_h")
        if c_f5_by_h is not None and ex_c is not None:
            for h_k, f5_arr_h in c_f5_by_h.items():
                rf5_h = np.asarray(ex_c[h_k]["realized_f5_ret_bp"], dtype=np.float64)
                if np.any(np.isfinite(rf5_h[np.asarray(f5_arr_h, dtype=np.int64) >= val_start - purge_d])):
                    raise CausalLeakageError(f"D_core[{h_k}] 存在越界未置 NaN 的 realized_f5_ret_bp")
        if v_f5_by_h is not None and ex_v is not None:
            for h_k, f5_arr_h in v_f5_by_h.items():
                rf5_h = np.asarray(ex_v[h_k]["realized_f5_ret_bp"], dtype=np.float64)
                if np.any(np.isfinite(rf5_h[np.asarray(f5_arr_h, dtype=np.int64) >= b_test - purge_d])):
                    raise CausalLeakageError(f"D_val[{h_k}] 存在越界未置 NaN 的 realized_f5_ret_bp")
        c_real_f5 = np.asarray(task["c_real_f5"], dtype=np.float64)
        v_real_f5 = np.asarray(task["v_real_f5"], dtype=np.float64)
        if np.any(np.isfinite(c_real_f5[np.asarray(task["c_f5"], dtype=np.int64) >= val_start - purge_d])):
            raise CausalLeakageError("D_core 存在越界未置 NaN 的 realized_f5_ret_bp")
        if np.any(np.isfinite(v_real_f5[np.asarray(task["v_f5"], dtype=np.int64) >= b_test - purge_d])):
            raise CausalLeakageError("D_val 存在越界未置 NaN 的 realized_f5_ret_bp")
        mkt = str(task["market"])
        side = str(task["side"])
        c_pb, c_pa, c_enb, c_ena = task["c_pb"], task["c_pa"], task["c_enb"], task["c_ena"]
        c_esb, c_ess, c_v1m, c_sp = task["c_esb"], task["c_ess"], task["c_v1m"], task["c_sp"]
        c_ld, c_lu, c_day, c_f5 = task["c_ld"], task["c_lu"], task["c_day"], task["c_f5"]
        c_lck, c_cut, c_mkt, c_brd = task["c_lck"], task["c_cut"], task["c_mkt"], task["c_brd"]
        c_beta, c_mkt_ret = task.get("c_beta"), task.get("c_mkt_ret")
        c_beta_by_h = task.get("c_beta_by_h") or {}
        v_beta_by_h = task.get("v_beta_by_h") or {}
        v_pb, v_pa, v_enb, v_ena = task["v_pb"], task["v_pa"], task["v_enb"], task["v_ena"]
        v_esb, v_ess, v_v1m, v_sp = task["v_esb"], task["v_ess"], task["v_v1m"], task["v_sp"]
        v_ld, v_lu, v_day, v_f5 = task["v_ld"], task["v_lu"], task["v_day"], task["v_f5"]
        v_lck, v_cut, v_mkt, v_brd = task["v_lck"], task["v_cut"], task["v_mkt"], task["v_brd"]
        v_beta, v_mkt_ret = task.get("v_beta"), task.get("v_mkt_ret")
        val_dates = task["val_dates"]

    t_c = build_dual_anchor_horizon_targets(
        market=mkt,
        side=side,
        pre_bid1=c_pb,
        pre_ask1=c_pa,
        entry_next_bid1=c_enb,
        entry_next_ask1=c_ena,
        entry_buy_sweep_extra_bp=c_esb,
        entry_sell_sweep_extra_bp=c_ess,
        entry_1m_vwap=c_v1m,
        spread_bp=c_sp,
        limit_down_px=c_ld,
        limit_up_px=c_lu,
        exit_by_horizon=ex_c,
        horizon_source_types=task["h_src"],
        day_idx=c_day,
        f5_settle_day_idx=c_f5,
        is_f5_locked=c_lck,
        cutoff_limit_ret_bp=c_cut,
        realized_f5_ret_bp=c_real_f5,
        markets=c_mkt,
        boards=c_brd,
        boundary_day_idx=val_start,
        purge_days=purge_d,
        r7_by_market_board=task["r7_mb"],
        split_name="D_core",
        beta_20d_mkt=c_beta,
        mkt_mid_ret_bp_by_horizon=c_mkt_ret,
        beta_h_by_horizon=(c_beta_by_h if c_beta_by_h else None),
    )
    t_v = build_dual_anchor_horizon_targets(
        market=mkt,
        side=side,
        pre_bid1=v_pb,
        pre_ask1=v_pa,
        entry_next_bid1=v_enb,
        entry_next_ask1=v_ena,
        entry_buy_sweep_extra_bp=v_esb,
        entry_sell_sweep_extra_bp=v_ess,
        entry_1m_vwap=v_v1m,
        spread_bp=v_sp,
        limit_down_px=v_ld,
        limit_up_px=v_lu,
        exit_by_horizon=ex_v,
        horizon_source_types=task["h_src"],
        day_idx=v_day,
        f5_settle_day_idx=v_f5,
        is_f5_locked=v_lck,
        cutoff_limit_ret_bp=v_cut,
        realized_f5_ret_bp=v_real_f5,
        markets=v_mkt,
        boards=v_brd,
        boundary_day_idx=b_test,
        purge_days=purge_d,
        r7_by_market_board=task["r7_mb"],
        split_name="D_val",
        km_prior=t_c["km_prior"],
        beta_20d_mkt=v_beta,
        mkt_mid_ret_bp_by_horizon=v_mkt_ret,
        km_prior_by_horizon=t_c.get("km_prior_by_horizon"),
        beta_h_by_horizon=(v_beta_by_h if v_beta_by_h else None),
    )
    del (
        ex_c, ex_v,
        c_pb, c_pa, c_enb, c_ena, c_esb, c_ess, c_v1m, c_sp, c_ld, c_lu, c_day, c_f5, c_lck, c_cut, c_mkt, c_brd, c_real_f5, c_beta,
        v_pb, v_pa, v_enb, v_ena, v_esb, v_ess, v_v1m, v_sp, v_ld, v_lu, v_day, v_f5, v_lck, v_cut, v_mkt, v_brd, v_real_f5, v_beta,
    )
    if bool(task.get("zero_copy_shm", False)):
        del c_mkt_ret, v_mkt_ret
    use_vol_std = bool(task.get("use_vol_standardization", False))
    sigma_core_by_h: dict[str, np.ndarray] | None = None
    sigma_val_by_h: dict[str, np.ndarray] | None = None
    sigma_test_by_h: dict[str, np.ndarray] | None = None
    if use_vol_std:
        if bool(task.get("zero_copy_shm", False)):
            views_sig = direct_views if direct_views is not None else _W4_WORKER_VIEWS
            sc_map: dict[str, np.ndarray] = {}
            sv_map: dict[str, np.ndarray] = {}
            st_map: dict[str, np.ndarray] = {}
            for h_k in task["avail_model_hs"]:
                sk = f"sigma_h_{h_k}"
                if sk in views_sig:
                    sc_map[h_k] = np.asarray(views_sig[sk][idx_core], dtype=np.float64)
                    sv_map[h_k] = np.asarray(views_sig[sk][idx_val], dtype=np.float64)
                    st_map[h_k] = np.asarray(views_sig[sk][idx_test], dtype=np.float64)
            if sc_map and sv_map and st_map:
                sigma_core_by_h, sigma_val_by_h, sigma_test_by_h = sc_map, sv_map, st_map
        else:
            sigma_core_by_h = task.get("sigma_core_by_h")
            sigma_val_by_h = task.get("sigma_val_by_h")
            sigma_test_by_h = task.get("sigma_test_by_h")
    col_keep_idx = task.get("col_keep_idx")
    if col_keep_idx is not None:
        ck_arr = np.asarray(col_keep_idx, dtype=np.int64)
        x_core_in = x_mat[idx_core][:, ck_arr]
        x_val_in = x_mat[idx_val][:, ck_arr]
        x_test_in = x_mat[idx_test][:, ck_arr]
        x_test_src_in = None
        idx_test_in = None
        feat_names_in = tuple(task["feature_names"])
    else:
        x_core_in = x_mat[idx_core]
        x_val_in = x_mat[idx_val]
        x_test_in = np.empty((0, x_mat.shape[1]), dtype=np.float32)
        x_test_src_in = x_mat
        idx_test_in = idx_test
        feat_names_in = task["feature_names"]
    test_sp_in: np.ndarray | None = None
    if bool(task.get("zero_copy_shm", False)):
        views_sp = direct_views if direct_views is not None else _W4_WORKER_VIEWS
        if "spread_bp" in views_sp:
            test_sp_in = np.asarray(views_sp["spread_bp"][idx_test], dtype=np.float64)
    else:
        test_sp_in = task.get("t_sp")
    res = fit_predict_wave4_asymmetric_fold(
        market=mkt,
        regime=task["regime"],
        side=side,
        feature_names=feat_names_in,
        X_core=x_core_in,
        X_val=x_val_in,
        X_test=x_test_in,
        targets_core=t_c,
        targets_val=t_v,
        val_dates=val_dates,
        threads_per_worker=tpw,
        num_boost_round=int(task["num_boost_round"]),
        early_stopping_rounds=25,
        ensemble_specs=task["ensemble_specs"],
        max_bin=255,
        X_test_src=x_test_src_in,
        idx_test=idx_test_in,
        test_chunk_rows=65_536,
        max_morning_static_reps=task.get("max_morning_static_reps", 24),
        use_vol_standardization=use_vol_std,
        sigma_core_by_h=sigma_core_by_h,
        sigma_val_by_h=sigma_val_by_h,
        sigma_test_by_h=sigma_test_by_h,
        test_spread_bp=(test_sp_in if str(task["regime"]) in ("opening_anchor", "intraday_rolling") else None),
    )
    km_p = t_c["km_prior"]
    fa = dict(res["fold_audit"])
    fa["fold_start"] = str(task["fold_start"])
    fa["km_prior_by_stratum_bp"] = {k: round(float(v), 4) for k, v in sorted(km_p.prior_by_stratum_bp.items())}
    fa["km_counts_by_stratum"] = {k: int(v) for k, v in sorted(km_p.counts_by_stratum.items())}
    fa["km_censored_rows_core"] = int(sum(int(a.get("censored_rows_count", 0)) for a in t_c["km_audits"].values()))
    fa["km_censored_rows_val"] = int(sum(int(a.get("censored_rows_count", 0)) for a in t_v["km_audits"].values()))
    km_prior_by_h_out = dict(t_c.get("km_prior_by_horizon") or {})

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
    pred_entry_f32 = {h: np.asarray(v, dtype=np.float32) for h, v in res["pred_entry_lcb_test"].items()}
    pred_cont_f32 = {h: np.asarray(v, dtype=np.float32) for h, v in res["pred_cont_mid_lcb_test"].items()}
    pred_haz_f32 = {h: np.asarray(v, dtype=np.float32) for h, v in res["pred_hazard_test"].items()}
    pred_sample_parts: list[np.ndarray] = []
    for _h_s, arr_s in pred_entry_f32.items():
        fin_s = arr_s[np.isfinite(arr_s)]
        if len(fin_s) > 0:
            step_s = max(1, len(fin_s) // 256)
            pred_sample_parts.append(fin_s[::step_s][:256].astype(np.float64, copy=False))
    pred_lcb_samples = np.concatenate(pred_sample_parts) if pred_sample_parts else np.empty(0, dtype=np.float64)
    del t_c, t_v, res
    gc.collect()
    _malloc_trim_os()
    return {
        "order_idx": int(task["order_idx"]),
        "market": task["market"],
        "regime": task["regime"],
        "side": task["side"],
        "fold_start": str(task["fold_start"]),
        "idx_test": idx_test,
        "fold_audit": fa,
        "pred_entry_lcb_test": pred_entry_f32,
        "pred_cont_mid_lcb_test": pred_cont_f32,
        "pred_hazard_test": pred_haz_f32,
        "pred_lcb_samples": pred_lcb_samples,
        "km_prior_by_horizon": km_prior_by_h_out,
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
) -> dict[tuple[int, int], list[tuple[int, int, str, dict[str, float], dict[str, float]]]]:
    """按 (day_idx, code_id) 升序聚合该方向全部 Grid18/ConfirmedWakeup 因果预测轨迹（含分期限 p_hazard）。"""
    if active_dc_keys is not None and len(active_dc_keys) == 0:
        return {}
    traj: dict[tuple[int, int], list[tuple[int, int, str, dict[str, float], dict[str, float]]]] = {}
    day_arr = bundle.day_idx
    cid_arr = bundle.code_id
    dec_arr = bundle.decision_at_ns
    tk_arr = bundle.trigger_kind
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
        cont_lists = {h: np.asarray(cont_map[h], dtype=np.float64)[keep_pos].tolist() for h in cont_hs}
        haz_lists = {h: np.asarray(haz_map[h], dtype=np.float64)[keep_pos].tolist() for h in haz_hs}
        sub_ri_arr = idx_te[keep_pos]
        sub_day = day_arr[sub_ri_arr].tolist()
        sub_cid = cid_arr[sub_ri_arr].tolist()
        sub_dec = dec_arr[sub_ri_arr].tolist()
        sub_tk = tk_arr[sub_ri_arr].tolist()
        sub_ri_l = sub_ri_arr.tolist()
        for i_k in range(len(sub_ri_l)):
            key = (int(sub_day[i_k]), int(sub_cid[i_k]))
            row_reg = "defensive_wakeup" if is_defensive_only_wakeup(int(sub_tk[i_k])) else reg
            mu_d = {
                h: v
                for h in cont_hs
                if math.isfinite(v := cont_lists[h][i_k])
            }
            haz_d = {
                h: hv
                for h in haz_hs
                if math.isfinite(hv := haz_lists[h][i_k])
            }
            traj.setdefault(key, []).append((int(sub_ri_l[i_k]), int(sub_dec[i_k]), row_reg, mu_d, haz_d))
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
    exec_cost_phi_table: StratifiedExecCostAndPhiTable | None = None,
    intraday_1m_series: Mapping[str, Any] | None = None,
    max_core_rows: int = 100_000,
    max_val_rows: int = 50_000,
    max_test_rows: int | None = None,
    max_signals_per_fold: int | None = None,
    x_shm_spec: tuple[str, tuple[int, ...], str] | None = None,
    pit_limits_bundle: Mapping[str, Any] | None = None,
    s3: Any | None = None,
    catalog: Any | None = None,
    regime_mode: str = "legacy_unified",
    enable_market_drift_head: bool = True,
    max_entry_notional_rmb: float = DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
    legacy_present_cols: Sequence[str] = (),
) -> dict[str, Any]:
    """在单市场已完成 G1 挂载的 `bundle` 上运行仅传索引零拷贝 SharedMemory 连续化引擎（100% 全量 idx_test）。"""
    t_f0 = time.monotonic()
    n_rows = int(x_shm_spec[1][0]) if x_shm_spec is not None else int(bundle.X.shape[0])
    n_cols = len(bundle.feature_names)
    day_arr = bundle.day_idx.astype(np.int64, copy=False)
    dec_arr_all = bundle.decision_at_ns.astype(np.int64, copy=False)
    n_d = len(bundle.dates)
    codes_vocab = bundle.codes_vocab

    code_boards_m = {c: infer_board(c) for c in codes_vocab}
    cum_adj_m: Mapping[str, Mapping[str, float]] | None = None
    daily_corp_actions_m: dict[str, dict[str, dict[str, Any]]] = {}
    is_st_m: Mapping[str, Mapping[str, bool]] = {}
    if pit_limits_bundle is not None:
        lim_up_m = pit_limits_bundle["limit_up"]
        lim_dn_m = pit_limits_bundle["limit_down"]
        is_st_m = pit_limits_bundle.get("is_st") or {}
        daily_corp_actions_m = dict(pit_limits_bundle.get("daily_corp_actions") or {})
        cum_adj_m = pit_limits_bundle.get("cum_adj_factor")
    elif s3 is not None and catalog is not None:
        pit_res = load_authoritative_pit_daily_limits_and_adj(
            s3=s3,
            catalog=catalog,
            dates=bundle.dates,
            code_meta={c: {"board": code_boards_m[c]} for c in codes_vocab},
            markets=(mkt,),
            max_date=DEV_MAX_DATE,
        )
        lim_up_m = pit_res["limit_up"]
        lim_dn_m = pit_res["limit_down"]
        is_st_m = pit_res.get("is_st") or {}
        daily_corp_actions_m = dict(pit_res.get("daily_corp_actions") or {})
        cum_adj_m = pit_res.get("cum_adj_factor")
    else:
        lim_up_m, lim_dn_m = build_daily_limit_maps(
            dates=bundle.dates,
            combined_close_marks=bundle.daily_close_marks,
            code_meta={c: {"board": code_boards_m[c]} for c in codes_vocab},
        )
    # 向量化构造每行物理涨跌停价（紧凑 float32 控父进程常驻内存）
    ld_arr = np.full(n_rows, np.nan, dtype=np.float32)
    lu_arr = np.full(n_rows, np.nan, dtype=np.float32)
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
        ld_arr[rows_d] = np.where(np.isfinite(ld_v), ld_v, ld_fallback[rows_d]).astype(np.float32, copy=False)
        lu_arr[rows_d] = np.where(np.isfinite(lu_v), lu_v, lu_fallback[rows_d]).astype(np.float32, copy=False)

    ok_mid = np.isfinite(pre_mid_arr) & (pre_mid_arr > 0.0)
    safe_mid = np.where(ok_mid, pre_mid_arr, 1.0)
    cutoff_ret_buy = np.where(ok_mid, np.clip((ld_arr.astype(np.float64) / safe_mid - 1.0) * 1e4, -2500.0, 0.0), -250.0).astype(np.float32)
    cutoff_ret_sell = np.where(ok_mid, np.clip((1.0 - lu_arr.astype(np.float64) / safe_mid) * 1e4, -2500.0, 0.0), -250.0).astype(np.float32)

    # O1.2 / P0-4：跨期限共享单份紧凑 F5 结算数组 (int32/float32)，对称 6 档并兼容旧 XSHG Snap v1
    load_hs = _XSHE_LOAD_HORIZONS if mkt == "XSHE" else _XSHG_LOAD_HORIZONS
    avail_model_hs = [
        h for h in WAVE4_HORIZONS
        if _resolve_bundle_exit_key(mkt, h, bundle.exit_data_by_horizon) is not None
    ]
    sigma_by_h, prior_vol_iqr_bp = _compute_causal_prior_sigma_by_h(bundle, avail_model_hs)
    legacy_set_m = {str(c) for c in legacy_present_cols}
    rolling_keep_idx = np.array(
        [
            j
            for j, c in enumerate(bundle.feature_names)
            if (not is_morning_0935_static_col(str(c))) and (str(c) not in legacy_set_m)
        ],
        dtype=np.int64,
    )
    rolling_feat_names = tuple(str(bundle.feature_names[j]) for j in rolling_keep_idx.tolist())
    long_h_key = (
        "60m"
        if "60m" in bundle.exit_data_by_horizon
        else (
            _resolve_bundle_exit_key(mkt, avail_model_hs[-1], bundle.exit_data_by_horizon)
            if avail_model_hs
            else load_hs[-1]
        )
    )
    long_w4_h = "session_end" if long_h_key == "session" else str(long_h_key)
    panel_index_m = _W4IntradayPanelIndex.from_bundle(bundle)
    row_s_di_buy_by_h, row_ret_buy_by_h = _compute_w4_per_horizon_f5_arrays(
        market=mkt, bundle=bundle, side="buy", avail_hs=avail_model_hs,
        pre_mid_arr=pre_mid_arr, lim_up_m=lim_up_m, lim_dn_m=lim_dn_m,
        panel_index=panel_index_m, cum_adj_factor=cum_adj_m,
    )
    row_s_di_sell_by_h, row_ret_sell_by_h = _compute_w4_per_horizon_f5_arrays(
        market=mkt, bundle=bundle, side="sell", avail_hs=avail_model_hs,
        pre_mid_arr=pre_mid_arr, lim_up_m=lim_up_m, lim_dn_m=lim_dn_m,
        panel_index=panel_index_m, cum_adj_factor=cum_adj_m,
    )
    row_s_di_buy = row_s_di_buy_by_h[long_w4_h]
    row_ret_buy = row_ret_buy_by_h[long_w4_h]
    row_s_di_sell = row_s_di_sell_by_h[long_w4_h]
    row_ret_sell = row_ret_sell_by_h[long_w4_h]
    is_f5_lock_buy_long = np.asarray(bundle.exit_data_by_horizon[long_h_key]["sell_locked"], dtype=bool)
    is_f5_lock_sell_long = np.asarray(bundle.exit_data_by_horizon[long_h_key]["buy_locked"], dtype=bool)
    real_f5_finite_buy = int(np.count_nonzero(is_f5_lock_buy_long & np.isfinite(row_ret_buy)))
    real_f5_finite_sell = int(np.count_nonzero(is_f5_lock_sell_long & np.isfinite(row_ret_sell)))
    locked_rows_buy = int(np.count_nonzero(is_f5_lock_buy_long))
    locked_rows_sell = int(np.count_nonzero(is_f5_lock_sell_long))

    # 对齐 signal_engine.py：行合法掩码 + 确认唤醒过滤 + 原生 pool_slice + 因果 20d 深度/成交额代理
    prior_t3m_mat = _compute_causal_prior_20d_3m_turnover(bundle.dates, bundle.daily_turnover_3m, codes_vocab)
    prior_t3m_row = prior_t3m_mat[bundle.day_idx, bundle.code_id].astype(np.float32, copy=False)
    prior_depth_mat = _compute_causal_prior_depth_proxy(
        bundle.dates, bundle.daily_depth_proxy_rmb, bundle.daily_turnover_3m, codes_vocab,
        cap_at_400k=False,
    )
    prior_depth_row = prior_depth_mat[bundle.day_idx, bundle.code_id].astype(np.float32, copy=False)
    del prior_t3m_mat, prior_depth_mat
    row_pool_arr, bm_arr, bm_int_arr = _build_row_native_pool_and_benchmark_arrays(
        bundle.dates, bundle.day_idx, bundle.code_id, codes_vocab, pit_members
    )
    beta_raw_all = np.asarray(bundle.beta_20d_mkt, dtype=np.float32)
    beta_c_all = np.clip(np.where(np.isfinite(beta_raw_all), beta_raw_all, np.float32(1.0)), np.float32(0.10), np.float32(3.50)).astype(np.float32, copy=False)
    beta_h_all_by_h: dict[str, np.ndarray] = {}
    for h_k in avail_model_hs:
        bh_src = bundle.beta_h_by_horizon.get(h_k) if isinstance(bundle.beta_h_by_horizon, Mapping) else None
        if bh_src is not None:
            bh_arr = np.asarray(bh_src, dtype=np.float32)
            beta_h_all_by_h[h_k] = np.clip(np.where(np.isfinite(bh_arr), bh_arr, beta_c_all), np.float32(0.10), np.float32(3.50)).astype(np.float32, copy=False)
        else:
            beta_h_all_by_h[h_k] = beta_c_all

    base_valid = (
        ((bundle.state_flags & FLAG_BOOK_VALID) != 0)
        & ((bundle.state_flags & FLAG_L1_HALTED) == 0)
        & ((bundle.state_flags & FLAG_IS_ST) == 0)
        & ok_mid
    )
    # 因果截面均值归一：消除 beta_h 估计衰减偏差（均值 < 1.0）在中性化时漏入大盘漂移
    ts_key_beta = day_arr * 100_000_000_000_000 + dec_arr_all
    _, ts_inv_b, ts_cnt_b = np.unique(ts_key_beta, return_inverse=True, return_counts=True)
    bv_cnt_ts = np.bincount(ts_inv_b, weights=base_valid.astype(np.float64), minlength=len(ts_cnt_b))[ts_inv_b]

    def _unit_mean_cs_beta(
        b_vec: np.ndarray,
        inv_arr: np.ndarray = ts_inv_b,
        cnt_len: int = len(ts_cnt_b),
        bv_ts: np.ndarray = bv_cnt_ts,
    ) -> np.ndarray:
        b_f64 = b_vec.astype(np.float64)
        b_sum = np.bincount(
            inv_arr,
            weights=np.where(base_valid, b_f64, 0.0),
            minlength=cnt_len,
        )[inv_arr]
        b_mean = np.where(bv_ts >= 20.0, b_sum / np.maximum(bv_ts, 1.0), 1.0)
        return np.clip(b_f64 / np.maximum(b_mean, 0.25), 0.10, 3.50).astype(np.float32, copy=False)

    beta_c_all = _unit_mean_cs_beta(beta_c_all)
    for h_k in list(beta_h_all_by_h.keys()):
        beta_h_all_by_h[h_k] = _unit_mean_cs_beta(beta_h_all_by_h[h_k])
    del _unit_mean_cs_beta, ts_key_beta, ts_inv_b, ts_cnt_b, bv_cnt_ts
    mkt_mid_ret_by_h = {
        h_k: np.asarray(v_arr, dtype=np.float32)
        for h_k, v_arr in _compute_cross_sectional_mkt_mid_ret_bp(
            market=mkt,
            bundle=bundle,
            avail_hs=avail_model_hs,
            pre_mid_arr=pre_mid_arr,
            base_valid=base_valid,
            benchmark_ids=bm_arr,
            intraday_1m_series=intraday_1m_series,
        ).items()
    }
    del ld_fallback, lu_fallback, safe_mid, pre_mid_arr, is_20_arr, beta_raw_all
    # 因果 +5s 大盘特征：仅在唯一 (day_idx, decision_at_ns, bm_int) 市场 bar 上计算再广播回全量行
    if intraday_1m_series and avail_model_hs and n_rows > 0:
        src0 = _resolve_bundle_exit_key(mkt, avail_model_hs[0], bundle.exit_data_by_horizon) or avail_model_hs[0]
        bar_key_all = day_arr * 1_000_000_000_000_000 + dec_arr_all * 4 + bm_int_arr.astype(np.int64, copy=False)
        _, uniq_idx, uniq_inv = np.unique(bar_key_all, return_index=True, return_inverse=True)
        mkt_X_u, mkt_av_u, _ = _compute_futures_features_and_targets(
            dates=bundle.dates,
            day_idx=day_arr[uniq_idx],
            decision_at_ns=dec_arr_all[uniq_idx],
            exit_at_ns=np.asarray(bundle.exit_data_by_horizon[src0]["exit_at_ns"][uniq_idx], dtype=np.int64),
            benchmark_ids=bm_arr[uniq_idx],
            intraday_1m_series=intraday_1m_series,
        )
        mkt_X_all = mkt_X_u[uniq_inv]
        mkt_avail_all = mkt_av_u[uniq_inv]
    else:
        mkt_X_all = np.zeros((n_rows, 3), dtype=np.float64)
        mkt_avail_all = dec_arr_all.copy()

    offensive_admitted, allow_buy_wake, allow_sell_wake, wake_stats = compute_w4_unbiased_wakeup_masks(
        trigger_kind=bundle.trigger_kind,
        base_valid_mask=base_valid,
        spread_bp=bundle.spread_bp,
        max_spread_cap=np.full(n_rows, 60.0, dtype=np.float64),
        dist_to_limit_up_bp=bundle.dist_to_limit_up_bp,
        dist_to_limit_down_bp=bundle.dist_to_limit_down_bp,
    )

    def_only_mask = np.asarray(is_defensive_only_wakeup(bundle.trigger_kind), dtype=bool)
    dates_tuple = tuple(str(d) for d in bundle.dates)
    d_to_i = {d: i for i, d in enumerate(bundle.dates)}
    h_src_common = {
        h: (
            "unavailable"
            if _resolve_bundle_exit_key(mkt, h, bundle.exit_data_by_horizon) is None
            else "r_clock_l10"
        )
        for h in WAVE4_HORIZONS
    }
    tasks: list[dict[str, Any]] = []
    fold_audits: list[dict[str, Any]] = []
    mkt_train_rows = 0
    n_boost = 80 if stage == "phase-a-speed-gate" else 160

    mode_norm = str(regime_mode).strip().lower()
    if mode_norm == "opening_anchor_only":
        reg_specs: list[tuple[str, bool]] = [("opening_anchor", True)]
    elif mode_norm == "intraday_rolling_only":
        reg_specs = [("intraday_rolling", True)]
    elif mode_norm == "dual_specialist":
        reg_specs = [("opening_anchor", True), ("intraday_rolling", True)]
    elif mode_norm == "legacy_unified":
        reg_specs = [("unified_intraday", False)]
    else:
        raise ValueError(f"未知 regime_mode={regime_mode!r}")

    slot_arr_all = np.asarray(getattr(bundle, "slot_id", np.zeros(n_rows, dtype=np.uint8)), dtype=np.int64)
    flow_abs_all = np.abs(np.asarray(getattr(bundle, "snap_flow_signed_15s", np.zeros(n_rows, dtype=np.float32)), dtype=np.float64))
    open_anchor_mask = (bundle.trigger_kind == 0) & (slot_arr_all == OPENING_ANCHOR_SLOT_ID)
    roll_time_ok = dec_arr_all >= INTRADAY_ROLLING_START_NS
    roll_wake_ok = (np.asarray(bundle.spread_bp, dtype=np.float64) <= 30.0) & np.isfinite(flow_abs_all) & (flow_abs_all > 0.0)

    for f_idx, f_start in enumerate(fold_starts):
        b_test = d_to_i.get(f_start)
        if b_test is None or b_test < 6:
            continue
        f_end = d_to_i.get(fold_starts[f_idx + 1], n_d) if f_idx + 1 < len(fold_starts) else n_d
        if mode_norm in ("opening_anchor_only", "intraday_rolling_only", "dual_specialist"):
            val_start = max(2, min(int(b_test * 0.75), max(int(b_test * 0.55), int(b_test) - 16)))
        else:
            val_start = max(2, int(b_test * 0.75))
        purge_d = 1
        core_day_mask = day_arr < max(1, val_start - purge_d)
        val_day_mask = (day_arr >= val_start) & (day_arr < max(val_start + 1, b_test - purge_d))
        for reg, use_vol_std_reg in reg_specs:
            if reg == "opening_anchor":
                reg_mask_test = open_anchor_mask | ((bundle.trigger_kind != 0) & base_valid & def_only_mask)
                feat_names_tk = tuple(bundle.feature_names)
                col_keep_tk: np.ndarray | None = None
                max_m_reps: int | None = None
            elif reg == "intraday_rolling":
                reg_mask_test = roll_time_ok & (
                    (bundle.trigger_kind == 0)
                    | ((bundle.trigger_kind != 0) & ((offensive_admitted & roll_wake_ok) | (base_valid & def_only_mask)))
                )
                feat_names_tk = rolling_feat_names
                col_keep_tk = rolling_keep_idx
                max_m_reps = 0
            else:
                # 兼容旧测试：unified_intraday 合并 grid18 与 confirmed_wakeup
                reg_mask_test = (bundle.trigger_kind == 0) | (
                    (bundle.trigger_kind != 0) & (offensive_admitted | (base_valid & def_only_mask))
                )
                feat_names_tk = tuple(bundle.feature_names)
                col_keep_tk = None
                max_m_reps = 24
            side_splits: dict[str, tuple[np.ndarray, np.ndarray]] = {}
            for s_k, s_wake_mask in (("buy", allow_buy_wake), ("sell", allow_sell_wake)):
                if reg == "opening_anchor":
                    reg_mask_train_side = open_anchor_mask
                    s_core = _subsample_indices_stratified_by_day(
                        np.flatnonzero(base_valid & reg_mask_train_side & core_day_mask), day_arr, max_core_rows
                    ).astype(np.int32, copy=False)
                    s_val = _subsample_indices_stratified_by_day(
                        np.flatnonzero(base_valid & reg_mask_train_side & val_day_mask), day_arr, max_val_rows
                    ).astype(np.int32, copy=False)
                elif reg == "intraday_rolling":
                    reg_mask_train_side = roll_time_ok & (
                        (bundle.trigger_kind == 0)
                        | ((bundle.trigger_kind != 0) & s_wake_mask & roll_wake_ok & (~def_only_mask))
                    )
                    s_core = _subsample_indices_stratified_by_day(
                        np.flatnonzero(base_valid & reg_mask_train_side & core_day_mask), day_arr, max_core_rows
                    ).astype(np.int32, copy=False)
                    s_val = _subsample_indices_stratified_by_day(
                        np.flatnonzero(base_valid & reg_mask_train_side & val_day_mask), day_arr, max_val_rows
                    ).astype(np.int32, copy=False)
                else:
                    reg_mask_train_side = (bundle.trigger_kind == 0) | (
                        (bundle.trigger_kind != 0) & s_wake_mask & (~def_only_mask)
                    )
                    s_core = _subsample_indices(
                        np.flatnonzero(base_valid & reg_mask_train_side & core_day_mask), max_core_rows
                    ).astype(np.int32, copy=False)
                    s_val = _subsample_indices(
                        np.flatnonzero(base_valid & reg_mask_train_side & val_day_mask), max_val_rows
                    ).astype(np.int32, copy=False)
                side_splits[s_k] = (s_core, s_val)
            mkt_train_rows += (len(side_splits["buy"][0]) + len(side_splits["sell"][0])) // 2
            # 严禁对 idx_test 降采样（max_test_rows 默认 None -> 100% 全量评估）
            idx_test = _subsample_indices(
                np.flatnonzero(reg_mask_test & (day_arr >= b_test) & (day_arr < f_end)),
                max_test_rows,
            ).astype(np.int32, copy=False)
            for side in ("buy", "sell"):
                idx_core, idx_val = side_splits[side]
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
                # O1.2：仅传 int32 索引与标量折边界，子进程按只读 SharedMemory 切片并即时施加 < boundary-purge 掩码
                tasks.append({
                    "order_idx": len(tasks),
                    "zero_copy_shm": True,
                    "market": mkt,
                    "regime": reg,
                    "side": side,
                    "fold_start": f_start,
                    "feature_names": feat_names_tk,
                    "col_keep_idx": col_keep_tk,
                    "max_morning_static_reps": max_m_reps,
                    "use_vol_standardization": bool(use_vol_std_reg),
                    "dates_tuple": dates_tuple,
                    "avail_model_hs": tuple(avail_model_hs),
                    "long_w4_h": long_w4_h,
                    "idx_core": idx_core,
                    "idx_val": idx_val,
                    "idx_test": idx_test,
                    "val_start": int(val_start),
                    "b_test": int(b_test),
                    "purge_d": int(purge_d),
                    "h_src": dict(h_src_common),
                    "r7_mb": r7_mb,
                    "threads_per_worker": int(threads_per_worker),
                    "num_boost_round": int(n_boost),
                    "ensemble_specs": tuple(ensemble_specs),
                    "pkl_path": str(ckpt_dir / f"w4_{mkt.lower()}_{f_start}_{reg}_{side}.pkl"),
                })

    aux_arrays: dict[str, np.ndarray] = {
        "pre_bid1": bundle.pre_bid1,
        "pre_ask1": bundle.pre_ask1,
        "entry_next_snap_bid1": bundle.entry_next_snap_bid1,
        "entry_next_snap_ask1": bundle.entry_next_snap_ask1,
        "entry_buy_sweep_extra_bp": bundle.entry_buy_sweep_extra_bp,
        "entry_sell_sweep_extra_bp": bundle.entry_sell_sweep_extra_bp,
        "entry_1m_vwap": bundle.entry_1m_vwap,
        "spread_bp": bundle.spread_bp,
        "day_idx": bundle.day_idx.astype(np.int32, copy=False),
        "board_code": bundle.board_code.astype(np.uint8, copy=False),
        "ld_arr": ld_arr,
        "lu_arr": lu_arr,
        "beta_c": beta_c_all.astype(np.float32, copy=False),
        "cutoff_ret_buy": cutoff_ret_buy,
        "cutoff_ret_sell": cutoff_ret_sell,
        "row_s_di_buy": row_s_di_buy,
        "row_s_di_sell": row_s_di_sell,
        "row_ret_buy": row_ret_buy,
        "row_ret_sell": row_ret_sell,
    }
    for h_k in avail_model_hs:
        src_k = _resolve_bundle_exit_key(mkt, h_k, bundle.exit_data_by_horizon)
        if src_k is None:
            continue
        hd_k = bundle.exit_data_by_horizon[src_k]
        aux_arrays[f"ex_{h_k}_bid1"] = np.asarray(hd_k["bid1"], dtype=np.float32)
        aux_arrays[f"ex_{h_k}_ask1"] = np.asarray(hd_k["ask1"], dtype=np.float32)
        aux_arrays[f"ex_{h_k}_sell_locked"] = np.asarray(hd_k["sell_locked"], dtype=np.uint8)
        aux_arrays[f"ex_{h_k}_buy_locked"] = np.asarray(hd_k["buy_locked"], dtype=np.uint8)
        aux_arrays[f"mkt_ret_{h_k}"] = np.asarray(mkt_mid_ret_by_h[h_k], dtype=np.float32)
        aux_arrays[f"beta_h_{h_k}"] = np.asarray(beta_h_all_by_h[h_k], dtype=np.float32)
        aux_arrays[f"row_s_di_buy_{h_k}"] = np.asarray(row_s_di_buy_by_h[h_k], dtype=np.int32)
        aux_arrays[f"row_ret_buy_{h_k}"] = np.asarray(row_ret_buy_by_h[h_k], dtype=np.float32)
        aux_arrays[f"row_s_di_sell_{h_k}"] = np.asarray(row_s_di_sell_by_h[h_k], dtype=np.int32)
        aux_arrays[f"row_ret_sell_{h_k}"] = np.asarray(row_ret_sell_by_h[h_k], dtype=np.float32)
        aux_arrays[f"sigma_h_{h_k}"] = np.asarray(sigma_by_h[h_k], dtype=np.float32)

    eff_pool_w = min(max(1, int(workers)), max(1, len(tasks)))
    task_results: list[dict[str, Any]] = []
    if eff_pool_w > 1 and tasks:
        with _SharedArrayPool() as aux_pool:
            if x_shm_spec is None:
                eff_x_spec = aux_pool.put("X", bundle.X)
                bundle.X = np.empty((0, n_cols), dtype=np.float32)
                gc.collect()
                _malloc_trim_os()
            else:
                eff_x_spec = x_shm_spec
            aux_specs: dict[str, tuple[str, tuple[int, ...], str]] = {}
            for ak, arr_v in aux_arrays.items():
                aux_specs[ak] = aux_pool.put(ak, arr_v)
            aux_arrays.clear()
            gc.collect()
            _malloc_trim_os()
            mp_ctx = get_safe_fold_mp_context()
            # 重轻交错调度：最多 2 个重型 grid18 worker 与 2 个轻量 confirmed_wakeup worker 并发，压低峰值内存
            heavy_t = sorted([t for t in tasks if t["regime"] == "grid18"], key=lambda t: (-len(t["idx_core"]), t["order_idx"]))
            light_t = sorted([t for t in tasks if t["regime"] != "grid18"], key=lambda t: (-len(t["idx_core"]), t["order_idx"]))
            sched_tasks: list[dict[str, Any]] = []
            for i_s in range(max(len(heavy_t), len(light_t))):
                if i_s < len(heavy_t):
                    sched_tasks.append(heavy_t[i_s])
                if i_s < len(light_t):
                    sched_tasks.append(light_t[i_s])
            with ProcessPoolExecutor(
                max_workers=eff_pool_w,
                mp_context=mp_ctx,
                initializer=_w4_fold_worker_init,
                initargs=(int(threads_per_worker), eff_x_spec, int(n_cols), aux_specs),
            ) as ex:
                task_results = list(ex.map(_w4_fold_worker_run, sched_tasks))
        gc.collect()
        _malloc_trim_os()
    else:
        shm_x_ro_local: Any = None
        x_raw_d: np.ndarray | None = None
        x_direct = bundle.X
        if x_shm_spec is not None and x_direct.shape[0] == 0:
            shm_x_ro_local = _open_shm_readonly(x_shm_spec[0])
            x_raw_d = np.ndarray(x_shm_spec[1], dtype=np.dtype(x_shm_spec[2]), buffer=shm_x_ro_local.buf)
            x_raw_d.flags.writeable = False
            x_direct = x_raw_d[:, :n_cols] if (x_raw_d.ndim == 2 and x_raw_d.shape[1] > n_cols) else x_raw_d
        try:
            for tk in tasks:
                task_results.append(_w4_fold_worker_run(tk, direct_X=x_direct, direct_views=aux_arrays))
        finally:
            aux_arrays.clear()
            if shm_x_ro_local is not None:
                del x_direct, x_raw_d
                shm_x_ro_local.close()

    task_results.sort(key=lambda r: r["order_idx"])
    pkl_paths: list[Path] = []
    total_ds_reused = 0
    for tr in task_results:
        fa = tr["fold_audit"]
        fold_audits.append(fa)
        total_ds_reused += int(fa.get("dataset_reused_count", 0))
        pkl_paths.append(Path(tr["pkl_path"]))

    # F4c：按 (fold_start, horizon) 在唯一市场 bar (< b_test - purge_d) 上拟合因果 MarketDriftHead（默认可关闭避免漂移失真）
    md_cache: dict[tuple[str, str], Any] = {}
    md_se_samples: list[float] = []
    md_abs_mu_max = 0.0
    md_folds_fitted = 0
    md_zero_fb = 0
    fold_btest_map = {str(fs): int(d_to_i[fs]) for fs in fold_starts if fs in d_to_i}
    tr_by_fstart_h: dict[tuple[str, str], list[np.ndarray]] = {}
    if enable_market_drift_head:
        for tr in task_results:
            if len(tr["idx_test"]) == 0 or not tr["pred_entry_lcb_test"]:
                continue
            fs_t = str(tr["fold_start"])
            for h_k in tr["pred_entry_lcb_test"]:
                tr_by_fstart_h.setdefault((fs_t, h_k), []).append(tr["idx_test"])
        for (fs_t, h_k), _idx_parts in tr_by_fstart_h.items():
            b_test_f = fold_btest_map.get(fs_t)
            if b_test_f is None or b_test_f < 2:
                md_cache[(fs_t, h_k)] = None
                md_zero_fb += 1
                continue
            strict_lim = b_test_f - 1
            tr_m = base_valid & (day_arr < strict_lim) & np.isfinite(mkt_mid_ret_by_h[h_k])
            tr_idx = np.flatnonzero(tr_m)
            if len(tr_idx) == 0:
                md_cache[(fs_t, h_k)] = None
                md_zero_fb += 1
                continue
            bar_keys = day_arr[tr_idx] * 1_000_000_000_000_000 + dec_arr_all[tr_idx] * 4 + bm_int_arr[tr_idx].astype(np.int64, copy=False)
            _, uniq_pos = np.unique(bar_keys, return_index=True)
            tr_u = tr_idx[uniq_pos]
            if len(tr_u) < 15:
                md_cache[(fs_t, h_k)] = None
                md_zero_fb += 1
                continue
            mdh = MarketDriftHead(purge_days=1, ridge_alpha=5.0, default_se_bp=5.0)
            mdh.fit(
                mkt_X=mkt_X_all[tr_u],
                mkt_ret_h_bp=mkt_mid_ret_by_h[h_k][tr_u],
                benchmark_id=bm_arr[tr_u],
                day_idx=day_arr[tr_u],
                maturity_day_idx=day_arr[tr_u],
                first_day_k=b_test_f,
                mkt_feat_avail_ns=mkt_avail_all[tr_u],
                decision_at_ns=dec_arr_all[tr_u],
            )
            md_cache[(fs_t, h_k)] = mdh
            md_folds_fitted += 1

    # 将对称净 Beta 漂移惩罚叠加到各 task 的 pred_entry_lcb_test（并保留 resid_lcb_by_h / mkt_drift_by_h）
    md_pred_by_tr: list[tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, dict[str, np.ndarray]]]] = []
    for tr in task_results:
        idx_te = tr["idx_test"]
        r_lcb_map = tr.get("pred_entry_lcb_test") or {}
        if len(idx_te) == 0 or not r_lcb_map:
            md_pred_by_tr.append(({}, {}, {}))
            continue
        fs_t = str(tr["fold_start"])
        sd_t = str(tr["side"])
        side_arr_te = np.full(len(idx_te), sd_t, dtype=object)
        beta_te = beta_c_all[idx_te]
        te_bar_keys = (
            day_arr[idx_te] * 1_000_000_000_000_000
            + dec_arr_all[idx_te] * 4
            + bm_int_arr[idx_te].astype(np.int64, copy=False)
        )
        _, u_te_pos, u_te_inv = np.unique(te_bar_keys, return_index=True, return_inverse=True)
        u_te_rows = idx_te[u_te_pos]
        adj_lcb_map: dict[str, np.ndarray] = {}
        adj_cont_map: dict[str, np.ndarray] = {}
        orig_cont_map = tr.get("pred_cont_mid_lcb_test") or {}
        md_out_map: dict[str, dict[str, np.ndarray]] = {}
        for h_k, r_lcb_raw in r_lcb_map.items():
            r_lcb_h = np.asarray(r_lcb_raw, dtype=np.float64)
            r_cont_h = np.asarray(orig_cont_map[h_k], dtype=np.float64) if h_k in orig_cont_map else None
            beta_h_te = beta_h_all_by_h[h_k][idx_te] if h_k in beta_h_all_by_h else beta_te
            mdh = md_cache.get((fs_t, h_k)) if enable_market_drift_head else None
            if mdh is not None:
                pr = mdh.predict(
                    mkt_X=mkt_X_all[u_te_rows],
                    benchmark_id=bm_arr[u_te_rows],
                    mkt_feat_avail_ns=mkt_avail_all[u_te_rows],
                    decision_at_ns=dec_arr_all[u_te_rows],
                )
                mu_h = pr.mkt_drift_bp[u_te_inv]
                lcb_h = pr.mkt_drift_lcb_bp[u_te_inv]
                ucb_h = pr.mkt_drift_ucb_bp[u_te_inv]
                if len(pr.mkt_drift_se_bp) > 0:
                    md_se_samples.append(float(np.nanmedian(pr.mkt_drift_se_bp[u_te_inv])))
                    md_abs_mu_max = max(md_abs_mu_max, float(np.nanmax(np.abs(pr.mkt_drift_bp))))
                sym_entry = compute_symmetric_gross_edge_lcb(
                    resid_edge_lcb_bp=r_lcb_h,
                    beta_h=beta_h_te,
                    mkt_drift_lcb_bp=lcb_h,
                    mkt_drift_ucb_bp=ucb_h,
                    side=side_arr_te,
                )
                adj_lcb_map[h_k] = np.where(np.isfinite(r_lcb_h), sym_entry, r_lcb_h)
                if r_cont_h is not None:
                    sym_cont = compute_symmetric_gross_edge_lcb(
                        resid_edge_lcb_bp=r_cont_h,
                        beta_h=beta_h_te,
                        mkt_drift_lcb_bp=lcb_h,
                        mkt_drift_ucb_bp=ucb_h,
                        side=side_arr_te,
                    )
                    adj_cont_map[h_k] = np.where(np.isfinite(r_cont_h), sym_cont, r_cont_h)
            else:
                mu_h = np.zeros(len(idx_te), dtype=np.float64)
                lcb_h = np.zeros(len(idx_te), dtype=np.float64)
                ucb_h = np.zeros(len(idx_te), dtype=np.float64)
                adj_lcb_map[h_k] = r_lcb_h
                if r_cont_h is not None:
                    adj_cont_map[h_k] = r_cont_h
            md_out_map[h_k] = {"mu": mu_h, "lcb": lcb_h, "ucb": ucb_h}
        tr["pred_entry_lcb_test"] = adj_lcb_map
        if adj_cont_map:
            tr["pred_cont_mid_lcb_test"] = adj_cont_map
        md_pred_by_tr.append((adj_lcb_map, r_lcb_map, md_out_map))

    # 按买卖方向预筛有候选入场行的 (day_idx, code_id) 再聚合 Grid18 + ConfirmedWakeup 因果轨迹
    tr_buy = [r for r in task_results if r["side"] == "buy"]
    tr_sell = [r for r in task_results if r["side"] == "sell"]
    n_codes_m = len(bundle.codes_vocab)
    active_buy_dc = _collect_active_dc_keys_for_side(tr_buy, bundle, base_valid, n_codes_m)
    active_sell_dc = _collect_active_dc_keys_for_side(tr_sell, bundle, base_valid, n_codes_m)
    traj_buy = _build_trajectory_index_for_side(tr_buy, bundle, active_dc_keys=active_buy_dc, n_codes=n_codes_m)
    traj_sell = _build_trajectory_index_for_side(tr_sell, bundle, active_dc_keys=active_sell_dc, n_codes=n_codes_m)

    sigs_mkt: list[CandidateSignal] = []
    signals_by_fold: dict[str, dict[str, int]] = {str(fs): {"total": 0, "buy": 0, "sell": 0} for fs in fold_starts}
    marg_caps_mkt: list[float] = []
    stop_agg = {
        "q_star_evaluated": 0,
        "entry_locked_skipped": 0,
        "base_invalid_skipped": 0,
        "wakeup_unconfirmed_skipped": 0,
        "defensive_only_entry_blocked": 0,
        "hazard_entry_blocked": 0,
        "f5_locked_signals": 0,
        "hazard_escape_count": 0,
        "hysteresis_stopping_exit_count": 0,
        "bellman_escape_count": 0,
        "defensive_wakeup_escape_count": 0,
        "close_cutoff_145657_count": 0,
        "stopping_blocked_by_limit_lock": 0,
        "q_star_notional_sum": 0.0,
        "q_star_high_px_gt100_emitted": 0,
    }
    for tr, (_adj_lcb_m, resid_lcb_m, md_out_m) in zip(task_results, md_pred_by_tr):
        idx_te = tr["idx_test"]
        if len(idx_te) == 0 or not tr["pred_entry_lcb_test"]:
            continue
        sd_t = str(tr["side"])
        fs_t = str(tr["fold_start"])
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
            exec_cost_phi_table=exec_cost_phi_table,
            base_valid_mask=base_valid,
            allow_wake_mask=(allow_buy_wake if sd_t == "buy" else allow_sell_wake),
            row_pool_arr=row_pool_arr,
            prior_t3m_row=prior_t3m_row,
            prior_depth_row=prior_depth_row,
            book_model=book_model,
            stopping_cfg=stopping_cfg,
            traj_index_by_dc=(traj_buy if sd_t == "buy" else traj_sell),
            max_signals_per_fold=max_signals_per_fold,
            resid_lcb_by_h=resid_lcb_m,
            mkt_drift_by_h=md_out_m,
            beta_c_arr=beta_c_all[idx_te],
            beta_h_by_h={h_k: beta_h_all_by_h[h_k][idx_te] for h_k in beta_h_all_by_h},
            km_prior_by_h=tr.get("km_prior_by_horizon"),
            intraday_panel_index=panel_index_m,
            cum_adj_factor=cum_adj_m,
            max_entry_notional_rmb=float(max_entry_notional_rmb),
        )
        emitted_ev = [s for s in sigs if s.date in eval_dates_set]
        sigs_mkt.extend(emitted_ev)
        bf = signals_by_fold.setdefault(fs_t, {"total": 0, "buy": 0, "sell": 0})
        bf["total"] += len(emitted_ev)
        bf[sd_t] += len(emitted_ev)
        marg_caps_mkt.extend(s_info["marginal_cap_samples"])
        for k_s in stop_agg:
            stop_agg[k_s] += s_info[k_s]

    # 汇总真实 KM 额外尾损先验审计 + 活跃开盘专职折老因子实入树列数下界
    km_priors_seen: dict[str, list[float]] = {}
    km_counts_max: dict[str, int] = {}
    km_cens_core = 0
    km_cens_val = 0
    opening_legacy_counts: list[int] = []
    for fa in fold_audits:
        if fa.get("skipped"):
            continue
        km_cens_core += int(fa.get("km_censored_rows_core", 0))
        km_cens_val += int(fa.get("km_censored_rows_val", 0))
        for sk, pv in (fa.get("km_prior_by_stratum_bp") or {}).items():
            km_priors_seen.setdefault(sk, []).append(float(pv))
        for sk, cv in (fa.get("km_counts_by_stratum") or {}).items():
            km_counts_max[sk] = max(km_counts_max.get(sk, 0), int(cv))
        if str(fa.get("regime", "")) == "opening_anchor":
            adm_names_fa = list((fa.get("admission_audit") or {}).get("admitted_names") or ())
            if legacy_set_m:
                opening_legacy_counts.append(len(set(adm_names_fa) & legacy_set_m))
            else:
                opening_legacy_counts.append(count_legacy_factor_columns(adm_names_fa, mkt))

    pred_lcb_parts: list[np.ndarray] = []
    for tr in task_results:
        for _h_s, arr_s in (tr.get("pred_entry_lcb_test") or {}).items():
            a_s = np.asarray(arr_s, dtype=np.float64)
            fin_s = a_s[np.isfinite(a_s)]
            if len(fin_s) > 0:
                step_s = max(1, len(fin_s) // 256)
                pred_lcb_parts.append(fin_s[::step_s][:256])
    pred_lcb_samples_all = np.concatenate(pred_lcb_parts) if pred_lcb_parts else np.empty(0, dtype=np.float64)
    min_active_opening_legacy_cols: int | None = (
        min(opening_legacy_counts)
        if opening_legacy_counts
        else (0 if str(mode_norm) in ("opening_anchor_only", "dual_specialist") else None)
    )
    buy_sigs_cnt = sum(1 for s in sigs_mkt if s.side == "buy")
    sell_sigs_cnt = sum(1 for s in sigs_mkt if s.side == "sell")
    sigs_total_by_fold = {fs: int(v["total"]) for fs, v in signals_by_fold.items()}

    mkt_drift_audit = {
        "enabled": bool(enable_market_drift_head),
        "folds_x_horizons_fitted": int(md_folds_fitted),
        "folds_x_horizons_zero_fallback": int(md_zero_fb),
        "mkt_drift_se_bp_median": round(float(np.median(md_se_samples)), 4) if md_se_samples else 0.0,
        "mkt_drift_se_bp_max": round(float(np.max(md_se_samples)), 4) if md_se_samples else 0.0,
        "mkt_drift_abs_mu_bp_max": round(float(md_abs_mu_max), 4),
    }
    fit_s = time.monotonic() - t_f0
    del traj_buy, traj_sell, task_results, tasks, md_pred_by_tr, md_cache
    del ld_arr, lu_arr, cutoff_ret_buy, cutoff_ret_sell
    del row_s_di_buy, row_s_di_sell, row_ret_buy, row_ret_sell
    del is_f5_lock_buy_long, is_f5_lock_sell_long, mkt_mid_ret_by_h, mkt_X_all, mkt_avail_all
    gc.collect()
    intraday_panel_quotes_m = build_intraday_panel_quotes(
        bundle,
        signals=sigs_mkt,
        eval_dates_set=eval_dates_set,
        daily_limit_ups=lim_up_m,
        daily_limit_downs=lim_dn_m,
    )
    return {
        "fit_seconds": float(fit_s),
        "train_rows": int(mkt_train_rows),
        "fold_audits": fold_audits,
        "pkl_paths": pkl_paths,
        "dataset_reused_total": int(total_ds_reused),
        "signals": sigs_mkt,
        "signals_by_fold_start": signals_by_fold,
        "signals_total_by_fold": sigs_total_by_fold,
        "buy_signals_count": int(buy_sigs_cnt),
        "sell_signals_count": int(sell_sigs_cnt),
        "total_panel_rows": int(n_rows),
        "locked_panel_rows": int(max(locked_rows_buy, locked_rows_sell)),
        "prior_vol_iqr_bp": float(prior_vol_iqr_bp),
        "pred_lcb_samples_bp": pred_lcb_samples_all,
        "min_active_opening_legacy_cols": min_active_opening_legacy_cols,
        "regime_mode": str(mode_norm),
        "mkt_drift_audit": mkt_drift_audit,
        "marginal_cap_samples": marg_caps_mkt,
        "stop_and_q_telemetry": stop_agg,
        "wake_stats": wake_stats,
        "zero_copy_index_only_tasks": True,
        "km_audit": {
            "censored_rows_core_total": int(km_cens_core),
            "censored_rows_val_total": int(km_cens_val),
            "locked_rows_buy": locked_rows_buy,
            "locked_rows_sell": locked_rows_sell,
            "real_f5_finite_buy": real_f5_finite_buy,
            "real_f5_finite_sell": real_f5_finite_sell,
            "mean_km_prior_by_stratum_bp": {sk: round(float(np.mean(vs)), 4) for sk, vs in sorted(km_priors_seen.items())},
            "max_mature_locked_counts_by_stratum": dict(sorted(km_counts_max.items())),
        },
        "code_boards": code_boards_m,
        "intraday_panel_quotes": intraday_panel_quotes_m,
        "daily_corp_actions": daily_corp_actions_m,
        "limit_up": lim_up_m,
        "limit_down": lim_dn_m,
        "is_st": is_st_m,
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
    exec_cost_phi_table: StratifiedExecCostAndPhiTable | None = None,
    intraday_1m_series: Mapping[str, Any] | None = None,
    max_core_rows: int = 120_000,
    max_val_rows: int = 60_000,
    max_test_rows: int | None = None,
    max_signals_per_fold: int | None = None,
    prefetch_workers: int = 8,
    snap_prefix_by_market: Mapping[str, str] | None = None,
    cg_sampler: CgroupMemorySampler | None = None,
    regime_mode: str = "legacy_unified",
    enable_market_drift_head: bool = True,
    attach_szse344: bool = False,
    szse344_s3_prefix: str = S3_SZSE344_DEV425_PREFIX,
    apply_morning_static_decay: bool = True,
    run_physics_probes: bool = False,
    allow_synthetic_phi_fallback: bool = False,
    allow_formal_trial_ledger_burn: bool = False,
    max_entry_notional_rmb: float = DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
) -> dict[str, Any]:
    """在真实 wenjie 面板（支持全量 SZSE344 / SSE340 + W4 10 列 + Barra17）上串行双市运行连续化引擎。"""
    unlock_p = inputs_dir / "column_unlock_manifest.json"
    w4_um_p = inputs_dir / "wave4_column_unlock_manifest.json"
    _unlock_map, _unlock_meta, registry = load_wave4_unlock_manifest_and_registry(
        unlock_p,
        w4_unlock_manifest_path=(w4_um_p if w4_um_p.is_file() else None),
        expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
    )
    eff_stop_cfg = stopping_cfg if stopping_cfg is not None else StoppingAndReplacementConfig()

    load_total_s = 0.0
    fit_s_by_mkt: dict[str, float] = {}
    train_rows_by_mkt: dict[str, int] = {}
    signals_by_fold_by_mkt: dict[str, Any] = {}
    mkt_drift_audit_by_mkt: dict[str, Any] = {}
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
    all_intraday_panel_quotes: dict[tuple[str, str], dict[str, np.ndarray]] = {}
    all_daily_corp_actions: dict[str, dict[str, dict[str, Any]]] = {}
    all_pit_lim_up: dict[str, dict[str, float]] = {}
    all_pit_lim_dn: dict[str, dict[str, float]] = {}
    marg_cap_all: list[float] = []
    phi_used = DEFAULT_PHI_SYNTHETIC
    phi_cal_by_mkt: dict[str, dict[str, Any]] = {}
    physics_probes_by_mkt: dict[str, dict[str, Any]] = {}
    eval_set = set(eval_dates)

    if not load_dates or max(load_dates) > WARMUP_CUTOFF_DATE:
        raise CausalLeakageError(f"阶段 A load_dates 越过预热期边界 {WARMUP_CUTOFF_DATE}: {max(load_dates) if load_dates else None}")
    # load_market_panel_compact 需读取跨期单文件日频汇总表 (<= DEV_MAX_DATE)，仅传入严格 <= WARMUP_CUTOFF_DATE 的 load_dates
    panel_catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)

    own_sampler = cg_sampler is None
    eff_sampler = cg_sampler if cg_sampler is not None else CgroupMemorySampler(interval_s=0.5)
    if own_sampler:
        eff_sampler.start()

    try:
        for mkt, load_hs in (("XSHE", _XSHE_LOAD_HORIZONS), ("XSHG", _XSHG_LOAD_HORIZONS)):
            eff_sampler.set_phase("load_attach")
            t_l0 = time.monotonic()
            extra_cols = estimate_wave4_attach_extra_cols(
                mkt,
                merged_feature_manifest,
                attach_barra17=True,
                attach_sse340=(mkt == "XSHG"),
                attach_szse344=(attach_szse344 and mkt == "XSHE"),
            )
            use_shm_single = int(workers) > 1
            mkt_x_shm: _SharedArrayPool | None = _SharedArrayPool() if use_shm_single else None
            try:
                mkt_snap_pref = (
                    str(snap_prefix_by_market[mkt])
                    if (snap_prefix_by_market and mkt in snap_prefix_by_market)
                    else (S3_XSHE_SNAP_V4 if mkt == "XSHE" else S3_XSHG_SNAP_V4)
                )
                mkt_l2_pref = S3_XSHE_L2_V3 if mkt == "XSHE" else S3_XSHG_L2_V3
                bundle = load_market_panel_compact(
                    market=mkt,
                    dates=load_dates,
                    admitted_track_a_cols=w3_adm[mkt],
                    registry=registry,
                    s3=s3,
                    catalog=panel_catalog,
                    horizons=load_hs,
                    prefetch_workers=min(4, max(1, workers)),
                    spot_check_minute_align=False,
                    x_shm_pool=mkt_x_shm,
                    x_reserve_extra_cols=(extra_cols if use_shm_single else 0),
                    snap_prefix_override=mkt_snap_pref,
                    l2_prefix_override=mkt_l2_pref,
                    use_l2_decision_ns_join=True,
                    enforce_minute_same_half_day=True,
                    max_minute_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
                    include_w4_unified_context_cols=True,
                    cap_depth_proxy_at_400k=False,
                    include_w2_szse344_prior=(mkt == "XSHE" and not attach_szse344),
                )
                mkt_x_spec = mkt_x_shm.specs.get("X") if mkt_x_shm is not None else None
                if mkt_x_shm is not None and mkt_x_spec is not None:
                    shm_obj_x = mkt_x_shm.get_shm("X")
                    assert shm_obj_x is not None
                    x_view = np.ndarray(mkt_x_spec[1], dtype=np.dtype(mkt_x_spec[2]), buffer=shm_obj_x.buf)
                    try:
                        w4_att = attach_wave4_track2_features_to_panel(
                            bundle,
                            s3=s3,
                            catalog=catalog,
                            max_date=WARMUP_CUTOFF_DATE,
                            merged_feature_manifest=merged_feature_manifest,
                            attach_barra17=True,
                            attach_sse340=(mkt == "XSHG"),
                            attach_szse344=(attach_szse344 and mkt == "XSHE"),
                            szse344_s3_prefix=szse344_s3_prefix,
                            apply_morning_static_decay=apply_morning_static_decay,
                            keep_existing_base_causal_cols=True,
                            prefetch_workers=prefetch_workers,
                            x_shm_spec=mkt_x_spec,
                            x_shm_view=x_view,
                        )
                    finally:
                        del x_view
                else:
                    w4_att = attach_wave4_track2_features_to_panel(
                        bundle,
                        s3=s3,
                        catalog=catalog,
                        max_date=WARMUP_CUTOFF_DATE,
                        merged_feature_manifest=merged_feature_manifest,
                        attach_barra17=True,
                        attach_sse340=(mkt == "XSHG"),
                        attach_szse344=(attach_szse344 and mkt == "XSHE"),
                        szse344_s3_prefix=szse344_s3_prefix,
                        apply_morning_static_decay=apply_morning_static_decay,
                        keep_existing_base_causal_cols=True,
                        prefetch_workers=prefetch_workers,
                        x_shm_spec=mkt_x_spec,
                    )
                load_s_m = time.monotonic() - t_l0
                load_total_s += load_s_m
                attach_audits[mkt] = {"load_and_attach_seconds": round(load_s_m, 2), **w4_att}
                eff_sampler.record_post_attach(f"{mkt}_post_attach_shm_live")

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

                phi_mkt = _calibrate_phi_from_bundle_warmup(bundle, warmup_cutoff_date=WARMUP_CUTOFF_DATE)
                phi_cal_by_mkt[mkt] = phi_mkt
                phi_used_mkt = (
                    float(phi_mkt.get("global_phi", DEFAULT_PHI_SYNTHETIC))
                    if int(phi_mkt.get("n_obs", 0)) > 0
                    else phi_used
                )
                legacy_present_mkt = tuple(
                    w4_att.get("szse344_present_cols", ())
                    if mkt == "XSHE"
                    else w4_att.get("sse340_present_cols", ())
                )
                eff_sampler.set_phase("fold_fit")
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
                    phi_val=phi_used_mkt,
                    exec_cost_phi_table=exec_cost_phi_table,
                    intraday_1m_series=intraday_1m_series,
                    max_core_rows=max_core_rows,
                    max_val_rows=max_val_rows,
                    max_test_rows=max_test_rows,
                    max_signals_per_fold=max_signals_per_fold,
                    x_shm_spec=mkt_x_spec,
                    s3=s3,
                    catalog=panel_catalog,
                    regime_mode=regime_mode,
                    enable_market_drift_head=enable_market_drift_head,
                    max_entry_notional_rmb=max_entry_notional_rmb,
                    legacy_present_cols=legacy_present_mkt,
                )
                if run_physics_probes:
                    exp_leg_cnt = (
                        m_res["min_active_opening_legacy_cols"]
                        if (
                            str(regime_mode).strip().lower() in ("opening_anchor_only", "dual_specialist")
                            and m_res.get("min_active_opening_legacy_cols") is not None
                        )
                        else None
                    )
                    physics_probes_by_mkt[mkt] = assert_financial_physics_invariants(
                        market=mkt,
                        regime_mode=regime_mode,
                        feature_names=bundle.feature_names,
                        total_rows=int(m_res["total_panel_rows"]),
                        locked_rows=int(m_res["locked_panel_rows"]),
                        phi_calibration=phi_mkt,
                        signals_by_fold=m_res["signals_total_by_fold"],
                        buy_count=int(m_res["buy_signals_count"]),
                        sell_count=int(m_res["sell_signals_count"]),
                        preds_bp=m_res["pred_lcb_samples_bp"],
                        prior_vol_iqr_bp=float(m_res["prior_vol_iqr_bp"]),
                        km_prior_by_stratum_bp=(m_res["km_audit"] or {}).get("mean_km_prior_by_stratum_bp"),
                        km_counts_by_stratum=(m_res["km_audit"] or {}).get("max_mature_locked_counts_by_stratum"),
                        explicit_legacy_col_count=exp_leg_cnt,
                        allow_synthetic_phi_fallback=allow_synthetic_phi_fallback,
                        allow_formal_trial_ledger_burn=allow_formal_trial_ledger_burn,
                        bidirectional=True,
                        check_zero_fold_and_side=True,
                    )
                fit_s_by_mkt[mkt] = m_res["fit_seconds"]
                train_rows_by_mkt[mkt] = m_res["train_rows"]
                signals_by_fold_by_mkt[mkt] = m_res["signals_by_fold_start"]
                mkt_drift_audit_by_mkt[mkt] = m_res["mkt_drift_audit"]
                fold_audits.extend(m_res["fold_audits"])
                pkl_paths.extend(m_res["pkl_paths"])
                total_ds_reused += int(m_res["dataset_reused_total"])
                all_signals.extend(m_res["signals"])
                marg_cap_all.extend(m_res["marginal_cap_samples"])
                km_audits_by_mkt[mkt] = m_res["km_audit"]
                stop_telemetry_by_mkt[mkt] = m_res["stop_and_q_telemetry"]
                all_intraday_panel_quotes.update(m_res.get("intraday_panel_quotes") or {})
                _merge_market_dicts(all_daily_corp_actions, m_res.get("daily_corp_actions") or {})
                _merge_market_dicts(all_pit_lim_up, m_res.get("limit_up") or {})
                _merge_market_dicts(all_pit_lim_dn, m_res.get("limit_down") or {})
                eff_sampler.sample(f"{mkt}_post_fit")
                del bundle, m_res
            finally:
                if mkt_x_shm is not None:
                    mkt_x_shm.close_and_unlink_all()
                gc.collect()
                _malloc_trim_os()

        eff_sampler.set_phase("ledger_curves")
        t_led0 = time.monotonic()
        if all_pit_lim_up and all_pit_lim_dn:
            lim_up_all = {d: dict(all_pit_lim_up.get(d, {})) for d in eval_dates}
            lim_dn_all = {d: dict(all_pit_lim_dn.get(d, {})) for d in eval_dates}
        else:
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
            intraday_panel_quotes=all_intraday_panel_quotes,
            daily_corp_actions=all_daily_corp_actions,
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

        phi_total_n = sum(int(v.get("n_obs", 0)) for v in phi_cal_by_mkt.values())
        if phi_total_n > 0:
            weighted_phi = sum(
                float(v.get("global_phi", DEFAULT_PHI_SYNTHETIC)) * int(v.get("n_obs", 0))
                for v in phi_cal_by_mkt.values()
                if int(v.get("n_obs", 0)) > 0
            ) / float(phi_total_n)
            phi_cal: dict[str, Any] = {
                "source": "warmup_bundle_d10_retention_ratio",
                "n_obs": int(phi_total_n),
                "global_phi": float(weighted_phi),
                "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
                "by_market": phi_cal_by_mkt,
            }
        else:
            phi_cal = calibrate_phi_by_signal_tercile(
                dates=eval_dates,
                signal_strength=[float(s.net_edge_lcb_bp) for s in all_signals] or [1.0, 2.0, 3.0],
                depth_retention_ratio=None,
                warmup_cutoff_date=WARMUP_CUTOFF_DATE,
            )
            phi_cal["by_market"] = phi_cal_by_mkt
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
            "bellman_escape_count": sum(int(v.get("bellman_escape_count", 0)) for v in stop_telemetry_by_mkt.values()),
            "defensive_wakeup_escape_count": sum(int(v.get("defensive_wakeup_escape_count", 0)) for v in stop_telemetry_by_mkt.values()),
            "defensive_only_entry_blocked": sum(int(v.get("defensive_only_entry_blocked", 0)) for v in stop_telemetry_by_mkt.values()),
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

    finally:
        if own_sampler:
            eff_sampler.stop()

    cg_stat_out = eff_sampler.summary()
    cg_stat_out["structural_ledger_ctx_bytes"] = estimate_ledger_shared_ctx_bytes(
        all_signals, all_intraday_panel_quotes, matrix_workers=8,
    )
    cg_stat_out["gate_eval_days"] = len(eval_dates)
    cg_stat_out["full_oof_days"] = 308
    cg_stat_out["signal_sets_k"] = 3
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
        "signals_by_fold_start": signals_by_fold_by_mkt,
        "mkt_drift_audit": mkt_drift_audit_by_mkt,
        "all_signals": all_signals,
        "all_close_marks": all_close_marks,
        "all_turnover_3m": all_turnover_3m,
        "all_vol_bp": all_vol_bp,
        "all_depth_rmb": all_depth_rmb,
        "all_code_market": all_code_market,
        "all_code_boards": all_code_boards,
        "all_code_beta20": all_code_beta20,
        "all_intraday_panel_quotes": all_intraday_panel_quotes,
        "all_daily_corp_actions": all_daily_corp_actions,
        "all_pit_limit_up": all_pit_lim_up,
        "all_pit_limit_down": all_pit_lim_dn,
        "w4_p14_summary": p14_summary,
        "dataset_reused_total": int(total_ds_reused),
        "checkpoint_manifest": ckpt_manifest,
        "checkpoint_verify": ckpt_verify,
        "checkpoint_corrupt_rejected": corrupt_rejected,
        "phi_calibration": phi_cal,
        "financial_physics_probes": physics_probes_by_mkt,
        "regime_mode": str(regime_mode),
        "enable_market_drift_head": bool(enable_market_drift_head),
        "stopping_smoke": stop_smoke,
        "replacement_smoke": rep_smoke,
        "w4_p15_stress_suite": stress_res,
        "ledger_summary": l_sum,
        "w4_p19_telemetry": w4_p19_telemetry,
        "cgroup_memory_stat": cg_stat_out,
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
        daily_futures_limit_states=ctx.get("daily_futures_limit_states"),
        target_ticket_rmb=None,
        min_notional_mode="continuous_q_star",
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=float(ctx["switch_hysteresis_rmb"]),
        enable_w4_waterfilling_q_star=True,
        intraday_panel_quotes=ctx.get("intraday_panel_quotes"),
        daily_corp_actions=ctx.get("daily_corp_actions"),
        monthly_pit_rebalance=bool(ctx.get("monthly_pit_rebalance", False)),
        monthly_target_weights_by_date=ctx.get("monthly_target_weights_by_date"),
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
    daily_futures_limit_states: Mapping[str, Mapping[str, Mapping[str, bool]]] | None = None,
    switch_hysteresis_rmb: float,
    candidates_rmb: Sequence[float] = DEFAULT_DEADBAND_CANDIDATES_RMB,
    max_workers: int = 1,
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
    daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    monthly_pit_rebalance: bool = False,
    monthly_slice_weights_by_date: Mapping[str, Mapping[str, Mapping[str, float]]] | None = None,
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
        "daily_futures_limit_states": daily_futures_limit_states,
        "switch_hysteresis_rmb": float(switch_hysteresis_rmb),
        "intraday_panel_quotes": intraday_panel_quotes,
        "daily_corp_actions": daily_corp_actions,
        "monthly_pit_rebalance": bool(monthly_pit_rebalance),
        "monthly_target_weights_by_date": (
            {d_k: w_m[s_name] for d_k, w_m in monthly_slice_weights_by_date.items() if s_name in w_m}
            if monthly_slice_weights_by_date
            else None
        ),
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


def _build_signal_bundle_row_lookup(
    signals: Sequence[CandidateSignal],
    bundle: Any,
    *,
    label: str = "W4-P16",
) -> dict[tuple[int, int, int], int]:
    d_to_i = {str(d): i for i, d in enumerate(bundle.dates)}
    c_to_i = {str(c): i for i, c in enumerate(bundle.codes_vocab)}
    need_keys: set[tuple[int, int, int]] = set()
    for sig in signals:
        di = d_to_i.get(str(sig.date))
        ci = c_to_i.get(str(sig.code))
        if di is None or ci is None:
            raise KeyError(f"{label} 原始盘口查表缺失 (date={sig.date}, code={sig.code})")
        need_keys.add((int(di), int(ci), int(sig.decision_at_ns)))
    if not need_keys:
        return {}
    need_dc = sorted({(k[0], k[1]) for k in need_keys})
    n_c = max(1, len(bundle.codes_vocab))
    need_dc_arr = np.asarray([di * n_c + ci for di, ci in need_dc], dtype=np.int64)
    b_day = bundle.day_idx.astype(np.int64, copy=False)
    b_cid = bundle.code_id.astype(np.int64, copy=False)
    b_dec = bundle.decision_at_ns.astype(np.int64, copy=False)
    dc_all = b_day * n_c + b_cid
    hit_pos = np.flatnonzero(np.isin(dc_all, need_dc_arr, assume_unique=False))
    row_lookup: dict[tuple[int, int, int], int] = {}
    for ri in hit_pos.tolist():
        key = (int(b_day[ri]), int(b_cid[ri]), int(b_dec[ri]))
        if key in need_keys and key not in row_lookup:
            row_lookup[key] = ri
    return row_lookup


def _apply_w4_p16_xshg_ruler_to_wave3_signals(
    w3_signals: Sequence[CandidateSignal],
    *,
    bundle: Any,
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    r7_mb: Mapping[str, Mapping[str, Any]],
) -> list[CandidateSignal]:
    """将冻结波次 3 60m 信号流中的沪市入场价按 bundle 原始盘口重算为 W4-P16 保守事后时延尺（严禁反推重扣滑点）。"""
    sh_sigs = [s for s in w3_signals if s.market == "XSHG"]
    if not sh_sigs:
        return list(w3_signals)
    d_to_i = {str(d): i for i, d in enumerate(bundle.dates)}
    c_to_i = {str(c): i for i, c in enumerate(bundle.codes_vocab)}
    row_lookup = _build_signal_bundle_row_lookup(sh_sigs, bundle, label="W4-P16")

    out: list[CandidateSignal] = []
    for sig in w3_signals:
        if sig.market != "XSHG":
            out.append(sig)
            continue
        key = (int(d_to_i[str(sig.date)]), int(c_to_i[str(sig.code)]), int(sig.decision_at_ns))
        ri = row_lookup.get(key)
        if ri is None:
            raise KeyError(f"W4-P16 原始盘口查表缺失 (date={sig.date}, code={sig.code}, decision_at_ns={sig.decision_at_ns})")
        pb = float(bundle.pre_bid1[ri])
        pa_q = float(bundle.pre_ask1[ri])
        v1m = float(bundle.entry_1m_vwap[ri])
        if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
            raise ValueError(f"W4-P16 原始盘口价非法: (date={sig.date}, code={sig.code}, pb={pb}, pa={pa_q})")
        ref_px = 0.5 * (pb + pa_q)
        lu = float(daily_limit_ups.get(sig.date, {}).get(sig.code, ref_px * (1.20 if sig.board in ("688", "300") else 1.10)))
        ld = float(daily_limit_downs.get(sig.date, {}).get(sig.code, ref_px * (0.80 if sig.board in ("688", "300") else 0.90)))
        new_in_px, _ = compute_xshg_conservative_entry_px(
            board=sig.board, side=sig.side, pre_bid1=pb, pre_ask1=pa_q,
            entry_1m_vwap=(v1m if (math.isfinite(v1m) and v1m > 0.0) else 0.0),
            limit_down_px=ld, limit_up_px=lu, r7_by_market_board=r7_mb,
        )
        eff_in_px = float(min(lu, max(ld, new_in_px)))
        d_sig = asdict(sig)
        d_sig["entry_exec_px"] = eff_in_px
        out.append(CandidateSignal(**d_sig))
    return out


def _apply_w4_matched_entry_exit_ruler_to_wave3_signals(
    w3_signals: Sequence[CandidateSignal],
    *,
    bundle: Any,
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    r7_mb: Mapping[str, Mapping[str, Any]],
    book_model: BookSliceImpactModel | None,
    phi_val: float = DEFAULT_PHI_SYNTHETIC,
    target_ticket_rmb: float = 30_000.0,
) -> list[CandidateSignal]:
    """O2.3：将冻结波次 3 30k 信号同时对齐至 W4-P16 沪市入场 + 快照 bid1/ask1 ± max(0, I_exit(30k/phi) - half_spread) 平仓尺。"""
    if not w3_signals:
        return []
    d_to_i = {str(d): i for i, d in enumerate(bundle.dates)}
    c_to_i = {str(c): i for i, c in enumerate(bundle.codes_vocab)}
    row_lookup = _build_signal_bundle_row_lookup(w3_signals, bundle, label="W3-W4-Matched")
    eff_phi = max(0.05, min(1.0, float(phi_val)))
    eff_q_rmb = float(target_ticket_rmb)

    out: list[CandidateSignal] = []
    for sig in w3_signals:
        key = (int(d_to_i[str(sig.date)]), int(c_to_i[str(sig.code)]), int(sig.decision_at_ns))
        ri = row_lookup.get(key)
        if ri is None:
            raise KeyError(
                f"W3-W4-Matched 原始盘口查表缺失 (date={sig.date}, code={sig.code}, decision_at_ns={sig.decision_at_ns})"
            )
        pb = float(bundle.pre_bid1[ri])
        pa_q = float(bundle.pre_ask1[ri])
        if not (math.isfinite(pb) and math.isfinite(pa_q) and pb > 0.0 and pa_q > 0.0):
            raise ValueError(f"W3-W4-Matched 原始盘口价非法: (date={sig.date}, code={sig.code}, pb={pb}, pa={pa_q})")
        ref_px = 0.5 * (pb + pa_q)
        lu = float(daily_limit_ups.get(sig.date, {}).get(sig.code, ref_px * (1.20 if sig.board in ("688", "300") else 1.10)))
        ld = float(daily_limit_downs.get(sig.date, {}).get(sig.code, ref_px * (0.80 if sig.board in ("688", "300") else 0.90)))
        native_pool = "other" if sig.pool_slice == "NON_INDEX_LIQUID" else str(sig.pool_slice).lower()
        ent_curve = extract_book_impact_curve(
            book_model, market=sig.market, board=sig.board, native_pool=native_pool,
            clock_ns=int(sig.decision_at_ns), side=sig.side, ref_price=ref_px, slice_name=sig.pool_slice,
        )
        ex_curve = extract_book_impact_curve(
            book_model, market=sig.market, board=sig.board, native_pool=native_pool,
            clock_ns=int(sig.exit_at_ns), side=("sell" if sig.side == "buy" else "buy"),
            ref_price=ref_px, slice_name=sig.pool_slice,
        )

        # 入场对齐：沪市走 W4-P16 + 相对 30k 曲线差，深市走 q=30k/phi 缩放 sweep
        if sig.market == "XSHG":
            v1m = float(bundle.entry_1m_vwap[ri])
            base_in_px, _ = compute_xshg_conservative_entry_px(
                board=sig.board, side=sig.side, pre_bid1=pb, pre_ask1=pa_q,
                entry_1m_vwap=(v1m if (math.isfinite(v1m) and v1m > 0.0) else 0.0),
                limit_down_px=ld, limit_up_px=lu, r7_by_market_board=r7_mb,
            )
            sh_extra = max(
                0.0,
                _extra_book_impact_bp(ent_curve, eff_q_rmb / eff_phi)
                - _extra_book_impact_bp(ent_curve, 30_000.0),
            )
            in_px = (base_in_px * (1.0 + sh_extra * 1e-4)) if sig.side == "buy" else (base_in_px * (1.0 - sh_extra * 1e-4))
            eff_in_px = float(min(lu, max(ld, in_px)))
        else:
            en_b = float(bundle.entry_next_snap_bid1[ri])
            en_a = float(bundle.entry_next_snap_ask1[ri])
            if math.isfinite(en_b) and math.isfinite(en_a) and en_b > 0.0 and en_a > 0.0:
                ex_s = float(bundle.entry_buy_sweep_extra_bp[ri] if sig.side == "buy" else bundle.entry_sell_sweep_extra_bp[ri])
                ex_s = max(0.0, ex_s) if math.isfinite(ex_s) else 0.0
                scale_30k = _compute_xshe_q_sweep_scale(ent_curve, eff_q_rmb, eff_phi)
                in_px = (en_a * (1.0 + ex_s * scale_30k * 1e-4)) if sig.side == "buy" else (en_b * (1.0 - ex_s * scale_30k * 1e-4))
                eff_in_px = float(min(lu, max(ld, in_px)))
            else:
                eff_in_px = float(sig.entry_exec_px if sig.entry_exec_px is not None else ref_px)

        # 平仓对齐：快照顶档 bid1/ask1 ± max(0, I_exit(30k/phi) - half_spread)
        src_k = "session" if (sig.market == "XSHG" and sig.horizon_tag == "session_end") else sig.horizon_tag
        eff_ex_px = float(sig.exit_exec_px if sig.exit_exec_px is not None else ref_px)
        if src_k in bundle.exit_data_by_horizon:
            hd = bundle.exit_data_by_horizon[src_k]
            ex_raw = float(hd["bid1"][ri] if sig.side == "buy" else hd["ask1"][ri])
            if math.isfinite(ex_raw) and ex_raw > 0.0:
                ex_extra_bp = _extra_book_impact_bp(ex_curve, eff_q_rmb / eff_phi)
                ex_px = (
                    ex_raw * (1.0 - ex_extra_bp * 1e-4)
                    if sig.side == "buy"
                    else ex_raw * (1.0 + ex_extra_bp * 1e-4)
                )
                eff_ex_px = max(0.01, float(min(lu, max(ld, ex_px))))

        d_sig = asdict(sig)
        d_sig["entry_exec_px"] = eff_in_px
        d_sig["exit_exec_px"] = eff_ex_px
        d_sig["exit_ref_price"] = eff_ex_px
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
    daily_futures_limit_states: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    switch_hysteresis_rmb: float = 50.0,
    enable_w4_rmb_replacement: bool = True,
    target_ticket_rmb: float | None = None,
    min_notional_mode: str = "continuous_q_star",
    intraday_panel_quotes: Mapping[tuple[str, str], Mapping[str, np.ndarray]] | None = None,
    daily_corp_actions: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    monthly_pit_rebalance: bool = False,
    monthly_target_weights_by_date: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[str, Any]:
    """单市场（XSHE 或 XSHG）独立 308d OOF HAC，供 TrialLedger 原子递增（8->9, 3->4）及基线对照。"""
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
        daily_futures_limit_states=daily_futures_limit_states,
        target_ticket_rmb=target_ticket_rmb,
        min_notional_mode=min_notional_mode,
        strict_audit_each_day=True,
        enable_w4_rmb_replacement=bool(enable_w4_rmb_replacement),
        w4_switch_hysteresis_rmb=switch_hysteresis_rmb,
        intraday_panel_quotes=intraday_panel_quotes,
        daily_corp_actions=daily_corp_actions,
        monthly_pit_rebalance=bool(monthly_pit_rebalance),
        monthly_target_weights_by_date=monthly_target_weights_by_date,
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


def _compare_w3_warmup_curves(
    got_curves: Mapping[str, Any],
    ref_curves: Mapping[str, Any],
) -> dict[str, Any]:
    """O3.1：逐切片逐点对拍波次 3 117 日预热资金曲线与锁定拐点。"""
    max_pure_diff = 0.0
    max_cb_diff = 0.0
    max_cons_err = float(got_curves.get("max_conservation_err_rmb", 0.0))
    filled_mismatches = 0
    knee_mismatches = 0
    points_checked_a = 0
    points_checked_b = 0
    per_slice: dict[str, Any] = {}

    slices = list(ref_curves.get("slices") or ())
    ref_ca = ref_curves.get("curve_a_futures_substitution") or {}
    got_ca = got_curves.get("curve_a_futures_substitution") or {}
    ref_cb = ref_curves.get("curve_b_margin_intraday_credit") or {}
    got_cb = got_curves.get("curve_b_margin_intraday_credit") or {}
    ref_knees = ref_curves.get("locked_oof_knees_by_slice") or {}
    got_knees = got_curves.get("locked_oof_knees_by_slice") or {}

    for sl in slices:
        s_pure_d = 0.0
        s_cb_d = 0.0
        s_fm = 0
        ra_pts = {round(float(p["f_fut"]), 6): p for p in (ref_ca.get(sl, {}).get("points") or ())}
        ga_pts = {round(float(p["f_fut"]), 6): p for p in (got_ca.get(sl, {}).get("points") or ())}
        if set(ra_pts) != set(ga_pts):
            s_fm += abs(len(ra_pts) - len(ga_pts)) + len(set(ra_pts) ^ set(ga_pts))
        for k_f, rp in ra_pts.items():
            gp = ga_pts.get(k_f)
            if gp is None:
                continue
            points_checked_a += 1
            dp = abs(float(gp["pure_t0_net_bp"]) - float(rp["pure_t0_net_bp"]))
            s_pure_d = max(s_pure_d, dp)
            max_pure_diff = max(max_pure_diff, dp)
            max_cons_err = max(max_cons_err, float(gp.get("max_conservation_err_rmb", 0.0)))
            if int(gp.get("filled_entries", -1)) != int(rp.get("filled_entries", -2)):
                s_fm += 1

        rb_pts = {round(float(p["intraday_margin_credit_rmb"]), 2): p for p in (ref_cb.get(sl, {}).get("points") or ())}
        gb_pts = {round(float(p["intraday_margin_credit_rmb"]), 2): p for p in (got_cb.get(sl, {}).get("points") or ())}
        if set(rb_pts) != set(gb_pts):
            s_fm += abs(len(rb_pts) - len(gb_pts)) + len(set(rb_pts) ^ set(gb_pts))
        for k_c, rp in rb_pts.items():
            gp = gb_pts.get(k_c)
            if gp is None:
                continue
            points_checked_b += 1
            dp = abs(float(gp["pure_t0_net_bp"]) - float(rp["pure_t0_net_bp"]))
            dc = abs(float(gp.get("net_after_interest_bp", 0.0)) - float(rp.get("net_after_interest_bp", 0.0)))
            s_pure_d = max(s_pure_d, dp)
            s_cb_d = max(s_cb_d, dc)
            max_pure_diff = max(max_pure_diff, dp)
            max_cb_diff = max(max_cb_diff, dc)
            max_cons_err = max(max_cons_err, float(gp.get("max_conservation_err_rmb", 0.0)))
            if int(gp.get("filled_entries", -1)) != int(rp.get("filled_entries", -2)):
                s_fm += 1

        rk = ref_knees.get(sl) or {}
        gk = got_knees.get(sl) or {}
        k_bad = (
            abs(float(gk.get("f_fut_star", -1.0)) - float(rk.get("f_fut_star", -2.0))) > 1e-9
            or abs(float(gk.get("credit_star_rmb", -1.0)) - float(rk.get("credit_star_rmb", -2.0))) > 1e-3
            or abs(float(gk.get("spot_ratio_star", -1.0)) - float(rk.get("spot_ratio_star", -2.0))) > 1e-9
        )
        if k_bad:
            knee_mismatches += 1
        filled_mismatches += s_fm
        per_slice[sl] = {
            "max_abs_pure_t0_bp_diff": float(s_pure_d),
            "max_abs_curve_b_bp_diff": float(s_cb_d),
            "filled_entries_mismatches": int(s_fm),
            "knee_matched": bool(not k_bad),
        }

    passed = bool(
        points_checked_a > 0
        and points_checked_b > 0
        and max_pure_diff < 1e-4
        and max_cb_diff < 1e-4
        and max_cons_err < EQUITY_CONSERVATION_TOL_RMB
        and filled_mismatches == 0
        and knee_mismatches == 0
    )
    return {
        "passed": passed,
        "points_checked_curve_a": int(points_checked_a),
        "points_checked_curve_b": int(points_checked_b),
        "max_abs_pure_t0_bp_diff": float(max_pure_diff),
        "max_abs_curve_b_bp_diff": float(max_cb_diff),
        "max_conservation_err_rmb": float(max_cons_err),
        "filled_entries_mismatches": int(filled_mismatches),
        "knee_mismatches": int(knee_mismatches),
        "per_slice": per_slice,
    }


def _execute_phase_a_w3_warmup_parity(
    *,
    inputs_dir: Path,
    out_dir: Path,
    warmup_all: Sequence[str],
    w3_adm: Mapping[str, Sequence[str]],
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    eff_w: int,
    eff_tpw: int,
    git_revision: str,
    t0: float,
) -> dict[str, Any]:
    """O3.1：0 OOF 校验当前 HEAD 的账簿与信号生成在波次 3 117d 预热基准上的一致性（< 1e-4 bp / < 1e-7 RMB）。"""
    if not warmup_all or max(warmup_all) > WARMUP_CUTOFF_DATE or len(warmup_all) != 117:
        raise CausalLeakageError(
            f"phase-a-w3-warmup-parity 仅允许 117 个预热日 (<= {WARMUP_CUTOFF_DATE})，实得 {len(warmup_all)}"
        )
    ref_p = inputs_dir / "real_warmup117d_capital_curves.json"
    if not ref_p.is_file():
        raise FileNotFoundError(f"缺少波次 3 117d 预热基准文件: {ref_p}")
    ref_doc = json.loads(ref_p.read_text(encoding="utf-8"))
    if (
        ref_doc.get("data_source") != "wenjie_real_warmup_117d"
        or int(ref_doc.get("n_days", -1)) != 117
        or int(ref_doc.get("oof_days_touched", -1)) != 0
        or not ref_doc.get("passed", False)
    ):
        raise ValueError("real_warmup117d_capital_curves.json 未通过 117 日预热防火墙校验")

    unlock_map, _ = load_authoritative_unlock_manifest(
        inputs_dir / "column_unlock_manifest.json",
        expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
    )
    registry = build_authoritative_plugin_registry(unlock_map, strict=True)
    book_entry_model = LegacyV2FlatTakerCostModel.from_book_json_path(inputs_dir / "book.json")
    cost_adapter = TrackBConditionalCostAdapter.from_calibration_json(
        inputs_dir / "asymmetric_exec_cost_table_warmup117d.json",
        entry_cost_model=book_entry_model,
        enforce_warmup_firewall=True,
        warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )
    panel_catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
    pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
    fut_bundle = load_dominant_futures_and_intraday(
        s3=s3, catalog=catalog, cache_dir=out_dir / "cache_w3_parity", dates=warmup_all, max_date=WARMUP_CUTOFF_DATE,
    )
    fold_starts = _biweekly_warmup_fold_starts(warmup_all, seed_days=25, step_days=10)
    eval_set = set(warmup_all)

    all_w3_sigs: list[CandidateSignal] = []
    close_marks: dict[str, dict[str, float]] = {}
    turnover_3m: dict[str, dict[str, float]] = {}
    vol_bp: dict[str, dict[str, float]] = {}
    depth_rmb: dict[str, dict[str, float]] = {}
    code_market_map: dict[str, str] = {}
    code_board_map: dict[str, str] = {}
    code_beta20_map: dict[str, float] = {}
    sig_counts_by_mkt: dict[str, int] = {}

    for mkt in ("XSHE", "XSHG"):
        mkt_x_shm: _SharedArrayPool | None = _SharedArrayPool() if int(eff_w) > 1 else None
        try:
            bundle = load_market_panel_compact(
                market=mkt,
                dates=warmup_all,
                admitted_track_a_cols=w3_adm[mkt],
                registry=registry,
                s3=s3,
                catalog=panel_catalog,
                horizons=("60m",),
                prefetch_workers=min(4, max(1, eff_w)),
                spot_check_minute_align=False,
                x_shm_pool=mkt_x_shm,
                x_reserve_extra_cols=0,
                snap_prefix_override=(S3_XSHE_SNAP_V2 if mkt == "XSHE" else S3_XSHG_SNAP_V1),
                cap_depth_proxy_at_400k=True,
            )
            mkt_x_spec = mkt_x_shm.specs.get("X") if mkt_x_shm is not None else None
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
                dates=warmup_all,
                combined_close_marks=bundle.daily_close_marks,
                code_meta={c: {"board": code_board_map[c]} for c in bundle.codes_vocab},
            )
            sigs_m, _s_aud = generate_market_signals_for_schedule(
                bundle=bundle,
                horizon="60m",
                fold_first_dates=fold_starts,
                eval_dates_filter=eval_set,
                phase1_warmup_only=True,
                registry=registry,
                cost_adapter=cost_adapter,
                book_entry_model=book_entry_model,
                pit_members=pit_members,
                intraday_1m_series=fut_bundle["intraday_1m_series"],
                combined_close_marks=bundle.daily_close_marks,
                daily_limit_ups=tmp_lu,
                daily_limit_downs=tmp_ld,
                target_ticket_rmb=30_000.0,
                workers=eff_w,
                threads_per_worker=eff_tpw,
                loco_max_core_rows=WAVE3_FROZEN_LOCO_MAX_CORE_ROWS,
                loco_max_val_rows=WAVE3_FROZEN_LOCO_MAX_VAL_ROWS,
                x_shm_spec=mkt_x_spec,
                seed=20261223,
            )
            sig_counts_by_mkt[mkt] = len(sigs_m)
            all_w3_sigs.extend(sigs_m)
            del bundle, tmp_lu, tmp_ld
        finally:
            if mkt_x_shm is not None:
                mkt_x_shm.close_and_unlink_all()
            gc.collect()
            _malloc_trim_os()

    code_meta, slice_weights, daily_lu, daily_ld = _build_universe_and_reference(
        all_dates=warmup_all,
        eval_first_date=warmup_all[0],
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
        dates=warmup_all, combined_close_marks=close_marks, pit_members=pit_members,
    )
    got_curves = scan_warmup_capital_curves(
        dates=warmup_all,
        universe=code_meta,
        slice_weights=slice_weights,
        signals=all_w3_sigs,
        daily_close_marks=close_marks,
        daily_limit_ups=daily_lu,
        daily_limit_downs=daily_ld,
        daily_futures_marks=fut_bundle["daily_futures_marks"],
        daily_spot_index_marks=spot_idx_marks,
        slices=tuple(ref_doc.get("slices", MANDATORY_PORTFOLIO_SLICES)),
        target_ticket_rmb=30_000.0,
        min_notional_mode="sliced_20k_30k",
        data_source="wenjie_real_warmup_117d",
        require_real_117d_warmup=True,
        curve_b_objective="net_after_interest_bp",
        enable_w4_rmb_replacement=False,
        max_workers=min(12, eff_w * eff_tpw),
    )
    cmp_res = _compare_w3_warmup_curves(got_curves, ref_doc)
    receipt: dict[str, Any] = {
        "schema": "t0fp.wave4.phase_a_w3_warmup_parity_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "stage": "phase-a-w3-warmup-parity",
        "oof_days_touched": 0,
        "database_queries": 0,
        "s3fs_used": False,
        "n_days": len(warmup_all),
        "max_warmup_date": warmup_all[-1],
        "reference_curves_sha256": file_sha256(ref_p),
        "fold_starts": fold_starts,
        "workers": eff_w,
        "threads_per_worker": eff_tpw,
        "ref_total_signals_60m": int(ref_doc.get("total_signals_60m_emitted", -1)),
        "got_total_signals_60m": len(all_w3_sigs),
        "got_signals_by_market": sig_counts_by_mkt,
        "tolerance_bp": 1e-4,
        "tolerance_conservation_rmb": float(EQUITY_CONSERVATION_TOL_RMB),
        "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
        "data_boundary_disclosures": _build_data_boundary_disclosures(fold_starts),
        **cmp_res,
        "wall_seconds": round(time.monotonic() - t0, 3),
        "peak_rss_gib": round(_peak_rss_gib(), 3),
    }
    _write_clean_json(out_dir / "wenjie_w4_phase_a_w3_warmup_parity_receipt.json", receipt)
    return receipt


def _merge_pit_limits_with_fallback(
    pit_map: Mapping[str, Mapping[str, float]] | None,
    fallback_map: Mapping[str, Mapping[str, float]],
) -> dict[str, dict[str, float]]:
    """优先使用权威 PIT 涨跌停价，缺失日期/代码回退参考映射（仅限波次 4 路径）。"""
    out: dict[str, dict[str, float]] = {str(d): {str(c): float(v) for c, v in m.items()} for d, m in fallback_map.items()}
    if pit_map:
        for d, m in pit_map.items():
            dst = out.setdefault(str(d), {})
            for c, v in m.items():
                dst[str(c)] = float(v)
    return out


def _extract_physical_metrics_for_gate(
    mat_w4_arms: Mapping[str, Mapping[str, Any]],
    mat_w3_matched_arms: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """从 mat_w4 优选可部署臂及同尺基线提取 Gate G2 v3 四项物理短板与改善/恶化判定字段。"""
    dep_keys = [k for k in sorted(mat_w4_arms) if not _is_non_selecting_diagnostic_arm(k)]
    if not dep_keys:
        return {}
    csi_keys = [k for k in dep_keys if k.startswith("CSI1800__")]
    pool = csi_keys if csi_keys else dep_keys
    best_k = max(
        pool,
        key=lambda k: float(np.mean(mat_w4_arms[k]["daily_pure_t0_net_bp"])) if mat_w4_arms[k].get("daily_pure_t0_net_bp") else -1e9,
    )
    sm = mat_w4_arms[best_k].get("summary") or {}
    filled_entries = int(sm.get("filled_entries", 0))
    filled_exits = int(sm.get("filled_exits", 0))
    f5_locked = int(sm.get("f5_locked_events", 0))
    total_notional = float(sm.get("total_notional_rmb", 0.0))
    pure_pnl = float(sm.get("pure_t0_net_pnl_rmb", 0.0))
    stock_fees = float(sm.get("cum_stock_fees_rmb", 0.0))
    half_notional = (0.5 * total_notional) if total_notional > 0.0 else 0.0
    pre_fee_gross_bp = ((pure_pnl + stock_fees) / half_notional * 1e4) if (filled_entries > 0 and half_notional > 0.0) else None
    avg_fee_bp = (stock_fees / half_notional * 1e4) if (filled_entries > 0 and half_notional > 0.0) else None
    f5_share = (float(f5_locked) / float(filled_entries)) if filled_entries > 0 else None
    inv_insuff_rate = float(sm.get("sellable_inventory_insufficiency_rate", 0.0))

    w3_f5_share: float | None = None
    w3_inv_insuff_rate: float | None = None
    f5_improved: bool | None = None
    inv_improved: bool | None = None
    core_improved: bool | None = None
    core_worsened = False
    if mat_w3_matched_arms and best_k in mat_w3_matched_arms:
        w3_sm = mat_w3_matched_arms[best_k].get("summary") or {}
        w3_entries = int(w3_sm.get("filled_entries", 0))
        w3_f5_locked = int(w3_sm.get("f5_locked_events", 0))
        w3_f5_share = (float(w3_f5_locked) / float(w3_entries)) if w3_entries > 0 else None
        if w3_sm.get("sellable_inventory_insufficiency_rate") is not None:
            w3_inv_insuff_rate = float(w3_sm["sellable_inventory_insufficiency_rate"])
        if f5_share is not None and w3_f5_share is not None:
            f5_improved = bool(f5_share < w3_f5_share)
        if w3_inv_insuff_rate is not None:
            inv_improved = bool(inv_insuff_rate < w3_inv_insuff_rate)
        if f5_improved is not None or inv_improved is not None:
            core_improved = bool(f5_improved is True or inv_improved is True)
        f5_worsened = bool(f5_share is not None and w3_f5_share is not None and f5_share > w3_f5_share + 0.02)
        inv_worsened = bool(w3_inv_insuff_rate is not None and inv_insuff_rate > w3_inv_insuff_rate + 0.05)
        core_worsened = bool(f5_worsened or inv_worsened)

    return {
        "source_arm": best_k,
        "filled_entries": filled_entries,
        "filled_exits": filled_exits,
        "pre_fee_gross_bp_per_trade": pre_fee_gross_bp,
        "avg_fee_bp_per_trade": avg_fee_bp,
        "f5_locked_events": f5_locked,
        "f5_tail_loss_share": f5_share,
        "w3_f5_tail_loss_share": w3_f5_share,
        "f5_improved_vs_baseline": f5_improved,
        "sellable_inventory_insufficiency_rate": inv_insuff_rate,
        "w3_sellable_inventory_insufficiency_rate": w3_inv_insuff_rate,
        "inventory_improved_vs_baseline": inv_improved,
        "core_physical_mechanism_improved": core_improved,
        "core_physical_mechanism_worsened": core_worsened,
        "inventory_insufficient_rejects": int(sm.get("inventory_insufficient_rejects", 0)),
        "cash_insufficient_rejects": int(sm.get("cash_insufficient_rejects", 0)),
        "daily_turnover_multiple": float(sm.get("daily_turnover_multiple", 0.0)),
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
    snap_prefix_by_market: Mapping[str, str] | None = None,
    step4b_deps: Mapping[str, Any] | None = None,
    step4b_phase: str = "all",
    step4b_markets: str = "all",
    include_w3_signals: bool = True,
    step4b_w3_markets: str = "all",
    local_s3_root: Path | None = None,
    allow_formal_trial_ledger_burn: bool = False,
) -> dict[str, Any]:
    """G5 + O3.2 + A4：受前置门与启动锁保护的波次 4 308 日联合 OOF 流水线（支持 all / signals-only / ledgers-only 双机拆分）。"""
    if step4b_phase not in ("all", "signals-only", "ledgers-only"):
        raise ValueError(f"非法 step4b_phase={step4b_phase!r}，仅支持 all / signals-only / ledgers-only")
    if step4b_markets not in ("all", "XSHE", "XSHG"):
        raise ValueError(f"非法 step4b_markets={step4b_markets!r}，仅支持 all / XSHE / XSHG")
    if step4b_w3_markets not in ("all", "XSHE", "XSHG"):
        raise ValueError(f"非法 step4b_w3_markets={step4b_w3_markets!r}，仅支持 all / XSHE / XSHG")
    # 前置门 1：显式终考授权
    if not authorize_step4b_exam:
        raise PermissionError(
            "Step 4.B 308d 联合 OOF 未获授权（缺少 --authorize-step4b-exam）；阶段 A 严禁运行 OOF"
        )
    if step4b_phase != "signals-only":
        assert_formal_trial_ledger_burn_guard(
            allow_formal_trial_ledger_burn=allow_formal_trial_ledger_burn,
            context="step4-b-joint-oof",
        )
    # 前置门 2：远端 watch_max_hours 合规下界（>= max(9.0h, 2 * 全链路外推工期)）
    if watch_max_hours is None:
        raise ValueError(f"Step 4.B watch_max_hours 必须 >= {MIN_STEP4B_WATCH_MAX_HOURS}")
    # 前置门 3：阶段 A 预热就绪回执 + 117 日预热拐点锁定文件
    ready_p = out_dir / "wenjie_w4_phase_a_readiness_receipt.json"
    curves_p = out_dir / WARMUP_CURVES_FILENAME
    manifest_p = out_dir / "wenjie_w4_merged_feature_manifest.json"
    if not ready_p.is_file():
        raise FileNotFoundError(f"Step 4.B 缺少阶段 A 预热就绪回执: {ready_p}")
    ready_doc = json.loads(ready_p.read_text(encoding="utf-8"))
    if not ready_doc.get("passed", False) or int(ready_doc.get("oof_days_touched", -1)) != 0:
        raise ValueError("阶段 A 预热就绪回执未通过验收")
    ready_sha_bind = file_sha256(ready_p)
    proj_doc = ready_doc.get("step4b_full_pipeline_projection") or {}
    proj_total_s = proj_doc.get("projected_total_step4b_seconds")
    validate_step4b_watch_max_hours(
        float(watch_max_hours),
        nonlinear_projected_seconds=(float(proj_total_s) if proj_total_s is not None else None),
        min_hours=MIN_STEP4B_WATCH_MAX_HOURS,
    )
    if not curves_p.is_file():
        raise FileNotFoundError(f"Step 4.B 缺少 117 日预热拐点锁定文件: {curves_p}")
    curves_doc = json.loads(curves_p.read_text(encoding="utf-8"))
    if (
        not curves_doc.get("passed", False)
        or int(curves_doc.get("oof_days_touched", -1)) != 0
        or int(curves_doc.get("n_days", -1)) != 117
    ):
        raise ValueError("117 日预热拐点锁定文件未通过防火墙校验")
    curves_sha_bind = file_sha256(curves_p)
    # 前置门 4：TrialLedger 尚未递增（确保唯一一次 308d OOF）
    tl_xshe_out = out_dir / "trial_ledger_xshe_wave4.json"
    tl_xshg_out = out_dir / "trial_ledger_xshg_wave4.json"
    if tl_xshe_out.exists() or tl_xshg_out.exists():
        raise RuntimeError("Step 4.B TrialLedger 输出已存在；波次 4 308 日联合 OOF 严禁重复运行！")
    unlock_p_v4 = out_dir / "v4_deterministic_unlock_receipt.json"
    if step4b_deps is None or unlock_p_v4.is_file():
        if not unlock_p_v4.is_file():
            raise FileNotFoundError(f"Step 4.B 真实运行缺少确定性解锁回执: {unlock_p_v4}")
        unlock_doc_v4 = json.loads(unlock_p_v4.read_text(encoding="utf-8"))
        if unlock_doc_v4.get("step4b_unlocked") is not True:
            raise PermissionError("v4_deterministic_unlock_receipt.json 未解锁 (step4b_unlocked != true)")
        u_rev = str(unlock_doc_v4.get("git_revision") or "")
        if not u_rev or u_rev == "unknown" or u_rev != str(git_revision):
            raise RuntimeError(
                f"v4_deterministic_unlock_receipt.json git_revision 不匹配当前 HEAD: {u_rev!r} != {git_revision!r}"
            )
    if step4b_deps is None:
        rr_rev_chk = str(ready_doc.get("git_revision") or "")
        if not rr_rev_chk or rr_rev_chk == "unknown" or rr_rev_chk != str(git_revision):
            raise RuntimeError(
                f"阶段 A 预热就绪回执 git_revision 不匹配当前 HEAD: {rr_rev_chk!r} != {git_revision!r}"
            )

    # 前置门 5：崩溃安全原子启动锁（同 git_revision 未落定可断点续跑，异版本或已落定严拒）
    lock_p = out_dir / STEP4B_START_LOCK_FILENAME
    lock_started_utc = datetime.now(timezone.utc).isoformat()
    if lock_p.is_file():
        existing_lock = json.loads(lock_p.read_text(encoding="utf-8"))
        if bool(existing_lock.get("finalized", False)):
            raise RuntimeError("Step 4.B 启动锁显示终考已落定；波次 4 308 日联合 OOF 严禁重复运行！")
        if str(existing_lock.get("git_revision")) != str(git_revision):
            raise RuntimeError(
                f"Step 4.B 启动锁 git_revision 不一致，严禁跨版本续跑: "
                f"{existing_lock.get('git_revision')} != {git_revision}"
            )
        lock_started_utc = str(existing_lock.get("started_at_utc") or lock_started_utc)
    else:
        _write_clean_json(
            lock_p,
            {
                "schema": "t0fp.wave4.step4b_start_lock.v1",
                "git_revision": str(git_revision),
                "started_at_utc": lock_started_utc,
                "finalized": False,
                "watch_max_hours": float(watch_max_hours),
                "oof_exam_initiated": True,
                "step4b_phase": str(step4b_phase),
            },
        )

    if w3_adm is None:
        w3_adm = _load_w3_admitted_cols(inputs_dir)
    exec_cost_phi_table = load_exec_cost_and_phi_table(
        inputs_dir, warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )
    if r7_mb is None:
        r7_mb = exec_cost_phi_table.r7_by_market_board or json.loads(
            (inputs_dir / "asymmetric_exec_cost_table_warmup117d.json").read_text(encoding="utf-8")
        ).get("r7_by_market_board", {})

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

    w4_snap_pref_map = deps.get("snap_prefix_by_market") or snap_prefix_by_market
    unlock_p = inputs_dir / "column_unlock_manifest.json"
    w4_um_p = inputs_dir / "wave4_column_unlock_manifest.json"
    if "all_dates" in deps and "oof_dates" in deps:
        all_dates = list(deps["all_dates"])
        oof_dates = list(deps["oof_dates"])
        pit_members = deps["pit_members"]
        fut_bundle = deps["fut_bundle"]
        market_bundles_w3 = deps.get("market_bundles_w3") or deps.get("market_bundles")
        market_bundles_w4 = deps.get("market_bundles_w4") or deps.get("market_bundles")
        panel_loader_fn = deps.get("panel_loader_fn") or load_market_panel_compact
        s3 = deps.get("s3")
        catalog = deps.get("catalog")
        manifest_doc = deps.get("merged_feature_manifest") or (json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.is_file() else None)
        registry_w3 = deps.get("registry_w3") or deps.get("registry")
        registry_w4 = deps.get("registry_w4") or deps.get("registry")
        if registry_w3 is None and unlock_p.is_file():
            unlock_map_w3, _ = load_authoritative_unlock_manifest(
                unlock_p, expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION
            )
            registry_w3 = build_authoritative_plugin_registry(unlock_map_w3, strict=True)
        if registry_w4 is None and unlock_p.is_file():
            _unlock_map_w4, _meta_w4, registry_w4 = load_wave4_unlock_manifest_and_registry(
                unlock_p,
                w4_unlock_manifest_path=(w4_um_p if w4_um_p.is_file() else None),
                expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
            )
        w3_signal_gen_fn = deps.get("w3_signal_gen_fn") or generate_market_signals_for_schedule
        w4_market_runner_fn = deps.get("w4_market_runner_fn") or _run_market_wave4_engine
        attach_fn = deps.get("attach_fn") or attach_wave4_track2_features_to_panel
        expected_w3_oof_days = int(deps.get("expected_w3_oof_days", 308))
        enforce_w3_parity = bool(deps.get("enforce_w3_parity", True))
        ensemble_specs_use = tuple(deps.get("ensemble_specs", DEFAULT_ENSEMBLE_SPECS))
    else:
        s3 = make_wave4_readonly_s3(local_s3_root, bucket="wenjie", max_bytes=256 * 1024 * 1024)
        catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
        all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
        oof_dates = [d for d in all_dates if OOF_START_DATE <= d <= DEV_MAX_DATE]
        if len(oof_dates) != 308:
            raise RuntimeError(f"wenjie 真实 OOF 日历日数异常: {len(oof_dates)} != 308")
        if step4b_phase != "ledgers-only":
            if not manifest_p.is_file():
                raise FileNotFoundError(f"Step 4.B 缺少合并特征清单: {manifest_p}")
            manifest_doc = json.loads(manifest_p.read_text(encoding="utf-8"))
            if not manifest_doc.get("w4_p11_all_7_passed_both_markets", False):
                raise ValueError("wenjie_w4_merged_feature_manifest.json 未通过 W4-P11 七重断言")
        else:
            manifest_doc = json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.is_file() else None
        unlock_map_w3, _ = load_authoritative_unlock_manifest(
            unlock_p, expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION
        )
        registry_w3 = build_authoritative_plugin_registry(unlock_map_w3, strict=True)
        _unlock_map_w4, _meta_w4, registry_w4 = load_wave4_unlock_manifest_and_registry(
            unlock_p,
            w4_unlock_manifest_path=(w4_um_p if w4_um_p.is_file() else None),
            expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
        )
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=DEV_MAX_DATE)
        fut_bundle = load_dominant_futures_and_intraday(
            s3=s3, catalog=catalog, cache_dir=out_dir / "cache_step4b", dates=all_dates, max_date=DEV_MAX_DATE,
        )
        market_bundles_w3 = None
        market_bundles_w4 = None
        panel_loader_fn = load_market_panel_compact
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
    slices_use = tuple(deps.get("slices", MANDATORY_PORTFOLIO_SLICES))
    w3_knees = w3_summary_doc.get("locked_knees_used")
    matrix_workers = min(8, max(1, eff_w * eff_tpw))
    daily_fut_marks = fut_bundle["daily_futures_marks"]
    intraday_fut_marks = fut_bundle["intraday_futures_marks"]
    daily_fut_limit_states = derive_daily_futures_limit_states(fut_bundle, oof_dates)

    if step4b_phase == "all":
        w3_markets_sel: tuple[str, ...] = ("XSHE", "XSHG")
        w4_markets_sel: tuple[str, ...] = ("XSHG", "XSHE")
    elif step4b_phase == "signals-only":
        w4_markets_sel = ("XSHG", "XSHE") if step4b_markets == "all" else (step4b_markets,)
        if not include_w3_signals:
            w3_markets_sel = ()
        else:
            w3_markets_sel = ("XSHE", "XSHG") if step4b_w3_markets == "all" else (step4b_w3_markets,)
    else:
        w3_markets_sel = ("XSHE", "XSHG")
        w4_markets_sel = ("XSHE", "XSHG")

    w3_by_mkt: dict[str, dict[str, Any]] = {}
    w4_by_mkt: dict[str, dict[str, Any]] = {}
    signals_bundle_manifests: dict[str, str] = {}
    sig_bundle_manifest_files: list[str] = []
    close_marks: dict[str, dict[str, float]] = {}
    turnover_3m: dict[str, dict[str, float]] = {}
    vol_bp: dict[str, dict[str, float]] = {}
    depth_rmb: dict[str, dict[str, float]] = {}
    code_market_map: dict[str, str] = {}
    code_board_map: dict[str, str] = {}
    code_beta20_map: dict[str, float] = {}
    written_manifests_signals_only: dict[str, str] = {}

    def _extract_bundle_meta(mkt_s: str, b_obj: Any) -> dict[str, Any]:
        cm_m = dict(b_obj.daily_close_marks)
        t3_m = dict(b_obj.daily_turnover_3m)
        vb_m = dict(b_obj.daily_vol_bp)
        dp_m = dict(b_obj.daily_depth_proxy_rmb)
        cm_mkt_m: dict[str, str] = {}
        cb_mkt_m: dict[str, str] = {}
        b20_mkt_m: dict[str, float] = {}
        for ci, c_s in enumerate(b_obj.codes_vocab):
            cm_mkt_m[c_s] = mkt_s
            cb_mkt_m[c_s] = infer_board(c_s)
            mc = b_obj.code_id == ci
            if np.any(mc):
                bv = float(np.nanmedian(b_obj.beta_20d_mkt[mc]))
                b20_mkt_m[c_s] = bv if math.isfinite(bv) else 1.0
        return {
            "close_marks": cm_m,
            "turnover_3m": t3_m,
            "vol_bp": vb_m,
            "depth_rmb": dp_m,
            "code_market_map": cm_mkt_m,
            "code_board_map": cb_mkt_m,
            "code_beta20_map": b20_mkt_m,
        }

    def _bundle_cfg_obj(stage_tag: str, mkt_tag: str) -> dict[str, Any]:
        return {
            "stage": stage_tag,
            "market": mkt_tag,
            "oof_dates": [oof_dates[0], oof_dates[-1], len(oof_dates)],
            "readiness_sha256": ready_sha_bind,
            "warmup_curves_sha256": curves_sha_bind,
        }

    def _bundle_cfg_sha(stage_tag: str, mkt_tag: str) -> str:
        raw = json.dumps(
            _bundle_cfg_obj(stage_tag, mkt_tag),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        return sha256(raw).hexdigest()

    # ledgers-only：强制先验签全部 4 份信号包清单 SHA-256 及 readiness/curves 配置绑定（W4-P15 fail-closed，零模型拟合）
    if step4b_phase == "ledgers-only":
        for mkt_chk in ("XSHE", "XSHG"):
            verify_checkpoint_manifest(
                ckpt_dir / f"step4b_{mkt_chk.lower()}_w3_signals_bundle_manifest.json",
                pkl_dir=ckpt_dir,
                expected_git_revision=git_revision,
                expected_config_sha256=_bundle_cfg_sha("step4-b-w3-signals-bundle", mkt_chk),
            )
            verify_checkpoint_manifest(
                ckpt_dir / f"step4b_{mkt_chk.lower()}_signals_bundle_manifest.json",
                pkl_dir=ckpt_dir,
                expected_git_revision=git_revision,
                expected_config_sha256=_bundle_cfg_sha("step4-b-signals-bundle", mkt_chk),
            )
        for mkt in ("XSHE", "XSHG"):
            w3_bundle_p = ckpt_dir / f"step4b_{mkt.lower()}_w3_signals_bundle.pkl"
            w3_manifest_p = ckpt_dir / f"step4b_{mkt.lower()}_w3_signals_bundle_manifest.json"
            wb_doc = pickle.loads(w3_bundle_p.read_bytes())
            _merge_market_dicts(close_marks, wb_doc["close_marks"])
            _merge_market_dicts(turnover_3m, wb_doc["turnover_3m"])
            _merge_market_dicts(vol_bp, wb_doc["vol_bp"])
            _merge_market_dicts(depth_rmb, wb_doc["depth_rmb"])
            code_market_map.update(wb_doc["code_market_map"])
            code_board_map.update(wb_doc["code_board_map"])
            code_beta20_map.update(wb_doc["code_beta20_map"])
            w3_by_mkt[mkt] = {
                "w3_sigs_orig": wb_doc["w3_sigs_orig"],
                "w3_sigs_matched": wb_doc["w3_sigs_matched"],
            }
            sig_bundle_manifest_files.append(w3_manifest_p.name)

            sig_bundle_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle.pkl"
            sig_manifest_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle_manifest.json"
            sb_doc = pickle.loads(sig_bundle_p.read_bytes())
            w4_by_mkt[mkt] = sb_doc
            signals_bundle_manifests[mkt] = file_sha256(sig_manifest_p)
            sig_bundle_manifest_files.append(sig_manifest_p.name)
    else:
        # 阶段 1：运行所选市场冻结波次 3 60m 重放（移除已废除的 mat_w3_p16 过渡尺）
        for mkt in w3_markets_sel:
            sig_bundle_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle.pkl"
            sig_manifest_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle_manifest.json"
            w3_bundle_p = ckpt_dir / f"step4b_{mkt.lower()}_w3_signals_bundle.pkl"
            w3_manifest_p = ckpt_dir / f"step4b_{mkt.lower()}_w3_signals_bundle_manifest.json"

            if step4b_phase == "all" and sig_bundle_p.is_file() and sig_manifest_p.is_file():
                verify_checkpoint_manifest(sig_manifest_p, pkl_dir=ckpt_dir, expected_git_revision=git_revision)
                sb_doc = pickle.loads(sig_bundle_p.read_bytes())
                _merge_market_dicts(close_marks, sb_doc["close_marks"])
                _merge_market_dicts(turnover_3m, sb_doc["turnover_3m"])
                _merge_market_dicts(vol_bp, sb_doc["vol_bp"])
                _merge_market_dicts(depth_rmb, sb_doc["depth_rmb"])
                code_market_map.update(sb_doc["code_market_map"])
                code_board_map.update(sb_doc["code_board_map"])
                code_beta20_map.update(sb_doc["code_beta20_map"])
                if "w3_sigs_orig" in sb_doc and "w3_sigs_matched" in sb_doc and sb_doc["w3_sigs_orig"] is not None:
                    w3_by_mkt[mkt] = {
                        "w3_sigs_orig": sb_doc["w3_sigs_orig"],
                        "w3_sigs_matched": sb_doc["w3_sigs_matched"],
                    }
                w4_by_mkt[mkt] = sb_doc
                signals_bundle_manifests[mkt] = file_sha256(sig_manifest_p)
                sig_bundle_manifest_files.append(sig_manifest_p.name)
                if mkt in w3_by_mkt:
                    continue

            if w3_bundle_p.is_file() and w3_manifest_p.is_file():
                verify_checkpoint_manifest(w3_manifest_p, pkl_dir=ckpt_dir, expected_git_revision=git_revision)
                wb_doc = pickle.loads(w3_bundle_p.read_bytes())
                _merge_market_dicts(close_marks, wb_doc["close_marks"])
                _merge_market_dicts(turnover_3m, wb_doc["turnover_3m"])
                _merge_market_dicts(vol_bp, wb_doc["vol_bp"])
                _merge_market_dicts(depth_rmb, wb_doc["depth_rmb"])
                code_market_map.update(wb_doc["code_market_map"])
                code_board_map.update(wb_doc["code_board_map"])
                code_beta20_map.update(wb_doc["code_beta20_map"])
                w3_by_mkt[mkt] = wb_doc
                sig_bundle_manifest_files.append(w3_manifest_p.name)
                written_manifests_signals_only[f"{mkt}_w3"] = file_sha256(w3_manifest_p)
                continue

            mkt_x_shm: _SharedArrayPool | None = None
            mkt_x_spec: tuple[str, tuple[int, ...], str] | None = None
            bundle: Any = None
            tmp_lu: Any = None
            tmp_ld: Any = None
            try:
                if market_bundles_w3 is not None:
                    bundle = market_bundles_w3[mkt]
                else:
                    use_shm_single = int(eff_w) > 1
                    mkt_x_shm = _SharedArrayPool() if use_shm_single else None
                    bundle = panel_loader_fn(
                        market=mkt,
                        dates=all_dates,
                        admitted_track_a_cols=w3_adm[mkt],
                        registry=registry_w3,
                        s3=s3,
                        catalog=catalog,
                        horizons=(PRIMARY_SELECTION_HORIZON,),
                        prefetch_workers=min(4, max(1, eff_w)),
                        spot_check_minute_align=True,
                        x_shm_pool=mkt_x_shm,
                        x_reserve_extra_cols=0,
                        snap_prefix_override=(S3_XSHE_SNAP_V2 if mkt == "XSHE" else S3_XSHG_SNAP_V1),
                        cap_depth_proxy_at_400k=True,
                    )
                    mkt_x_spec = mkt_x_shm.specs.get("X") if mkt_x_shm is not None else None

                b_meta = _extract_bundle_meta(mkt, bundle)
                _merge_market_dicts(close_marks, b_meta["close_marks"])
                _merge_market_dicts(turnover_3m, b_meta["turnover_3m"])
                _merge_market_dicts(vol_bp, b_meta["vol_bp"])
                _merge_market_dicts(depth_rmb, b_meta["depth_rmb"])
                code_market_map.update(b_meta["code_market_map"])
                code_board_map.update(b_meta["code_board_map"])
                code_beta20_map.update(b_meta["code_beta20_map"])

                tmp_lu, tmp_ld = build_daily_limit_maps(
                    dates=bundle.dates,
                    combined_close_marks=bundle.daily_close_marks,
                    code_meta={c: {"board": code_board_map[c]} for c in bundle.codes_vocab},
                )
                w3_gen_kw: dict[str, Any] = {
                    "bundle": bundle,
                    "horizon": PRIMARY_SELECTION_HORIZON,
                    "fold_first_dates": oof_fold_starts,
                    "eval_dates_filter": eval_set,
                    "phase1_warmup_only": False,
                    "registry": registry_w3,
                    "cost_adapter": cost_adapter,
                    "book_entry_model": book_entry_model,
                    "pit_members": pit_members,
                    "intraday_1m_series": fut_bundle["intraday_1m_series"],
                    "combined_close_marks": bundle.daily_close_marks,
                    "daily_limit_ups": tmp_lu,
                    "daily_limit_downs": tmp_ld,
                    "workers": eff_w,
                    "threads_per_worker": eff_tpw,
                    "loco_max_core_rows": WAVE3_FROZEN_LOCO_MAX_CORE_ROWS,
                    "loco_max_val_rows": WAVE3_FROZEN_LOCO_MAX_VAL_ROWS,
                }
                if mkt_x_spec is not None:
                    w3_gen_kw["x_shm_spec"] = mkt_x_spec
                w3_m_sigs, _w3_aud = w3_signal_gen_fn(**w3_gen_kw)
                w3_m_matched = _apply_w4_matched_entry_exit_ruler_to_wave3_signals(
                    w3_m_sigs,
                    bundle=bundle,
                    daily_limit_ups=tmp_lu,
                    daily_limit_downs=tmp_ld,
                    r7_mb=r7_mb,
                    book_model=book_slice_model,
                    phi_val=DEFAULT_PHI_SYNTHETIC,
                    target_ticket_rmb=30_000.0,
                )
                wb_doc = {
                    "market": mkt,
                    **b_meta,
                    "w3_sigs_orig": w3_m_sigs,
                    "w3_sigs_matched": w3_m_matched,
                }
                tmp_wb = w3_bundle_p.with_suffix(".pkl.tmp")
                tmp_wb.write_bytes(pickle.dumps(wb_doc, protocol=pickle.HIGHEST_PROTOCOL))
                tmp_wb.replace(w3_bundle_p)
                write_checkpoint_manifest(
                    w3_manifest_p,
                    git_revision=git_revision,
                    config_obj=_bundle_cfg_obj("step4-b-w3-signals-bundle", mkt),
                    pkl_paths=[w3_bundle_p],
                    stage=f"step4-b-w3-signals-bundle-{mkt.lower()}",
                )
                verify_checkpoint_manifest(
                    w3_manifest_p,
                    pkl_dir=ckpt_dir,
                    expected_git_revision=git_revision,
                    expected_config_sha256=_bundle_cfg_sha("step4-b-w3-signals-bundle", mkt),
                )
                sig_bundle_manifest_files.append(w3_manifest_p.name)
                written_manifests_signals_only[f"{mkt}_w3"] = file_sha256(w3_manifest_p)
                w3_by_mkt[mkt] = wb_doc
            finally:
                if mkt_x_shm is not None:
                    mkt_x_shm.close_and_unlink_all()
                del bundle, tmp_lu, tmp_ld
                gc.collect()
                _malloc_trim_os()

    # 构建全市场 7 大切片权重与连续现货指数基准（signals-only 无需运行账簿矩阵）
    code_meta: dict[str, Any] = {}
    slice_weights: dict[str, Any] = {}
    daily_lu: dict[str, dict[str, float]] = {}
    daily_ld: dict[str, dict[str, float]] = {}
    spot_idx_marks: dict[str, Any] = {}
    w3_sigs_orig: list[CandidateSignal] = []
    w3_sigs_matched: list[CandidateSignal] = []
    mat_w3_orig: dict[str, Any] = {}
    w3_parity_diffs: dict[str, float] = {}
    max_w3_parity_err_bp = 0.0
    w3_parity_soft_warning = False

    if step4b_phase in ("all", "ledgers-only"):
        w3_sigs_orig = list(w3_by_mkt["XSHE"]["w3_sigs_orig"]) + list(w3_by_mkt["XSHG"]["w3_sigs_orig"])
        w3_sigs_matched = list(w3_by_mkt["XSHE"]["w3_sigs_matched"]) + list(w3_by_mkt["XSHG"]["w3_sigs_matched"])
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

        # 先跑原尺 mat_w3_orig 并立即执行 < 0.05 bp 硬对拍门禁（失败即停，0 个波次 4 OOF 折被触碰！）
        mat_w3_orig = run_formal_oof_evaluation_matrix(
            dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w3_sigs_orig,
            daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
            daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
            intraday_futures_marks=intraday_fut_marks, daily_futures_limit_states=daily_fut_limit_states,
            locked_knees_by_slice=w3_knees,
            slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
            horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
            attach_degenerate_structural_refs=True,
            target_ticket_rmb=30_000.0, min_notional_mode="sliced_20k_30k",
            enable_w4_rmb_replacement=False,
            expected_post_xshe_trials=8, expected_post_xshg_trials=3,
            max_workers=matrix_workers,
        )
        w3_ref_arms = w3_summary_doc.get("arms", {})
        for ak, a_doc in mat_w3_orig["arms"].items():
            if ak in w3_ref_arms:
                got_m = float(np.mean(a_doc["daily_pure_t0_net_bp"]))
                ref_m = float(w3_ref_arms[ak].get("daily_mean_pure_t0_net_bp", 0.0))
                w3_parity_diffs[ak] = abs(got_m - ref_m)
        max_w3_parity_err_bp = max(w3_parity_diffs.values()) if w3_parity_diffs else 0.0
        w3_parity_soft_warning = bool(w3_parity_diffs and max_w3_parity_err_bp >= 1e-4)
        if enforce_w3_parity and not w3_parity_diffs:
            raise RuntimeError("冻结波次 3 原尺重放与 summary.json 无任何匹配臂名，拒绝空跑通过")
        if enforce_w3_parity and w3_parity_diffs and max_w3_parity_err_bp >= 0.05:
            raise RuntimeError(
                f"冻结波次 3 原尺重放均值偏离 summary.json >= 0.05 bp: max_diff={max_w3_parity_err_bp:.6e}"
            )

    # 阶段 2：逐市独立加载 Snap v4 与 registry_w4 跑波次 4（ledgers-only 跳过；signals-only 绝不动 TrialLedger）
    if step4b_phase != "ledgers-only":
        for mkt in w4_markets_sel:
            load_hs = _XSHG_LOAD_HORIZONS if mkt == "XSHG" else _XSHE_LOAD_HORIZONS
            if step4b_phase == "all" and mkt in w4_by_mkt:
                continue
            sig_bundle_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle.pkl"
            sig_manifest_p = ckpt_dir / f"step4b_{mkt.lower()}_signals_bundle_manifest.json"
            mkt_x_shm = None
            mkt_x_spec = None
            bundle = None
            b_meta_w4: dict[str, Any] = {}
            try:
                if market_bundles_w4 is not None:
                    bundle = market_bundles_w4[mkt]
                else:
                    use_shm_single = int(eff_w) > 1
                    reserve_cols = (
                        estimate_wave4_attach_extra_cols(
                            mkt, manifest_doc, attach_barra17=True, attach_sse340=(mkt == "XSHG")
                        )
                        if use_shm_single
                        else 0
                    )
                    mkt_snap_pref = (
                        str(w4_snap_pref_map[mkt])
                        if (w4_snap_pref_map and mkt in w4_snap_pref_map)
                        else (S3_XSHE_SNAP_V4 if mkt == "XSHE" else S3_XSHG_SNAP_V4)
                    )
                    mkt_l2_pref = S3_XSHE_L2_V3 if mkt == "XSHE" else S3_XSHG_L2_V3
                    mkt_x_shm = _SharedArrayPool() if use_shm_single else None
                    bundle = panel_loader_fn(
                        market=mkt,
                        dates=all_dates,
                        admitted_track_a_cols=w3_adm[mkt],
                        registry=registry_w4,
                        s3=s3,
                        catalog=catalog,
                        horizons=load_hs,
                        prefetch_workers=min(4, max(1, eff_w)),
                        spot_check_minute_align=True,
                        x_shm_pool=mkt_x_shm,
                        x_reserve_extra_cols=reserve_cols,
                        snap_prefix_override=mkt_snap_pref,
                        l2_prefix_override=mkt_l2_pref,
                        use_l2_decision_ns_join=True,
                        enforce_minute_same_half_day=True,
                        max_minute_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
                        include_w4_unified_context_cols=True,
                        cap_depth_proxy_at_400k=False,
                        include_w2_szse344_prior=(mkt == "XSHE"),
                    )
                    mkt_x_spec = mkt_x_shm.specs.get("X") if mkt_x_shm is not None else None

                b_meta_w4 = _extract_bundle_meta(mkt, bundle)
                att_kw: dict[str, Any] = {
                    "s3": s3,
                    "catalog": catalog,
                    "max_date": DEV_MAX_DATE,
                    "merged_feature_manifest": manifest_doc,
                    "attach_barra17": True,
                    "attach_sse340": (mkt == "XSHG"),
                    "keep_existing_base_causal_cols": True,
                    "prefetch_workers": prefetch_workers,
                }
                if mkt_x_spec is not None:
                    att_kw["x_shm_spec"] = mkt_x_spec
                if (
                    mkt_x_shm is not None
                    and mkt_x_spec is not None
                    and attach_fn is attach_wave4_track2_features_to_panel
                ):
                    shm_obj_x = mkt_x_shm.get_shm("X")
                    assert shm_obj_x is not None
                    x_view = np.ndarray(mkt_x_spec[1], dtype=np.dtype(mkt_x_spec[2]), buffer=shm_obj_x.buf)
                    try:
                        att_kw["x_shm_view"] = x_view
                        w4_att = attach_fn(bundle, **att_kw)
                    finally:
                        att_kw.pop("x_shm_view", None)
                        del x_view
                else:
                    w4_att = attach_fn(bundle, **att_kw)

                w4_run_kw: dict[str, Any] = {
                    "mkt": mkt,
                    "bundle": bundle,
                    "fold_starts": oof_fold_starts,
                    "eval_dates_set": eval_set,
                    "stage": "step4-b-joint-oof",
                    "r7_mb": r7_mb,
                    "pit_members": pit_members,
                    "book_model": book_slice_model,
                    "workers": eff_w,
                    "threads_per_worker": eff_tpw,
                    "ckpt_dir": ckpt_dir,
                    "ensemble_specs": ensemble_specs_use,
                    "stopping_cfg": locked_stop_cfg,
                    "phi_val": DEFAULT_PHI_SYNTHETIC,
                    "intraday_1m_series": fut_bundle["intraday_1m_series"],
                    "max_core_rows": MAX_CORE_TRAIN_ROWS,
                    "max_val_rows": MAX_VAL_CAL_ROWS,
                    "max_test_rows": None,
                    "max_signals_per_fold": None,
                }
                if mkt_x_spec is not None:
                    w4_run_kw["x_shm_spec"] = mkt_x_spec
                if w4_market_runner_fn is _run_market_wave4_engine:
                    w4_run_kw["exec_cost_phi_table"] = exec_cost_phi_table
                    w4_run_kw["s3"] = s3
                    w4_run_kw["catalog"] = catalog
                m_res = w4_market_runner_fn(**w4_run_kw)
            finally:
                if mkt_x_shm is not None:
                    mkt_x_shm.close_and_unlink_all()
                del bundle
                gc.collect()
                _malloc_trim_os()

            has_w3 = mkt in w3_by_mkt
            if has_w3:
                wb_m = w3_by_mkt[mkt]
                meta_src = {
                    "close_marks": wb_m["close_marks"],
                    "turnover_3m": wb_m["turnover_3m"],
                    "vol_bp": wb_m["vol_bp"],
                    "depth_rmb": wb_m["depth_rmb"],
                    "code_market_map": wb_m["code_market_map"],
                    "code_board_map": wb_m["code_board_map"],
                    "code_beta20_map": wb_m["code_beta20_map"],
                }
                w3_orig_m = wb_m["w3_sigs_orig"]
                w3_matched_m = wb_m["w3_sigs_matched"]
            else:
                meta_src = b_meta_w4
                w3_orig_m = None
                w3_matched_m = None

            sb_doc = {
                "market": mkt,
                **meta_src,
                "has_embedded_w3_signals": has_w3,
                "w3_sigs_orig": w3_orig_m,
                "w3_sigs_matched": w3_matched_m,
                "w4_sigs": m_res["signals"],
                "w4_fold_audits": m_res["fold_audits"],
                "w4_pkl_paths": [str(p) for p in m_res["pkl_paths"]],
                "attach_audit": w4_att,
                "km_audit": m_res["km_audit"],
                "stop_telemetry": m_res["stop_and_q_telemetry"],
                "dataset_reused_total": int(m_res["dataset_reused_total"]),
                "marginal_cap_samples": m_res["marginal_cap_samples"],
                "signals_by_fold_start": m_res.get("signals_by_fold_start", {}),
                "mkt_drift_audit": m_res.get("mkt_drift_audit", {}),
                "intraday_panel_quotes": m_res.get("intraday_panel_quotes") or {},
                "daily_corp_actions": m_res.get("daily_corp_actions") or {},
                "limit_up": m_res.get("limit_up") or {},
                "limit_down": m_res.get("limit_down") or {},
            }
            tmp_sb = sig_bundle_p.with_suffix(".pkl.tmp")
            tmp_sb.write_bytes(pickle.dumps(sb_doc, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_sb.replace(sig_bundle_p)
            write_checkpoint_manifest(
                sig_manifest_p,
                git_revision=git_revision,
                config_obj=_bundle_cfg_obj("step4-b-signals-bundle", mkt),
                pkl_paths=[sig_bundle_p],
                stage=f"step4-b-signals-bundle-{mkt.lower()}",
            )
            verify_checkpoint_manifest(
                sig_manifest_p,
                pkl_dir=ckpt_dir,
                expected_git_revision=git_revision,
                expected_config_sha256=_bundle_cfg_sha("step4-b-signals-bundle", mkt),
            )
            sig_sha = file_sha256(sig_manifest_p)
            signals_bundle_manifests[mkt] = sig_sha
            written_manifests_signals_only[f"{mkt}_w4"] = sig_sha
            sig_bundle_manifest_files.append(sig_manifest_p.name)
            w4_by_mkt[mkt] = sb_doc
            del m_res
            gc.collect()
            _malloc_trim_os()

    if step4b_phase == "signals-only":
        markets_tag = step4b_markets.lower()
        sig_only_receipt: dict[str, Any] = {
            "schema": "t0fp.wave4.step4b_signals_only_receipt.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": "step4-b-joint-oof",
            "step4b_phase": "signals-only",
            "markets": list(w4_markets_sel),
            "include_w3_signals": bool(include_w3_signals),
            "w3_markets": list(w3_markets_sel),
            "written_manifests": written_manifests_signals_only,
            "trial_ledger_incremented": False,
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "oof_days_touched": len(oof_dates),
            "database_queries": 0,
            "wall_seconds": round(time.monotonic() - t0, 3),
            "peak_rss_gib": round(_peak_rss_gib(), 3),
            "passed": True,
        }
        _write_clean_json(out_dir / f"step4b_signals_only_receipt_{markets_tag}.json", sig_only_receipt)
        return sig_only_receipt

    w4_sigs: list[CandidateSignal] = []
    w4_fold_audits: list[dict[str, Any]] = []
    w4_pkl_paths: list[Path] = []
    attach_audits: dict[str, Any] = {}
    km_audits_by_mkt: dict[str, Any] = {}
    stop_telemetry_by_mkt: dict[str, Any] = {}
    signals_by_fold_by_mkt: dict[str, Any] = {}
    mkt_drift_audit_by_mkt: dict[str, Any] = {}
    total_ds_reused = 0
    marg_cap_all: list[float] = []
    w4_intraday_quotes: dict[tuple[str, str], dict[str, np.ndarray]] = {}
    w4_daily_corp_actions: dict[str, dict[str, dict[str, Any]]] = {}
    w4_pit_lu: dict[str, dict[str, float]] = {}
    w4_pit_ld: dict[str, dict[str, float]] = {}
    for mkt in ("XSHE", "XSHG"):
        sb = w4_by_mkt[mkt]
        w4_sigs.extend(sb["w4_sigs"])
        w4_intraday_quotes.update(sb.get("intraday_panel_quotes") or {})
        _merge_market_dicts(w4_daily_corp_actions, sb.get("daily_corp_actions") or {})
        _merge_market_dicts(w4_pit_lu, sb.get("limit_up") or {})
        _merge_market_dicts(w4_pit_ld, sb.get("limit_down") or {})
        w4_fold_audits.extend(sb["w4_fold_audits"])
        w4_pkl_paths.extend(Path(p) for p in sb["w4_pkl_paths"])
        attach_audits[mkt] = sb["attach_audit"]
        km_audits_by_mkt[mkt] = sb["km_audit"]
        stop_telemetry_by_mkt[mkt] = sb["stop_telemetry"]
        signals_by_fold_by_mkt[mkt] = sb.get("signals_by_fold_start", {})
        mkt_drift_audit_by_mkt[mkt] = sb.get("mkt_drift_audit", {})
        total_ds_reused += int(sb["dataset_reused_total"])
        marg_cap_all.extend(sb["marginal_cap_samples"])
    w4_daily_lu = _merge_pit_limits_with_fallback(w4_pit_lu, daily_lu)
    w4_daily_ld = _merge_pit_limits_with_fallback(w4_pit_ld, daily_ld)

    # 阶段 3：同尺基线 + 波次 4 矩阵 + 单市独立 OOF（已移除废除的 mat_w3_p16 54 臂重放）
    mat_w3_matched = run_formal_oof_evaluation_matrix(
        dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w3_sigs_matched,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks, daily_futures_limit_states=daily_fut_limit_states,
        locked_knees_by_slice=w3_knees,
        slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
        target_ticket_rmb=30_000.0, min_notional_mode="sliced_20k_30k",
        enable_w4_rmb_replacement=False,
        expected_post_xshe_trials=8, expected_post_xshg_trials=3,
        max_workers=matrix_workers,
    )
    w4_monthly_slice_weights = _build_monthly_slice_weights_by_date(
        dates_all=all_dates,
        eval_dates=oof_dates,
        close_marks=close_marks,
        turnover_3m=turnover_3m,
        vol_bp=vol_bp,
        depth_rmb=depth_rmb,
        pit_members=pit_members,
        code_meta=code_meta,
    )
    mat_w4 = run_formal_oof_evaluation_matrix(
        dates=oof_dates, universe=code_meta, slice_weights=slice_weights, signals=w4_sigs,
        daily_close_marks=close_marks, daily_limit_ups=w4_daily_lu, daily_limit_downs=w4_daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks, daily_futures_limit_states=daily_fut_limit_states,
        warmup_curves_receipt=curves_doc,
        slices=slices_use, include_100_0_diagnostic=True, primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"), book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
        target_ticket_rmb=None, min_notional_mode="continuous_q_star",
        enable_w4_rmb_replacement=True,
        w4_switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
        enable_w4_waterfilling_q_star=True,
        intraday_panel_quotes=w4_intraday_quotes,
        daily_corp_actions=w4_daily_corp_actions,
        monthly_pit_rebalance=True,
        monthly_slice_weights_by_date=w4_monthly_slice_weights,
        dynamic_hedge_min_deadband_rmb=locked_deadband,
        expected_post_xshe_trials=9, expected_post_xshg_trials=4,
        max_workers=matrix_workers,
    )

    # 双市独立 standalone_market_oof HAC 与波次 3 同市同尺基线对比
    standalone_xshe = _run_standalone_market_w4_hac(
        market_tag="XSHE", dates=oof_dates, signals=w4_sigs, universe=code_meta,
        slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=w4_daily_lu,
        daily_limit_downs=w4_daily_ld, daily_futures_marks=daily_fut_marks,
        daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
        daily_futures_limit_states=daily_fut_limit_states,
        switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
        intraday_panel_quotes=w4_intraday_quotes,
        daily_corp_actions=w4_daily_corp_actions,
    )
    standalone_xshg = _run_standalone_market_w4_hac(
        market_tag="XSHG", dates=oof_dates, signals=w4_sigs, universe=code_meta,
        slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=w4_daily_lu,
        daily_limit_downs=w4_daily_ld, daily_futures_marks=daily_fut_marks,
        daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
        daily_futures_limit_states=daily_fut_limit_states,
        switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
        intraday_panel_quotes=w4_intraday_quotes,
        daily_corp_actions=w4_daily_corp_actions,
    )
    w3_standalone_ref = w3_summary_doc.get("standalone_market_oof") or {}
    standalone_w3_means: dict[str, float] = {}
    standalone_w3_matched_means: dict[str, float] = {}
    for mk in ("XSHE", "XSHG"):
        st_w3_matched = _run_standalone_market_w4_hac(
            market_tag=mk, dates=oof_dates, signals=w3_sigs_matched, universe=code_meta,
            slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=daily_lu,
            daily_limit_downs=daily_ld, daily_futures_marks=daily_fut_marks,
            daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
            daily_futures_limit_states=daily_fut_limit_states,
            switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
            enable_w4_rmb_replacement=False,
            target_ticket_rmb=30_000.0,
            min_notional_mode="sliced_20k_30k",
        )
        standalone_w3_matched_means[mk] = float(st_w3_matched["hac"]["mean_bp"])
        if mk in w3_standalone_ref and "hac" in w3_standalone_ref[mk] and "mean_bp" in w3_standalone_ref[mk]["hac"]:
            standalone_w3_means[mk] = float(w3_standalone_ref[mk]["hac"]["mean_bp"])
        else:
            st_w3_orig = _run_standalone_market_w4_hac(
                market_tag=mk, dates=oof_dates, signals=w3_sigs_orig, universe=code_meta,
                slice_weights=slice_weights, daily_close_marks=close_marks, daily_limit_ups=daily_lu,
                daily_limit_downs=daily_ld, daily_futures_marks=daily_fut_marks,
                daily_spot_index_marks=spot_idx_marks, intraday_futures_marks=intraday_fut_marks,
                daily_futures_limit_states=daily_fut_limit_states,
                switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
                enable_w4_rmb_replacement=False,
                target_ticket_rmb=30_000.0,
                min_notional_mode="sliced_20k_30k",
            )
            standalone_w3_means[mk] = float(st_w3_orig["hac"]["mean_bp"])
    standalone_w4_means = {
        "XSHE": float(standalone_xshe["hac"]["mean_bp"]),
        "XSHG": float(standalone_xshg["hac"]["mean_bp"]),
    }

    regime_breakdown = _compute_w4_regime_breakdown(oof_dates, mat_w4["arms"])
    regime_breakdown_by_arm: dict[str, dict[str, Any]] = {}
    for reg_name, reg_doc in regime_breakdown.items():
        for ak, arm_reg_doc in reg_doc["arms"].items():
            regime_breakdown_by_arm.setdefault(ak, {})[reg_name] = arm_reg_doc
    physical_metrics = _extract_physical_metrics_for_gate(mat_w4["arms"], mat_w3_matched["arms"])

    # 双口径披露 + Gate G2 v3（唯一绑定同尺 w3_w4_matched_entry_exit_ruler 三档分流）
    w4_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w4["arms"].items()}
    w3_orig_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w3_orig["arms"].items()}
    w3_matched_daily_by_arm = {k: v["daily_pure_t0_net_bp"] for k, v in mat_w3_matched["arms"].items()}

    replayer_orig = replay_frozen_wave3_60m_baseline(
        dry_run=False,
        wave3_summary_path=w3_summary_p,
        expected_oof_days=expected_w3_oof_days,
        authorize_step4b_exam=True,
        dates=oof_dates,
        wave4_pure_t0_daily_bp_by_arm=w4_daily_by_arm,
        wave3_pure_t0_daily_bp_by_arm=w3_orig_daily_by_arm,
        global_consecutive_nonpositive_entering=ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
        clean_base_consecutive_nonpositive_entering=CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING,
    )
    replayer_matched = replay_frozen_wave3_60m_baseline(
        dry_run=False,
        wave3_summary_path=w3_summary_p,
        expected_oof_days=expected_w3_oof_days,
        authorize_step4b_exam=True,
        dates=oof_dates,
        wave4_pure_t0_daily_bp_by_arm=w4_daily_by_arm,
        wave3_pure_t0_daily_bp_by_arm=w3_matched_daily_by_arm,
        global_consecutive_nonpositive_entering=ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
        clean_base_consecutive_nonpositive_entering=CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING,
        original_ruler_wave3_pure_t0_daily_bp_by_arm=w3_orig_daily_by_arm,
        standalone_w4_daily_mean_bp_by_market=standalone_w4_means,
        standalone_w3_daily_mean_bp_by_market=standalone_w3_matched_means,
        regime_breakdown_by_arm=regime_breakdown_by_arm,
        physical_metrics=physical_metrics,
        mbb_block_length_days=DEFAULT_MBB_BLOCK_LENGTH_DAYS,
        mbb_n_resamples=DEFAULT_MBB_MIN_RESAMPLES,
        mbb_seed=DEFAULT_MBB_SEED,
    )
    g2_res = replayer_matched["stagnation_gate"]

    p14_summary = aggregate_w4_p14_fold_audits(w4_fold_audits)
    bundle_pkls_local = [
        ckpt_dir / f"step4b_{mk}_w3_signals_bundle.pkl" for mk in ("xshe", "xshg")
    ] + [
        ckpt_dir / f"step4b_{mk}_signals_bundle.pkl" for mk in ("xshe", "xshg")
    ]
    ckpt_pkl_candidates = list(bundle_pkls_local) + list(w4_pkl_paths)
    seen_pkl_names: set[str] = set()
    ckpt_pkl_final: list[Path] = []
    for pp in ckpt_pkl_candidates:
        if pp.is_file() and pp.parent.resolve() == ckpt_dir.resolve() and pp.name not in seen_pkl_names:
            ckpt_pkl_final.append(pp)
            seen_pkl_names.add(pp.name)

    ckpt_manifest_p = ckpt_dir / "checkpoint_manifest.json"
    ckpt_manifest = write_checkpoint_manifest(
        ckpt_manifest_p,
        git_revision=git_revision,
        config_obj={
            "stage": "step4-b-joint-oof",
            "step4b_phase": str(step4b_phase),
            "oof_dates": [oof_dates[0], oof_dates[-1], len(oof_dates)],
            "fold_starts": oof_fold_starts,
            "w": eff_w,
            "tpw": eff_tpw,
            "locked_deadband_rmb": locked_deadband,
            "locked_stopping_cfg": asdict(locked_stop_cfg),
        },
        pkl_paths=ckpt_pkl_final,
        stage="step4-b-joint-oof",
    )
    ckpt_verify = verify_checkpoint_manifest(
        ckpt_manifest_p, pkl_dir=ckpt_dir, expected_git_revision=git_revision,
    )
    arms_enriched = {k: _enrich_w4_arm_metrics(v, len(oof_dates)) for k, v in mat_w4["arms"].items()}
    g2_arms_map = g2_res.get("arms") or {}
    dep_enriched_keys = [k for k in sorted(arms_enriched) if not _is_non_selecting_diagnostic_arm(k)]
    csi1800_keys = [k for k in dep_enriched_keys if k.startswith("CSI1800__")]
    primary_keys = csi1800_keys if csi1800_keys else dep_enriched_keys
    primary_arms_csi1800: list[dict[str, Any]] = []
    for ak in primary_keys:
        ae = arms_enriched[ak]
        g2_a = g2_arms_map.get(ak) or {}
        d_hac = g2_a.get("delta_vs_wave3_paired_hac") or {}
        raw_t = d_hac.get("t_stat")
        t_val = float(raw_t) if (raw_t is not None and math.isfinite(float(raw_t))) else 0.0
        primary_arms_csi1800.append({
            "arm": ak,
            "pure_t0_net_bp": float(ae["daily_mean_pure_t0_net_bp"]),
            "delta_vs_w3_matched_bp": float(d_hac.get("mean_delta_bp", 0.0)),
            "paired_t_stat": t_val,
            "annualized_pct": float(ae["annualized_pure_t0_net_bp"]) / 100.0,
            "filled_entries": int(ae["filled_entries"]),
        })
    standalone_markets = {
        "XSHE": {
            "pure_t0_net_bp": float(standalone_w4_means["XSHE"]),
            "w3_matched_pure_t0_net_bp": float(standalone_w3_matched_means["XSHE"]),
            "delta_vs_w3_matched_bp": float(standalone_w4_means["XSHE"] - standalone_w3_matched_means["XSHE"]),
            "filled_entries": int(standalone_xshe["filled_entries"]),
        },
        "XSHG": {
            "pure_t0_net_bp": float(standalone_w4_means["XSHG"]),
            "w3_matched_pure_t0_net_bp": float(standalone_w3_matched_means["XSHG"]),
            "delta_vs_w3_matched_bp": float(standalone_w4_means["XSHG"] - standalone_w3_matched_means["XSHG"]),
            "filled_entries": int(standalone_xshg["filled_entries"]),
        },
    }

    phi_cal_summary = ready_doc.get("phi_calibration") or calibrate_phi_by_signal_tercile(
        dates=[d for d in all_dates if d <= WARMUP_CUTOFF_DATE],
        signal_strength=[1.0, 2.0, 3.0],
        depth_retention_ratio=None,
        warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )

    # 全部终产物（含 TrialLedger 8->9 / 3->4）先写 .tmp 并过零证券代码校验，零异常后统一 os.replace
    ckpt_out_final = out_dir / "wave4_joint_oof_checkpoint_manifest.json"
    summary_final = out_dir / "wave4_joint_oof_308d_summary.json"
    readiness_final = out_dir / "wave4_joint_oof_readiness_receipt.json"
    ckpt_out_tmp = ckpt_out_final.with_suffix(".json.tmp")
    summary_tmp = summary_final.with_suffix(".json.tmp")
    readiness_tmp = readiness_final.with_suffix(".json.tmp")
    tl_xshe_tmp = tl_xshe_out.with_suffix(".json.tmp")
    tl_xshg_tmp = tl_xshg_out.with_suffix(".json.tmp")
    lock_tmp = lock_p.with_suffix(".json.tmp")
    staged_tmps = [ckpt_out_tmp, summary_tmp, readiness_tmp, tl_xshe_tmp, tl_xshg_tmp, lock_tmp]

    try:
        ckpt_raw = (json.dumps(ckpt_manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        assert_zero_security_codes(ckpt_manifest)
        ckpt_out_tmp.write_bytes(ckpt_raw)
        ckpt_out_sha = sha256(ckpt_raw).hexdigest()

        shutil.copy2(inputs_dir / "trial_ledger_xshe_wave3.json", tl_xshe_tmp)
        shutil.copy2(inputs_dir / "trial_ledger_xshg_wave3.json", tl_xshg_tmp)
        tl_res = record_wave3_joint_oof_trial_ledgers(
            xshe_ledger_path=tl_xshe_tmp,
            xshg_ledger_path=tl_xshg_tmp,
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
        assert_zero_security_codes(json.loads(tl_xshe_tmp.read_text(encoding="utf-8")))
        assert_zero_security_codes(json.loads(tl_xshg_tmp.read_text(encoding="utf-8")))

        summary_308d: dict[str, Any] = {
            "schema": "t0fp.wave4.joint_oof_308d_summary.v3",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "step4b_phase": str(step4b_phase),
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
            "phi_calibration": phi_cal_summary,
            "arm_names": mat_w4["arm_names"],
            "total_arms": int(mat_w4["total_arms"]),
            "total_signals_w4": len(w4_sigs),
            "total_signals_w3_orig": len(w3_sigs_orig),
            "total_signals_w3_matched": len(w3_sigs_matched),
            "signals_by_fold_start": signals_by_fold_by_mkt,
            "mkt_drift_audit": mkt_drift_audit_by_mkt,
            "wave3_orig_parity_max_diff_bp": float(max_w3_parity_err_bp),
            "wave3_orig_parity_soft_warning_ge_1e4_bp": w3_parity_soft_warning,
            "ruler_definitions": {
                "original_wave3_ruler": "Frozen Wave 3 30k signals on original Wave 3 entry/exit prices (read-only < 0.05 bp parity verification).",
                "w3_w4_matched_entry_exit_ruler": "Frozen Wave 3 30k signals with both entry and exit matched to Wave 4 (sole Gate G2 v3 paired ruler).",
            },
            "gate_g2_rule_spec": build_gate_g2_preregistration_spec(),
            "gate_g2_triage_verdict": str(g2_res["gate_g2_decision"]),
            "gate_g2_decision": str(g2_res["gate_g2_decision"]),
            "auto_advance_wave5": bool(g2_res["auto_advance_wave5"]),
            "human_review_pause": bool(g2_res["human_review_pause"]),
            "branch_circuit_break": bool(g2_res["branch_circuit_break"]),
            "target_achieved_stop": bool(g2_res["target_achieved_stop"]),
            "hard_stop_before_wave5": bool(g2_res["hard_stop_before_wave5"]),
            "physical_bottleneck_triage": g2_res["physical_bottleneck_triage"],
            "mbb_max_t_audit": g2_res["mbb_max_t_audit"],
            "primary_arms_csi1800": primary_arms_csi1800,
            "standalone_markets": standalone_markets,
            "trial_counts": dict(tl_res["post_trial_counts"]),
            "data_boundary_disclosures": _build_data_boundary_disclosures(),
            "w4_p13_dual_ruler_comparison": {
                "original_wave3_ruler": replayer_orig,
                "w3_w4_matched_entry_exit_ruler": replayer_matched,
            },
            "w4_p14_summary": p14_summary,
            "w4_p15_checkpoint_manifest_sha256": ckpt_out_sha,
            "w4_p15_checkpoint_verify": ckpt_verify,
            "w4_p15_signals_bundle_manifests_sha256": signals_bundle_manifests,
            "w4_p17_daily_futures_limit_states_days": len(daily_fut_limit_states),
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
            "standalone_wave3_baseline_daily_mean_bp": standalone_w3_means,
            "standalone_wave3_matched_baseline_daily_mean_bp": standalone_w3_matched_means,
            "trial_ledger_update": tl_res,
            "wall_seconds": round(time.monotonic() - t0, 3),
            "peak_rss_gib": round(_peak_rss_gib(), 3),
        }
        assert_zero_security_codes(summary_308d)
        summary_tmp.write_bytes(
            (json.dumps(summary_308d, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        )

        readiness_exam: dict[str, Any] = {
            "schema": "t0fp.wave4.joint_oof_readiness_receipt.v3",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "step4b_phase": str(step4b_phase),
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
            "w4_p13_stagnation_breaker_matched": bool(g2_res["stagnation_circuit_breaker"]),
            "gate_g2_triage_verdict": str(g2_res["gate_g2_decision"]),
            "gate_g2_decision": str(g2_res["gate_g2_decision"]),
            "auto_advance_wave5": bool(g2_res["auto_advance_wave5"]),
            "human_review_pause": bool(g2_res["human_review_pause"]),
            "branch_circuit_break": bool(g2_res["branch_circuit_break"]),
            "target_achieved_stop": bool(g2_res["target_achieved_stop"]),
            "hard_stop_before_wave5": bool(g2_res["hard_stop_before_wave5"]),
            "physical_bottleneck_triage": g2_res["physical_bottleneck_triage"],
            "mbb_max_t_audit": g2_res["mbb_max_t_audit"],
            "gate_g2_rule_spec": build_gate_g2_preregistration_spec(),
            "data_boundary_disclosures": _build_data_boundary_disclosures(),
            "passed": bool(
                mat_w4["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
                and mat_w4["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
                and p14_summary["passed"]
                and ckpt_verify["verified"]
                and tl_res["post_trial_counts"] == {"XSHE": 9, "XSHG": 4}
            ),
        }
        assert_zero_security_codes(readiness_exam)
        readiness_tmp.write_bytes(
            (json.dumps(readiness_exam, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        )

        lock_final_doc = {
            "schema": "t0fp.wave4.step4b_start_lock.v1",
            "git_revision": str(git_revision),
            "started_at_utc": lock_started_utc,
            "finalized_at_utc": datetime.now(timezone.utc).isoformat(),
            "finalized": True,
            "watch_max_hours": float(watch_max_hours),
            "oof_exam_initiated": True,
            "step4b_phase": str(step4b_phase),
        }
        assert_zero_security_codes(lock_final_doc)
        lock_tmp.write_bytes(
            (json.dumps(lock_final_doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        )

        if deps.get("fail_before_atomic_commit", False):
            raise RuntimeError("injected crash before atomic TrialLedger commit")

        commit_pairs = (
            (ckpt_out_tmp, ckpt_out_final),
            (summary_tmp, summary_final),
            (readiness_tmp, readiness_final),
            (tl_xshe_tmp, tl_xshe_out),
            (tl_xshg_tmp, tl_xshg_out),
            (lock_tmp, lock_p),
        )
        for src_tmp, dst_fin in commit_pairs:
            os.replace(src_tmp, dst_fin)
    except Exception:
        for tp in staged_tmps:
            if tp.exists():
                tp.unlink()
        raise

    sum_files = [
        "wenjie_w4_merged_feature_manifest.json",
        WARMUP_CURVES_FILENAME,
        "wave4_joint_oof_checkpoint_manifest.json",
        "wave4_joint_oof_308d_summary.json",
        "trial_ledger_xshe_wave4.json",
        "trial_ledger_xshg_wave4.json",
        "wave4_joint_oof_readiness_receipt.json",
        STEP4B_START_LOCK_FILENAME,
    ]
    lines = [f"{file_sha256(out_dir / fn)}  {fn}" for fn in sum_files if (out_dir / fn).is_file()]
    for mfn in sig_bundle_manifest_files:
        mp_f = ckpt_dir / mfn
        if mp_f.is_file():
            lines.append(f"{file_sha256(mp_f)}  ckpt_step4b/{mfn}")
    sums_tmp = (out_dir / "SHA256SUMS.txt").with_suffix(".txt.tmp")
    sums_tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(sums_tmp, out_dir / "SHA256SUMS.txt")
    return readiness_exam


def verify_v4_and_unlock_step4b(
    *,
    inputs_dir: Path,
    out_dir: Path,
    repo_root: Path | None = None,
    readiness_receipt_path: Path | None = None,
    warmup_curves_path: Path | None = None,
    w3_parity_receipt_path: Path | None = None,
    cgroup_shmem_bytes: int | None = None,
    cgroup_peak_anon_bytes: int | None = None,
    gate_days: int = 117,
    full_days: int = 425,
    limit_gib: float = 85.0,
    max_w3_parity_diff_bp: float = 0.05,
    git_status_fn: Any = None,
    git_head_fn: Any = None,
) -> dict[str, Any]:
    """A3：无二次 LLM 盲审确定性验收解锁门，全绿即落盘 v4_deterministic_unlock_receipt.json (step4b_unlocked=true)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    rr_p = Path(readiness_receipt_path) if readiness_receipt_path is not None else (out_dir / "wenjie_w4_phase_a_readiness_receipt.json")
    cc_p = Path(warmup_curves_path) if warmup_curves_path is not None else (out_dir / WARMUP_CURVES_FILENAME)
    wp_p = Path(w3_parity_receipt_path) if w3_parity_receipt_path is not None else (out_dir / "wenjie_w4_phase_a_w3_warmup_parity_receipt.json")
    eff_repo = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[2]

    violations: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    readiness_doc = json.loads(rr_p.read_text(encoding="utf-8")) if rr_p.is_file() else {}
    curves_doc = json.loads(cc_p.read_text(encoding="utf-8")) if cc_p.is_file() else {}
    parity_doc = json.loads(wp_p.read_text(encoding="utf-8")) if wp_p.is_file() else {}

    if not rr_p.is_file():
        violations.append({"check": "files", "message": f"缺少预热就绪回执: {rr_p.name}"})
    if not cc_p.is_file():
        violations.append({"check": "files", "message": f"缺少 117d 预热曲线文件: {cc_p.name}"})
    if not wp_p.is_file():
        violations.append({"check": "files", "message": f"缺少波次 3 117d 对拍回执: {wp_p.name}"})

    # 1. 工作区零 git diff + HEAD 一致性
    if git_status_fn is not None:
        porcelain = str(git_status_fn()).strip()
    else:
        porcelain = subprocess.check_output(
            ["git", "-C", str(eff_repo), "status", "--porcelain"], text=True, timeout=10,
        ).strip()
    if git_head_fn is not None:
        head_rev = str(git_head_fn()).strip()
    else:
        head_rev = subprocess.check_output(
            ["git", "-C", str(eff_repo), "rev-parse", "HEAD"], text=True, timeout=10,
        ).strip()
    rr_rev = str(readiness_doc.get("git_revision") or "")
    rev_match = bool(rr_rev) and rr_rev != "unknown" and (rr_rev == head_rev)
    git_clean_ok = (porcelain == "") and rev_match
    checks["zero_git_diff"] = {"passed": git_clean_ok, "porcelain_empty": (porcelain == ""), "head_revision": head_rev, "readiness_git_revision": rr_rev, "revision_match": rev_match}
    if not git_clean_ok:
        violations.append({"check": "zero_git_diff", "message": f"工作区存在未提交改动或 git_revision 不匹配: clean={porcelain == ''}, rev_match={rev_match}"})

    # 2. oof_days_touched == 0
    oof_vals = {
        "readiness": readiness_doc.get("oof_days_touched"),
        "curves": curves_doc.get("oof_days_touched"),
        "parity": parity_doc.get("oof_days_touched"),
    }
    oof_ok = all(v == 0 and not isinstance(v, bool) for v in oof_vals.values())
    checks["oof_days_touched_zero"] = {"passed": oof_ok, "values": oof_vals}
    if not oof_ok:
        violations.append({"check": "oof_days_touched_zero", "message": f"oof_days_touched 不全为 0: {oof_vals}"})

    # 3. TrialLedger 8/3
    tl_err: str | None = None
    tl_ok = False
    try:
        verify_inherited_trial_ledgers(
            inputs_dir / "trial_ledger_xshe_wave3.json",
            inputs_dir / "trial_ledger_xshg_wave3.json",
            expected_xshe=8,
            expected_xshg=3,
        )
        w4_exists = (out_dir / "trial_ledger_xshe_wave4.json").exists() or (out_dir / "trial_ledger_xshg_wave4.json").exists()
        rr_untouched = readiness_doc.get("trial_counts_untouched") == {"XSHE": 8, "XSHG": 3}
        tl_ok = (not w4_exists) and rr_untouched
        if w4_exists:
            tl_err = "检测到 wave4 TrialLedger 已存在"
        elif not rr_untouched:
            tl_err = f"readiness trial_counts_untouched 异常: {readiness_doc.get('trial_counts_untouched')!r}"
    except Exception as exc:
        tl_err = str(exc)
    checks["trial_ledger_8_3"] = {"passed": tl_ok, "error": tl_err}
    if not tl_ok:
        violations.append({"check": "trial_ledger_8_3", "message": tl_err or "TrialLedger 8/3 校验失败"})

    # 4. 资金守恒误差 < 1e-6 RMB
    cons_vals: dict[str, float | None] = {}
    for nm, raw_v in (
        ("readiness_ledger", (readiness_doc.get("ledger_summary") or {}).get("max_conservation_err_rmb")),
        ("curves", curves_doc.get("max_conservation_err_rmb")),
        ("stress_suite", (readiness_doc.get("w4_p15_stress_suite") or {}).get("max_conservation_err_rmb")),
        ("parity", parity_doc.get("max_conservation_err_rmb")),
    ):
        if raw_v is None:
            cons_vals[nm] = None
        else:
            fv = float(raw_v)
            cons_vals[nm] = fv if math.isfinite(fv) else None
    req_cons = [cons_vals["readiness_ledger"], cons_vals["curves"]]
    present_cons = [v for v in cons_vals.values() if v is not None]
    cons_ok = all(v is not None and v < float(EQUITY_CONSERVATION_TOL_RMB) for v in req_cons) and all(
        v < float(EQUITY_CONSERVATION_TOL_RMB) for v in present_cons
    )
    checks["conservation_lt_1e6_rmb"] = {"passed": cons_ok, "tol_rmb": float(EQUITY_CONSERVATION_TOL_RMB), "values": cons_vals}
    if not cons_ok:
        violations.append({"check": "conservation_lt_1e6_rmb", "message": f"资金守恒误差未过 < 1e-6 RMB: {cons_vals}"})

    # 5. 预热容量曲线 passed
    curves_ok = (
        curves_doc.get("passed") is True
        and int(curves_doc.get("n_days", -1)) == 117
        and readiness_doc.get("passed") is True
        and readiness_doc.get("warmup_capital_curves_passed") is True
    )
    checks["warmup_capital_curves_passed"] = {
        "passed": curves_ok,
        "curves_passed": bool(curves_doc.get("passed") is True),
        "curves_n_days": curves_doc.get("n_days"),
        "readiness_passed": bool(readiness_doc.get("passed") is True),
        "readiness_curves_passed": bool(readiness_doc.get("warmup_capital_curves_passed") is True),
    }
    if not curves_ok:
        violations.append({"check": "warmup_capital_curves_passed", "message": "117d 预热资金曲线或就绪回执未通过"})

    # 6. 波次 3 117d 对拍偏差 < 0.05 bp
    p_pure = parity_doc.get("max_abs_pure_t0_bp_diff")
    p_cb = parity_doc.get("max_abs_curve_b_bp_diff")
    p_pure_f = float(p_pure) if (p_pure is not None and math.isfinite(float(p_pure))) else None
    p_cb_f = float(p_cb) if (p_cb is not None and math.isfinite(float(p_cb))) else None
    parity_ok = (
        parity_doc.get("passed") is True
        and p_pure_f is not None
        and p_pure_f < float(max_w3_parity_diff_bp)
        and (p_cb_f is None or p_cb_f < float(max_w3_parity_diff_bp))
    )
    checks["wave3_117d_parity_lt_0_05_bp"] = {
        "passed": parity_ok,
        "threshold_bp": float(max_w3_parity_diff_bp),
        "max_abs_pure_t0_bp_diff": p_pure_f,
        "max_abs_curve_b_bp_diff": p_cb_f,
        "parity_receipt_passed": bool(parity_doc.get("passed") is True),
    }
    if not parity_ok:
        violations.append({"check": "wave3_117d_parity_lt_0_05_bp", "message": f"波次 3 117d 对拍未过 < {max_w3_parity_diff_bp} bp"})

    # 7. Linux cgroup memory.stat 分项外推 <= 85 GiB
    rr_cg_adm = readiness_doc.get("cgroup_component_memory_admission") or {}
    rr_cg_stat = readiness_doc.get("cgroup_memory_stat") or {}
    eff_shmem = (
        cgroup_shmem_bytes
        if cgroup_shmem_bytes is not None
        else (rr_cg_adm.get("shmem_bytes") if rr_cg_adm.get("shmem_bytes") is not None else rr_cg_stat.get("shmem_bytes"))
    )
    eff_anon = (
        cgroup_peak_anon_bytes
        if cgroup_peak_anon_bytes is not None
        else (rr_cg_adm.get("peak_anon_bytes") if rr_cg_adm.get("peak_anon_bytes") is not None else rr_cg_stat.get("peak_anon_bytes"))
    )
    if eff_shmem is None or eff_anon is None:
        mem_adm: dict[str, Any] = {"available": False, "passed": False, "reason": "missing_shmem_or_peak_anon_bytes"}
        violations.append({"check": "cgroup_memory_stat_le_85_gib", "message": "缺少 Linux cgroup memory.stat (shmem/peak_anon)"})
    else:
        mem_adm = evaluate_cgroup_component_memory_admission(
            eff_shmem,
            eff_anon,
            gate_days=gate_days,
            full_days=full_days,
            limit_gib=limit_gib,
            baseline_anon_bytes=(
                rr_cg_adm.get("baseline_anon_bytes")
                if rr_cg_adm.get("baseline_anon_bytes") is not None
                else rr_cg_stat.get("baseline_anon_bytes")
            ),
            resident_panel_anon_delta_bytes=(
                rr_cg_adm.get("resident_panel_anon_delta_bytes")
                if rr_cg_adm.get("resident_panel_anon_delta_bytes") is not None
                else rr_cg_stat.get("resident_panel_anon_delta_bytes")
            ),
            fit_transient_anon_bytes=(
                rr_cg_adm.get("fit_transient_anon_bytes")
                if rr_cg_adm.get("fit_transient_anon_bytes") is not None
                else rr_cg_stat.get("fit_transient_anon_bytes")
            ),
            ledger_baseline_anon_bytes=(
                rr_cg_adm.get("ledger_baseline_anon_bytes")
                if rr_cg_adm.get("ledger_baseline_anon_bytes") is not None
                else rr_cg_stat.get("ledger_baseline_anon_bytes")
            ),
            ledger_phase_anon_delta_bytes=(
                rr_cg_adm.get("ledger_phase_anon_delta_bytes")
                if rr_cg_adm.get("ledger_phase_anon_delta_bytes") is not None
                else rr_cg_stat.get("ledger_phase_anon_delta_bytes")
            ),
            structural_ledger_ctx_bytes=(
                rr_cg_adm.get("structural_ledger_ctx_bytes")
                if rr_cg_adm.get("structural_ledger_ctx_bytes") is not None
                else rr_cg_stat.get("structural_ledger_ctx_bytes")
            ),
            gate_eval_days=(
                rr_cg_stat.get("gate_eval_days")
                if rr_cg_stat.get("gate_eval_days") is not None
                else gate_days
            ),
            full_oof_days=float(rr_cg_stat.get("full_oof_days", 308)),
            signal_sets_k=float(rr_cg_stat.get("signal_sets_k", 3)),
        )
        if not mem_adm["passed"]:
            violations.append({
                "check": "cgroup_memory_stat_le_85_gib",
                "message": f"memory.stat 外推 {mem_adm['projected_total_gib']} GiB > {limit_gib} GiB",
            })
    checks["cgroup_memory_stat_le_85_gib"] = mem_adm

    unlocked = len(violations) == 0
    receipt: dict[str, Any] = {
        "schema": "t0fp.wave4.v4_deterministic_unlock_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": head_rev,
        "step4b_unlocked": unlocked,
        "passed": unlocked,
        "oof_days_touched": 0,
        "database_queries": 0,
        "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
        "checks": checks,
        "violations": violations,
    }
    _write_clean_json(out_dir / "v4_deterministic_unlock_receipt.json", receipt)
    return receipt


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
    max_warmup_days: int | None = None,
    snap_prefix_by_market: Mapping[str, str] | None = None,
    step4b_deps: Mapping[str, Any] | None = None,
    step4b_phase: str = "all",
    step4b_markets: str = "all",
    include_w3_signals: bool = True,
    step4b_w3_markets: str = "all",
    local_s3_root: Path | None = None,
    regime_mode: str = "opening_anchor_only",
    enable_market_drift_head: bool = False,
    allow_formal_trial_ledger_burn: bool = False,
    szse344_s3_prefix: str = S3_SZSE344_DEV425_PREFIX,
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
            snap_prefix_by_market=snap_prefix_by_market,
            step4b_deps=step4b_deps,
            step4b_phase=step4b_phase,
            step4b_markets=step4b_markets,
            include_w3_signals=include_w3_signals,
            step4b_w3_markets=step4b_w3_markets,
            local_s3_root=local_s3_root,
            allow_formal_trial_ledger_burn=allow_formal_trial_ledger_burn,
        )

    w3_adm = _load_w3_admitted_cols(inputs_dir)
    exec_cost_phi_table = load_exec_cost_and_phi_table(
        inputs_dir, warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )
    r7_mb = exec_cost_phi_table.r7_by_market_board or json.loads(
        (inputs_dir / "asymmetric_exec_cost_table_warmup117d.json").read_text(encoding="utf-8")
    ).get("r7_by_market_board", {})

    book_doc = json.loads((inputs_dir / "book.json").read_text(encoding="utf-8"))
    book_slice_model = BookSliceImpactModel(book_doc)
    s3 = make_wave4_readonly_s3(local_s3_root, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    catalog = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    all_dates = list_trading_dates_from_s3(s3, max_date=WARMUP_CUTOFF_DATE)
    warmup_all = [d for d in all_dates if WARMUP_START_DATE <= d <= WARMUP_END_DATE]
    if not warmup_all or max(warmup_all) > WARMUP_CUTOFF_DATE:
        raise CausalLeakageError("预热期日历越过 2024-06-28")

    if stage == "phase-a-w3-warmup-parity":
        return _execute_phase_a_w3_warmup_parity(
            inputs_dir=inputs_dir,
            out_dir=out_dir,
            warmup_all=warmup_all,
            w3_adm=w3_adm,
            s3=s3,
            catalog=catalog,
            eff_w=eff_w,
            eff_tpw=eff_tpw,
            git_revision=git_revision,
            t0=t0,
        )

    if stage in ("phase-a-mem-point-60d", "phase-a-mem-point-90d"):
        default_sub = 90 if stage == "phase-a-mem-point-90d" else 60
        mem_tag = "mem90d" if stage == "phase-a-mem-point-90d" else "mem60d"
        n_sub = int(max_warmup_days) if max_warmup_days is not None else default_sub
        if n_sub < 10 or n_sub > len(warmup_all):
            raise ValueError(f"{stage} max_warmup_days 须在 [10, {len(warmup_all)}] 区间，实得 {n_sub}")
        sub_dates = warmup_all[-n_sub:]
        manifest_p = out_dir / "wenjie_w4_merged_feature_manifest.json"
        if manifest_p.is_file():
            manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
            if not manifest.get("w4_p11_all_7_passed_both_markets", False):
                raise ValueError("复用 merged_feature_manifest 未通过 W4-P11 七重断言")
            mount_s = 0.0
        else:
            t_mount0 = time.monotonic()
            manifest = mount_and_screen_wenjie_track2_warmup(
                s3_get_large=s3.get_large,
                warmup_dates=sub_dates,
                w4_unlock_manifest_path=inputs_dir / "wave4_column_unlock_manifest.json",
                w3_admitted_by_market=w3_adm,
                max_date=WARMUP_CUTOFF_DATE,
                warmup_cutoff_date=WARMUP_CUTOFF_DATE,
                prefetch_workers=prefetch_workers,
            )
            mount_s = time.monotonic() - t_mount0
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
        fut_bundle = load_dominant_futures_and_intraday(
            s3=s3, catalog=catalog, cache_dir=out_dir / f"cache_{mem_tag}", dates=sub_dates, max_date=WARMUP_CUTOFF_DATE,
        )
        fold_starts_sub = _biweekly_warmup_fold_starts(
            sub_dates, seed_days=min(35, max(10, len(sub_dates) - 20)), step_days=20
        )
        t_eng0 = time.monotonic()
        eng_res = _run_real_panel_continuous_engine(
            stage=stage,
            load_dates=sub_dates,
            eval_dates=sub_dates,
            fold_starts=fold_starts_sub,
            inputs_dir=inputs_dir,
            w3_adm=w3_adm,
            r7_mb=r7_mb,
            s3=s3,
            catalog=catalog,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            ckpt_dir=out_dir / f"ckpt_{mem_tag}",
            git_revision=git_revision,
            config_obj={"stage": stage, "warmup_days": len(sub_dates), "fold_starts": fold_starts_sub, "w": eff_w, "tpw": eff_tpw},
            ensemble_specs=DEFAULT_ENSEMBLE_SPECS,
            merged_feature_manifest=manifest,
            pit_members=pit_members,
            book_model=book_slice_model,
            stopping_cfg=StoppingAndReplacementConfig(),
            exec_cost_phi_table=exec_cost_phi_table,
            intraday_1m_series=fut_bundle["intraday_1m_series"],
            max_core_rows=300_000,
            max_val_rows=150_000,
            max_test_rows=None,
            max_signals_per_fold=None,
            prefetch_workers=prefetch_workers,
            snap_prefix_by_market=snap_prefix_by_market,
        )
        eng_s = time.monotonic() - t_eng0
        peak_gib = _peak_rss_gib()
        wall_s = time.monotonic() - t0
        receipt_mem = {
            "schema": f"t0fp.wave4.phase_a_{mem_tag}_receipt.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": stage,
            "oof_days_touched": 0,
            "database_queries": 0,
            "s3fs_used": False,
            "max_warmup_date": sub_dates[-1],
            "warmup_day_count": len(sub_dates),
            "fold_starts": fold_starts_sub,
            "max_core_rows": 300_000,
            "max_val_rows": 150_000,
            "zero_copy_index_only_tasks": True,
            "workers": eff_w,
            "threads_per_worker": eff_tpw,
            "wall_seconds": round(wall_s, 3),
            "mount_seconds": round(mount_s, 3),
            "engine_seconds": round(eng_s, 3),
            "panel_load_seconds": eng_res["load_total_seconds"],
            "fit_seconds_by_market": eng_res["fit_seconds_by_market"],
            "ledger_replay_seconds": eng_res["ledger_replay_seconds"],
            "attach_audits": eng_res["attach_audits"],
            "peak_rss_gib": round(peak_gib, 3),
            "peak_rss_bytes": int(round(peak_gib * (1024.0 ** 3))),
            "w4_p11_all_7_passed_both_markets": bool(manifest["w4_p11_all_7_passed_both_markets"]),
            "w4_p14_passed": bool(eng_res["w4_p14_summary"]["passed"]),
            "max_conservation_err_rmb": float(eng_res["ledger_summary"]["max_conservation_err_rmb"]),
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "data_boundary_disclosures": _build_data_boundary_disclosures(fold_starts_sub),
            "passed": bool(
                manifest["w4_p11_all_7_passed_both_markets"]
                and eng_res["w4_p14_summary"]["passed"]
                and float(eng_res["ledger_summary"]["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and peak_gib < 85.0
            ),
        }
        _write_clean_json(out_dir / f"wenjie_w4_phase_a_{mem_tag}_receipt.json", receipt_mem)
        return receipt_mem

    if stage == "phase-a-speed-gate":
        load_days = warmup_all[-31:-1]  # 30 real warmup days <= 2024-06-27
        gate_days = warmup_all[-5:-1]   # 4 real eval days (2024-06-24..2024-06-27)
        with CgroupMemorySampler(interval_s=0.5) as cg_sampler_sg:
            t_mount0 = time.monotonic()
            manifest = mount_and_screen_wenjie_track2_warmup(
                s3_get_large=s3.get_large,
                warmup_dates=gate_days,
                w4_unlock_manifest_path=inputs_dir / "wave4_column_unlock_manifest.json",
                w3_admitted_by_market=w3_adm,
                max_date=WARMUP_CUTOFF_DATE,
                warmup_cutoff_date=WARMUP_CUTOFF_DATE,
                prefetch_workers=prefetch_workers,
                min_corr_overlap=10,
            )
            mount_s = time.monotonic() - t_mount0
            pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
            fut_bundle = load_dominant_futures_and_intraday(
                s3=s3, catalog=catalog, cache_dir=out_dir / "cache_speed_gate", dates=load_days, max_date=WARMUP_CUTOFF_DATE,
            )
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
                exec_cost_phi_table=exec_cost_phi_table,
                intraday_1m_series=fut_bundle["intraday_1m_series"],
                max_core_rows=300_000,
                max_val_rows=150_000,
                max_test_rows=None,
                max_signals_per_fold=None,
                prefetch_workers=prefetch_workers,
                snap_prefix_by_market=snap_prefix_by_market,
                cg_sampler=cg_sampler_sg,
            )
        cg_stat_sg = cg_sampler_sg.summary()
        eng_cg_sg = eng_res.get("cgroup_memory_stat") or {}
        cg_stat_sg["structural_ledger_ctx_bytes"] = eng_cg_sg.get("structural_ledger_ctx_bytes", 0)
        cg_stat_sg["gate_eval_days"] = len(gate_days)
        cg_stat_sg["full_oof_days"] = 308
        cg_stat_sg["signal_sets_k"] = 3
        nl_proj = compute_wave4_capped_308d_oof_projection(
            load_seconds=float(eng_res["load_total_seconds"]),
            ledger_replay_seconds=float(eng_res["ledger_replay_seconds"]),
            fit_seconds_by_market=eng_res["fit_seconds_by_market"],
            gate_train_rows_by_market=eng_res["train_rows_by_market"],
            n_gate_load_days=len(load_days),
            n_gate_eval_days=len(gate_days),
            n_gate_mature_days=max(1, len(load_days) - len(gate_days)),
            oof_fold_mature_days=[117 + 21 * k for k in range(FORMAL_OOF_FOLD_COUNT)],
            n_gate_folds=1,
            n_full_load_days=425,
            n_oof_days=308,
            gate_horizons_by_market={"XSHE": len(_XSHE_LOAD_HORIZONS), "XSHG": len(_XSHG_LOAD_HORIZONS)},
            full_horizons_by_market={"XSHE": 6, "XSHG": 6},
            gate_max_core_rows=MAX_CORE_TRAIN_ROWS,
            full_max_core_rows=MAX_CORE_TRAIN_ROWS,
            gate_max_val_rows=MAX_VAL_CAL_ROWS,
            full_max_val_rows=MAX_VAL_CAL_ROWS,
        )
        full_pipe_proj = compute_step4b_full_pipeline_projection(
            nl_proj=nl_proj,
            gate_ensemble_size=1,
            full_ensemble_size=len(DEFAULT_ENSEMBLE_SPECS),
            gate_max_core_rows=MAX_CORE_TRAIN_ROWS,
            full_max_core_rows=MAX_CORE_TRAIN_ROWS,
            gate_max_val_rows=MAX_VAL_CAL_ROWS,
            full_max_val_rows=MAX_VAL_CAL_ROWS,
            gate_n_folds=1,
            full_n_folds=FORMAL_OOF_FOLD_COUNT,
            n_eval_matrices=3,
        )
        if cg_stat_sg.get("available") and cg_stat_sg.get("shmem_bytes") is not None and cg_stat_sg.get("peak_anon_bytes") is not None:
            cg_adm_sg: dict[str, Any] = evaluate_cgroup_component_memory_admission(
                cg_stat_sg["shmem_bytes"],
                cg_stat_sg["peak_anon_bytes"],
                gate_days=len(load_days),
                full_days=425,
                limit_gib=85.0,
                baseline_anon_bytes=cg_stat_sg.get("baseline_anon_bytes"),
                resident_panel_anon_delta_bytes=cg_stat_sg.get("resident_panel_anon_delta_bytes"),
                fit_transient_anon_bytes=cg_stat_sg.get("fit_transient_anon_bytes"),
                ledger_baseline_anon_bytes=cg_stat_sg.get("ledger_baseline_anon_bytes"),
                ledger_phase_anon_delta_bytes=cg_stat_sg.get("ledger_phase_anon_delta_bytes"),
                structural_ledger_ctx_bytes=cg_stat_sg.get("structural_ledger_ctx_bytes"),
                gate_eval_days=len(gate_days),
                full_oof_days=308,
                signal_sets_k=3,
            )
            cg_mem_ok_sg = bool(cg_adm_sg["passed"])
        else:
            cg_adm_sg = {"available": False, "passed": None, "reason": "linux_cgroup_unavailable"}
            cg_mem_ok_sg = True
        wall_s = time.monotonic() - t0
        proj_117d_s = (
            mount_s * (117.0 / float(len(gate_days)))
            + float(eng_res["load_total_seconds"]) * (117.0 / float(len(load_days)))
            + sum(eng_res["fit_seconds_by_market"].values()) * 4.0
            + float(eng_res["ledger_replay_seconds"]) * 10.0
        )
        peak_gib_sg = _peak_rss_gib()
        receipt = {
            "schema": "t0fp.wave4.phase_a_speed_gate_receipt.v2",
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
            "zero_copy_index_only_tasks": True,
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
            "step4b_full_pipeline_projection": full_pipe_proj,
            "recommended_watch_max_hours": float(full_pipe_proj["recommended_watch_max_hours"]),
            "cgroup_memory_stat": cg_stat_sg,
            "cgroup_component_memory_admission": cg_adm_sg,
            "gate_g2_rule_spec": build_gate_g2_preregistration_spec(),
            "data_boundary_disclosures": _build_data_boundary_disclosures([gate_days[0]]),
            "peak_rss_gib": round(peak_gib_sg, 3),
            "peak_rss_bytes": int(round(peak_gib_sg * (1024.0 ** 3))),
            "attach_audits": eng_res["attach_audits"],
            "km_tail_loss_audit": eng_res["km_tail_loss_audit"],
            "ac2_stopping_telemetry": eng_res["ac2_stopping_telemetry"],
            "ac2_rmb_replacement_telemetry": eng_res["ac2_rmb_replacement_telemetry"],
            "ac3_q_star_telemetry": eng_res["ac3_q_star_telemetry"],
            "signals_by_fold_start": eng_res["signals_by_fold_start"],
            "mkt_drift_audit": eng_res["mkt_drift_audit"],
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
                and peak_gib_sg < 85.0
                and cg_mem_ok_sg
                and proj_117d_s <= 3600.0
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
            max_date=WARMUP_CUTOFF_DATE,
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
        warmup_fut_limit_states = derive_daily_futures_limit_states(fut_bundle, warmup_all)
        fold_starts = _biweekly_warmup_fold_starts(warmup_all, seed_days=35, step_days=20)
        locked_stop_cfg = StoppingAndReplacementConfig()

        with CgroupMemorySampler(interval_s=0.5) as cg_sampler_wu:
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
                exec_cost_phi_table=exec_cost_phi_table,
                intraday_1m_series=fut_bundle["intraday_1m_series"],
                max_core_rows=300_000,
                max_val_rows=150_000,
                max_test_rows=None,
                max_signals_per_fold=None,
                prefetch_workers=prefetch_workers,
                snap_prefix_by_market=snap_prefix_by_market,
                cg_sampler=cg_sampler_wu,
            )
            eng_s = time.monotonic() - t_eng0

            # G5：在 117 日预热期（<= 2024-06-28, 0 OOF）唯一按 pure_t0_net_bp 锁定 7 切片资金拐点与 ARCH4 死区
            cg_sampler_wu.set_phase("ledger_curves")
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
            warmup_monthly_sw = _build_monthly_slice_weights_by_date(
                dates_all=warmup_all,
                eval_dates=warmup_all,
                close_marks=eng_res["all_close_marks"],
                turnover_3m=eng_res["all_turnover_3m"],
                vol_bp=eng_res["all_vol_bp"],
                depth_rmb=eng_res["all_depth_rmb"],
                pit_members=pit_members,
                code_meta=code_meta,
            )
            warmup_intraday_q = eng_res.get("all_intraday_panel_quotes") or {}
            warmup_corp_act = eng_res.get("all_daily_corp_actions") or {}
            w4_daily_lu = _merge_pit_limits_with_fallback(eng_res.get("all_pit_limit_up"), daily_lu)
            w4_daily_ld = _merge_pit_limits_with_fallback(eng_res.get("all_pit_limit_down"), daily_ld)
            curves = scan_warmup_capital_curves(
                dates=warmup_all,
                universe=code_meta,
                slice_weights=slice_weights,
                signals=eng_res["all_signals"],
                daily_close_marks=eng_res["all_close_marks"],
                daily_limit_ups=w4_daily_lu,
                daily_limit_downs=w4_daily_ld,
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
                enable_w4_waterfilling_q_star=True,
                arch2_min_f_fut=0.0,
                intraday_panel_quotes=warmup_intraday_q,
                daily_corp_actions=warmup_corp_act,
                monthly_pit_rebalance=True,
                monthly_slice_weights_by_date=warmup_monthly_sw,
                max_workers=min(12, eff_w * eff_tpw),
            )
            deadband_lock = _lock_arch4_deadband_on_warmup(
                warmup_dates=warmup_all,
                code_meta=code_meta,
                slice_weights=slice_weights,
                signals=eng_res["all_signals"],
                close_marks=eng_res["all_close_marks"],
                daily_lu=w4_daily_lu,
                daily_ld=w4_daily_ld,
                daily_fut_marks=fut_bundle["daily_futures_marks"],
                spot_idx_marks=spot_idx_marks,
                intraday_fut_marks=fut_bundle["intraday_futures_marks"],
                daily_futures_limit_states=warmup_fut_limit_states,
                switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
                max_workers=min(4, eff_w * eff_tpw),
                intraday_panel_quotes=warmup_intraday_q,
                daily_corp_actions=warmup_corp_act,
                monthly_pit_rebalance=True,
                monthly_slice_weights_by_date=warmup_monthly_sw,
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
        # 基于实测 117d (300k/150k) 预热外推全链路 Step 4.B 工期
        gate_mature_days_wu = max(1, sum(max(0, warmup_all.index(fs) - 1) for fs in fold_starts))
        nl_proj_wu = compute_wave4_capped_308d_oof_projection(
            load_seconds=float(eng_res["load_total_seconds"]),
            ledger_replay_seconds=float(eng_res["ledger_replay_seconds"]),
            fit_seconds_by_market=eng_res["fit_seconds_by_market"],
            gate_train_rows_by_market=eng_res["train_rows_by_market"],
            n_gate_load_days=len(warmup_all),
            n_gate_eval_days=len(warmup_all),
            n_gate_mature_days=gate_mature_days_wu,
            oof_fold_mature_days=[117 + 21 * k for k in range(FORMAL_OOF_FOLD_COUNT)],
            n_gate_folds=max(1, len(fold_starts)),
            n_full_load_days=425,
            n_oof_days=308,
            gate_horizons_by_market={"XSHE": len(_XSHE_LOAD_HORIZONS), "XSHG": len(_XSHG_LOAD_HORIZONS)},
            full_horizons_by_market={"XSHE": 6, "XSHG": 6},
            gate_max_core_rows=MAX_CORE_TRAIN_ROWS,
            full_max_core_rows=MAX_CORE_TRAIN_ROWS,
            gate_max_val_rows=MAX_VAL_CAL_ROWS,
            full_max_val_rows=MAX_VAL_CAL_ROWS,
        )
        full_pipe_proj_wu = compute_step4b_full_pipeline_projection(
            nl_proj=nl_proj_wu,
            gate_ensemble_size=len(DEFAULT_ENSEMBLE_SPECS),
            full_ensemble_size=len(DEFAULT_ENSEMBLE_SPECS),
            gate_max_core_rows=MAX_CORE_TRAIN_ROWS,
            full_max_core_rows=MAX_CORE_TRAIN_ROWS,
            gate_max_val_rows=MAX_VAL_CAL_ROWS,
            full_max_val_rows=MAX_VAL_CAL_ROWS,
            gate_n_folds=max(1, len(fold_starts)),
            full_n_folds=FORMAL_OOF_FOLD_COUNT,
            n_eval_matrices=3,
        )
        cg_stat_wu = cg_sampler_wu.summary()
        eng_cg_wu = eng_res.get("cgroup_memory_stat") or {}
        cg_stat_wu["structural_ledger_ctx_bytes"] = eng_cg_wu.get("structural_ledger_ctx_bytes", 0)
        cg_stat_wu["gate_eval_days"] = len(warmup_all)
        cg_stat_wu["full_oof_days"] = 308
        cg_stat_wu["signal_sets_k"] = 3
        if cg_stat_wu.get("available") and cg_stat_wu.get("shmem_bytes") is not None and cg_stat_wu.get("peak_anon_bytes") is not None:
            cg_adm_wu: dict[str, Any] = evaluate_cgroup_component_memory_admission(
                cg_stat_wu["shmem_bytes"],
                cg_stat_wu["peak_anon_bytes"],
                gate_days=len(warmup_all),
                full_days=425,
                limit_gib=85.0,
                baseline_anon_bytes=cg_stat_wu.get("baseline_anon_bytes"),
                resident_panel_anon_delta_bytes=cg_stat_wu.get("resident_panel_anon_delta_bytes"),
                fit_transient_anon_bytes=cg_stat_wu.get("fit_transient_anon_bytes"),
                ledger_baseline_anon_bytes=cg_stat_wu.get("ledger_baseline_anon_bytes"),
                ledger_phase_anon_delta_bytes=cg_stat_wu.get("ledger_phase_anon_delta_bytes"),
                structural_ledger_ctx_bytes=cg_stat_wu.get("structural_ledger_ctx_bytes"),
                gate_eval_days=len(warmup_all),
                full_oof_days=308,
                signal_sets_k=3,
            )
            cg_mem_ok_wu = bool(cg_adm_wu["passed"])
        else:
            cg_adm_wu = {"available": False, "passed": None, "reason": "linux_cgroup_unavailable"}
            cg_mem_ok_wu = True
        wall_s = time.monotonic() - t0
        peak_gib_wu = _peak_rss_gib()
        readiness = {
            "schema": "t0fp.wave4.phase_a_readiness_receipt.v2",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": stage,
            "data_source": "wenjie_real_warmup_panels_and_track2_s3",
            "oof_days_touched": 0,
            "database_queries": 0,
            "s3fs_used": False,
            "idx_test_downsampled": False,
            "max_signals_per_fold": None,
            "max_core_rows": MAX_CORE_TRAIN_ROWS,
            "max_val_rows": MAX_VAL_CAL_ROWS,
            "zero_copy_index_only_tasks": True,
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
            "nonlinear_projection_308d": nl_proj_wu,
            "step4b_full_pipeline_projection": full_pipe_proj_wu,
            "recommended_watch_max_hours": float(full_pipe_proj_wu["recommended_watch_max_hours"]),
            "cgroup_memory_stat": cg_stat_wu,
            "cgroup_component_memory_admission": cg_adm_wu,
            "gate_g2_rule_spec": build_gate_g2_preregistration_spec(),
            "data_boundary_disclosures": _build_data_boundary_disclosures(fold_starts),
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
            "peak_rss_gib": round(peak_gib_wu, 3),
            "peak_rss_bytes": int(round(peak_gib_wu * (1024.0 ** 3))),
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
            "signals_by_fold_start": eng_res["signals_by_fold_start"],
            "mkt_drift_audit": eng_res["mkt_drift_audit"],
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
                and peak_gib_wu < 85.0
                and cg_mem_ok_wu
                and wall_s <= 3600.0
            ),
        }
        _write_clean_json(out_dir / "wenjie_w4_phase_a_readiness_receipt.json", readiness)
        return readiness

    if stage == "step1-opening-anchor-warmup":
        # 推倒重来 Step 1：0 Doris SQL、0 正式 308d TrialLedger 烧耗，专职早盘 09:40 锚点 + 原版 SZSE344/SSE340 全量底座 + 6 项硬探针
        warmup_sub = (
            warmup_all[-int(max_warmup_days):]
            if (max_warmup_days is not None and int(max_warmup_days) > 0)
            else warmup_all
        )
        if not warmup_sub or max(warmup_sub) > WARMUP_CUTOFF_DATE:
            raise CausalLeakageError(f"Step 1 预热日期越界: {warmup_sub[-1] if warmup_sub else None}")
        gc.collect()
        _malloc_trim_os()
        pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=WARMUP_CUTOFF_DATE)
        fut_bundle = load_dominant_futures_and_intraday(
            s3=s3, catalog=catalog, cache_dir=out_dir / "cache_rebirth_step1", dates=warmup_sub, max_date=WARMUP_CUTOFF_DATE,
        )
        seed_d = min(35, max(10, len(warmup_sub) // 3))
        fold_starts = _biweekly_warmup_fold_starts(warmup_sub, seed_days=seed_d, step_days=20)
        locked_stop_cfg = StoppingAndReplacementConfig()

        with CgroupMemorySampler(interval_s=0.5) as cg_sampler_s1:
            t_eng0 = time.monotonic()
            eng_res = _run_real_panel_continuous_engine(
                stage=stage,
                load_dates=warmup_sub,
                eval_dates=warmup_sub,
                fold_starts=fold_starts,
                inputs_dir=inputs_dir,
                w3_adm=w3_adm,
                r7_mb=r7_mb,
                s3=s3,
                catalog=catalog,
                workers=eff_w,
                threads_per_worker=eff_tpw,
                ckpt_dir=out_dir / "ckpt_rebirth_step1",
                git_revision=git_revision,
                config_obj={
                    "stage": stage,
                    "regime_mode": regime_mode,
                    "enable_market_drift_head": bool(enable_market_drift_head),
                    "attach_szse344": True,
                    "apply_morning_static_decay": False,
                    "warmup_days": len(warmup_sub),
                    "fold_starts": fold_starts,
                    "w": eff_w,
                    "tpw": eff_tpw,
                },
                ensemble_specs=DEFAULT_ENSEMBLE_SPECS,
                merged_feature_manifest=None,
                pit_members=pit_members,
                book_model=book_slice_model,
                stopping_cfg=locked_stop_cfg,
                exec_cost_phi_table=exec_cost_phi_table,
                intraday_1m_series=fut_bundle["intraday_1m_series"],
                max_core_rows=MAX_CORE_TRAIN_ROWS,
                max_val_rows=MAX_VAL_CAL_ROWS,
                max_test_rows=None,
                max_signals_per_fold=None,
                prefetch_workers=prefetch_workers,
                snap_prefix_by_market=snap_prefix_by_market,
                cg_sampler=cg_sampler_s1,
                regime_mode=regime_mode,
                enable_market_drift_head=enable_market_drift_head,
                attach_szse344=True,
                szse344_s3_prefix=szse344_s3_prefix,
                apply_morning_static_decay=False,
                run_physics_probes=True,
                allow_synthetic_phi_fallback=False,
                allow_formal_trial_ledger_burn=False,
                max_entry_notional_rmb=DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB,
            )
            eng_s = time.monotonic() - t_eng0

            cg_sampler_s1.set_phase("ledger_curves")
            t_cur0 = time.monotonic()
            code_meta, slice_weights, daily_lu, daily_ld = _build_universe_and_reference(
                all_dates=warmup_sub,
                eval_first_date=warmup_sub[0],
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
                dates=warmup_sub, combined_close_marks=eng_res["all_close_marks"], pit_members=pit_members,
            )
            warmup_monthly_sw = _build_monthly_slice_weights_by_date(
                dates_all=warmup_sub,
                eval_dates=warmup_sub,
                close_marks=eng_res["all_close_marks"],
                turnover_3m=eng_res["all_turnover_3m"],
                vol_bp=eng_res["all_vol_bp"],
                depth_rmb=eng_res["all_depth_rmb"],
                pit_members=pit_members,
                code_meta=code_meta,
            )
            w4_daily_lu = _merge_pit_limits_with_fallback(eng_res.get("all_pit_limit_up"), daily_lu)
            w4_daily_ld = _merge_pit_limits_with_fallback(eng_res.get("all_pit_limit_down"), daily_ld)
            curves = scan_warmup_capital_curves(
                dates=warmup_sub,
                universe=code_meta,
                slice_weights=slice_weights,
                signals=eng_res["all_signals"],
                daily_close_marks=eng_res["all_close_marks"],
                daily_limit_ups=w4_daily_lu,
                daily_limit_downs=w4_daily_ld,
                daily_futures_marks=fut_bundle["daily_futures_marks"],
                daily_spot_index_marks=spot_idx_marks,
                slices=MANDATORY_PORTFOLIO_SLICES,
                target_ticket_rmb=None,
                min_notional_mode="continuous_q_star",
                data_source="wenjie_real_warmup_117d",
                require_real_117d_warmup=(len(warmup_sub) >= 117),
                curve_b_objective="pure_t0_net_bp",
                enable_w4_rmb_replacement=True,
                w4_switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
                enable_w4_waterfilling_q_star=True,
                arch2_min_f_fut=0.0,
                intraday_panel_quotes=(eng_res.get("all_intraday_panel_quotes") or {}),
                daily_corp_actions=(eng_res.get("all_daily_corp_actions") or {}),
                monthly_pit_rebalance=True,
                monthly_slice_weights_by_date=warmup_monthly_sw,
                max_workers=min(12, eff_w * eff_tpw),
            )
            # 同步对照：严格因果 Top-350 高 T0 容量精选底仓（释放闲置底仓占用）
            conc_summary: dict[str, Any] = {"evaluated": False}
            if len(warmup_sub) > 20 and "CSI1800" in slice_weights:
                from research.t0_relay_ledger.portfolio_templates import CapitalStructureConfig

                conc_dates = warmup_sub[20:]
                conc_start = conc_dates[0]
                prev_close_19: dict[str, float] = {}
                for d_hist in warmup_sub[:20]:
                    for c_h, px_h in (eng_res["all_close_marks"].get(d_hist) or {}).items():
                        if px_h is not None and math.isfinite(float(px_h)) and float(px_h) > 0.0:
                            prev_close_19[str(c_h)] = float(px_h)
                csi1800_cands = [c for c in slice_weights["CSI1800"].keys() if str(c) in prev_close_19]
                conc_w, conc_audit = build_t0_capacity_concentrated_weights(
                    as_of_date=conc_start,
                    dates_all=warmup_sub,
                    candidate_codes=csi1800_cands,
                    combined_vol_bp=eng_res["all_vol_bp"],
                    combined_depth_rmb=eng_res["all_depth_rmb"],
                    combined_turnover_3m=eng_res["all_turnover_3m"],
                    top_k=350,
                    lookback_days=20,
                )
                if conc_w:
                    conc_cfg = CapitalStructureConfig.pure_spot_100_0(name="PURE_SPOT_CSI1800_TOP350_CAP")
                    conc_tpl = build_portfolio_template(
                        slice_name="CSI1800",
                        cash_regime=conc_cfg.name,
                        as_of_date=conc_start,
                        weights=conc_w,
                        prev_close_prices=prev_close_19,
                        constituent_meta=code_meta,
                        futures_marks=fut_bundle["daily_futures_marks"].get(warmup_sub[19], {}),
                        capital_config=conc_cfg,
                    )
                    conc_res = conc_tpl.make_ledger().run_signal_stream(
                        trading_dates=conc_dates,
                        signals=[s for s in eng_res["all_signals"] if s.date >= conc_start],
                        daily_close_marks=eng_res["all_close_marks"],
                        daily_limit_ups=w4_daily_lu,
                        daily_limit_downs=w4_daily_ld,
                        target_ticket_rmb=None,
                        min_notional_mode="continuous_q_star",
                        strict_audit_each_day=True,
                        enable_w4_rmb_replacement=True,
                        w4_switch_hysteresis_rmb=locked_stop_cfg.switch_hysteresis_rmb,
                        enable_w4_waterfilling_q_star=True,
                        intraday_panel_quotes=(eng_res.get("all_intraday_panel_quotes") or {}),
                        daily_corp_actions=(eng_res.get("all_daily_corp_actions") or {}),
                    )
                    c_sum = conc_res["summary"]
                    c_daily = [float(r["day_pure_t0_net_bp"]) for r in conc_res["daily_records"]]
                    conc_summary = {
                        "evaluated": True,
                        "start_date": conc_start,
                        "n_days": len(conc_dates),
                        "weight_audit": conc_audit,
                        "mean_pure_t0_net_bp": float(np.mean(c_daily)) if c_daily else 0.0,
                        "sum_pure_t0_net_bp": float(c_sum["pure_t0_net_bp"]),
                        "filled_entries": int(c_sum.get("filled_entries", 0)),
                        "inventory_insufficient_rejects": int(c_sum.get("inventory_insufficient_rejects", 0)),
                        "sellable_inventory_insufficiency_rate": float(c_sum.get("sellable_inventory_insufficiency_rate", 0.0)),
                        "max_conservation_err_rmb": float(c_sum["max_conservation_err_rmb"]),
                    }
            curves_s = time.monotonic() - t_cur0
            cg_stat_s1 = cg_sampler_s1.summary()

        peak_gib_s1 = _peak_rss_gib()
        wall_s = time.monotonic() - t0
        receipt_s1 = {
            "schema": "t0fp.rebirth.step1_opening_anchor_warmup117d_receipt.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision,
            "stage": stage,
            "regime_mode": str(regime_mode),
            "enable_market_drift_head": bool(enable_market_drift_head),
            "attach_szse344": True,
            "attach_sse340": True,
            "apply_morning_static_decay": False,
            "oof_days_touched": 0,
            "database_queries": 0,
            "s3fs_used": False,
            "allow_formal_trial_ledger_burn": False,
            "trial_counts_untouched": {"XSHE": 8, "XSHG": 3},
            "warmup_day_count": len(warmup_sub),
            "warmup_start_date": warmup_sub[0],
            "warmup_end_date": warmup_sub[-1],
            "fold_starts": fold_starts,
            "workers": eff_w,
            "threads_per_worker": eff_tpw,
            "wall_seconds": round(wall_s, 3),
            "engine_seconds": round(eng_s, 3),
            "warmup_curves_seconds": round(curves_s, 3),
            "peak_rss_gib": round(peak_gib_s1, 3),
            "cgroup_memory_stat": cg_stat_s1,
            "attach_audits": eng_res["attach_audits"],
            "financial_physics_probes": eng_res["financial_physics_probes"],
            "phi_calibration": eng_res["phi_calibration"],
            "km_tail_loss_audit": eng_res["km_tail_loss_audit"],
            "mkt_drift_audit": eng_res["mkt_drift_audit"],
            "ac2_stopping_telemetry": eng_res["ac2_stopping_telemetry"],
            "ac3_q_star_telemetry": eng_res["ac3_q_star_telemetry"],
            "signals_total": int(eng_res["signals_total"]),
            "signals_by_fold_start": eng_res["signals_by_fold_start"],
            "ledger_summary": eng_res["ledger_summary"],
            "w4_p19_telemetry": eng_res["w4_p19_telemetry"],
            "warmup_capital_curves": curves,
            "concentrated_top350_capacity_template": conc_summary,
            "passed": bool(
                all(p.get("all_passed", False) for p in eng_res["financial_physics_probes"].values())
                and float(eng_res["ledger_summary"]["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and float(curves["max_conservation_err_rmb"]) < EQUITY_CONSERVATION_TOL_RMB
                and peak_gib_s1 < 85.0
            ),
        }
        _write_clean_json(out_dir / "rebirth_step1_opening_anchor_warmup117d_receipt.json", receipt_s1)
        return receipt_s1

    raise ValueError(f"未知阶段 stage={stage!r}")
