"""深市 XSHE 轨道 C 全开发期正交新因子海选、个股波动率缩放与涨跌停锁死 Hazard 实证。

严格遵守冻结评价内核 `eval_kernel.py`、开发期物理二极管 `dev_catalog.py` 与规格校验器
`wave_spec_schema.py`（零字节修改冻结文件、全程 `database_queries == 0`、零裸 `read_parquet`）：
1. 闭合波次 1 全部 5 项机制传导漏洞并构建单变量对称基线臂 Arm C0（原 42 维基座特征）：
   - 放开 `exit_minute_for_horizon` 至 18 固定截点（新增 `14:45 -> 14:56` [grid_16, 11m] 与
     `14:50 -> 14:56` [grid_17, 6m] 独立槽位波动率，连续竞价最晚退出锁于 `14:56`）；
   - 唤醒桶个股事前波动率非退化：在成熟 Barra 残差上计算 `grid_00..17` 个股 20 日事前波动率
     （与 `eval_kernel.compute_stock_ex_ante_vol_bp` 精确对账），唤醒事件锚定同股最近前置 `grid_k`
     满 20 日波动率乘以事前槽位唤醒放大系数（断言唤醒行 `n_obs == 0` 退化率 `< 5%`），
     全量 OOF 截面通过 `eval_kernel.assert_individual_vol_scaling`；
   - 个股 1 分钱 Tick 半价差物理地板：`max(stage0_pool_half_spread_bp, 50.0 / decision_px)`；
   - `grid` 与 `wake` 分两条独立单调 PAVA 曲线在无量纲标准化标签 `z_y` 上校准，
     88 截点 L2 流量唤醒 (`z > 3.0`) 严格仅在 `CLOCK[m] == CUTOFF[k]` 新包到达当分钟触发；
   - 同股同刻 `(date, code, decision_at_ns)` 买卖双向正净边际强制互斥（仅保留净边际更大且超对侧
     `>= 3.0 bp` 的一侧，否则双撤，断言双向冲突保留数 == 0）；
   - 无类权重 L2-Logistic + 内部子折 PAVA 校准涨跌停锁死概率 `p_lock`（训练概率守恒偏差 `< 0.002`），
     分 `(board, side)` 统计 `< first_day_k` 已成熟 `f5_deferred` 条件尾损 `max(150bp, E[-gross|f5])`，
     经 `eval_kernel.restore_stock_net_edge_bp` 还原单票预期净边际。
2. 零 SQL 提取规格卡全部 26 项多源候选原子特征并执行严格因果掩码：
   - 复用 `SZSE344` 原生 344 列买卖分侧逐笔微观矩阵与 `Recipe("XSHE")` 正交簇投影 + 20 日体质与当日惊喜；
   - 经 `dev_catalog.materialize_truncated_parquet_slice(..., max_date="2025-09-30")` 物理截断 `wangly`
     本桶已签收 28 列 G2 特征（剔除 `wenjie` 桶 6 列 `batch4c`），硬断言 `< 09:35:00` 置当日 SZSE344/G2 为掩码；
   - 隔夜跳空与开盘后路径 Barra 残差及秩交互、88 截点 L2 增量 z 分数与带价符扫撤不对称、
     `<= m - 3` 事前锁定行业前 10% 龙头 3m 领涨差、LOO 行业涨停传染率、+5s 送达延迟 Beta 匹配期指 3m 领滞、
     1 分钱 Tick 负担比、全天累计 VWAP 偏离、Amihud 冲击、14:35..14:50 尾盘流动性失衡与冲板/挤压 Hazard。
3. 按月滚动 15 折严格因果（`< first_day_k` 成熟集）事前正交 BH-FDR 准入 (`q <= 0.10, |t| >= 1.96`)
   + 嵌套子折选 `lambda*` 线性 Ridge 先行 + 受控浅树 LightGBM 拟合残差加法融合实验臂 Arm C1，
   与全 308 日独立诊断台账 `factor_screen_ledger.json` 物理单向隔离。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import ctypes
from dataclasses import dataclass
import gc
from hashlib import sha256
import json
import math
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import shutil
import signal
import sys
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from algobench.ml.baseline_fill_rules import DAY, MINUTE, SECOND

from . import dev_catalog, wave_spec_schema
from .dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    materialize_truncated_parquet_slice,
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import (
    AnchorEvalResult,
    BookDepthTable,
    CausalLeakageError,
    CleanLabelResult,
    DualAnchorReport,
    SignalEvent,
    TrialLedger,
    _barra_residualize_section,
    assert_causal_invariance,
    assert_individual_vol_scaling,
    assert_symmetric_arm_gating,
    compare_dual_anchor_reports,
    compute_clean_label,
    compute_stock_ex_ante_vol_bp,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    infer_board,
    paired_daily_hac,
    restore_stock_net_edge_bp,
    summarize_daily_series,
)
from .execution import END, FEE_BP, dev
from .experiment import _open_native_collection
from .factor_factory import (
    DEFAULT_RIDGE_LAMBDA_GRID,
    FactorScreenLedger,
    _daily_hac_stats_ex_ante,
    accumulate_orthogonal_factor_sections,
    benjamini_hochberg_fdr,
    centered_uniform_ranks_by_sections,
    evaluate_orthogonal_factor_batch,
    finalize_orthogonal_factor_batch,
    fit_nested_cv_ridge_on_admitted,
    fit_ridge_orthogonal_projector_from_gram,
)
from .gates import OOF, _predict, folds
from .inputs import PILOT, ROOT, bars_for, calendar, daily_bytes, read_bytes
from .stages234 import (
    LABEL_CLIP_BP,
    _load_pit_industries,
    _load_pit_pools,
    barra_residualize_day,
    pava_nondecreasing,
)
from .terrain import CLOCK, CUTOFF, POOLS, decode_l2, labels
from .transform import Recipe
from .wave_spec_schema import WaveSpec, load_and_validate_wave_spec

# 冻结内核与输入文件精确 SHA-256（启动前硬核验，严禁更改）
FROZEN_EVAL_KERNEL_SHA256 = "1728417014945be80085d13959eeef0c4a22d1ad7d0b2bd494bb50e7fac43ff0"
FROZEN_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
FROZEN_WAVE_SPEC_SCHEMA_SHA256 = "89dd32f37ef3ce0f15505067f18adf17671be6c3b582fa4414f8b3085811d279"
FROZEN_STAGE0_BOOK_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

XSHE_BOARDS = ("00", "300")
SIDES = ("buy", "sell")

# 期指 IF/IC/IM 1m 送达缓冲 +5s（HH:MM:00 仅可读 <= HH:(MM-1) 期指 bar）
FUTURES_1M_DELIVERY_LAG_NS = 5 * SECOND

CLOCK_LABELS = tuple(labels(CLOCK))
CLOCK_NS = np.asarray(CLOCK, dtype=np.int64) * MINUTE
LABEL_TO_MIN_IDX = {lbl: idx for idx, lbl in enumerate(CLOCK_LABELS)}

_HM_MIN_TO_IDX = np.full(1440, -1, dtype=np.int16)
for _m_i, _clk_min in enumerate(CLOCK.tolist()):
    _HM_MIN_TO_IDX[int(_clk_min)] = _m_i

CUTOFF_LABELS = tuple(labels(CUTOFF))
CUTOFF_NS = np.asarray(CUTOFF, dtype=np.int64) * MINUTE
CUTOFF_DURATION_MIN = np.maximum(1.0, np.diff(CUTOFF, prepend=CUTOFF[0]).astype(np.float64))
CUTOFF_DURATION_MIN[CUTOFF == 780] = 1.0
_CUTOFF_PREV_MINS = np.zeros(len(CUTOFF), dtype=np.float64)
for _k in range(len(CUTOFF)):
    _CUTOFF_PREV_MINS[_k] = float(np.sum(CUTOFF_DURATION_MIN[1:_k])) if _k >= 2 else 5.0

MINUTE_TO_L2_IDX = np.searchsorted(CUTOFF, CLOCK, side="right") - 1
IS_EXACT_L2_CUTOFF_240 = np.isin(CLOCK, CUTOFF)

# 每个 L2 截点 k 对应的最新已结束交易分钟索引 m_end[k] 及前一截点结束分钟 m_prev[k]
_L2_CUTOFF_END_MIN = np.clip(np.searchsorted(CLOCK, CUTOFF, side="right") - 1, 0, 239).astype(np.int32)
_L2_CUTOFF_PREV_MIN = np.r_[0, _L2_CUTOFF_END_MIN[:-1]].astype(np.int32)

POOL_TO_IDX = {p: i for i, p in enumerate(POOLS)}

# 18 固定截点（较波次 1 补齐 14:45 [grid_16, 11m] 与 14:50 [grid_17, 6m] 独立槽位）
GRID_18_LABELS = (
    "09:31", "09:35", "09:40", "09:45", "09:55",
    "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
    "13:05", "13:25", "13:50", "14:15", "14:35", "14:45", "14:50",
)
GRID_18_INDICES = tuple(LABEL_TO_MIN_IDX[c] for c in GRID_18_LABELS)
GRID_18_SET = frozenset(GRID_18_INDICES)
N_GRID_SLOTS = len(GRID_18_LABELS)

GRID_18_SLOT_KEYS = tuple(f"grid_{i:02d}" for i in range(N_GRID_SLOTS))
WAKE_18_SLOT_KEYS = tuple(f"wake_{i:02d}" for i in range(N_GRID_SLOTS))
BUCKET_SLOT_KEYS = GRID_18_SLOT_KEYS + WAKE_18_SLOT_KEYS
_BUCKET_SLOT_KEYS_ARR = np.asarray(BUCKET_SLOT_KEYS, dtype=object)
_MIN_TO_GRID_POS = np.clip(
    np.searchsorted(GRID_18_INDICES, np.arange(240), side="right") - 1,
    0,
    N_GRID_SLOTS - 1,
).astype(np.int16)

IDX_0931 = LABEL_TO_MIN_IDX["09:31"]  # 0
IDX_0935 = LABEL_TO_MIN_IDX["09:35"]  # 4
IDX_1120 = LABEL_TO_MIN_IDX["11:20"]  # 109
IDX_1129 = LABEL_TO_MIN_IDX["11:29"]  # 118
IDX_1301 = LABEL_TO_MIN_IDX["13:01"]  # 120
IDX_1435 = LABEL_TO_MIN_IDX["14:35"]  # 214
IDX_1445 = LABEL_TO_MIN_IDX["14:45"]  # 224
IDX_1450 = LABEL_TO_MIN_IDX["14:50"]  # 229
IDX_1456 = LABEL_TO_MIN_IDX["14:56"]  # 235
IDX_1457 = LABEL_TO_MIN_IDX["14:57"]  # 236

# 允许决策分钟：上午 09:31..11:20 (0..109) ∪ 下午 13:01..14:50 (120..229)
ALLOWED_TRACK_C_MINUTES = np.asarray(
    (*range(IDX_0931, IDX_1120 + 1), *range(IDX_1301, IDX_1450 + 1)),
    dtype=np.int32,
)
_ALLOWED_IS_GRID = np.asarray([int(m) in GRID_18_SET for m in ALLOWED_TRACK_C_MINUTES.tolist()], dtype=bool)
_ALLOWED_L2_IDX = MINUTE_TO_L2_IDX[ALLOWED_TRACK_C_MINUTES].astype(np.intp)
_ALLOWED_EXACT_L2 = IS_EXACT_L2_CUTOFF_240[ALLOWED_TRACK_C_MINUTES]
_ALLOWED_SIN = np.sin(2.0 * math.pi * ALLOWED_TRACK_C_MINUTES.astype(np.float64) / 240.0)
_ALLOWED_COS = np.cos(2.0 * math.pi * ALLOWED_TRACK_C_MINUTES.astype(np.float64) / 240.0)

# 轨道 C 5 个评估期限（主期限 15m）
HORIZON_KEYS = ("3m", "5m", "15m", "30m", "session_end")
PRIMARY_HORIZON = "15m"
DEFAULT_SPEED_GATE_CEILING_SECONDS = 1800.0

WAKEUP_Z_THRESHOLD = 3.0
MAX_WAKEUPS_PER_STOCK_DAY = 12
CONFLICT_MIN_MARGIN_BP = 3.0
MORNING_PRIOR_DECAY_TAU_MIN = 60.0
LIMIT_EPS = 1e-4
SAME_DAY_F5_NONE = np.uint8(255)
STD_LABEL_CLIP = 15.0
HAZARD_COND_LOSS_FLOOR_BP = 150.0
HAZARD_MAX_PROB_CONSERVATION_ERR = 0.002
WAKE_ZERO_OBS_MAX_RATE = 0.05

# 09:35 轻量先验辅助 28 维（完全复用波次 1 零前视构造）
MORNING_AUX_FEATURES = (
    "ret_1m_0935_bp",
    "ret_3m_0935_bp",
    "ret_from_open_0935_bp",
    "overnight_gap_bp",
    "hl_range_0931_0935_bp",
    "vwap_dev_0931_0935_bp",
    "open5m_to_vs_prior20d",
    "open5m_to_vs_lag_amt",
    "dist_up_0935_bp",
    "dist_dn_0935_bp",
    "l2_0935_cancel_to_order_cum",
    "l2_0935_trade_to_order_cum",
    "l2_0935_fast1s_to_cancel_cum",
    "l2_0935_last1m_cancel_accel",
    "l2_0935_last1m_fast1s_accel",
    "l2_0930_auction_order_share",
    "fut_if_0935_lead_bp",
    "fut_ic_0935_lead_bp",
    "fut_im_0935_lead_bp",
    "fut_matched_0935_lead_bp",
    "prev_1d_ret_bp",
    "prev_5d_ret_bp",
    "prev_5d_vol_bp",
    "prev_intraday_bp",
    "log_circ_mcap",
    "sector_peer_ret_0935_bp",
    "idio_ret_0935_bp",
    "prior_half_spread_0935_bp",
)

# 原波次 1 42 维基座特征（Arm C0 独占，Arm C1 作为基座并集）
BASE_42_FEATURES = (
    "ret_1m_lag0",
    "ret_3m_lag0",
    "ret_5m_lag0",
    "ret_15m_lag0",
    "ret_from_open",
    "ret_overnight_auction",
    "hl_range_1m",
    "vwap_dev_1m",
    "turnover_ratio_prior20d_slot",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "fut_if_lead_1m",
    "fut_ic_lead_1m",
    "fut_im_lead_1m",
    "fut_lead_5m_beta_adj",
    "sector_peer_ret_1m",
    "sector_peer_ret_5m",
    "board_is_chinext300",
    "slot_sin_time",
    "slot_cos_time",
    "morning_szse344_prior_score_decayed",
    "l2_cancel_to_order_inc",
    "l2_trade_to_order_inc",
    "l2_fast_cancel_1s_to_cancel_inc",
    "l2_fast_cancel_1s_to_order_inc",
    "l2_cancel_to_order_cum",
    "l2_cancel_rate_accel",
    "l2_fast_cancel_1s_accel",
    "l2_order_intensity_vs_lag_amt",
    "turnover_z_prior20d_slot",
    "is_anomaly_wakeup",
    "cum_turnover_vs_lag_amt",
    "intraday_realized_vol_bp",
    "idio_ret_1m_bp",
    "idio_ret_5m_bp",
    "prev_1d_ret_bp",
    "prev_5d_ret_bp",
    "prev_5d_vol_bp",
    "log_circ_mcap",
    "limit_squeeze_interaction",
    "panic_dump_interaction",
    "prior_half_spread_bp",
)
BASE_42_INDEX = {name: i for i, name in enumerate(BASE_42_FEATURES)}

# Arm C0 基座 4 特征 Hazard 集合（均取自原 42 维基座）
BASE_HAZARD_4_NAMES = (
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "ret_5m_lag0",
    "limit_squeeze_interaction",
)
BASE_HAZARD_4_INDICES = tuple(BASE_42_INDEX[n] for n in BASE_HAZARD_4_NAMES)

# 规格卡全部 26 项候选原子特征（与 track_c_xshe_factor_hazard_v1_spec.json features_added 逐字一致）
TRACK_C_26_FEATURES = (
    "g2_28col_auction_imbalance_orth_prior",      # 0  (>=09:35)
    "g2_28col_auction_revision_2seg_prior",       # 1  (>=09:35)
    "g2_28col_prev_closeauc_resid_prior",         # 2  (>=09:35)
    "g2_28col_tplusone_gainmass_overhang",        # 3  (>=09:35)
    "szse344_dir_taker_sweep_minus_maker_prior",  # 4  (>=09:35)
    "szse344_dir_cancel_phase_impact_prior",      # 5  (>=09:35)
    "trait20d_szse344_quantile_mean",             # 6  (<=T-1, all mins)
    "surprise_szse344_vs_trait20d",               # 7  (>=09:35)
    "overnight_gap_barra_resid_bp",               # 8  (09:31+)
    "post_open_path_barra_resid_bp",              # 9  (all mins)
    "gap_vs_intraday_reversal_rank_interaction",  # 10 (all mins)
    "l2_88c_trade_to_order_increment_z20d",       # 11 (all mins)
    "l2_88c_cancel_to_order_increment_z20d",      # 12 (all mins)
    "l2_88c_fast1s_cancel_share_surprise",        # 13 (all mins)
    "l2_88c_signed_sweep_minus_cancel_asym",      # 14 (all mins)
    "sector_top10pct_leader_ex_ante_lead_3m_bp",  # 15 (m >= 3)
    "sector_limit_up_contagion_loo_ratio",        # 16 (all mins)
    "fut_ic_im_beta_matched_lead_3m_bp",          # 17 (m >= 4, +5s lag)
    "min_tick_spread_burden_ratio",               # 18 (all mins)
    "intraday_vwap_cum_dev_vol_units",            # 19 (all mins)
    "amihud_illiquidity_shock_20d_signed",        # 20 (all mins)
    "late_pm_1435_1450_liquidity_imbalance",      # 21 (m >= 14:35)
    "stock_ex_ante_slot_vol_20d_bp",              # 22 (hazard/vol)
    "signed_dist_to_adverse_limit_vol_units",     # 23 (hazard, side-aware)
    "hazard_limit_chase_velocity_5m",             # 24 (hazard, side-aware)
    "hazard_l2_squeeze_signed_asymmetry",         # 25 (hazard, side-aware)
)
TRACK_C_26_INDEX = {name: i for i, name in enumerate(TRACK_C_26_FEATURES)}

# 事前按物理机制固定划分：前 22 项为方向性 Alpha 候选集 F_alpha，后 4 项为波动/锁死 Hazard 集 F_haz
ALPHA_22_FEATURES = TRACK_C_26_FEATURES[:22]
HAZARD_NEW_4_FEATURES = TRACK_C_26_FEATURES[22:]

# 当日 >= 09:35 才物理可用的特征下标（在 < 09:35:00 一律硬置 NaN 掩码）
TODAY_0935_ONLY_ALPHA_INDICES = (0, 1, 2, 3, 4, 5, 7)
LATE_PM_1435_ALPHA_IDX = 21
SECTOR_LEADER_3M_ALPHA_IDX = 15
FUT_LEAD_3M_ALPHA_IDX = 17
SECTOR_CONTAGION_ALPHA_IDX = 16
TICK_BURDEN_ALPHA_IDX = 18

# 6 个因果不变性必检截点（覆盖早盘、盘中与新增尾盘）
CAUSAL_CHECK_CUTOFFS = ("09:31", "09:35", "10:35", "13:50", "14:45", "14:50")

# G2 28 列（仅 wangly 本桶签收）四个经济正交分组定义
G2_GROUP_DEFINITIONS: dict[str, tuple[tuple[str, float], ...]] = {
    "auction_imbalance": (
        ("fc__auction_imbalance_001_01__mkt_szse", 1.0),
        ("fc__auction_imbalance_001_02__mkt_szse", 1.0),
        ("fc__auction_imbalance_001_03__mkt_szse", 1.0),
        ("fc__auction_imbalance_001_04__mkt_szse", 1.0),
        ("fc__auction_imbalance_001_06__mkt_szse", 1.0),
        ("fc__auction_imbalance_001_07__mkt_szse", 1.0),
        ("fc__gap_state_001_01__mkt_szse", 1.0),
        ("fc__gap_state_001_03__mkt_szse", 1.0),
    ),
    "auction_revision": (
        ("fc__auction_revision_001_01__mkt_szse", 1.0),
        ("fc__auction_revision_001_03__mkt_szse", 1.0),
        ("fc__auction_revision_001_04__mkt_szse", 1.0),
        ("fc__auction_revision_001_05__mkt_szse", 1.0),
    ),
    "prev_closeauc_resid": (
        ("fc__closeauc_resid_002_01__mkt_szse", 1.0),
        ("fc__closeauc_resid_002_02__mkt_szse", 1.0),
        ("fc__closeauc_resid_002_03__mkt_szse", 1.0),
        ("fc__closeauc_resid_002_05__mkt_szse", 1.0),
        ("fc__prev_close_001_01__mkt_szse", 1.0),
        ("fc__prev_close_001_03__mkt_szse", 1.0),
        ("fc__close_concentration_001_01__mkt_szse", 1.0),
        ("fc__close_concentration_001_03__mkt_szse", 1.0),
        ("fc__close_concentration_001_04__mkt_szse", 1.0),
        ("fc__close_concentration_001_05__mkt_szse", 1.0),
        ("fc__close_concentration_001_06__mkt_szse", -1.0),
    ),
    "tplusone_gainmass": (
        ("fc__tplusone_gainmass_001_01__mkt_szse", 1.0),
        ("fc__tplusone_gainmass_001_02__mkt_szse", 1.0),
        ("fc__tplusone_gainmass_001_03__mkt_szse", 1.0),
        ("fc__tplusone_gainmass_001_04__mkt_szse", 1.0),
        ("fc__tplusone_gainmass_001_05__mkt_szse", 1.0),
    ),
}
G2_EXPECTED_28_COLS = frozenset(col for grp in G2_GROUP_DEFINITIONS.values() for col, _ in grp)


def clock_and_delivery_contract_doc() -> dict[str, Any]:
    """统一时钟、送达缓冲、唤醒隔离与因果掩码契约声明。"""
    return {
        "stock_rq1m_clock_basis": "E_clock_proxy",
        "futures_1m_delivery_lag_ns": int(FUTURES_1M_DELIVERY_LAG_NS),
        "futures_1m_delivery_rule": (
            "available_at_ns = CLOCK_NS[m] + 5s; HH:MM:00决策仅读<=HH:(MM-1)期指bar; "
            "09:31:00全部期指特征置0.0; 3m期指领滞须m>=4(>=09:35)才启用"
        ),
        "today_szse344_and_g2_lt_0935_hard_masked": True,
        "trait20d_szse344_strictly_le_t_minus_1": True,
        "l2_88c_wakeup_exact_cutoff_arrival_only": True,
        "max_wakeups_per_stock_day": MAX_WAKEUPS_PER_STOCK_DAY,
        "grid_cutoffs_count": N_GRID_SLOTS,
        "latest_continuous_exit": "14:56",
        "tick_half_spread_floor_formula": "max(stage0_pool_half_spread_bp, 50.0 / decision_px)",
        "same_timestamp_buy_sell_min_margin_bp": CONFLICT_MIN_MARGIN_BP,
        "clean_label_bucket_isolation": "grid_00..grid_17与wake_00..wake_17分36桶隔离调用compute_clean_label",
        "pava_regime_separation": "grid与wake分两条独立单调PAVA曲线在无量纲标准化标签z_y上校准",
        "factor_admission_isolation": (
            "策略每折仅用date<first_day_k且maturity_date<first_day_k成熟集做正交BH-FDR准入与Ridge+残差树拟合，"
            "与全308日FactorScreenLedger物理单向隔离"
        ),
    }


def _disable_thp_for_process() -> None:
    if os.name != "posix":
        return
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        libc.prctl(41, 1, 0, 0, 0)
    except Exception:
        pass


def _limit_blas_threads() -> None:
    _disable_thp_for_process()
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    try:
        from threadpoolctl import threadpool_limits
        threadpool_limits(limits=1, user_api="blas")
    except Exception:
        pass
    try:
        import pyarrow as pa
        pa.set_cpu_count(2)
        pa.set_io_thread_count(4)
    except Exception:
        pass


def _single_thread_blas_ctx():
    try:
        from threadpoolctl import threadpool_limits
        return threadpool_limits(limits=1, user_api="blas")
    except Exception:
        return nullcontext()


_LIBC_MALLOC_TRIM: Any = None
if os.name == "posix":
    try:
        _libc = ctypes.CDLL("libc.so.6")
        _libc.malloc_trim.argtypes = [ctypes.c_size_t]
        _libc.malloc_trim.restype = ctypes.c_int
        _LIBC_MALLOC_TRIM = _libc.malloc_trim
    except Exception:
        _LIBC_MALLOC_TRIM = None


def _malloc_trim() -> None:
    if _LIBC_MALLOC_TRIM is not None:
        try:
            _LIBC_MALLOC_TRIM(0)
        except Exception:
            pass


_SHM_SUPPORTS_TRACK = sys.version_info >= (3, 13)


def _open_shm_untracked(name: str) -> shared_memory.SharedMemory:
    if _SHM_SUPPORTS_TRACK:
        return shared_memory.SharedMemory(name=name, track=False)
    return shared_memory.SharedMemory(name=name)


def _get_safe_mp_context() -> mp.context.BaseContext:
    """返回禁止 POSIX fork 的多进程上下文（Linux 优先 forkserver 并清空 preload，其余回退 spawn）。"""
    avail = tuple(mp.get_all_start_methods())
    if sys.platform.startswith("linux") and "forkserver" in avail:
        method = "forkserver"
    elif "spawn" in avail:
        method = "spawn"
    else:
        raise RuntimeError(f"当前平台 {sys.platform!r} 缺少安全多进程上下文 (forkserver/spawn)，可用: {avail}")
    if method not in ("forkserver", "spawn"):
        raise RuntimeError(f"禁止使用不安全多进程上下文 {method!r}")
    ctx = mp.get_context(method)
    if ctx.get_start_method() == "forkserver" and hasattr(ctx, "set_forkserver_preload"):
        ctx.set_forkserver_preload([])
    return ctx


def _prefork_warmup_worker(_idx: int) -> int:
    time.sleep(0.05)
    return os.getpid()


def _prefork_pool_workers(pool: ProcessPoolExecutor, n_workers: int) -> int:
    seen_pids: set[int] = set()
    for _ in range(3):
        futs = [pool.submit(_prefork_warmup_worker, i) for i in range(n_workers)]
        for fut in futs:
            seen_pids.add(int(fut.result()))
        if len(seen_pids) >= n_workers:
            break
    return len(seen_pids)


def _read_linux_vm_hwm_mb() -> float | None:
    status_p = Path("/proc/self/status")
    if not status_p.is_file():
        return None
    try:
        for line in status_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2:
                    return round(float(parts[1]) / 1024.0, 2)
    except Exception:
        return None
    return None


def _read_linux_vm_rss_mb() -> float | None:
    status_p = Path("/proc/self/status")
    if not status_p.is_file():
        return None
    try:
        for line in status_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return round(float(parts[1]) / 1024.0, 2)
    except Exception:
        return None
    return None


def _log_stage_progress(stage: str, t0: float) -> None:
    rss = _read_linux_vm_rss_mb()
    hwm = _read_linux_vm_hwm_mb()
    rss_s = f"{rss:.0f}MB" if rss is not None else "n/a"
    hwm_s = f"{hwm:.0f}MB" if hwm is not None else "n/a"
    print(f"[track_c_xshe] {stage} elapsed={time.perf_counter() - t0:.1f}s parent_rss={rss_s} parent_hwm={hwm_s}", flush=True)


def _folds_from_sorted_day_idx(day_idx: np.ndarray, days_tuple: Sequence[str]) -> list[list[tuple[str, slice]]]:
    n = len(day_idx)
    if n == 0:
        return []
    d_arr = np.asarray(day_idx, dtype=np.int32)
    if n > 1 and not bool(np.all(d_arr[:-1] <= d_arr[1:])):
        raise ValueError("_folds_from_sorted_day_idx: day_idx 必须单调非递减")
    changes = np.flatnonzero(d_arr[1:] != d_arr[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, changes]
    stops = np.r_[changes, n]
    blocks: dict[str, list[tuple[str, slice]]] = {}
    for st, sp in zip(starts.tolist(), stops.tolist()):
        d_str = str(days_tuple[int(d_arr[st])])
        blocks.setdefault(d_str[:7], []).append((d_str, slice(st, sp)))
    return list(blocks.values())


def assert_dates_monotonic_nondecreasing(dates: Sequence[str] | np.ndarray, *, caller: str = "") -> None:
    arr = np.asarray(dates)
    if arr.ndim != 1:
        raise ValueError(f"{caller}: dates 必须为一维数组")
    if len(arr) > 1 and not bool(np.all(arr[:-1] <= arr[1:])):
        prefix = f"{caller}: " if caller else ""
        raise ValueError(f"{prefix}dates 必须按交易日单调非递减排序")


def assert_frozen_identities(
    book_json_path: str | Path | None = None,
    *,
    enforce_book_sha: bool = True,
) -> dict[str, str]:
    """运行时强断言冻结内核、物理二极管、规格校验器及 Stage0 book.json 的 SHA-256 与 AST 零裸读门禁。"""
    k_sha = eval_kernel_sha256()
    if k_sha != FROZEN_EVAL_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 违约: {k_sha} != {FROZEN_EVAL_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != FROZEN_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 违约: {c_sha} != {FROZEN_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != FROZEN_WAVE_SPEC_SCHEMA_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 违约: {w_sha} != {FROZEN_WAVE_SPEC_SCHEMA_SHA256}")

    pkg_root = Path(__file__).resolve().parent
    ast_violations = scan_ast_raw_parquet_violations(pkg_root)
    if ast_violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {ast_violations}")

    out = {
        "eval_kernel_sha256": k_sha,
        "dev_catalog_sha256": c_sha,
        "wave_spec_schema_sha256": w_sha,
    }
    if book_json_path is not None:
        b_sha = file_sha256(Path(book_json_path))
        if enforce_book_sha and b_sha != FROZEN_STAGE0_BOOK_SHA256:
            raise RuntimeError(f"Stage0 book.json SHA-256 违约: {b_sha} != {FROZEN_STAGE0_BOOK_SHA256}")
        out["book_json_sha256"] = b_sha
    return out


class Stage0HalfSpreadTable:
    """Stage0 425 日 book.json 分板块 (`00`/`300`) × 指数池 × 截点实测半价差只读查询表。"""

    def __init__(self, cutoffs_ns: Sequence[int], spread_bp: np.ndarray) -> None:
        self.cutoffs_ns = np.asarray(cutoffs_ns, dtype=np.int64)
        if self.cutoffs_ns.ndim != 1 or len(self.cutoffs_ns) == 0 or np.any(np.diff(self.cutoffs_ns) <= 0):
            raise ValueError("cutoffs_ns 必须严格递增且非空")
        arr = np.asarray(spread_bp, dtype=np.float64)
        if arr.shape != (2, len(POOLS), len(self.cutoffs_ns)):
            raise ValueError(f"半价差矩阵形状不符: {arr.shape}")
        if not np.isfinite(arr).all() or np.any(arr <= 0.0):
            raise ValueError("实测半价差必须全部有限且严格为正")
        self.spread_bp = arr
        pos_240 = np.searchsorted(self.cutoffs_ns, CLOCK_NS, side="left")
        self._pos_240 = np.clip(pos_240, 0, len(self.cutoffs_ns) - 1)
        self.minute_spread_bp = self.spread_bp[:, :, self._pos_240]

    @classmethod
    def from_stage0_book_json(cls, book_doc: Mapping[str, Any]) -> Stage0HalfSpreadTable:
        cutoffs_str = book_doc["cutoffs"]
        cutoffs_ns = [BookDepthTable._hhmm_to_ns(c) for c in cutoffs_str]
        n_bins = len(cutoffs_ns)
        scale = float(book_doc.get("scale", 1_000_000))
        pool_key_map = {"300": "csi300", "500": "csi500", "1000": "csi1000", "2000": "csi2000", "other": "other"}
        board_key_map = {0: ("00", "XSHE.main"), 1: ("300", "XSHE.chinext")}
        spread_bp = np.full((2, len(POOLS), n_bins), np.nan, dtype=np.float64)
        groups = book_doc.get("groups", {})
        for b_idx, (_, g_pref) in board_key_map.items():
            for p_idx, p_name in enumerate(POOLS):
                g_name = f"{g_pref}.{pool_key_map[p_name]}"
                if g_name not in groups:
                    raise ValueError(f"Stage0 book.json 缺少深市分组 {g_name}")
                g_entry = groups[g_name]
                cols = list(g_entry["columns"])
                vals = np.asarray(g_entry["values"], dtype=np.float64)
                col_map = {c: i for i, c in enumerate(cols)}
                if "book.half_spread_bp" in col_map:
                    raw_hs = vals[:, col_map["book.half_spread_bp"]].copy()
                else:
                    v_cnt = vals[:, col_map["book.valid"]]
                    hs_sum = vals[:, col_map["book.half_spread"]]
                    raw_hs = np.divide(hs_sum, v_cnt * scale, out=np.full(n_bins, np.nan), where=v_cnt > 0)
                pos_valid = np.flatnonzero(np.isfinite(raw_hs) & (raw_hs > 0.0))
                if not len(pos_valid):
                    raise ValueError(f"分组 {g_name} 无任何有效正半价差观测")
                spread_bp[b_idx, p_idx, :] = np.interp(np.arange(n_bins), pos_valid, raw_hs[pos_valid])
        return cls(cutoffs_ns, spread_bp)

    def lookup_minute_vec(
        self,
        is_chinext: np.ndarray,
        pool_idx: np.ndarray,
        minute_idx: np.ndarray | int,
    ) -> np.ndarray:
        return self.minute_spread_bp[
            np.asarray(is_chinext, dtype=np.intp),
            np.asarray(pool_idx, dtype=np.intp),
            np.asarray(minute_idx, dtype=np.intp),
        ]


def apply_tick_half_spread_floor(
    stage0_half_spread_bp: np.ndarray,
    decision_px: np.ndarray,
) -> np.ndarray:
    """强制实施 A 股 1 分钱最小报价单位物理半价差地板：`max(stage0_hs, 50.0 / decision_px)`。"""
    hs = np.asarray(stage0_half_spread_bp, dtype=np.float64)
    px = np.asarray(decision_px, dtype=np.float64)
    tick_floor = np.where(np.isfinite(px) & (px > 0.0), 50.0 / np.maximum(px, 1e-6), hs)
    return np.maximum(hs, tick_floor)


def exit_minute_for_horizon(entry_min_idx: int, horizon_key: str) -> int:
    """将建仓决策分钟索引 `m_in` (`0..109` ∪ `120..229`，含 14:45/14:50) 映射至连续竞价合规退出分钟 (`<= 14:56`)。"""
    valid_min = (0 <= entry_min_idx <= IDX_1120) or (IDX_1301 <= entry_min_idx <= IDX_1450)
    if not valid_min:
        raise ValueError(f"建仓分钟索引超出允许连续竞价区间 [09:31..11:20] ∪ [13:01..14:50]: {entry_min_idx}")
    if horizon_key == "3m":
        raw_out = min(entry_min_idx + 3, IDX_1456)
    elif horizon_key == "5m":
        raw_out = min(entry_min_idx + 5, IDX_1456)
    elif horizon_key == "15m":
        raw_out = min(entry_min_idx + 15, IDX_1456)
    elif horizon_key == "30m":
        raw_out = min(entry_min_idx + 30, IDX_1456)
    elif horizon_key == "session_end":
        raw_out = IDX_1129 if entry_min_idx <= 116 else IDX_1456
    else:
        raise ValueError(f"未知持有期标识: {horizon_key!r}")

    if raw_out == 119:
        raw_out = IDX_1129 if entry_min_idx + 1 < IDX_1129 else IDX_1301
    if raw_out <= entry_min_idx + 1 or raw_out > IDX_1456:
        raise ValueError(f"退出时点非法: entry={entry_min_idx}, exit={raw_out}")
    return int(raw_out)


_EXIT_MINUTE_LUT: dict[str, np.ndarray] = {}
for _hk in HORIZON_KEYS:
    _lut = np.full(240, -1, dtype=np.int32)
    for _m in ALLOWED_TRACK_C_MINUTES.tolist():
        _lut[_m] = exit_minute_for_horizon(_m, _hk)
    _EXIT_MINUTE_LUT[_hk] = _lut


def build_causal_quote_pair(
    ref_px: np.ndarray,
    vol_at_ref: np.ndarray,
    low_at_ref: np.ndarray,
    high_at_ref: np.ndarray,
    lim_dn: np.ndarray,
    lim_up: np.ndarray,
    half_spread_bp: np.ndarray,
    halted: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """由 `<= decision_at` 参考价与含 1 分钱 Tick 地板的事前半价差还原双边一档报价及可成交标记。"""
    n = len(ref_px)
    bid1 = np.zeros(n, dtype=np.float64)
    ask1 = np.zeros(n, dtype=np.float64)
    bid_ok = np.zeros(n, dtype=bool)
    ask_ok = np.zeros(n, dtype=bool)

    eff_hs = apply_tick_half_spread_floor(half_spread_bp, ref_px)
    valid_base = (
        (~halted)
        & np.isfinite(ref_px)
        & (ref_px > 0.0)
        & np.isfinite(lim_dn)
        & np.isfinite(lim_up)
        & (lim_dn > 0.0)
        & (lim_up > lim_dn)
    )
    is_lim_up = valid_base & (ref_px >= lim_up - LIMIT_EPS) & ((vol_at_ref <= 0.0) | (low_at_ref >= lim_up - LIMIT_EPS))
    is_lim_dn = valid_base & (~is_lim_up) & (ref_px <= lim_dn + LIMIT_EPS) & ((vol_at_ref <= 0.0) | (high_at_ref <= lim_dn + LIMIT_EPS))
    normal = valid_base & (~is_lim_up) & (~is_lim_dn)

    if is_lim_up.any():
        bid1[is_lim_up] = lim_up[is_lim_up]
        ask1[is_lim_up] = 0.0
        bid_ok[is_lim_up] = True
        ask_ok[is_lim_up] = False
    if is_lim_dn.any():
        bid1[is_lim_dn] = 0.0
        ask1[is_lim_dn] = lim_dn[is_lim_dn]
        bid_ok[is_lim_dn] = False
        ask_ok[is_lim_dn] = True
    if normal.any():
        h_frac = eff_hs[normal] * 1e-4
        p_norm = ref_px[normal]
        ld_n = lim_dn[normal]
        lu_n = lim_up[normal]
        lo_mid = ld_n / np.maximum(1.0 - h_frac, 1e-6)
        hi_mid = lu_n / (1.0 + h_frac)
        can_shift = hi_mid > lo_mid
        mid_eff = np.where(can_shift, np.clip(p_norm, lo_mid, hi_mid), p_norm)
        b_n = np.maximum(ld_n, mid_eff * (1.0 - h_frac))
        a_n = np.minimum(lu_n, mid_eff * (1.0 + h_frac))
        a_n = np.maximum(a_n, b_n)
        bid1[normal] = b_n
        ask1[normal] = a_n
        bid_ok[normal] = True
        ask_ok[normal] = True

    return bid1, ask1, bid_ok, ask_ok


def resolve_same_timestamp_buy_sell_conflict(
    net_edge_buy: np.ndarray,
    net_edge_sell: np.ndarray,
    *,
    min_margin_bp: float = CONFLICT_MIN_MARGIN_BP,
) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    """同股同刻 `(date, code, decision_at_ns)` 买卖双向正净边际强制互斥：

    仅保留净边际更大且严格超出对侧 `>= min_margin_bp` (默认 3.0 bp) 的一侧；否则双撤。
    硬断言输出中同时 > 0 的冲突行数为 0。
    """
    b = np.asarray(net_edge_buy, dtype=np.float64).copy()
    s = np.asarray(net_edge_sell, dtype=np.float64).copy()
    if b.shape != s.shape:
        raise ValueError("买卖净边际数组形状不一致")

    both_pos = np.isfinite(b) & (b > 0.0) & np.isfinite(s) & (s > 0.0)
    raw_conflicts = int(np.sum(both_pos))
    kept_buy = 0
    kept_sell = 0
    dropped_both = 0

    if raw_conflicts > 0:
        diff = b[both_pos] - s[both_pos]
        win_buy = diff >= float(min_margin_bp)
        win_sell = (-diff) >= float(min_margin_bp)
        drop_all = (~win_buy) & (~win_sell)

        idx_both = np.flatnonzero(both_pos)
        if np.any(win_buy):
            s[idx_both[win_buy]] = np.nan
            kept_buy = int(np.sum(win_buy))
        if np.any(win_sell):
            b[idx_both[win_sell]] = np.nan
            kept_sell = int(np.sum(win_sell))
        if np.any(drop_all):
            b[idx_both[drop_all]] = np.nan
            s[idx_both[drop_all]] = np.nan
            dropped_both = int(np.sum(drop_all))

    remaining = int(np.sum(np.isfinite(b) & (b > 0.0) & np.isfinite(s) & (s > 0.0)))
    if remaining != 0:
        raise RuntimeError(f"同股同刻双向冲突未清零: remaining={remaining}")

    return b, s, {
        "raw_both_positive_count": raw_conflicts,
        "kept_buy_count": kept_buy,
        "kept_sell_count": kept_sell,
        "dropped_both_count": dropped_both,
        "remaining_conflicts": remaining,
    }


def _centered_rank_1d(vals: np.ndarray) -> np.ndarray:
    """将单截面有效有限值映射为中心化均匀秩 (-0.5, 0.5)，缺失保留 NaN。"""
    arr = np.asarray(vals, dtype=np.float64)
    out = np.full(len(arr), np.nan, dtype=np.float64)
    fin = np.isfinite(arr)
    cnt = int(fin.sum())
    if cnt >= 2:
        sub = arr[fin]
        if float(np.max(sub) - np.min(sub)) > 1e-12:
            out[fin] = (rankdata(sub, method="average") - 0.5) / float(cnt) - 0.5
        else:
            out[fin] = 0.0
    elif cnt == 1:
        out[fin] = 0.0
    return out


def materialize_g2_28col_dev_sealed_slices(
    g2_report_json_path: str | Path,
    sealed_g2_dir: str | Path,
    *,
    max_date: str = DEV_MAX_DATE,
    byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
) -> dict[str, Any]:
    """从 `2026-11-10-model-szse344-factor-comparison.json` 提取 `wangly` 本桶已签收 28 列 G2 源表，
    统一调用冻结 `dev_catalog.materialize_truncated_parquet_slice(..., max_date='2025-09-30')`
    在 Arrow I/O 层物理截断为只读切片并写零证券代码清单 `g2_manifest.json`（严格剔除 `wenjie` 桶 6 列 `batch4c`）。
    """
    if byte_reader is None:
        byte_reader = read_bytes
    out_root = Path(sealed_g2_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "g2_manifest.json"

    doc = json.loads(Path(g2_report_json_path).read_text(encoding="utf-8"))
    g2 = doc["dedup"]["frozen"]["schemes"]["G2"]

    wangly_cols: list[str] = []
    excluded_wenjie_cols: list[str] = []
    source_files: dict[str, dict[str, Any]] = {}

    for col_meta in g2["columns"]:
        vid = col_meta["variant_id"]
        cname = str(col_meta["column"])
        srcs = g2["sources"][vid]
        if all("/home/wangly/" in str(r["path"]) for r in srcs):
            wangly_cols.append(cname)
            for rec in srcs:
                p = str(rec["path"])
                if p not in source_files:
                    source_files[p] = {
                        "source_path": p,
                        "source_sha256": str(rec["sha256"]),
                        "registry": str(col_meta["registry"]),
                        "columns": [],
                    }
                if cname not in source_files[p]["columns"]:
                    source_files[p]["columns"].append(cname)
        else:
            excluded_wenjie_cols.append(cname)

    if len(wangly_cols) != 28 or set(wangly_cols) != G2_EXPECTED_28_COLS:
        raise ValueError(
            f"wangly 本桶 G2 已签收列不符: count={len(wangly_cols)} (expected 28), "
            f"excluded_wenjie={len(excluded_wenjie_cols)}"
        )

    # 幂等复用已物化且 SHA 完好的只读切片
    if manifest_path.is_file():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            existing.get("schema") == "t0fp.track_c.g2_dev_sealed_manifest.v1"
            and existing.get("max_date") == max_date
            and existing.get("wangly_column_count") == 28
            and existing.get("excluded_wenjie_column_count") == len(excluded_wenjie_cols)
        ):
            all_ok = True
            for item in existing.get("slices", {}).values():
                p_slice = out_root / item["relative_path"]
                if not p_slice.is_file() or file_sha256(p_slice) != item["sha256"]:
                    all_ok = False
                    break
            if all_ok:
                return existing

    slices_meta: dict[str, Any] = {}
    for idx, (src_p, info) in enumerate(sorted(source_files.items())):
        year_tag = "2024" if "2024" in Path(src_p).name else "2025"
        reg_tag = info["registry"]
        rel_name = f"g2_{idx:02d}_{reg_tag}_{year_tag}_dev.parquet"
        dst_path = out_root / rel_name
        raw_buf = byte_reader({"path": src_p, "sha256": info["source_sha256"]})
        meta = materialize_truncated_parquet_slice(
            raw_buf,
            source_sha256=info["source_sha256"],
            out_path=dst_path,
            date_col="date",
            max_date=max_date,
        )
        del raw_buf
        meta["relative_path"] = rel_name
        meta["registry"] = reg_tag
        meta["year_tag"] = year_tag
        meta["columns"] = sorted(info["columns"])
        slices_meta[f"{reg_tag}_{year_tag}_{idx:02d}"] = meta

    manifest_doc = {
        "schema": "t0fp.track_c.g2_dev_sealed_manifest.v1",
        "database_queries": 0,
        "max_date": max_date,
        "sealed_root": str(out_root),
        "wangly_column_count": len(wangly_cols),
        "excluded_wenjie_column_count": len(excluded_wenjie_cols),
        "wangly_columns": sorted(wangly_cols),
        "excluded_wenjie_columns": sorted(excluded_wenjie_cols),
        "slices": slices_meta,
    }
    assert_zero_security_codes(manifest_doc)
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(manifest_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    tmp.replace(manifest_path)
    return manifest_doc


def load_g2_28col_composites(
    days: tuple[str, ...],
    code_to_j: Mapping[str, int],
    g2_manifest: Mapping[str, Any],
    *,
    catalog: DevSealedCatalog,
) -> dict[str, np.ndarray]:
    """经冻结 `DevSealedCatalog.read_parquet` 读取物理截断后的 28 列 G2 只读切片，
    在每个交易日横截面上构造 4 组零标签泄漏正交先验矩阵 `(n_days, n_codes)`（`available_at_ns = 09:35:00`）。
    """
    n_days = len(days)
    n_codes = len(code_to_j)
    day_to_i = {d: i for i, d in enumerate(days)}
    sealed_root = Path(g2_manifest["sealed_root"])
    col_names_28 = sorted(G2_EXPECTED_28_COLS)
    col_to_k = {c: k for k, c in enumerate(col_names_28)}
    raw_3d = np.full((n_days, n_codes, len(col_names_28)), np.nan, dtype=np.float32)

    def _read_slice(item: Mapping[str, Any]) -> tuple[list[str], pd.DataFrame]:
        p = sealed_root / item["relative_path"]
        req_cols = list(item["columns"])
        tbl = catalog.read_parquet(
            {"path": str(p), "sha256": item["sha256"], "bytes": item["bytes"]},
            columns=["date", "code", *req_cols],
            date_col="date",
        )
        df = tbl.to_pandas()
        df["date_s"] = df["date"].astype(str).str[:10]
        df["code_s"] = df["code"].astype(str).str.zfill(6)
        df = df.loc[df["date_s"].isin(day_to_i) & df["code_s"].isin(code_to_j)]
        return req_cols, df

    slice_items = list(g2_manifest["slices"].values())
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(slice_items)))) as pool:
        for req_cols, df in pool.map(_read_slice, slice_items):
            if df.empty:
                continue
            d_idx = np.array([day_to_i[d] for d in df["date_s"].tolist()], dtype=np.intp)
            c_idx = np.array([code_to_j[c] for c in df["code_s"].tolist()], dtype=np.intp)
            for cname in req_cols:
                vals = pd.to_numeric(df[cname], errors="coerce").to_numpy(dtype=np.float32)
                raw_3d[d_idx, c_idx, col_to_k[cname]] = vals

    # 在每日横截面上将各列转中心化均匀秩后按经济组等权合成（忽略单列缺失，全缺失保持 NaN）
    out: dict[str, np.ndarray] = {
        grp_name: np.full((n_days, n_codes), np.nan, dtype=np.float32)
        for grp_name in G2_GROUP_DEFINITIONS
    }
    grp_specs = [
        (grp_name, [(col_to_k[c], float(sgn)) for c, sgn in items])
        for grp_name, items in G2_GROUP_DEFINITIONS.items()
    ]

    def _compose_day(d_i: int) -> None:
        day_mat = raw_3d[d_i]  # (n_codes, 28)
        ranked = np.full(day_mat.shape, np.nan, dtype=np.float64)
        for k in range(day_mat.shape[1]):
            ranked[:, k] = _centered_rank_1d(day_mat[:, k])
        for grp_name, col_sgn_list in grp_specs:
            acc = np.zeros(n_codes, dtype=np.float64)
            cnt = np.zeros(n_codes, dtype=np.int32)
            for k, sgn in col_sgn_list:
                v = ranked[:, k]
                fin = np.isfinite(v)
                if np.any(fin):
                    acc[fin] += sgn * v[fin]
                    cnt[fin] += 1
            out[grp_name][d_i] = np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan).astype(np.float32)

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            list(pool.map(_compose_day, range(n_days)))
    else:
        for d_i in range(n_days):
            _compose_day(d_i)

    raw_3d = None
    return out


def extract_szse344_dir_and_trait20d(
    days: tuple[str, ...],
    n_codes: int,
    szse344_by_day: Mapping[str, tuple[np.ndarray, np.ndarray]],
    recipe: Recipe,
) -> dict[str, np.ndarray]:
    """在释放 SZSE344 原生 344 列矩阵前，经 `Recipe('XSHE')` 正交簇投影提取 4 项关键微观先验：
    - `dir_taker_sweep_minus_maker` (`>= 09:35:00`)：买卖分侧主动扫单减被动做市正交投影
    - `dir_cancel_phase_impact` (`>= 09:35:00`)：买卖分侧撤单相位核能量与 250ms 撤单冲击正交投影
    - `trait20d_quantile_mean` (`<= T-1`，全天含 `09:31` 可用)：过去 20 日 SZSE344 综合分位常态体质
    - `surprise_vs_trait20d` (`>= 09:35:00`)：当日 SZSE344 综合分位相对 20 日常态体质的意外冲击
    """
    n_days = len(days)
    raw_names = recipe.raw
    enc_names = recipe.names

    def _find_raw_pair(substr: str) -> tuple[int, int] | None:
        b_i = next((i for i, c in enumerate(raw_names) if substr in c and "side_buy" in c), None)
        s_i = next((i for i, c in enumerate(raw_names) if substr in c and "side_sell" in c), None)
        if b_i is not None and s_i is not None:
            return b_i, s_i
        return None

    taker_pairs: list[tuple[int, int, float]] = []
    for sub, sgn in (
        ("f133_directional_taker_net", 1.0),
        ("f108_taker_multilevel_sweep", 1.0),
        ("f106_taker_aggressive", 1.0),
        ("f107_taker_depth_consuming", 1.0),
        ("f131_maker_minus_taker", -1.0),
    ):
        pair = _find_raw_pair(sub)
        if pair is not None:
            taker_pairs.append((pair[0], pair[1], sgn))
    f110 = next((i for i, c in enumerate(raw_names) if "f110_taker_buy_pressure" in c), None)
    f111 = next((i for i, c in enumerate(raw_names) if "f111_taker_sell_pressure" in c), None)
    if f110 is not None and f111 is not None:
        taker_pairs.append((f110, f111, 1.0))

    cph_enc_pairs: list[tuple[int, int, float]] = []
    for num in range(1, 8):
        b_e = next((i for i, c in enumerate(enc_names) if c == f"cph{num}_buy_Level"), None)
        s_e = next((i for i, c in enumerate(enc_names) if c == f"cph{num}_sell_Level"), None)
        if b_e is not None and s_e is not None:
            cph_enc_pairs.append((b_e, s_e, 1.0))
    fc_b = next((i for i, c in enumerate(enc_names) if c == "fast_cancel_buy_Level"), None)
    fc_s = next((i for i, c in enumerate(enc_names) if c == "fast_cancel_sell_Level"), None)
    if fc_b is not None and fc_s is not None:
        cph_enc_pairs.append((fc_b, fc_s, 1.0))

    cancel_raw_pairs: list[tuple[int, int, float]] = []
    for sub, sgn in (
        ("f121_cancel_impact_signed_250ms", 1.0),
        ("f132_refill_minus_withdrawal", 1.0),
    ):
        pair = _find_raw_pair(sub)
        if pair is not None:
            cancel_raw_pairs.append((pair[0], pair[1], sgn))

    f54_pair = (int(recipe.f[54][0]), int(recipe.f[54][1]))

    dir_taker = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    dir_cph = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    daily_q = np.full((n_days, n_codes), np.nan, dtype=np.float32)

    def _proc_day(d_i: int) -> None:
        d_str = days[d_i]
        c_sub, raw_f32 = szse344_by_day[d_str]
        if not len(c_sub):
            return
        raw64 = raw_f32.astype(np.float64, copy=False)
        enc64, _ = recipe.encode(raw64)

        m = len(c_sub)
        acc_t = np.zeros(m, dtype=np.float64)
        cnt_t = np.zeros(m, dtype=np.int32)
        for bi, si, sgn in taker_pairs:
            diff = sgn * (raw64[:, bi] - raw64[:, si])
            rk = _centered_rank_1d(diff)
            fin = np.isfinite(rk)
            acc_t[fin] += rk[fin]
            cnt_t[fin] += 1
        t_comp = np.where(cnt_t > 0, acc_t / np.maximum(cnt_t, 1), np.nan)

        acc_c = np.zeros(m, dtype=np.float64)
        cnt_c = np.zeros(m, dtype=np.int32)
        for bi, si, sgn in cph_enc_pairs:
            diff = sgn * (enc64[:, bi] - enc64[:, si])
            rk = _centered_rank_1d(diff)
            fin = np.isfinite(rk)
            acc_c[fin] += rk[fin]
            cnt_c[fin] += 1
        for bi, si, sgn in cancel_raw_pairs:
            diff = sgn * (raw64[:, bi] - raw64[:, si])
            rk = _centered_rank_1d(diff)
            fin = np.isfinite(rk)
            acc_c[fin] += rk[fin]
            cnt_c[fin] += 1
        c_comp = np.where(cnt_c > 0, acc_c / np.maximum(cnt_c, 1), np.nan)

        f54_rk = _centered_rank_1d(raw64[:, f54_pair[0]] - raw64[:, f54_pair[1]])
        # 每日综合微观分位（用于 20 日常态体质与当日意外冲击）
        q_acc = np.zeros(m, dtype=np.float64)
        q_cnt = np.zeros(m, dtype=np.int32)
        for vec in (t_comp, c_comp, f54_rk):
            fin = np.isfinite(vec)
            q_acc[fin] += vec[fin]
            q_cnt[fin] += 1
        q_raw = np.where(q_cnt > 0, q_acc / np.maximum(q_cnt, 1), np.nan)
        q_day = _centered_rank_1d(q_raw)

        dir_taker[d_i, c_sub] = t_comp.astype(np.float32)
        dir_cph[d_i, c_sub] = c_comp.astype(np.float32)
        daily_q[d_i, c_sub] = q_day.astype(np.float32)

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            list(pool.map(_proc_day, range(n_days)))
    else:
        for d_i in range(n_days):
            _proc_day(d_i)

    # 严格 <= T-1 滚动 20 日常态分位体质（零当日泄漏，09:31 合法可用）
    trait20d = np.full((n_days, n_codes), np.nan, dtype=np.float32)
    ring_q = np.zeros((20, n_codes), dtype=np.float64)
    ring_v = np.zeros((20, n_codes), dtype=np.int32)
    sum_q = np.zeros(n_codes, dtype=np.float64)
    cnt_q = np.zeros(n_codes, dtype=np.int32)
    for d_i in range(n_days):
        has_obs = cnt_q >= 1
        trait20d[d_i] = np.where(has_obs, sum_q / np.maximum(cnt_q, 1), np.nan).astype(np.float32)
        slot = d_i % 20
        if d_i >= 20:
            sum_q -= ring_q[slot]
            cnt_q -= ring_v[slot]
        cur = daily_q[d_i].astype(np.float64)
        fin = np.isfinite(cur)
        ring_q[slot] = np.where(fin, cur, 0.0)
        ring_v[slot] = fin.astype(np.int32)
        sum_q += ring_q[slot]
        cnt_q += ring_v[slot]

    surprise = np.where(
        np.isfinite(daily_q) & np.isfinite(trait20d),
        daily_q.astype(np.float64) - trait20d.astype(np.float64),
        np.where(np.isfinite(daily_q), daily_q.astype(np.float64), np.nan),
    ).astype(np.float32)

    return {
        "dir_taker": dir_taker,
        "dir_cph": dir_cph,
        "trait20d": trait20d,
        "surprise": surprise,
        "daily_q": daily_q,
    }


def _barra_residualize_day_matrix(
    y_mat: np.ndarray,
    log_mcap: np.ndarray,
    ind_codes: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """单日一次 SVD 构造 Barra 投影矩阵：同步返回留一法行业均值与特异残差。"""
    n, n_cols = y_mat.shape
    y = np.where(np.isfinite(y_mat), y_mat, 0.0)
    s = np.where(
        np.isfinite(log_mcap),
        log_mcap,
        np.nanmedian(log_mcap) if np.isfinite(log_mcap).any() else 0.0,
    )
    s_std = float(np.std(s))
    s_z = (s - float(np.mean(s))) / s_std if s_std > 1e-9 else np.zeros(n, dtype=np.float64)

    uniq, inv, counts = np.unique(ind_codes, return_inverse=True, return_counts=True)
    n_ind = len(uniq)
    ind_one_hot = np.zeros((n_ind, n), dtype=np.float64)
    ind_one_hot[inv, np.arange(n)] = 1.0
    ind_sums = ind_one_hot @ y
    mkt_mean = np.mean(y, axis=0, keepdims=True) if n else np.zeros((1, n_cols), dtype=np.float64)
    loo_num = ind_sums[inv] - y
    loo_den = (counts[inv] - 1)[:, None]
    peer = np.where(loo_den > 0, loo_num / np.maximum(loo_den, 1), mkt_mean)

    valid_inds = [k for k, cnt in enumerate(counts) if cnt >= 3]
    if len(valid_inds) > 1 and n > len(valid_inds) + 4:
        ref_k = max(valid_inds, key=lambda k: counts[k])
        dummy_ks = [k for k in valid_inds if k != ref_k]
        design = np.empty((n, 2 + len(dummy_ks)), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1] = s_z
        for col_i, k in enumerate(dummy_ks, start=2):
            design[:, col_i] = (inv == k).astype(np.float64)
    else:
        design = np.column_stack((np.ones(n, dtype=np.float64), s_z))

    u_mat, s_sv, vt_mat = np.linalg.svd(design, full_matrices=False)
    cutoff = 1e-8 * float(s_sv[0]) if len(s_sv) else 0.0
    s_inv = np.where(s_sv > cutoff, 1.0 / np.where(s_sv > cutoff, s_sv, 1.0), 0.0)
    proj = (vt_mat.T * s_inv) @ u_mat.T
    resid = y - design @ (proj @ y)
    return peer, resid


@dataclass
class LoadedTrackCMarketTensors:
    days: tuple[str, ...]
    oof_days: tuple[str, ...]
    codes: tuple[str, ...]
    is_chinext: np.ndarray              # (n_codes,) bool
    close_1m: np.ndarray                # (n_days, n_codes, 240) float32
    low_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    high_1m: np.ndarray                 # (n_days, n_codes, 240) float32
    vol_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    amt_1m: np.ndarray                  # (n_days, n_codes, 240) float32
    l2_inc: np.ndarray                  # (n_days, n_codes, 88, 4) int32
    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]]
    # G2 28 列 4 组正交先验 (available_at_ns = 09:35:00)
    g2_auction_imb: np.ndarray          # (n_days, n_codes) float32
    g2_auction_rev: np.ndarray          # (n_days, n_codes) float32
    g2_prev_closeauc: np.ndarray        # (n_days, n_codes) float32
    g2_tplusone_gainmass: np.ndarray    # (n_days, n_codes) float32
    # SZSE344 方向性微观与 20 日体质/当日惊喜
    szse344_dir_taker: np.ndarray       # (n_days, n_codes) float32 (>=09:35)
    szse344_dir_cph: np.ndarray         # (n_days, n_codes) float32 (>=09:35)
    szse344_trait20d: np.ndarray        # (n_days, n_codes) float32 (<=T-1)
    szse344_surprise: np.ndarray        # (n_days, n_codes) float32 (>=09:35)
    # L1 日频与 T-1 先验
    l1_open: np.ndarray                 # (n_days, n_codes) float64
    l1_prev_close: np.ndarray           # (n_days, n_codes) float64
    l1_limit_up: np.ndarray             # (n_days, n_codes) float64
    l1_limit_down: np.ndarray           # (n_days, n_codes) float64
    l1_volume: np.ndarray               # (n_days, n_codes) float64
    adj: np.ndarray                     # (n_days, n_codes) float64
    econ_close: np.ndarray              # (n_days, n_codes) float64
    lag_amount: np.ndarray              # (n_days, n_codes) float64
    lag_mcap: np.ndarray                # (n_days, n_codes) float64
    prev_1d_ret_bp: np.ndarray          # (n_days, n_codes) float64
    prev_5d_ret_bp: np.ndarray          # (n_days, n_codes) float64
    prev_5d_vol_bp: np.ndarray          # (n_days, n_codes) float64
    prev_intraday_bp: np.ndarray        # (n_days, n_codes) float64
    ex_ante_fut_beta: np.ndarray        # (n_days, n_codes) float32 (<=T-1 20d beta vs matched index fut)
    ind_code_idx: np.ndarray            # (n_days, n_codes) int32
    ind_vocab: tuple[str, ...]
    pool_idx: np.ndarray                # (n_days, n_codes) int32
    # 期指 IF/IC/IM 1m (+5s 送达延迟)
    fut_ret_1m_bp: np.ndarray           # (n_days, 3, 240) float64
    fut_ret_3m_bp: np.ndarray           # (n_days, 3, 240) float64
    fut_ret_5m_bp: np.ndarray           # (n_days, 3, 240) float64
    fut_open_ret_0935_bp: np.ndarray    # (n_days, 3) float64
    fut_settle_ret_0935_bp: np.ndarray  # (n_days, 3) float64
    # 事前过去 20 日滑动统计（零当日泄漏）
    mu20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    sd20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    l2_z_t2o: np.ndarray                # (n_days, n_codes, 88) float32
    l2_z_c2o: np.ndarray                # (n_days, n_codes, 88) float32
    l2_z_f1s: np.ndarray                # (n_days, n_codes, 88) float32
    l2_z_flow: np.ndarray               # (n_days, n_codes, 88) float32
    base20_amihud_15m: np.ndarray       # (n_days, n_codes, 240) float32
    # 事前 20 日 15m 网格个股残差波动率先验（供特征 #19/#20/#23/#24 使用，<=T-1）
    grid18_vol20_15m_bp: np.ndarray     # (n_days, n_codes, 18) float32
    # F5 顺延清算查表
    next_f5_sell_day: np.ndarray
    next_f5_sell_clk_ns: np.ndarray
    next_f5_sell_vwap_adj: np.ndarray
    next_f5_buy_day: np.ndarray
    next_f5_buy_clk_ns: np.ndarray
    next_f5_buy_vwap_adj: np.ndarray
    terminal_mark_adj: np.ndarray
    same_day_f5_sell_min: np.ndarray | None = None
    same_day_f5_buy_min: np.ndarray | None = None


def compute_sliding_prior20d_1m_stats(amt_1m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """严格事前过去 20 日同一 1 分钟槽位成交额均值与样本标准差（零当日泄漏）。"""
    n_days, n_codes, n_mins = amt_1m.shape
    mu_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)
    sd_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)

    def _run_chunk(c_start: int, c_stop: int) -> None:
        m_c = c_stop - c_start
        ring = np.zeros((20, m_c, n_mins), dtype=np.float64)
        ring_valid = np.zeros((20, m_c, n_mins), dtype=np.int32)
        sum_x = np.zeros((m_c, n_mins), dtype=np.float64)
        sum_x2 = np.zeros((m_c, n_mins), dtype=np.float64)
        cnt = np.zeros((m_c, n_mins), dtype=np.int32)
        for d_i in range(n_days):
            has_2 = cnt >= 2
            has_1 = cnt >= 1
            mean_cur = np.divide(sum_x, np.maximum(cnt, 1), out=np.zeros_like(sum_x), where=has_1)
            var_num = np.maximum(0.0, sum_x2 - (sum_x * sum_x) / np.maximum(cnt, 1))
            var_cur = np.divide(var_num, np.maximum(cnt - 1, 1), out=np.zeros_like(sum_x), where=has_2)
            mu_out[d_i, c_start:c_stop] = mean_cur.astype(np.float32)
            sd_out[d_i, c_start:c_stop] = np.where(cnt >= 5, np.sqrt(var_cur), 0.0).astype(np.float32)
            slot = d_i % 20
            if d_i >= 20:
                old_x = ring[slot]
                sum_x -= old_x
                sum_x2 -= old_x * old_x
                cnt -= ring_valid[slot]
            cur_raw = amt_1m[d_i, c_start:c_stop].astype(np.float64)
            cur_ok = np.isfinite(cur_raw) & (cur_raw >= 0.0)
            cur_clean = np.where(cur_ok, cur_raw, 0.0)
            ring[slot] = cur_clean
            ring_valid[slot] = cur_ok.astype(np.int32)
            sum_x += cur_clean
            sum_x2 += cur_clean * cur_clean
            cnt += ring_valid[slot]

    if n_codes >= 256 and n_days >= 10:
        n_chunks = min(8, max(1, n_codes // 128))
        edges = np.linspace(0, n_codes, n_chunks + 1, dtype=np.intp).tolist()
        with ThreadPoolExecutor(max_workers=n_chunks) as pool:
            for fut in [pool.submit(_run_chunk, edges[i], edges[i + 1]) for i in range(n_chunks) if edges[i + 1] > edges[i]]:
                fut.result()
    else:
        _run_chunk(0, n_codes)
    return mu_out, sd_out


def compute_sliding_prior20d_l2_zscores(
    l2_inc: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """严格事前过去 20 日同一 88-cutoff 下标 `k` 的 L2 增量比率与流量 z 分数（零当日泄漏）。"""
    n_days, n_codes, n_cut, _ = l2_inc.shape
    z_t2o = np.zeros((n_days, n_codes, n_cut), dtype=np.float32)
    z_c2o = np.zeros((n_days, n_codes, n_cut), dtype=np.float32)
    z_f1s = np.zeros((n_days, n_codes, n_cut), dtype=np.float32)
    z_flow = np.zeros((n_days, n_codes, n_cut), dtype=np.float32)

    def _run_chunk(c_start: int, c_stop: int) -> None:
        m_c = c_stop - c_start
        rings = [np.zeros((20, m_c, n_cut), dtype=np.float64) for _ in range(4)]
        ring_v = np.zeros((20, m_c, n_cut), dtype=np.int32)
        sums = [np.zeros((m_c, n_cut), dtype=np.float64) for _ in range(4)]
        sum2s = [np.zeros((m_c, n_cut), dtype=np.float64) for _ in range(4)]
        cnt = np.zeros((m_c, n_cut), dtype=np.int32)
        outs = (z_t2o, z_c2o, z_f1s, z_flow)
        sd_floors = (1e-5, 1e-5, 1e-5, 1.0)

        for d_i in range(n_days):
            blk = l2_inc[d_i, c_start:c_stop].astype(np.float64)
            ord_v = blk[:, :, 0]
            trd_v = blk[:, :, 1]
            can_v = blk[:, :, 2]
            c1s_v = blk[:, :, 3]
            vals = (
                trd_v / (ord_v + 1.0),
                can_v / (ord_v + 1.0),
                c1s_v / (can_v + 1.0),
                ord_v + trd_v,
            )
            obs_ok = (ord_v > 0.0) | (trd_v > 0.0) | (can_v > 0.0)

            has_5 = cnt >= 5
            denom_c = np.maximum(cnt, 1)
            denom_v = np.maximum(cnt - 1, 1)
            for ch in range(4):
                mu = sums[ch] / denom_c
                var = np.maximum(0.0, (sum2s[ch] - (sums[ch] * sums[ch]) / denom_c) / denom_v)
                sd = np.sqrt(var)
                valid_z = has_5 & (sd > sd_floors[ch])
                z_cur = np.where(valid_z, (vals[ch] - mu) / np.where(valid_z, sd, 1.0), 0.0)
                outs[ch][d_i, c_start:c_stop] = np.clip(z_cur, -5.0, 15.0).astype(np.float32)

            slot = d_i % 20
            if d_i >= 20:
                cnt -= ring_v[slot]
                for ch in range(4):
                    old = rings[ch][slot]
                    sums[ch] -= old
                    sum2s[ch] -= old * old
            v_i = obs_ok.astype(np.int32)
            ring_v[slot] = v_i
            cnt += v_i
            for ch in range(4):
                clean = np.where(obs_ok, vals[ch], 0.0)
                rings[ch][slot] = clean
                sums[ch] += clean
                sum2s[ch] += clean * clean

    if n_codes >= 256 and n_days >= 10:
        n_chunks = min(8, max(1, n_codes // 128))
        edges = np.linspace(0, n_codes, n_chunks + 1, dtype=np.intp).tolist()
        with ThreadPoolExecutor(max_workers=n_chunks) as pool:
            for fut in [pool.submit(_run_chunk, edges[i], edges[i + 1]) for i in range(n_chunks) if edges[i + 1] > edges[i]]:
                fut.result()
    else:
        _run_chunk(0, n_codes)
    return z_t2o, z_c2o, z_f1s, z_flow


def compute_sliding_prior20d_amihud_15m(
    close_1m: np.ndarray,
    amt_1m: np.ndarray,
    l1_open: np.ndarray,
) -> np.ndarray:
    """严格事前过去 20 日同一分钟槽位 15m Amihud 非流动性基准 `E[|ret_15m_bp| / (amt_15m + 1e4)]`。"""
    n_days, n_codes, n_mins = close_1m.shape
    base_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)

    def _run_chunk(c_start: int, c_stop: int) -> None:
        m_c = c_stop - c_start
        ring = np.zeros((20, m_c, n_mins), dtype=np.float64)
        ring_v = np.zeros((20, m_c, n_mins), dtype=np.int32)
        sum_a = np.zeros((m_c, n_mins), dtype=np.float64)
        cnt = np.zeros((m_c, n_mins), dtype=np.int32)
        for d_i in range(n_days):
            base_out[d_i, c_start:c_stop] = np.where(
                cnt >= 1, sum_a / np.maximum(cnt, 1), 0.0
            ).astype(np.float32)

            c_d = close_1m[d_i, c_start:c_stop].astype(np.float64)
            a_d = np.maximum(np.nan_to_num(amt_1m[d_i, c_start:c_stop].astype(np.float64), nan=0.0), 0.0)
            op_d = l1_open[d_i, c_start:c_stop]
            ok_c = np.isfinite(c_d) & (c_d > 0.0)
            safe_p = np.where(ok_c, c_d, op_d[:, None])
            safe_p = np.maximum(np.where(np.isfinite(safe_p) & (safe_p > 0.0), safe_p, 1e-6), 1e-6)
            safe_op = np.maximum(np.where(np.isfinite(op_d)[:, None] & (op_d[:, None] > 0.0), op_d[:, None], safe_p), 1e-6)

            ref15 = safe_op.copy()
            ref15[:, 15:] = safe_p[:, :-15]
            abs_r15 = np.abs(np.clip(1e4 * (safe_p / ref15 - 1.0), -3500.0, 3500.0))

            csum_a = np.cumsum(a_d, axis=1)
            amt15 = csum_a.copy()
            amt15[:, 15:] = csum_a[:, 15:] - csum_a[:, :-15]
            ami = abs_r15 / (amt15 + 1e4)
            ok_ami = ok_c & (amt15 > 0.0)

            slot = d_i % 20
            if d_i >= 20:
                sum_a -= ring[slot]
                cnt -= ring_v[slot]
            clean = np.where(ok_ami, ami, 0.0)
            ring[slot] = clean
            ring_v[slot] = ok_ami.astype(np.int32)
            sum_a += clean
            cnt += ring_v[slot]

    if n_codes >= 256 and n_days >= 10:
        n_chunks = min(8, max(1, n_codes // 128))
        edges = np.linspace(0, n_codes, n_chunks + 1, dtype=np.intp).tolist()
        with ThreadPoolExecutor(max_workers=n_chunks) as pool:
            for fut in [pool.submit(_run_chunk, edges[i], edges[i + 1]) for i in range(n_chunks) if edges[i + 1] > edges[i]]:
                fut.result()
    else:
        _run_chunk(0, n_codes)
    return base_out


def compute_ex_ante_grid18_vol20_15m_prior(
    close_1m: np.ndarray,
    l1_open: np.ndarray,
    l1_limit_up: np.ndarray,
    l1_limit_down: np.ndarray,
    lag_mcap: np.ndarray,
    ind_code_idx: np.ndarray,
    *,
    prior_shrinkage_obs: float = 2.0,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 3.0,
) -> np.ndarray:
    """严格 `< day` 预计算 18 固定截点 `15m` 期限个股 20 日 Barra 残差事前波动率先验 `(n_days, n_codes, 18)`。

    仅纳入无日内锁死当日已成熟样本（`exit_px` 有效且不触涨跌停板），零跨日未成熟泄漏，
    供特征 `#19 min_tick_spread_burden_ratio`、`#20 intraday_vwap_cum_dev_vol_units`、
    `#23 stock_ex_ante_slot_vol_20d_bp` 与 `#24 signed_dist_to_adverse_limit_vol_units` 事前查表。
    """
    n_days, n_codes, _ = close_1m.shape
    out_vol = np.full((n_days, n_codes, N_GRID_SLOTS), float(initial_vol_bp), dtype=np.float32)
    g_in = np.asarray(GRID_18_INDICES, dtype=np.intp)
    g_out = np.asarray([exit_minute_for_horizon(int(m), PRIMARY_HORIZON) for m in GRID_18_INDICES], dtype=np.intp)

    # 先按日算齐 18 截点 15m Barra 残差 (n_days, n_codes, 18) 及当日成熟标记
    day_resid = np.full((n_days, n_codes, N_GRID_SLOTS), np.nan, dtype=np.float64)
    day_std = np.full((n_days, N_GRID_SLOTS), np.nan, dtype=np.float64)

    def _day_grid_resid(d_i: int) -> None:
        c_in = close_1m[d_i][:, g_in].astype(np.float64)
        c_out = close_1m[d_i][:, g_out].astype(np.float64)
        lu = l1_limit_up[d_i][:, None]
        ld = l1_limit_down[d_i][:, None]
        ok = (
            np.isfinite(c_in) & (c_in > 0.0) & np.isfinite(c_out) & (c_out > 0.0)
            & np.isfinite(lu) & np.isfinite(ld) & (lu > ld)
            & (c_in < lu - LIMIT_EPS) & (c_in > ld + LIMIT_EPS)
            & (c_out < lu - LIMIT_EPS) & (c_out > ld + LIMIT_EPS)
        )
        ret = np.where(ok, np.clip(1e4 * (c_out / np.maximum(c_in, 1e-6) - 1.0), -2500.0, 2500.0), 0.0)
        log_m = np.log10(1.0 + np.maximum(np.nan_to_num(lag_mcap[d_i], nan=0.0), 0.0))
        _, resid = _barra_residualize_day_matrix(ret, log_m, ind_code_idx[d_i])
        for g_k in range(N_GRID_SLOTS):
            m_g = ok[:, g_k]
            if int(m_g.sum()) >= 5:
                r_g = resid[m_g, g_k]
                r_c = r_g - float(np.median(r_g))
                day_resid[d_i, m_g, g_k] = r_c
                day_std[d_i, g_k] = float(np.std(r_c, ddof=1))

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            list(pool.map(_day_grid_resid, range(n_days)))
    else:
        for d_i in range(n_days):
            _day_grid_resid(d_i)

    ring_sq = np.zeros((20, n_codes, N_GRID_SLOTS), dtype=np.float64)
    ring_v = np.zeros((20, n_codes, N_GRID_SLOTS), dtype=np.int32)
    sum_sq = np.zeros((n_codes, N_GRID_SLOTS), dtype=np.float64)
    cnt = np.zeros((n_codes, N_GRID_SLOTS), dtype=np.int32)
    ring_prior = np.zeros((20, N_GRID_SLOTS), dtype=np.float64)
    ring_prior_v = np.zeros((20, N_GRID_SLOTS), dtype=np.int32)
    sum_prior = np.zeros(N_GRID_SLOTS, dtype=np.float64)
    cnt_prior = np.zeros(N_GRID_SLOTS, dtype=np.int32)

    for d_i in range(n_days):
        slot_prior = np.where(
            cnt_prior > 0,
            np.maximum(vol_floor_bp, sum_prior / np.maximum(cnt_prior, 1)),
            float(initial_vol_bp),
        )
        rms = np.sqrt(np.divide(sum_sq, np.maximum(cnt, 1), out=np.zeros_like(sum_sq), where=cnt > 0))
        n_obs_f = cnt.astype(np.float64)
        shrunk = np.where(
            cnt > 0,
            (n_obs_f * rms + prior_shrinkage_obs * slot_prior[None, :]) / (n_obs_f + prior_shrinkage_obs),
            slot_prior[None, :],
        )
        out_vol[d_i] = np.maximum(vol_floor_bp, shrunk).astype(np.float32)

        slot = d_i % 20
        if d_i >= 20:
            sum_sq -= ring_sq[slot]
            cnt -= ring_v[slot]
            sum_prior -= ring_prior[slot]
            cnt_prior -= ring_prior_v[slot]

        cur_r = day_resid[d_i]
        fin = np.isfinite(cur_r)
        ring_sq[slot] = np.where(fin, cur_r * cur_r, 0.0)
        ring_v[slot] = fin.astype(np.int32)
        sum_sq += ring_sq[slot]
        cnt += ring_v[slot]

        cur_p = day_std[d_i]
        fin_p = np.isfinite(cur_p)
        ring_prior[slot] = np.where(fin_p, cur_p, 0.0)
        ring_prior_v[slot] = fin_p.astype(np.int32)
        sum_prior += ring_prior[slot]
        cnt_prior += ring_prior_v[slot]

    return out_vol


def precompute_f5_cross_day_tables(
    low_1m: np.ndarray,
    high_1m: np.ndarray,
    vol_1m: np.ndarray,
    amt_1m: np.ndarray,
    lim_dn: np.ndarray,
    lim_up: np.ndarray,
    adj: np.ndarray,
    econ_close: np.ndarray,
) -> tuple[
    np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray,
    np.ndarray, np.ndarray, np.ndarray, np.ndarray,
]:
    """预计算跨日 F5 最早顺延清算点与同日 O(1) 后缀查表（沿用波次 1 零前视语义）。"""
    n_days, n_codes, _ = vol_1m.shape
    cont_slice = slice(0, IDX_1457 + 1)

    day_first_sell_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_sell_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    day_first_buy_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_buy_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    same_day_sell_min = np.full((n_days, n_codes, 240), SAME_DAY_F5_NONE, dtype=np.uint8)
    same_day_buy_min = np.full((n_days, n_codes, 240), SAME_DAY_F5_NONE, dtype=np.uint8)

    def _compute_day_f5(t: int) -> None:
        v_d = vol_1m[t, :, cont_slice].astype(np.float64)
        a_d = amt_1m[t, :, cont_slice].astype(np.float64)
        h_d = high_1m[t, :, cont_slice].astype(np.float64)
        l_d = low_1m[t, :, cont_slice].astype(np.float64)
        ld_t = lim_dn[t][:, None]
        lu_t = lim_up[t][:, None]
        adj_t = adj[t]

        can_sell_same = (v_d > 0.0) & np.isfinite(h_d) & np.isfinite(ld_t) & (h_d > ld_t + LIMIT_EPS)
        can_buy_same = (v_d > 0.0) & np.isfinite(l_d) & np.isfinite(lu_t) & (l_d < lu_t - LIMIT_EPS)
        cur_sm = np.full(n_codes, SAME_DAY_F5_NONE, dtype=np.uint8)
        cur_bm = np.full(n_codes, SAME_DAY_F5_NONE, dtype=np.uint8)
        for m in range(IDX_1457, -1, -1):
            m_u8 = np.uint8(m)
            cur_sm = np.where(can_sell_same[:, m], m_u8, cur_sm)
            cur_bm = np.where(can_buy_same[:, m], m_u8, cur_bm)
            same_day_sell_min[t, :, m] = cur_sm
            same_day_buy_min[t, :, m] = cur_bm

        traded = (
            np.isfinite(v_d) & (v_d > 0.0) & np.isfinite(a_d) & (a_d > 0.0)
            & np.isfinite(adj_t)[:, None] & (adj_t[:, None] > 0.0)
        )
        can_sell = traded & np.isfinite(ld_t) & (h_d > ld_t + LIMIT_EPS)
        can_buy = traded & np.isfinite(lu_t) & (l_d < lu_t - LIMIT_EPS)

        has_s = can_sell.any(axis=1)
        if has_s.any():
            m_s = np.argmax(can_sell[has_s], axis=1)
            rows_s = np.flatnonzero(has_s)
            day_first_sell_clk[t, rows_s] = CLOCK_NS[m_s]
            day_first_sell_px_adj[t, rows_s] = (a_d[rows_s, m_s] / v_d[rows_s, m_s]) * adj_t[rows_s]

        has_b = can_buy.any(axis=1)
        if has_b.any():
            m_b = np.argmax(can_buy[has_b], axis=1)
            rows_b = np.flatnonzero(has_b)
            day_first_buy_clk[t, rows_b] = CLOCK_NS[m_b]
            day_first_buy_px_adj[t, rows_b] = (a_d[rows_b, m_b] / v_d[rows_b, m_b]) * adj_t[rows_b]

    if n_days >= 8 and n_codes >= 128:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            list(pool.map(_compute_day_f5, range(n_days)))
    else:
        for t in range(n_days):
            _compute_day_f5(t)

    next_sell_day = np.full((n_days, n_codes), n_days, dtype=np.int32)
    next_sell_clk = np.full((n_days, n_codes), CLOCK_NS[IDX_1457], dtype=np.int64)
    next_sell_px = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    next_buy_day = np.full((n_days, n_codes), n_days, dtype=np.int32)
    next_buy_clk = np.full((n_days, n_codes), CLOCK_NS[IDX_1457], dtype=np.int64)
    next_buy_px = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    term_mark_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    cur_sd = np.full(n_codes, n_days, dtype=np.int32)
    cur_sc = np.full(n_codes, CLOCK_NS[IDX_1457], dtype=np.int64)
    cur_sp = np.full(n_codes, np.nan, dtype=np.float64)
    cur_bd = np.full(n_codes, n_days, dtype=np.int32)
    cur_bc = np.full(n_codes, CLOCK_NS[IDX_1457], dtype=np.int64)
    cur_bp = np.full(n_codes, np.nan, dtype=np.float64)
    running_mark = np.full(n_codes, np.nan, dtype=np.float64)

    for t in range(n_days - 1, -1, -1):
        ok_m = (~np.isfinite(running_mark)) & np.isfinite(econ_close[t]) & (econ_close[t] > 0.0)
        running_mark = np.where(ok_m, econ_close[t], running_mark)
        term_mark_adj[t] = running_mark
        next_sell_day[t], next_sell_clk[t], next_sell_px[t] = cur_sd, cur_sc, cur_sp
        next_buy_day[t], next_buy_clk[t], next_buy_px[t] = cur_bd, cur_bc, cur_bp

        ok_s = day_first_sell_clk[t] >= 0
        cur_sd = np.where(ok_s, t, cur_sd)
        cur_sc = np.where(ok_s, day_first_sell_clk[t], cur_sc)
        cur_sp = np.where(ok_s, day_first_sell_px_adj[t], cur_sp)
        ok_b = day_first_buy_clk[t] >= 0
        cur_bd = np.where(ok_b, t, cur_bd)
        cur_bc = np.where(ok_b, day_first_buy_clk[t], cur_bc)
        cur_bp = np.where(ok_b, day_first_buy_px_adj[t], cur_bp)

    return (
        next_sell_day, next_sell_clk, next_sell_px,
        next_buy_day, next_buy_clk, next_buy_px,
        term_mark_adj, same_day_sell_min, same_day_buy_min,
    )


def _load_futures_intraday_1m(
    days: tuple[str, ...],
    fut_root: Path,
    fut_manifest_sha: str,
    *,
    catalog: DevSealedCatalog,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """经 `DevSealedCatalog` 读取 IF/IC/IM 1m 收益（1m/3m/5m，+5s 缓冲）及历史日度收益（供 T-1 Beta 计算）。"""
    d_df = catalog.read_sealed_slice(
        "futures_daily",
        columns=["rq_code", "date", "close", "settlement", "open_interest"],
    ).to_pandas()
    d_df["date_s"] = d_df["date"].astype(str).str[:10]
    d_df["symbol"] = d_df["rq_code"].astype(str).str.extract(r"^([A-Z]+)")[0]
    d_df = d_df.loc[d_df["symbol"].isin(["IF", "IC", "IM"])].sort_values(["rq_code", "date_s"])
    d_df["prev_close"] = d_df.groupby("rq_code")["close"].shift(1)
    d_df["prev_settle"] = d_df.groupby("rq_code")["settlement"].shift(1)
    d_df["prev_oi"] = d_df.groupby("rq_code")["open_interest"].shift(1).fillna(-1.0)

    prev_settle_map = {
        (r.date_s, r.rq_code): float(r.prev_settle)
        for r in d_df.itertuples(index=False)
        if np.isfinite(r.prev_settle) and r.prev_settle > 0
    }
    prev_oi_map = {
        (r.date_s, r.rq_code): float(r.prev_oi)
        for r in d_df.itertuples(index=False)
    }

    # 主力合约历史日度收益（bp）供严格 <= T-1 个股 Beta 回归
    fut_daily_ret_bp: dict[str, dict[str, float]] = {"IF": {}, "IC": {}, "IM": {}}
    for (dt, sym), grp in d_df.groupby(["date_s", "symbol"]):
        valid = grp.loc[np.isfinite(grp["prev_close"]) & (grp["prev_close"] > 0) & np.isfinite(grp["close"])]
        if valid.empty:
            continue
        best = valid.sort_values("prev_oi", ascending=False).iloc[0]
        fut_daily_ret_bp[sym][dt] = float(1e4 * (best["close"] / best["prev_close"] - 1.0))

    cov = catalog.read_sealed_slice(
        "futures_coverage",
        columns=["date", "symbol", "rank", "rq_code", "price_path"],
    ).to_pandas()
    cov["date_s"] = cov["date"].astype(str).str[:10]
    day_to_i = {d: i for i, d in enumerate(days)}
    cov = cov.loc[cov["date_s"].isin(day_to_i) & cov["symbol"].isin(["IF", "IC", "IM"])].copy()
    cov["prev_oi"] = [prev_oi_map.get((r.date_s, r.rq_code), -1.0) for r in cov.itertuples(index=False)]
    cov = cov.sort_values(["date_s", "symbol", "prev_oi", "rank"], ascending=[True, True, False, True])
    chosen = cov.groupby(["date_s", "symbol"], as_index=False).first()

    man_raw = read_bytes({"path": str(fut_root / "TRANSFER_MANIFEST.json"), "sha256": fut_manifest_sha})
    files = {f["path"]: f for f in json.loads(man_raw)["files"]}

    sym_to_i = {"IF": 0, "IC": 1, "IM": 2}
    by_path_specs: dict[str, list[tuple[int, str, int, str]]] = {}
    for r in chosen.itertuples(index=False):
        dev(r.date_s)
        by_path_specs.setdefault(r.price_path, []).append(
            (day_to_i[r.date_s], r.date_s, sym_to_i[r.symbol], r.rq_code)
        )

    n_days = len(days)
    ret_1m = np.zeros((n_days, 3, 240), dtype=np.float64)
    ret_3m = np.zeros((n_days, 3, 240), dtype=np.float64)
    ret_5m = np.zeros((n_days, 3, 240), dtype=np.float64)
    open_ret_935 = np.zeros((n_days, 3), dtype=np.float64)
    settle_ret_935 = np.zeros((n_days, 3), dtype=np.float64)

    def _read_one_fut_path(path_and_items: tuple[str, list[tuple[int, str, int, str]]]) -> None:
        rel_p, items = path_and_items
        uniq_dates = {d for _, d, _, _ in items}
        part_d = next(iter(uniq_dates)) if len(uniq_dates) == 1 else None
        rec = dict(files[rel_p], path=str(fut_root / rel_p))
        m_df = catalog.read_parquet(
            rec,
            columns=["rq_code", "timestamp", "open", "close"],
            partition_date=part_d,
        ).to_pandas()
        if m_df.empty:
            return
        ts = pd.to_datetime(m_df["timestamp"])
        hm_min = ts.dt.hour.to_numpy(np.int32) * 60 + ts.dt.minute.to_numpy(np.int32)
        m_idx_all = _HM_MIN_TO_IDX[hm_min]
        keep_m = m_idx_all >= 0
        if not np.any(keep_m):
            return
        m_sub = m_df.loc[keep_m].copy()
        m_sub["_m_pos"] = m_idx_all[keep_m]
        multi_day = len(uniq_dates) > 1
        if multi_day:
            m_sub["_date_s"] = ts.loc[keep_m].dt.strftime("%Y-%m-%d").to_numpy()

        for t_i, d, s_i, rq_c in items:
            sub = m_sub.loc[(m_sub["rq_code"] == rq_c) & (m_sub["_date_s"] == d)] if multi_day else m_sub.loc[m_sub["rq_code"] == rq_c]
            if sub.empty:
                continue
            m_pos = sub["_m_pos"].to_numpy(np.intp)
            c_vec = np.full(240, np.nan, dtype=np.float64)
            o_vec = np.full(240, np.nan, dtype=np.float64)
            c_vec[m_pos] = pd.to_numeric(sub["close"], errors="coerce").to_numpy(np.float64)
            o_vec[m_pos] = pd.to_numeric(sub["open"], errors="coerce").to_numpy(np.float64)
            ref_settle = prev_settle_map.get((d, rq_c), float(o_vec[0]) if np.isfinite(o_vec[0]) else np.nan)
            if not (np.isfinite(ref_settle) and ref_settle > 0):
                continue
            last_p = ref_settle
            for m in range(240):
                if np.isfinite(c_vec[m]) and c_vec[m] > 0:
                    last_p = c_vec[m]
                else:
                    c_vec[m] = last_p
            op_day = float(o_vec[0]) if np.isfinite(o_vec[0]) and o_vec[0] > 0 else ref_settle
            prev_1 = np.r_[op_day, c_vec[:-1]]
            ret_1m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_1, 1e-6) - 1.0)
            prev_3 = np.r_[np.full(3, op_day), c_vec[:-3]]
            ret_3m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_3, 1e-6) - 1.0)
            prev_5 = np.r_[np.full(5, op_day), c_vec[:-5]]
            ret_5m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_5, 1e-6) - 1.0)
            c_934 = c_vec[IDX_0935 - 1]
            open_ret_935[t_i, s_i] = 1e4 * (c_934 / max(op_day, 1e-6) - 1.0)
            settle_ret_935[t_i, s_i] = 1e4 * (c_934 / max(ref_settle, 1e-6) - 1.0)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(_read_one_fut_path, by_path_specs.items()))

    return ret_1m, ret_3m, ret_5m, open_ret_935, settle_ret_935, fut_daily_ret_bp


def _select_pilot_gate_days(full_days: Sequence[str]) -> tuple[str, ...]:
    """选取覆盖 3 个前置预热月 (2024-04..2024-06) + 3 个分层代表日 PILOT 的 16 个真实交易日做速度门与因果门禁。"""
    picked: set[str] = set(PILOT) | {"2024-07-01", "2024-07-15"}
    for ym in ("2024-04", "2024-05", "2024-06"):
        m_days = [d for d in full_days if d.startswith(ym)]
        step = max(1, len(m_days) // 4)
        picked.update(m_days[::step][:4])
    return tuple(d for d in full_days if d in picked)


def load_xshe_track_c_market_tensors(
    request: Mapping[str, Any],
    scratch_dir: Path,
    *,
    catalog: DevSealedCatalog,
    pilot_only: bool = False,
) -> tuple[LoadedTrackCMarketTensors, dict[str, Any]]:
    """全程零 SQL (`database_queries == 0`) 经 `DevSealedCatalog` 并发读取深市轨道 C 全部多源签名输入。"""
    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT, source

    t_start = time.perf_counter()
    recipe = Recipe("XSHE")
    factors = _open_native_collection("XSHE", scratch_dir / "raw")
    full_days = calendar(factors.dates)
    days = _select_pilot_gate_days(full_days) if pilot_only else full_days
    for d in days:
        dev(d)
    oof_days = tuple(d for d in days if d >= OOF)

    with ThreadPoolExecutor(max_workers=12) as pool:
        raw_dfs = list(pool.map(factors.read_day, days))

    all_codes = tuple(sorted({str(c).zfill(6) for df in raw_dfs for c in df.code.tolist()}))
    if any(not c.startswith(("00", "30")) for c in all_codes):
        raise ValueError("深市 XSHE 股票池检测到非 00/300 代码")
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    codes_sorted_arr = np.asarray(all_codes)
    is_chinext = np.array([c.startswith("30") for c in all_codes], dtype=bool)

    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    szse344_f64_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for d, df in zip(days, raw_dfs):
        c_idx = np.array([code_to_j[str(c).zfill(6)] for c in df.code.tolist()], dtype=np.int32)
        x_f64 = df[recipe.raw].to_numpy(dtype=np.float64)
        szse344_f64_by_day[d] = (c_idx, x_f64)
        szse344_by_day[d] = (c_idx, x_f64.astype(np.float32))
    del raw_dfs

    # 物化/校验 wangly 本桶 28 列 G2 物理截断开发期只读切片
    g2_report_path = Path(request["g2_report_json_path"])
    sealed_g2_dir = Path(request["sealed_g2_dir"])
    g2_manifest = materialize_g2_28col_dev_sealed_slices(g2_report_path, sealed_g2_dir, max_date=DEV_MAX_DATE)

    src_cfg = request["multi_sources"]

    def _load_l1_bundle():
        l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
        l1_cols = [
            "date", "code", "market", "prev_close", "open", "close", "high", "low",
            "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
        ]
        l1_recs = [rec for rec in l1_man["files"] if "2023-11" <= rec["month"] <= END[:7]]

        def _read_l1_month(rec: dict[str, Any]) -> pd.DataFrame:
            df = catalog.read_parquet(rec, columns=l1_cols).to_pandas()
            df["date_s"] = df["date"].astype(str).str[:10]
            df["code"] = df["code"].astype(str).str.zfill(6)
            return df.loc[df["market"].eq("szse") & (df["date_s"] <= END) & df["code"].isin(code_to_j)]

        with ThreadPoolExecutor(max_workers=8) as pool:
            l1_frames = list(pool.map(_read_l1_month, l1_recs))
        l1_all = pd.concat(l1_frames, ignore_index=True)
        del l1_frames

        hist_days = sorted(l1_all["date_s"].unique())
        hist_days_arr = np.asarray(hist_days)
        h_len = len(hist_days)
        h_map = {d: i for i, d in enumerate(hist_days)}

        h_mat = {
            k: np.full((h_len, n_codes), np.nan, dtype=np.float64)
            for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down", "volume", "total_turnover", "circulation_a")
        }
        d_pos = np.searchsorted(hist_days_arr, l1_all["date_s"].to_numpy())
        c_pos = np.searchsorted(codes_sorted_arr, l1_all["code"].to_numpy())
        for k in h_mat:
            h_mat[k][d_pos, c_pos] = pd.to_numeric(l1_all[k], errors="coerce").to_numpy(np.float64)
        del l1_all, d_pos, c_pos

        adj_h = np.full((h_len, n_codes), np.nan, dtype=np.float64)
        econ_c_h = np.full((h_len, n_codes), np.nan, dtype=np.float64)
        cur_adj = np.ones(n_codes, dtype=np.float64)
        last_c = np.full(n_codes, np.nan, dtype=np.float64)
        for t in range(h_len):
            rc, rp = h_mat["close"][t], h_mat["prev_close"][t]
            obs = np.isfinite(rc) & (rc > 0.0)
            has_r = obs & np.isfinite(last_c) & (last_c > 0.0) & np.isfinite(rp) & (rp > 0.0)
            ratio = np.where(has_r, last_c / np.where(has_r, rp, 1.0), 1.0)
            ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
            cur_adj = np.where(has_r, cur_adj * ratio, cur_adj)
            adj_h[t] = np.where(obs, cur_adj, np.nan)
            econ_c_h[t] = np.where(obs, rc * cur_adj, np.nan)
            last_c = np.where(obs, rc, last_c)

        ret1_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0) & np.isfinite(h_mat["prev_close"]) & (h_mat["prev_close"] > 0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["prev_close"], 1e-6) - 1.0),
            0.0,
        )
        intra_h = np.where(
            np.isfinite(h_mat["close"]) & (h_mat["close"] > 0) & np.isfinite(h_mat["open"]) & (h_mat["open"] > 0),
            1e4 * (h_mat["close"] / np.maximum(h_mat["open"], 1e-6) - 1.0),
            0.0,
        )
        to_h = np.where(np.isfinite(h_mat["total_turnover"]) & (h_mat["total_turnover"] >= 0), h_mat["total_turnover"], 0.0)
        mcap_h = np.where(
            np.isfinite(h_mat["circulation_a"]) & (h_mat["circulation_a"] > 0) & np.isfinite(h_mat["close"]) & (h_mat["close"] > 0),
            h_mat["circulation_a"] * h_mat["close"],
            to_h * 20.0,
        )

        dev_hi = [h_map[d] for d in days]
        base_sc = np.where(np.isfinite(adj_h[dev_hi[0]]) & (adj_h[dev_hi[0]] > 0), adj_h[dev_hi[0]], 1.0)
        adj_v = adj_h[dev_hi] / base_sc[None, :]
        econ_c_v = econ_c_h[dev_hi] / base_sc[None, :]
        l1_open_v = h_mat["open"][dev_hi]
        l1_prev_c_v = h_mat["prev_close"][dev_hi]
        l1_lu_v = h_mat["limit_up"][dev_hi]
        l1_ld_v = h_mat["limit_down"][dev_hi]
        l1_vol_v = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
        lag_amt_v = np.vstack([to_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        lag_mcap_v = np.vstack([mcap_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_1d_v = np.vstack([ret1_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_intra_v = np.vstack([intra_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
        prev_5d_v = np.empty((n_days, n_codes), dtype=np.float64)
        prev_5d_vol_v = np.empty((n_days, n_codes), dtype=np.float64)
        for t_i, hi in enumerate(dev_hi):
            w5 = ret1_h[max(0, hi - 5):hi]
            prev_5d_v[t_i] = w5.sum(axis=0) if len(w5) else 0.0
            prev_5d_vol_v[t_i] = w5.std(axis=0) if len(w5) > 1 else 0.0
        return (
            adj_v, econ_c_v, l1_open_v, l1_prev_c_v, l1_lu_v, l1_ld_v, l1_vol_v,
            lag_amt_v, lag_mcap_v, prev_1d_v, prev_intra_v, prev_5d_v, prev_5d_vol_v,
            hist_days, dev_hi, ret1_h,
        )

    with ThreadPoolExecutor(max_workers=6) as meta_pool:
        f_l1 = meta_pool.submit(_load_l1_bundle)
        f_ind = meta_pool.submit(
            _load_pit_industries,
            days, Path(src_cfg["industry_root"]), src_cfg["industry_manifest_sha"], catalog=catalog,
        )
        f_pool = meta_pool.submit(
            _load_pit_pools,
            days, Path(src_cfg["components_root"]), src_cfg["components_sha"], src_cfg["prior_sets"], catalog=catalog,
        )
        f_fut = meta_pool.submit(
            _load_futures_intraday_1m,
            days, Path(src_cfg["futures_root"]), src_cfg["futures_manifest_sha"], catalog=catalog,
        )
        f_g2 = meta_pool.submit(load_g2_28col_composites, days, code_to_j, g2_manifest, catalog=catalog)
        f_sz = meta_pool.submit(extract_szse344_dir_and_trait20d, days, n_codes, szse344_f64_by_day, recipe)

        (
            adj, econ_close, l1_open, l1_prev_close, l1_limit_up, l1_limit_down, l1_volume,
            lag_amount, lag_mcap, prev_1d, prev_intra, prev_5d, prev_5d_vol,
            hist_days, dev_hi, ret1_h,
        ) = f_l1.result()
        ind_by_day = f_ind.result()
        pool_by_day = f_pool.result()
        fut_ret_1m, fut_ret_3m, fut_ret_5m, fut_open_935, fut_settle_935, fut_daily_ret_bp = f_fut.result()
        g2_comps = f_g2.result()
        sz_feats = f_sz.result()
    szse344_f64_by_day.clear()
    del szse344_f64_by_day

    ind_vocab_list = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
    ind_to_id = {name: idx for idx, name in enumerate(ind_vocab_list)}
    ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
    pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
    for t_i, d in enumerate(days):
        imap = ind_by_day[d]
        pmap = pool_by_day[d]
        ind_code_idx[t_i] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
        pool_idx[t_i] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

    # 严格 <= T-1 过去 20 日个股相对匹配指数期货日度 Beta（向 1.0 收缩，夹紧于 [0.3, 2.0]）
    fut_h_mat = np.zeros((len(hist_days), 3), dtype=np.float64)
    for hi, hd in enumerate(hist_days):
        fut_h_mat[hi, 0] = fut_daily_ret_bp["IF"].get(hd, 0.0)
        fut_h_mat[hi, 1] = fut_daily_ret_bp["IC"].get(hd, 0.0)
        fut_h_mat[hi, 2] = fut_daily_ret_bp["IM"].get(hd, 0.0)

    ex_ante_fut_beta = np.ones((n_days, n_codes), dtype=np.float32)
    for t_i, hi in enumerate(dev_hi):
        lo = max(0, hi - 20)
        if hi - lo < 5:
            continue
        r_stk = ret1_h[lo:hi]  # (W, n_codes)
        r_stk_c = r_stk - np.mean(r_stk, axis=0, keepdims=True)
        p_t = pool_idx[t_i]
        beta_row = np.ones(n_codes, dtype=np.float64)
        for sym_i, mask_p in ((0, p_t == 0), (1, p_t == 1), (2, p_t >= 2)):
            if not np.any(mask_p):
                continue
            r_f = fut_h_mat[lo:hi, sym_i]
            r_fc = r_f - float(np.mean(r_f))
            var_f = float(np.dot(r_fc, r_fc))
            if var_f > 1e-3:
                cov_sf = r_fc @ r_stk_c[:, mask_p]
                raw_b = cov_sf / var_f
                w_n = float(hi - lo)
                shrunk_b = (w_n * raw_b + 5.0 * 1.0) / (w_n + 5.0)
                beta_row[mask_p] = np.clip(shrunk_b, 0.3, 2.0)
        ex_ante_fut_beta[t_i] = beta_row.astype(np.float32)
    del ret1_h

    t_meta_done = time.perf_counter()
    providers = {name: source(name) for name in ("full", "prior")}
    l2_accepted = json.loads(
        read_bytes({"path": str(ROOT / "szse-full683-20261124/complete.json"), "sha256": request["l2_sha256"]})
    )["accepted"]
    rq_ids = [f"{c}.XSHE" for c in all_codes]

    close_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    low_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    high_1m = np.full((n_days, n_codes, 240), np.nan, dtype=np.float32)
    vol_1m = np.zeros((n_days, n_codes, 240), dtype=np.float32)
    amt_1m = np.zeros((n_days, n_codes, 240), dtype=np.float32)
    l2_inc = np.zeros((n_days, n_codes, 88, 4), dtype=np.int32)

    def _load_intraday_day(t_and_d: tuple[int, str]) -> None:
        import zstandard as zstd

        t_i, d = t_and_d
        dev(d)
        c_arr, l_arr, h_arr, v_arr, a_arr = bars_for(d, rq_ids, providers)
        close_1m[t_i] = c_arr.astype(np.float32)
        low_1m[t_i] = l_arr.astype(np.float32)
        high_1m[t_i] = h_arr.astype(np.float32)
        vol_1m[t_i] = np.nan_to_num(v_arr, nan=0.0).astype(np.float32)
        amt_1m[t_i] = np.nan_to_num(a_arr, nan=0.0).astype(np.float32)

        rec_l2 = l2_accepted[d]
        raw_zst = daily_bytes(
            d,
            {"path": str(Path(rec_l2["root"]) / "daily" / f"{d}.jsonl.zst"), "sha256": rec_l2["result_sha256"]},
            suffix=".jsonl.zst",
        )
        with zstd.ZstdDecompressor().stream_reader(raw_zst) as stream:
            buf = stream.read(16 * 1024**2 + 1)
        if len(buf) > 16 * 1024**2:
            raise ValueError(f"{d} L2 计数文件超过 16MiB 上限")
        l2_keys, l2_diff, _ = decode_l2(buf, d)
        dst_j = [code_to_j[c] for c in l2_keys if c in code_to_j]
        src_j = [i for i, c in enumerate(l2_keys) if c in code_to_j]
        if dst_j:
            l2_inc[t_i, dst_j] = l2_diff[src_j].astype(np.int32)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_load_intraday_day, enumerate(days)))
    t_intraday_done = time.perf_counter()

    with ThreadPoolExecutor(max_workers=5) as prep_pool:
        f_stats = prep_pool.submit(compute_sliding_prior20d_1m_stats, amt_1m)
        f_l2z = prep_pool.submit(compute_sliding_prior20d_l2_zscores, l2_inc)
        f_ami = prep_pool.submit(compute_sliding_prior20d_amihud_15m, close_1m, amt_1m, l1_open)
        f_vol = prep_pool.submit(
            compute_ex_ante_grid18_vol20_15m_prior,
            close_1m, l1_open, l1_limit_up, l1_limit_down, lag_mcap, ind_code_idx,
        )
        f_f5 = prep_pool.submit(
            precompute_f5_cross_day_tables,
            low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close,
        )
        mu20, sd20 = f_stats.result()
        z_t2o, z_c2o, z_f1s, z_flow = f_l2z.result()
        base_ami = f_ami.result()
        grid18_vol = f_vol.result()
        (
            next_s_day, next_s_clk, next_s_px,
            next_b_day, next_b_clk, next_b_px,
            term_mark, same_s_min, same_b_min,
        ) = f_f5.result()

    io_info = {
        "fixed_meta_and_factors_seconds": round(t_meta_done - t_start, 3),
        "intraday_bars_and_l2_seconds": round(t_intraday_done - t_meta_done, 3),
        "post_tensor_prep_seconds": round(time.perf_counter() - t_intraday_done, 3),
        "g2_wangly_column_count": int(g2_manifest["wangly_column_count"]),
        "g2_excluded_wenjie_column_count": int(g2_manifest["excluded_wenjie_column_count"]),
        "g2_sealed_max_date": str(g2_manifest["max_date"]),
    }

    return (
        LoadedTrackCMarketTensors(
            days=days,
            oof_days=oof_days,
            codes=all_codes,
            is_chinext=is_chinext,
            close_1m=close_1m,
            low_1m=low_1m,
            high_1m=high_1m,
            vol_1m=vol_1m,
            amt_1m=amt_1m,
            l2_inc=l2_inc,
            szse344_by_day=szse344_by_day,
            g2_auction_imb=g2_comps["auction_imbalance"],
            g2_auction_rev=g2_comps["auction_revision"],
            g2_prev_closeauc=g2_comps["prev_closeauc_resid"],
            g2_tplusone_gainmass=g2_comps["tplusone_gainmass"],
            szse344_dir_taker=sz_feats["dir_taker"],
            szse344_dir_cph=sz_feats["dir_cph"],
            szse344_trait20d=sz_feats["trait20d"],
            szse344_surprise=sz_feats["surprise"],
            l1_open=l1_open,
            l1_prev_close=l1_prev_close,
            l1_limit_up=l1_limit_up,
            l1_limit_down=l1_limit_down,
            l1_volume=l1_volume,
            adj=adj,
            econ_close=econ_close,
            lag_amount=lag_amount,
            lag_mcap=lag_mcap,
            prev_1d_ret_bp=prev_1d,
            prev_5d_ret_bp=prev_5d,
            prev_5d_vol_bp=prev_5d_vol,
            prev_intraday_bp=prev_intra,
            ex_ante_fut_beta=ex_ante_fut_beta,
            ind_code_idx=ind_code_idx,
            ind_vocab=tuple(ind_vocab_list),
            pool_idx=pool_idx,
            fut_ret_1m_bp=fut_ret_1m,
            fut_ret_3m_bp=fut_ret_3m,
            fut_ret_5m_bp=fut_ret_5m,
            fut_open_ret_0935_bp=fut_open_935,
            fut_settle_ret_0935_bp=fut_settle_935,
            mu20_amt_1m=mu20,
            sd20_amt_1m=sd20,
            l2_z_t2o=z_t2o,
            l2_z_c2o=z_c2o,
            l2_z_f1s=z_f1s,
            l2_z_flow=z_flow,
            base20_amihud_15m=base_ami,
            grid18_vol20_15m_bp=grid18_vol,
            next_f5_sell_day=next_s_day,
            next_f5_sell_clk_ns=next_s_clk,
            next_f5_sell_vwap_adj=next_s_px,
            next_f5_buy_day=next_b_day,
            next_f5_buy_clk_ns=next_b_clk,
            next_f5_buy_vwap_adj=next_b_px,
            terminal_mark_adj=term_mark,
            same_day_f5_sell_min=same_s_min,
            same_day_f5_buy_min=same_b_min,
        ),
        io_info,
    )


# =============================================================================
# Part 2: 36 桶纯净标签、个股事前波动率、日内特征提取与 6 截点因果不变性门禁
# =============================================================================

def _compute_clean_label_bucket_exact(
    *,
    day_idx: np.ndarray,
    ind_id: np.ndarray,
    log_mcap: np.ndarray,
    entry_bid1: np.ndarray,
    entry_ask1: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_bid_ok: np.ndarray,
    exit_ask_ok: np.ndarray,
    side: str,
    f5_px: np.ndarray,
    f5_dcode: np.ndarray,
    term_px: np.ndarray,
    days_tuple: tuple[str, ...],
    through_date: str = END,
    lookback_days: int = 20,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
    """单分桶向量化无损加速算子（调用冻结 `eval_kernel._barra_residualize_section`，与冻结 `compute_clean_label` 逐位 0-ULP 等价）。"""
    if side not in SIDES:
        raise ValueError(f"side 必须为 'buy' 或 'sell': {side!r}")
    dev(through_date)
    n = len(day_idx)
    if n == 0:
        raise ValueError("训练标签输入不能为空")

    b_in = np.asarray(entry_bid1, dtype=np.float64)
    a_in = np.asarray(entry_ask1, dtype=np.float64)
    b_out = np.asarray(exit_bid1, dtype=np.float64)
    a_out = np.asarray(exit_ask1, dtype=np.float64)
    if not (np.isfinite(b_in).all() and np.isfinite(a_in).all() and (b_in > 0.0).all() and (a_in >= b_in).all()):
        raise ValueError("训练样本池入场必须具备合法事前双边报价 (0 < bid1 <= ask1)")

    entry_mid = 0.5 * (b_in + a_in)
    b_ok = np.asarray(exit_bid_ok, dtype=bool) & np.isfinite(b_out) & (b_out > 0.0)
    a_ok = np.asarray(exit_ask_ok, dtype=bool) & np.isfinite(a_out) & (a_out > 0.0)
    both_ok = b_ok & a_ok & (a_out >= b_out)
    need_bid = side == "buy"
    own_side_ok = b_ok if need_bid else a_ok

    d_i32 = np.asarray(day_idx, dtype=np.int32)
    f5_p = np.asarray(f5_px, dtype=np.float64)
    f5_dc = np.asarray(f5_dcode, dtype=np.int16)
    t_p = np.asarray(term_px, dtype=np.float64)

    f5_deferred = (~both_ok) & (~own_side_ok)
    exit_px = np.empty(n, dtype=np.float64)
    mat_code = d_i32.astype(np.int16)

    if np.any(both_ok):
        exit_px[both_ok] = 0.5 * (b_out[both_ok] + a_out[both_ok])
    only_own = (~both_ok) & own_side_ok
    if np.any(only_own):
        exit_px[only_own] = b_out[only_own] if need_bid else a_out[only_own]

    if np.any(f5_deferred):
        def_idx = np.flatnonzero(f5_deferred)
        fp_d = f5_p[def_idx]
        tp_d = t_p[def_idx]
        dc_d = f5_dc[def_idx]
        cur_d = d_i32[def_idx]
        has_f5 = np.isfinite(fp_d) & (fp_d > 0.0)
        has_term = (~has_f5) & np.isfinite(tp_d) & (tp_d > 0.0)
        if not bool(np.all(has_f5 | has_term)):
            raise ValueError("退出锁死样本未提供有效 F5 顺延价或终端估值价")
        if np.any(has_f5):
            ok_dc = dc_d[has_f5]
            ok_cur = cur_d[has_f5]
            if np.any((ok_dc >= 0) & (ok_dc < ok_cur)):
                raise ValueError("F5 顺延成熟日早于建仓日")
            idx_f5 = def_idx[has_f5]
            exit_px[idx_f5] = fp_d[has_f5]
            mat_code[idx_f5] = ok_dc
        if np.any(has_term):
            idx_tm = def_idx[has_term]
            exit_px[idx_tm] = tp_d[has_term]
            mat_code[idx_tm] = np.int16(-1)

    ret = (exit_px / entry_mid - 1.0) if need_bid else (entry_mid / exit_px - 1.0)
    gross_clean_bp = ret * 1e4
    if not np.isfinite(gross_clean_bp).all():
        raise ValueError("纯净标签存在非有限值 (NaN/Inf)")

    is_sorted = (n <= 1) or bool(np.all(d_i32[:-1] <= d_i32[1:]))
    if is_sorted:
        changes = np.flatnonzero(d_i32[1:] != d_i32[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, changes]
        stops = np.r_[changes, n]
        uniq_dc = d_i32[starts]
        sec_idx_list: list[slice | np.ndarray] = [slice(int(st), int(sp)) for st, sp in zip(starts.tolist(), stops.tolist())]
    else:
        ord_d = np.argsort(d_i32, kind="stable")
        ds = d_i32[ord_d]
        changes = np.flatnonzero(ds[1:] != ds[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, changes]
        stops = np.r_[changes, n]
        uniq_dc = ds[starts]
        sec_idx_list = [ord_d[int(st):int(sp)] for st, sp in zip(starts.tolist(), stops.tolist())]

    mcap_arr = np.asarray(log_mcap, dtype=np.float64)
    ind_arr = np.asarray(ind_id, dtype=np.int32)
    n_u = len(uniq_dc)
    residual_bp = np.empty(n, dtype=np.float64)
    day_full_vol = np.full(n_u, np.nan, dtype=np.float64)
    day_len = np.empty(n_u, dtype=np.int32)
    day_has_open = np.zeros(n_u, dtype=bool)
    day_max_mat = np.full(n_u, -1, dtype=np.int32)

    for u in range(n_u):
        idx = sec_idx_list[u]
        res_u = _barra_residualize_section(gross_clean_bp[idx], mcap_arr[idx], ind_arr[idx])
        residual_bp[idx] = res_u
        cnt_u = len(res_u)
        day_len[u] = cnt_u
        if cnt_u >= 2:
            day_full_vol[u] = float(np.std(res_u, ddof=1))
        mc_u = mat_code[idx]
        if np.any(mc_u < 0):
            day_has_open[u] = True
        if cnt_u > 0:
            day_max_mat[u] = int(np.max(mc_u))

    hist20d_vol = np.empty(n, dtype=np.float64)
    for pos_d in range(n_u):
        d_cur_code = int(uniq_dc[pos_d])
        prior_vols: list[float] = []
        for prev_pos in range(pos_d - 1, -1, -1):
            if (not day_has_open[prev_pos]) and (day_max_mat[prev_pos] < d_cur_code):
                if day_len[prev_pos] >= 2:
                    prior_vols.append(float(day_full_vol[prev_pos]))
                    if len(prior_vols) >= lookback_days:
                        break
            else:
                p_idx = sec_idx_list[prev_pos]
                mc_p = mat_code[p_idx]
                ok_m = (mc_p >= 0) & (mc_p < d_cur_code)
                if int(np.sum(ok_m)) >= 2:
                    if isinstance(p_idx, slice):
                        g_m, mc_m, in_m = gross_clean_bp[p_idx][ok_m], mcap_arr[p_idx][ok_m], ind_arr[p_idx][ok_m]
                    else:
                        m_idx = p_idx[ok_m]
                        g_m, mc_m, in_m = gross_clean_bp[m_idx], mcap_arr[m_idx], ind_arr[m_idx]
                    mat_resid = _barra_residualize_section(g_m, mc_m, in_m)
                    prior_vols.append(float(np.std(mat_resid, ddof=1)))
                    if len(prior_vols) >= lookback_days:
                        break
        vol_est = max(vol_floor_bp, float(np.mean(prior_vols))) if prior_vols else float(initial_vol_bp)
        hist20d_vol[sec_idx_list[pos_d]] = vol_est

    standardized = residual_bp / hist20d_vol
    if not (np.isfinite(residual_bp).all() and np.isfinite(standardized).all()):
        raise ValueError("标准化纯净标签出现 NaN/Inf")

    return gross_clean_bp, residual_bp, hist20d_vol, standardized, mat_code, f5_deferred, eval_kernel_sha256()


def _clean_label_shm_bucket_worker(task: tuple[Any, ...]) -> tuple[str, str, int, str]:
    (
        h_key, side, bucket_id, n_rows, row_start, row_stop,
        days_tuple, through_date, in_shm_names, out_shm_names, verify_against_kernel,
    ) = task
    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        order = _open(in_shm_names["order"], (n_rows,), np.int32)
        rows = order[row_start:row_stop]
        m = len(rows)
        day_idx = _open(in_shm_names["day_idx"], (n_rows,), np.int32)[rows]
        ind_id = _open(in_shm_names["ind_id"], (n_rows,), np.int32)[rows]
        log_mcap = _open(in_shm_names["log_mcap"], (n_rows,), np.float64)[rows]
        pre_bid1 = _open(in_shm_names["pre_bid1"], (n_rows,), np.float64)[rows]
        pre_ask1 = _open(in_shm_names["pre_ask1"], (n_rows,), np.float64)[rows]
        exit_bid1 = _open(in_shm_names["exit_bid1"], (n_rows,), np.float64)[rows]
        exit_ask1 = _open(in_shm_names["exit_ask1"], (n_rows,), np.float64)[rows]
        exit_bid_ok = _open(in_shm_names["exit_bid_ok"], (n_rows,), np.bool_)[rows]
        exit_ask_ok = _open(in_shm_names["exit_ask_ok"], (n_rows,), np.bool_)[rows]
        f5_px = _open(in_shm_names["f5_px"], (n_rows,), np.float64)[rows]
        f5_dcode = _open(in_shm_names["f5_dcode"], (n_rows,), np.int16)[rows]
        term_px = _open(in_shm_names["term_px"], (n_rows,), np.float64)[rows]

        with _single_thread_blas_ctx():
            gross, resid, vol20, std_lbl, mat_codes, f5_def, k_sha = _compute_clean_label_bucket_exact(
                day_idx=day_idx, ind_id=ind_id, log_mcap=log_mcap,
                entry_bid1=pre_bid1, entry_ask1=pre_ask1,
                exit_bid1=exit_bid1, exit_ask1=exit_ask1,
                exit_bid_ok=exit_bid_ok, exit_ask_ok=exit_ask_ok,
                side=side, f5_px=f5_px, f5_dcode=f5_dcode, term_px=term_px,
                days_tuple=days_tuple, through_date=through_date,
            )
            if verify_against_kernel:
                days_arr = np.asarray(days_tuple, dtype=object)
                b_dates = days_arr[day_idx]
                b_f5_mat = np.where(f5_dcode >= 0, days_arr[np.maximum(f5_dcode, 0)], "open")
                ref = compute_clean_label(
                    dates=b_dates, entry_bid1=pre_bid1, entry_ask1=pre_ask1,
                    exit_bid1=exit_bid1, exit_ask1=exit_ask1,
                    exit_bid_ok=exit_bid_ok, exit_ask_ok=exit_ask_ok,
                    side=side, slot_keys=None, industry_codes=ind_id, log_mcap=log_mcap,
                    adj_ratio=np.ones(m, dtype=np.float64),
                    f5_settlement_prices=f5_px, f5_maturity_dates=b_f5_mat,
                    terminal_mark_prices=term_px, through_date=through_date,
                )
                day_to_code = {d: i for i, d in enumerate(days_tuple)}
                ref_mc = np.array(
                    [-1 if m_str == "open" else day_to_code[m_str] for m_str in ref.maturity_dates.tolist()],
                    dtype=np.int16,
                )
                if not (
                    np.array_equal(gross, ref.gross_clean_bp)
                    and np.array_equal(resid, ref.residual_bp)
                    and np.array_equal(vol20, ref.hist20d_slot_vol_bp)
                    and np.array_equal(std_lbl, ref.standardized_label)
                    and np.array_equal(mat_codes, ref_mc)
                    and np.array_equal(f5_def, ref.f5_deferred)
                ):
                    raise RuntimeError(f"分桶 ({h_key}, {side}, bucket={bucket_id}) 与冻结 compute_clean_label 存在逐位差异")

        _open(out_shm_names["gross"], (n_rows,), np.float64)[rows] = gross
        _open(out_shm_names["resid"], (n_rows,), np.float64)[rows] = resid
        _open(out_shm_names["vol20"], (n_rows,), np.float64)[rows] = vol20
        _open(out_shm_names["std"], (n_rows,), np.float64)[rows] = std_lbl
        _open(out_shm_names["mat_code"], (n_rows,), np.int16)[rows] = mat_codes
        _open(out_shm_names["f5_def"], (n_rows,), np.bool_)[rows] = f5_def
        return h_key, side, bucket_id, k_sha
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass
        _malloc_trim()


@dataclass
class _CompactCleanLabel:
    dates: np.ndarray
    slot_keys: np.ndarray
    side: str
    residual_bp: np.ndarray
    hist20d_slot_vol_bp: np.ndarray | None
    standardized_label: np.ndarray | None
    gross_clean_bp: np.ndarray | None
    mat_code: np.ndarray | None
    f5_deferred: np.ndarray | None
    days_tuple: tuple[str, ...]
    kernel_sha256: str

    @property
    def maturity_dates(self) -> np.ndarray:
        if self.mat_code is None:
            raise RuntimeError("mat_code 已释放")
        days_arr = np.asarray(self.days_tuple, dtype="<U10")
        return np.where(self.mat_code >= 0, days_arr[np.maximum(self.mat_code, 0)], "open")


def _compute_board_clean_labels_shm(
    *,
    day_idx: np.ndarray,
    ind_id: np.ndarray,
    log_mcap: np.ndarray,
    bucket_id: np.ndarray,
    days_tuple: tuple[str, ...],
    entry_cache: Mapping[str, np.ndarray],
    through_date: str,
    dates_shared: np.ndarray,
    slot_keys_shared: np.ndarray,
    executor: ProcessPoolExecutor | None,
    horizons: Sequence[str] = HORIZON_KEYS,
    resolve_horizon_fn: Callable[[str], dict[str, np.ndarray]] | None = None,
    qf_by_h: Mapping[str, Mapping[str, np.ndarray]] | None = None,
) -> dict[str, _CompactCleanLabel]:
    """用 SharedMemory + 预 fork 多进程池按 36 桶并行计算单板全部 `(horizon, side)` 纯净标签。"""
    n_rows = len(day_idx)
    day_to_code = {d: i for i, d in enumerate(days_tuple)}

    def _get_qf(h_k: str) -> Mapping[str, np.ndarray]:
        if qf_by_h is not None:
            return qf_by_h[h_k]
        assert resolve_horizon_fn is not None
        return resolve_horizon_fn(h_k)

    if executor is None or os.name != "posix":
        out_local: dict[str, _CompactCleanLabel] = {}
        order = np.argsort(bucket_id, kind="stable").astype(np.int32)
        sorted_b = bucket_id[order]
        uniq_b, b_starts, b_counts = np.unique(sorted_b, return_index=True, return_counts=True)
        bucket_ranges = [(int(b), int(st), int(st + cnt)) for b, st, cnt in zip(uniq_b.tolist(), b_starts.tolist(), b_counts.tolist())]
        for h_key in horizons:
            qf = _get_qf(h_key)
            for s in SIDES:
                is_buy = s == "buy"
                f5_px_all = qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]
                f5_dc_all = qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]
                gross = np.empty(n_rows, dtype=np.float64)
                resid = np.empty(n_rows, dtype=np.float64)
                vol20 = np.empty(n_rows, dtype=np.float64)
                std_l = np.empty(n_rows, dtype=np.float64)
                mc = np.empty(n_rows, dtype=np.int16)
                f5d = np.zeros(n_rows, dtype=bool)
                k_sha = eval_kernel_sha256()
                for b_val, st, sp in bucket_ranges:
                    rows = order[st:sp]
                    g_b, r_b, v_b, s_b, m_b, f_b, k_sha = _compute_clean_label_bucket_exact(
                        day_idx=day_idx[rows], ind_id=ind_id[rows], log_mcap=log_mcap[rows],
                        entry_bid1=entry_cache["pre_bid1"][rows], entry_ask1=entry_cache["pre_ask1"][rows],
                        exit_bid1=qf["exit_bid1"][rows], exit_ask1=qf["exit_ask1"][rows],
                        exit_bid_ok=qf["exit_bid_ok"][rows], exit_ask_ok=qf["exit_ask_ok"][rows],
                        side=s, f5_px=f5_px_all[rows], f5_dcode=f5_dc_all[rows],
                        term_px=entry_cache["terminal_mark_px"][rows],
                        days_tuple=days_tuple, through_date=through_date,
                    )
                    gross[rows], resid[rows], vol20[rows], std_l[rows], mc[rows], f5d[rows] = g_b, r_b, v_b, s_b, m_b, f_b
                out_local[f"{h_key}__{s}"] = _CompactCleanLabel(
                    dates=dates_shared, slot_keys=slot_keys_shared, side=s,
                    residual_bp=resid, hist20d_slot_vol_bp=vol20, standardized_label=std_l,
                    gross_clean_bp=gross, mat_code=mc, f5_deferred=f5d,
                    days_tuple=days_tuple, kernel_sha256=k_sha,
                )
        return out_local

    order = np.argsort(bucket_id, kind="stable").astype(np.int32)
    sorted_b = bucket_id[order]
    uniq_b, b_starts, b_counts = np.unique(sorted_b, return_index=True, return_counts=True)
    bucket_ranges = [
        (int(b_val), int(st), int(st + cnt), int(cnt))
        for b_val, st, cnt in zip(uniq_b.tolist(), b_starts.tolist(), b_counts.tolist())
    ]

    all_shms: list[shared_memory.SharedMemory] = []

    def _alloc_shm(arr: np.ndarray) -> tuple[shared_memory.SharedMemory, np.ndarray]:
        src = np.ascontiguousarray(arr)
        shm = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
        all_shms.append(shm)
        view = np.ndarray(src.shape, dtype=src.dtype, buffer=shm.buf)
        view[:] = src
        return shm, view

    results: dict[str, _CompactCleanLabel] = {}
    try:
        shm_order, _ = _alloc_shm(order)
        shm_day, _ = _alloc_shm(day_idx.astype(np.int32, copy=False))
        shm_ind, _ = _alloc_shm(ind_id.astype(np.int32, copy=False))
        shm_mcap, _ = _alloc_shm(log_mcap.astype(np.float64, copy=False))
        shm_pb, _ = _alloc_shm(entry_cache["pre_bid1"].astype(np.float64, copy=False))
        shm_pa, _ = _alloc_shm(entry_cache["pre_ask1"].astype(np.float64, copy=False))
        shm_term, _ = _alloc_shm(entry_cache["terminal_mark_px"].astype(np.float64, copy=False))

        first_grid_b = next((b_val for b_val, _, _, _ in bucket_ranges if b_val < N_GRID_SLOTS), bucket_ranges[0][0])

        for h_key in horizons:
            h_shms: list[shared_memory.SharedMemory] = []

            def _h_alloc(arr: np.ndarray) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                src = np.ascontiguousarray(arr)
                shm = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
                h_shms.append(shm)
                view = np.ndarray(src.shape, dtype=src.dtype, buffer=shm.buf)
                view[:] = src
                return shm, view

            def _h_empty(dtype: Any) -> tuple[shared_memory.SharedMemory, np.ndarray]:
                nbytes = n_rows * np.dtype(dtype).itemsize
                shm = shared_memory.SharedMemory(create=True, size=max(1, nbytes))
                h_shms.append(shm)
                return shm, np.ndarray((n_rows,), dtype=dtype, buffer=shm.buf)

            try:
                qf = _get_qf(h_key)
                shm_eb, _ = _h_alloc(qf["exit_bid1"].astype(np.float64, copy=False))
                shm_ea, _ = _h_alloc(qf["exit_ask1"].astype(np.float64, copy=False))
                shm_eb_ok, _ = _h_alloc(qf["exit_bid_ok"].astype(np.bool_, copy=False))
                shm_ea_ok, _ = _h_alloc(qf["exit_ask_ok"].astype(np.bool_, copy=False))
                wave_views: dict[str, dict[str, np.ndarray]] = {}
                tasks: list[tuple[int, tuple[Any, ...]]] = []

                for s in SIDES:
                    is_buy = s == "buy"
                    shm_f5_px, _ = _h_alloc((qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]).astype(np.float64, copy=False))
                    shm_f5_dc, _ = _h_alloc((qf["f5_buy_day_code"] if is_buy else qf["f5_sell_day_code"]).astype(np.int16, copy=False))
                    s_gross, v_gross = _h_empty(np.float64)
                    s_resid, v_resid = _h_empty(np.float64)
                    s_vol20, v_vol20 = _h_empty(np.float64)
                    s_std, v_std = _h_empty(np.float64)
                    s_matc, v_matc = _h_empty(np.int16)
                    s_f5d, v_f5d = _h_empty(np.bool_)
                    wave_views[s] = {
                        "gross": v_gross, "resid": v_resid, "vol20": v_vol20,
                        "std": v_std, "mat_code": v_matc, "f5_def": v_f5d,
                    }
                    in_names = {
                        "order": shm_order.name, "day_idx": shm_day.name, "ind_id": shm_ind.name,
                        "log_mcap": shm_mcap.name, "pre_bid1": shm_pb.name, "pre_ask1": shm_pa.name,
                        "exit_bid1": shm_eb.name, "exit_ask1": shm_ea.name,
                        "exit_bid_ok": shm_eb_ok.name, "exit_ask_ok": shm_ea_ok.name,
                        "f5_px": shm_f5_px.name, "f5_dcode": shm_f5_dc.name, "term_px": shm_term.name,
                    }
                    out_names = {
                        "gross": s_gross.name, "resid": s_resid.name, "vol20": s_vol20.name,
                        "std": s_std.name, "mat_code": s_matc.name, "f5_def": s_f5d.name,
                    }
                    for b_val, st, sp, cnt in bucket_ranges:
                        verify_k = (h_key == PRIMARY_HORIZON and s == "buy" and b_val == first_grid_b)
                        tasks.append((
                            cnt * (12 if verify_k else 1),
                            (h_key, s, b_val, n_rows, st, sp, days_tuple, through_date, in_names, out_names, verify_k),
                        ))
                del qf
                tasks.sort(key=lambda item: -item[0])
                k_sha = eval_kernel_sha256()
                futs = [executor.submit(_clean_label_shm_bucket_worker, t_payload) for _, t_payload in tasks]
                for fut in as_completed(futs):
                    _, _, _, k_sha = fut.result()

                for s in SIDES:
                    sv = wave_views[s]
                    results[f"{h_key}__{s}"] = _CompactCleanLabel(
                        dates=dates_shared, slot_keys=slot_keys_shared, side=s,
                        residual_bp=sv["resid"].copy(), hist20d_slot_vol_bp=sv["vol20"].copy(),
                        standardized_label=sv["std"].copy(), gross_clean_bp=sv["gross"].copy(),
                        mat_code=sv["mat_code"].copy(), f5_deferred=sv["f5_def"].copy(),
                        days_tuple=days_tuple, kernel_sha256=k_sha,
                    )
            finally:
                for s_obj in h_shms:
                    try:
                        s_obj.close()
                    except Exception:
                        pass
                    try:
                        s_obj.unlink()
                    except Exception:
                        pass
    finally:
        for s_obj in all_shms:
            try:
                s_obj.close()
            except Exception:
                pass
            try:
                s_obj.unlink()
            except Exception:
                pass
    return results


def compute_stock_ex_ante_vol_grid_and_wake(
    *,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    bucket_id: np.ndarray,
    residual_bp: np.ndarray,
    mat_code: np.ndarray,
    hist20d_slot_vol_bp: np.ndarray,
    days_tuple: tuple[str, ...],
    n_codes: int,
    oof_day_start_idx: int,
    lookback_days: int = 20,
    prior_shrinkage_obs: float = 2.0,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 3.0,
    verify_against_kernel: bool = True,
) -> tuple[np.ndarray, dict[str, Any]]:
    """计算固定网格与异常唤醒桶的非退化个股 20 日事前残差波动率：

    1) 对 `grid_00..17` 在严格成熟 (`mat_code >= 0 and mat_code < d_cur`) 的 Barra 残差 `residual_bp` 上
       精确计算与冻结 `eval_kernel.compute_stock_ex_ante_vol_bp` 逐位等价的个股 20 日经验贝叶斯收缩波动率；
    2) 对 `wake_00..17` 唤醒行锚定同股在对应最近前置固定网格槽位 `grid_g` 上满 20 日的个股事前波动率，
       乘以严格事前槽位唤醒波动放大系数 `clip(wake_slot_vol_20d / grid_slot_vol_20d, 0.5, 3.0)`；
    3) 运行时与冻结 `eval_kernel.compute_stock_ex_ante_vol_bp` 对账，并通过 `assert_individual_vol_scaling`
       与唤醒行 `n_obs == 0` 退化率 `< 5%` 双重硬断言。
    """
    n = len(day_idx)
    n_days = len(days_tuple)
    out_vol = np.full(n, float(initial_vol_bp), dtype=np.float64)
    grid_vol_tbl = np.full((n_days, n_codes, N_GRID_SLOTS), float(initial_vol_bp), dtype=np.float64)
    grid_nobs_tbl = np.zeros((n_days, n_codes, N_GRID_SLOTS), dtype=np.int16)
    grid_slot_prior_tbl = np.full((n_days, N_GRID_SLOTS), float(initial_vol_bp), dtype=np.float64)

    d_i32 = np.asarray(day_idx, dtype=np.int32)
    c_i32 = np.asarray(code_idx, dtype=np.int32)
    b_i16 = np.asarray(bucket_id, dtype=np.int16)
    r_f64 = np.asarray(residual_bp, dtype=np.float64)
    m_i16 = np.asarray(mat_code, dtype=np.int16)

    # 按 bucket_id 一次分组
    order = np.argsort(b_i16, kind="stable")
    b_sorted = b_i16[order]
    uniq_b, b_starts, b_counts = np.unique(b_sorted, return_index=True, return_counts=True)
    b_to_rows = {int(bv): order[int(st):int(st + cnt)] for bv, st, cnt in zip(uniq_b.tolist(), b_starts.tolist(), b_counts.tolist())}

    verified_max_diff = 0.0
    verify_done = False

    # 1) 固定网格 18 槽位 (bucket_id 0..17)：精确匹配 eval_kernel.compute_stock_ex_ante_vol_bp
    for g in range(N_GRID_SLOTS):
        g_rows = b_to_rows.get(g)
        if g_rows is None or len(g_rows) == 0:
            continue
        # 按 day_idx 切片（行本身已按 day_idx 单调非递减）
        gd = d_i32[g_rows]
        if len(gd) > 1 and not bool(np.all(gd[:-1] <= gd[1:])):
            sub_ord = np.argsort(gd, kind="stable")
            g_rows = g_rows[sub_ord]
            gd = gd[sub_ord]
        ch = np.flatnonzero(gd[1:] != gd[:-1]) + 1 if len(gd) > 1 else np.empty(0, dtype=np.intp)
        starts = np.r_[0, ch]
        stops = np.r_[ch, len(gd)]
        uniq_dc = gd[starts]
        n_u = len(uniq_dc)

        # 预计算无跨日未成熟 F5 交易日的中心化平方残差与截面标准差
        day_rows_list = [g_rows[int(st):int(sp)] for st, sp in zip(starts.tolist(), stops.tolist())]
        day_has_open = np.zeros(n_u, dtype=bool)
        day_max_mat = np.full(n_u, -1, dtype=np.int32)
        day_clean_std = np.full(n_u, np.nan, dtype=np.float64)
        day_clean_codes: list[np.ndarray | None] = [None] * n_u
        day_clean_sq: list[np.ndarray | None] = [None] * n_u
        day_clean_unique = np.zeros(n_u, dtype=bool)

        for u in range(n_u):
            rows_u = day_rows_list[u]
            mc_u = m_i16[rows_u]
            if np.any(mc_u < 0):
                day_has_open[u] = True
            if len(mc_u) > 0:
                day_max_mat[u] = int(np.max(mc_u))
            if len(rows_u) >= 2:
                y_u = r_f64[rows_u]
                yc_u = y_u - float(np.median(y_u))
                day_clean_std[u] = float(np.std(yc_u, ddof=1))
                cc_u = c_i32[rows_u]
                day_clean_codes[u] = cc_u
                day_clean_sq[u] = yc_u * yc_u
                day_clean_unique[u] = (len(cc_u) <= 1) or bool(np.all(cc_u[:-1] < cc_u[1:]))

        # 逐日聚合过去 lookback_days 个已成熟日（唯一代码直接索引加法，比 np.add.at 快 15× 且 0-ULP 等价）
        sum_sq = np.zeros(n_codes, dtype=np.float64)
        cnt_obs = np.zeros(n_codes, dtype=np.int32)
        g_vol_out = np.empty(len(g_rows), dtype=np.float64)

        for pos_d in range(n_u):
            d_cur = int(uniq_dc[pos_d])
            sum_sq.fill(0.0)
            cnt_obs.fill(0)
            prior_stds: list[float] = []
            days_collected = 0

            for prev_pos in range(pos_d - 1, -1, -1):
                if (not day_has_open[prev_pos]) and (day_max_mat[prev_pos] < d_cur):
                    cc = day_clean_codes[prev_pos]
                    if cc is None or len(cc) < 2:
                        continue
                    prior_stds.append(float(day_clean_std[prev_pos]))
                    if day_clean_unique[prev_pos]:
                        sum_sq[cc] += day_clean_sq[prev_pos]
                        cnt_obs[cc] += 1
                    else:
                        np.add.at(sum_sq, cc, day_clean_sq[prev_pos])
                        np.add.at(cnt_obs, cc, 1)
                    days_collected += 1
                    if days_collected >= lookback_days:
                        break
                else:
                    p_rows = day_rows_list[prev_pos]
                    mc_p = m_i16[p_rows]
                    ok_m = (mc_p >= 0) & (mc_p < d_cur)
                    if int(np.sum(ok_m)) < 2:
                        continue
                    m_rows = p_rows[ok_m]
                    y_m = r_f64[m_rows]
                    yc_m = y_m - float(np.median(y_m))
                    prior_stds.append(float(np.std(yc_m, ddof=1)))
                    np.add.at(sum_sq, c_i32[m_rows], yc_m * yc_m)
                    np.add.at(cnt_obs, c_i32[m_rows], 1)
                    days_collected += 1
                    if days_collected >= lookback_days:
                        break

            slot_prior = max(vol_floor_bp, float(np.mean(prior_stds))) if prior_stds else float(initial_vol_bp)
            grid_slot_prior_tbl[d_cur, g] = slot_prior

            has_obs = cnt_obs > 0
            rms = np.sqrt(np.divide(sum_sq, np.maximum(cnt_obs, 1), out=np.zeros(n_codes), where=has_obs))
            nf = cnt_obs.astype(np.float64)
            shrunk_all = np.where(
                has_obs,
                (nf * rms + prior_shrinkage_obs * slot_prior) / (nf + prior_shrinkage_obs),
                slot_prior,
            )
            shrunk_all = np.maximum(vol_floor_bp, shrunk_all)
            grid_vol_tbl[d_cur, :, g] = shrunk_all
            grid_nobs_tbl[d_cur, :, g] = np.minimum(cnt_obs, 32767).astype(np.int16)

            st_u, sp_u = int(starts[pos_d]), int(stops[pos_d])
            cur_c = c_i32[day_rows_list[pos_d]]
            g_vol_out[st_u:sp_u] = shrunk_all[cur_c]

        out_vol[g_rows] = g_vol_out

        # 对首个代表固定槽位抽样调用冻结 eval_kernel.compute_stock_ex_ante_vol_bp 核验 0-diff
        if verify_against_kernel and (not verify_done) and n_u >= 5:
            check_days = min(n_u, 25)
            cut_end = int(stops[check_days - 1])
            chk_rows = g_rows[:cut_end]
            days_arr = np.asarray(days_tuple, dtype=object)
            chk_dates = days_arr[d_i32[chk_rows]]
            chk_codes = np.array([f"{c:06d}" for c in c_i32[chk_rows].tolist()], dtype=object)
            chk_mc = m_i16[chk_rows]
            chk_mat = np.where(chk_mc >= 0, days_arr[np.maximum(chk_mc, 0)], "open")
            ref_vol = compute_stock_ex_ante_vol_bp(
                dates=chk_dates,
                codes=chk_codes,
                gross_clean_bp=r_f64[chk_rows],
                maturity_dates=chk_mat,
                slot_keys=None,
                lookback_days=lookback_days,
                prior_shrinkage_obs=prior_shrinkage_obs,
                initial_vol_bp=initial_vol_bp,
                vol_floor_bp=vol_floor_bp,
            )
            verified_max_diff = float(np.max(np.abs(g_vol_out[:cut_end] - ref_vol)))
            if verified_max_diff > 1e-10:
                raise RuntimeError(
                    f"向量化个股波动率与冻结 compute_stock_ex_ante_vol_bp 存在偏差: max_diff={verified_max_diff:.3e}"
                )
            verify_done = True

    # 2) 异常唤醒 18 槽位 (bucket_id 18..35)：锚定同股对应最近前置 grid_g 满 20 日波动率 × 事前槽位放大系数
    wake_oof_total = 0
    wake_oof_zero_obs = 0
    wake_amp_samples: list[float] = []

    for g in range(N_GRID_SLOTS):
        w_rows = b_to_rows.get(N_GRID_SLOTS + g)
        if w_rows is None or len(w_rows) == 0:
            continue
        wd = d_i32[w_rows]
        wc = c_i32[w_rows]

        # 从严格事前 hist20d_slot_vol_bp 计算该槽位每日唤醒放大系数（至少需 3 个历史成熟唤醒日才偏离 1.0）
        uniq_wd, inv_wd = np.unique(wd, return_inverse=True)
        amp_by_u = np.ones(len(uniq_wd), dtype=np.float64)
        for ui, d_cur in enumerate(uniq_wd.tolist()):
            if ui >= 3:
                w_row_sample = w_rows[inv_wd == ui][0]
                w_slot_v = float(hist20d_slot_vol_bp[w_row_sample])
                g_slot_v = float(grid_slot_prior_tbl[d_cur, g])
                if math.isfinite(w_slot_v) and math.isfinite(g_slot_v) and g_slot_v > 1.0:
                    amp_by_u[ui] = float(np.clip(w_slot_v / g_slot_v, 0.5, 3.0))
        row_amp = amp_by_u[inv_wd]
        base_g_vol = grid_vol_tbl[wd, wc, g]
        w_vol = np.maximum(vol_floor_bp, base_g_vol * row_amp)
        out_vol[w_rows] = w_vol

        oof_w = wd >= oof_day_start_idx
        if np.any(oof_w):
            wake_oof_total += int(np.sum(oof_w))
            wake_oof_zero_obs += int(np.sum(grid_nobs_tbl[wd[oof_w], wc[oof_w], g] == 0))
            wake_amp_samples.append(float(np.mean(row_amp[oof_w])))

    wake_zero_rate = (float(wake_oof_zero_obs) / float(wake_oof_total)) if wake_oof_total > 0 else 0.0
    if wake_oof_total >= 20 and wake_zero_rate >= WAKE_ZERO_OBS_MAX_RATE:
        raise RuntimeError(
            f"唤醒行个股波动率 n_obs==0 退化率 {wake_zero_rate:.4f} >= {WAKE_ZERO_OBS_MAX_RATE:.2f} "
            f"({wake_oof_zero_obs}/{wake_oof_total})"
        )

    # 3) 对 OOF grid 与 wake 截面调用冻结 eval_kernel.assert_individual_vol_scaling 硬核验
    oof_mask = d_i32 >= oof_day_start_idx
    if np.any(oof_mask):
        sec_int = d_i32.astype(np.int64) * 64 + b_i16.astype(np.int64)
        oof_grid = oof_mask & (b_i16 < N_GRID_SLOTS)
        if np.any(oof_grid):
            assert_individual_vol_scaling(out_vol[oof_grid], sec_int[oof_grid])
        oof_wake = oof_mask & (b_i16 >= N_GRID_SLOTS)
        if np.any(oof_wake):
            assert_individual_vol_scaling(out_vol[oof_wake], sec_int[oof_wake])

    diag = {
        "kernel_equiv_verified": verify_done,
        "kernel_equiv_max_abs_diff": verified_max_diff,
        "oof_wake_rows": wake_oof_total,
        "oof_wake_n_obs_zero_rows": wake_oof_zero_obs,
        "oof_wake_n_obs_zero_rate": wake_zero_rate,
        "oof_wake_amp_mean": float(np.mean(wake_amp_samples)) if wake_amp_samples else 1.0,
        "individual_vol_scaling_asserted": True,
    }
    return out_vol, diag


@dataclass(frozen=True)
class BoardSectionLayout:
    n: int
    uniq_days: np.ndarray
    uniq_slots: np.ndarray
    d_inv: np.ndarray
    s_inv: np.ndarray
    day_starts: np.ndarray
    slot_days: dict[int, list[int]]
    slot_day_pos: dict[tuple[int, int], int]
    sec_rows: dict[tuple[int, int], slice | np.ndarray]


def build_board_section_layout(
    day_idx: np.ndarray,
    bucket_id: np.ndarray,
    days_tuple: Sequence[str],
    slot_vocab: Sequence[str],
) -> BoardSectionLayout:
    d_arr = np.asarray(day_idx, dtype=np.int32)
    b_arr = np.asarray(bucket_id, dtype=np.int32)
    n = len(d_arr)
    if n == 0:
        raise ValueError("build_board_section_layout 输入不能为空")
    if n > 1 and not bool(np.all(d_arr[:-1] <= d_arr[1:])):
        raise ValueError("build_board_section_layout: day_idx 必须单调非递减")

    d_change = np.flatnonzero(d_arr[1:] != d_arr[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    day_starts = np.r_[0, d_change].astype(np.int64)
    day_counts = np.diff(np.r_[day_starts, n])
    uniq_d_codes = d_arr[day_starts]
    uniq_days = np.asarray([days_tuple[i] for i in uniq_d_codes.tolist()], dtype="<U10")
    d_inv = np.repeat(np.arange(len(uniq_d_codes), dtype=np.int32), day_counts)

    uniq_b_codes, s_inv_raw = np.unique(b_arr, return_inverse=True)
    uniq_slots = np.asarray([slot_vocab[b] for b in uniq_b_codes.tolist()], dtype=object)
    s_inv = s_inv_raw.astype(np.int32)
    n_s = max(1, len(uniq_slots))

    sec_key = d_inv.astype(np.int64) * n_s + s_inv.astype(np.int64)
    change_pos = np.flatnonzero(sec_key[1:] != sec_key[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, change_pos]
    stops = np.r_[change_pos, n]
    run_keys = sec_key[starts]
    is_contiguous = len(run_keys) == len(np.unique(run_keys))

    slot_days: dict[int, list[int]] = {si: [] for si in range(len(uniq_slots))}
    slot_day_pos: dict[tuple[int, int], int] = {}
    sec_rows: dict[tuple[int, int], slice | np.ndarray] = {}

    if is_contiguous:
        for st, sp, rk in zip(starts.tolist(), stops.tolist(), run_keys.tolist()):
            di, si = int(rk // n_s), int(rk % n_s)
            sec_rows[(si, di)] = slice(st, sp)
            slot_day_pos[(si, di)] = len(slot_days[si])
            slot_days[si].append(di)
    else:
        order = np.argsort(sec_key, kind="stable")
        sk_s = sec_key[order]
        cp = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
        sts, sps = np.r_[0, cp], np.r_[cp, n]
        for st, sp in zip(sts.tolist(), sps.tolist()):
            rk = int(sk_s[st])
            di, si = int(rk // n_s), int(rk % n_s)
            sec_rows[(si, di)] = order[st:sp]
            slot_day_pos[(si, di)] = len(slot_days[si])
            slot_days[si].append(di)

    return BoardSectionLayout(
        n=n, uniq_days=uniq_days, uniq_slots=uniq_slots,
        d_inv=d_inv, s_inv=s_inv, day_starts=day_starts,
        slot_days=slot_days, slot_day_pos=slot_day_pos, sec_rows=sec_rows,
    )


class CleanLabelFoldIndex:
    """跨折 F5 边界日重算索引：每折 `first_day` 仅用 `< first_day` 已成熟子集重算边界截面 OLS 残差与 20 日波动率。"""

    def __init__(
        self,
        lbl: CleanLabelResult | _CompactCleanLabel,
        log_mcap: np.ndarray | None = None,
        industry_codes: np.ndarray | None = None,
        *,
        lookback_days: int = 20,
        initial_vol_bp: float = 100.0,
        vol_floor_bp: float = 1.0,
        layout: BoardSectionLayout | None = None,
    ) -> None:
        self.lbl = lbl
        self.n = len(lbl.dates)
        self.log_mcap = None if log_mcap is None else np.asarray(log_mcap, dtype=np.float64)
        self.ind_codes = None if industry_codes is None else np.asarray(industry_codes)
        self.lookback_days = int(lookback_days)
        self.initial_vol_bp = float(initial_vol_bp)
        self.vol_floor_bp = float(vol_floor_bp)

        if layout is not None:
            self.uniq_days = layout.uniq_days
            self.uniq_slots = layout.uniq_slots
            self._d_inv = layout.d_inv
            self._s_inv = layout.s_inv
            self._day_starts = layout.day_starts
            self._slot_days = layout.slot_days
            self._slot_day_pos = layout.slot_day_pos
            self._sec_rows = layout.sec_rows
        else:
            assert_dates_monotonic_nondecreasing(lbl.dates, caller="CleanLabelFoldIndex")
            uniq_days, day_starts, d_inv = np.unique(lbl.dates, return_index=True, return_inverse=True)
            uniq_slots, s_inv = np.unique(lbl.slot_keys, return_inverse=True)
            self.uniq_days = uniq_days
            self.uniq_slots = uniq_slots
            self._d_inv = d_inv.astype(np.int32)
            self._s_inv = s_inv.astype(np.int32)
            self._day_starts = day_starts.astype(np.int64)
            n_s = max(1, len(uniq_slots))
            sec_key = self._d_inv.astype(np.int64) * n_s + self._s_inv.astype(np.int64)
            order = np.argsort(sec_key, kind="stable")
            sk_s = sec_key[order]
            cp = np.flatnonzero(sk_s[1:] != sk_s[:-1]) + 1 if self.n > 1 else np.empty(0, dtype=np.intp)
            sts, sps = np.r_[0, cp], np.r_[cp, self.n]
            self._slot_days = {si: [] for si in range(len(uniq_slots))}
            self._slot_day_pos = {}
            self._sec_rows = {}
            for st, sp in zip(sts.tolist(), sps.tolist()):
                rk = int(sk_s[st])
                di, si = int(rk // n_s), int(rk % n_s)
                self._sec_rows[(si, di)] = order[st:sp]
                self._slot_day_pos[(si, di)] = len(self._slot_days[si])
                self._slot_days[si].append(di)

        assert lbl.f5_deferred is not None
        f5_idx = np.flatnonzero(lbl.f5_deferred)
        self._f5_idx = f5_idx.astype(np.int32)
        if len(f5_idx):
            if isinstance(lbl, _CompactCleanLabel):
                assert lbl.mat_code is not None
                f5_mc = lbl.mat_code[f5_idx]
                f5_is_open = f5_mc < 0
                f5_closed = np.asarray(lbl.days_tuple, dtype=str)[f5_mc[~f5_is_open]] if np.any(~f5_is_open) else np.empty(0, dtype=str)
            else:
                f5_mats = lbl.maturity_dates[f5_idx]
                f5_is_open = f5_mats == "open"
                f5_closed = f5_mats[~f5_is_open].astype(str)
            extra_mats = np.unique(f5_closed) if len(f5_closed) else np.empty(0, dtype=str)
            all_date_vocab = np.unique(np.concatenate((self.uniq_days.astype(str), extra_mats)))
        else:
            f5_is_open = np.empty(0, dtype=bool)
            f5_closed = np.empty(0, dtype=str)
            all_date_vocab = self.uniq_days.astype(str)

        self._all_date_vocab = all_date_vocab
        self._open_code = int(len(all_date_vocab)) + 1
        day_to_vocab = np.searchsorted(all_date_vocab, self.uniq_days.astype(str)).astype(np.int32)
        self._day_vocab_codes = day_to_vocab

        mat_vocab = day_to_vocab[self._d_inv].copy()
        self._sec_max_mat_code: dict[tuple[int, int], int] = {}
        self._cross_day_sections: list[tuple[int, int, int]] = []
        if len(f5_idx):
            f5_codes = np.empty(len(f5_idx), dtype=np.int32)
            if np.any(f5_is_open):
                f5_codes[f5_is_open] = self._open_code
            if np.any(~f5_is_open):
                f5_codes[~f5_is_open] = np.searchsorted(all_date_vocab, f5_closed).astype(np.int32)
            mat_vocab[f5_idx] = f5_codes
            sec_max_f5: dict[tuple[int, int], int] = {}
            for si_v, di_v, mc_v in zip(self._s_inv[f5_idx].tolist(), self._d_inv[f5_idx].tolist(), f5_codes.tolist()):
                k = (si_v, di_v)
                prev_v = sec_max_f5.get(k)
                if prev_v is None or mc_v > prev_v:
                    sec_max_f5[k] = mc_v
            for (si_v, di_v), max_mc in sec_max_f5.items():
                if max_mc > int(day_to_vocab[di_v]):
                    self._sec_max_mat_code[(si_v, di_v)] = max_mc
                    self._cross_day_sections.append((si_v, di_v, max_mc))

        self._mat_vocab = mat_vocab
        self._override_cache: dict[str, tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}

    def precache_overrides(self, fold_first_days: Sequence[str], *, release_source: bool = False) -> None:
        for fd in fold_first_days:
            self.matured_train_overrides(fd)
        if release_source:
            self._mat_vocab = None
            self._f5_idx = None
            self.log_mcap = None
            self.ind_codes = None
            self._d_inv = None
            self._s_inv = None
            self._sec_rows = None

    def _rows_as_array(self, ref: slice | np.ndarray) -> np.ndarray:
        return np.arange(ref.start, ref.stop, dtype=np.intp) if isinstance(ref, slice) else ref

    def matured_train_overrides(
        self,
        first_day: str,
    ) -> tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        cached = self._override_cache.get(first_day)
        if cached is not None:
            return cached

        d_pos = int(np.searchsorted(self.uniq_days, first_day, side="left"))
        pre_end = int(self._day_starts[d_pos]) if d_pos < len(self._day_starts) else self.n
        if pre_end == 0:
            empty_i, empty_f = np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64)
            out = (0, empty_i, empty_i, empty_f, empty_f)
            self._override_cache[first_day] = out
            return out

        first_vcode = int(np.searchsorted(self._all_date_vocab, str(first_day), side="left"))
        if len(self._f5_idx):
            f5_pre = self._f5_idx[self._f5_idx < pre_end]
            excluded_ids = f5_pre[self._mat_vocab[f5_pre] >= first_vcode].astype(np.int32)
        else:
            excluded_ids = np.empty(0, dtype=np.int32)

        boundary = [
            (si, di) for si, di, max_mc in self._cross_day_sections
            if int(self._day_vocab_codes[di]) < first_vcode and max_mc >= first_vcode
        ]
        if not boundary:
            empty_i, empty_f = np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64)
            out = (pre_end, excluded_ids, empty_i, empty_f, empty_f)
            self._override_cache[first_day] = out
            return out

        gross_all = self.lbl.gross_clean_bp
        mcap_all = self.log_mcap
        ind_all = self.ind_codes
        ov_row_parts, ov_res_parts, ov_std_parts = [], [], []

        for si, di in boundary:
            d_vcode = int(self._day_vocab_codes[di])
            sec_rows = self._rows_as_array(self._sec_rows[(si, di)])
            m_rows = sec_rows[self._mat_vocab[sec_rows] < first_vcode]
            if len(m_rows) == 0:
                continue
            re_resid = _barra_residualize_section(
                gross_all[m_rows],
                None if mcap_all is None else mcap_all[m_rows],
                None if ind_all is None else ind_all[m_rows],
            )
            pos_d = self._slot_day_pos[(si, di)]
            s_days = self._slot_days[si]
            prior_vols: list[float] = []
            for d_prev_i in reversed(s_days[:pos_d]):
                p_ref = self._sec_rows[(si, d_prev_i)]
                p_max_c = self._sec_max_mat_code.get((si, d_prev_i), int(self._day_vocab_codes[d_prev_i]))
                if p_max_c < d_vcode:
                    p_res = self.lbl.residual_bp[p_ref]
                    if len(p_res) >= 2:
                        prior_vols.append(float(np.std(p_res, ddof=1)))
                        if len(prior_vols) >= self.lookback_days:
                            break
                else:
                    p_rows = self._rows_as_array(p_ref)
                    p_mat = p_rows[self._mat_vocab[p_rows] < d_vcode]
                    if len(p_mat) >= 2:
                        mat_r = _barra_residualize_section(
                            gross_all[p_mat],
                            None if mcap_all is None else mcap_all[p_mat],
                            None if ind_all is None else ind_all[p_mat],
                        )
                        prior_vols.append(float(np.std(mat_r, ddof=1)))
                        if len(prior_vols) >= self.lookback_days:
                            break
            vol_est = max(self.vol_floor_bp, float(np.mean(prior_vols))) if prior_vols else self.initial_vol_bp
            ov_row_parts.append(m_rows.astype(np.int32))
            ov_res_parts.append(re_resid)
            ov_std_parts.append(re_resid / vol_est)

        if ov_row_parts:
            ov_rows = np.concatenate(ov_row_parts)
            ov_res = np.concatenate(ov_res_parts)
            ov_std = np.concatenate(ov_std_parts)
        else:
            ov_rows = np.empty(0, dtype=np.int32)
            ov_res = np.empty(0, dtype=np.float64)
            ov_std = np.empty(0, dtype=np.float64)

        out = (pre_end, excluded_ids, ov_rows, ov_res, ov_std)
        self._override_cache[first_day] = out
        return out


def resolve_entry_vectors(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
) -> dict[str, np.ndarray]:
    """提取入场事前盘口（强制含 1 分钱 Tick 半价差地板）、下一 1m VWAP 与公共参考向量。"""
    n = len(day_idx)
    p_in = tensors.close_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    v_in_ref = tensors.vol_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    l_in_ref = tensors.low_1m[day_idx, code_idx, m_in_arr].astype(np.float64)
    h_in_ref = tensors.high_1m[day_idx, code_idx, m_in_arr].astype(np.float64)

    lim_dn = tensors.l1_limit_down[day_idx, code_idx]
    lim_up = tensors.l1_limit_up[day_idx, code_idx]
    adj_cur = np.where(
        np.isfinite(tensors.adj[day_idx, code_idx]) & (tensors.adj[day_idx, code_idx] > 0.0),
        tensors.adj[day_idx, code_idx],
        1.0,
    )
    halted = (tensors.l1_volume[day_idx, code_idx] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)

    is_cx = tensors.is_chinext[code_idx]
    p_pool = tensors.pool_idx[day_idx, code_idx]
    hs_stage0 = spread_table.lookup_minute_vec(is_cx, p_pool, m_in_arr)
    hs_eff = apply_tick_half_spread_floor(hs_stage0, p_in)
    pre_bid1, pre_ask1, pre_bid_ok, pre_ask_ok = build_causal_quote_pair(
        p_in, v_in_ref, l_in_ref, h_in_ref, lim_dn, lim_up, hs_eff, halted
    )

    m_in_exec = m_in_arr + 1
    v_in_1m = np.maximum(np.nan_to_num(tensors.vol_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    a_in_1m = np.maximum(np.nan_to_num(tensors.amt_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    l_in_1m = tensors.low_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    h_in_1m = tensors.high_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    vwap_in_1m = np.divide(a_in_1m, v_in_1m, out=np.zeros(n, dtype=np.float64), where=v_in_1m > 0.0)
    lock_in_buy = (v_in_1m > 0.0) & np.isfinite(lim_up) & (l_in_1m >= lim_up - LIMIT_EPS)
    lock_in_sell = (v_in_1m > 0.0) & np.isfinite(lim_dn) & (h_in_1m <= lim_dn + LIMIT_EPS)

    term_px = np.where(
        np.isfinite(tensors.terminal_mark_adj[day_idx, code_idx]) & (tensors.terminal_mark_adj[day_idx, code_idx] > 0.0),
        tensors.terminal_mark_adj[day_idx, code_idx] / adj_cur,
        0.5 * (np.maximum(pre_bid1, 1e-6) + np.maximum(pre_ask1, 1e-6)),
    )

    return {
        "halted": halted,
        "decision_px": p_in,
        "pre_bid1": pre_bid1,
        "pre_ask1": pre_ask1,
        "pre_two_sided_ok": pre_bid_ok & pre_ask_ok,
        "stage0_half_spread_bp": hs_stage0,
        "prior_half_spread_bp": hs_eff,
        "entry_1m_vwap": vwap_in_1m,
        "entry_1m_volume": v_in_1m,
        "entry_1m_locked_buy": lock_in_buy,
        "entry_1m_locked_sell": lock_in_sell,
        "terminal_mark_px": term_px,
        "_lim_dn": lim_dn,
        "_lim_up": lim_up,
        "_adj_cur": adj_cur,
        "_is_cx": is_cx,
        "_p_pool": p_pool,
    }


def resolve_exit_and_f5_vectors(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    *,
    entry_cache: Mapping[str, np.ndarray] | None = None,
) -> dict[str, np.ndarray]:
    n = len(day_idx)
    ec = entry_cache if entry_cache is not None else resolve_entry_vectors(
        tensors, spread_table, day_idx, code_idx, m_in_arr
    )
    lim_dn, lim_up, adj_cur, halted = ec["_lim_dn"], ec["_lim_up"], ec["_adj_cur"], ec["halted"]
    is_cx, p_pool, term_px = ec["_is_cx"], ec["_p_pool"], ec["terminal_mark_px"]

    p_out = tensors.close_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    v_out_ref = tensors.vol_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    l_out_ref = tensors.low_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    h_out_ref = tensors.high_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    hs_out = apply_tick_half_spread_floor(spread_table.lookup_minute_vec(is_cx, p_pool, m_out_arr), p_out)
    exit_bid1, exit_ask1, exit_bid_ok, exit_ask_ok = build_causal_quote_pair(
        p_out, v_out_ref, l_out_ref, h_out_ref, lim_dn, lim_up, hs_out, halted
    )

    m_out_exec = m_out_arr + 1
    v_out_1m = np.maximum(np.nan_to_num(tensors.vol_1m[day_idx, code_idx, m_out_exec].astype(np.float64), nan=0.0), 0.0)
    a_out_1m = np.maximum(np.nan_to_num(tensors.amt_1m[day_idx, code_idx, m_out_exec].astype(np.float64), nan=0.0), 0.0)
    l_out_1m = tensors.low_1m[day_idx, code_idx, m_out_exec].astype(np.float64)
    h_out_1m = tensors.high_1m[day_idx, code_idx, m_out_exec].astype(np.float64)
    vwap_out_1m = np.divide(a_out_1m, v_out_1m, out=np.zeros(n, dtype=np.float64), where=v_out_1m > 0.0)
    lock_out_buy_pos = (v_out_1m <= 0.0) | (np.isfinite(lim_dn) & (h_out_1m <= lim_dn + LIMIT_EPS))
    lock_out_sell_pos = (v_out_1m <= 0.0) | (np.isfinite(lim_up) & (l_out_1m >= lim_up - LIMIT_EPS))

    n_days = len(tensors.days)
    f5_buy_px = term_px.copy()
    f5_buy_day_code = np.full(n, -1, dtype=np.int16)
    f5_buy_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)
    f5_sell_px = term_px.copy()
    f5_sell_day_code = np.full(n, -1, dtype=np.int16)
    f5_sell_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)

    def _resolve_f5_side(
        need_idx: np.ndarray,
        same_tbl: np.ndarray | None,
        next_day_tbl: np.ndarray,
        next_clk_tbl: np.ndarray,
        next_px_tbl: np.ndarray,
        out_px: np.ndarray,
        out_dc: np.ndarray,
        out_clk: np.ndarray,
        is_buy_pos: bool,
    ) -> None:
        if not len(need_idx):
            return
        d_n, c_n = day_idx[need_idx], code_idx[need_idx]
        m_start = m_out_exec[need_idx] + 1
        in_rng = m_start <= IDX_1457
        if same_tbl is not None:
            m_cl = np.minimum(m_start, IDX_1457)
            hit_m = np.where(in_rng, same_tbl[d_n, c_n, m_cl], SAME_DAY_F5_NONE)
            found_same = hit_m <= IDX_1457
            if np.any(found_same):
                idx_s = need_idx[found_same]
                ds, cs, ms = d_n[found_same], c_n[found_same], hit_m[found_same].astype(np.intp)
                out_px[idx_s] = tensors.amt_1m[ds, cs, ms].astype(np.float64) / tensors.vol_1m[ds, cs, ms].astype(np.float64)
                out_dc[idx_s] = ds.astype(np.int16)
                out_clk[idx_s] = CLOCK_NS[ms]
            need_cross = ~found_same
            if np.any(need_cross):
                idx_c = need_idx[need_cross]
                dc, cc = d_n[need_cross], c_n[need_cross]
                nd, v_nd = next_day_tbl[dc, cc], next_px_tbl[dc, cc]
                ok_nd = (nd < n_days) & np.isfinite(v_nd)
                if np.any(ok_nd):
                    idx_ok = idx_c[ok_nd]
                    out_px[idx_ok] = v_nd[ok_nd] / adj_cur[idx_ok]
                    out_dc[idx_ok] = nd[ok_nd].astype(np.int16)
                    out_clk[idx_ok] = next_clk_tbl[dc[ok_nd], cc[ok_nd]]
        else:
            for idx in need_idx:
                d_i, c_i, ms0 = int(day_idx[idx]), int(code_idx[idx]), int(m_out_exec[idx]) + 1
                found_same = False
                if ms0 <= IDX_1457:
                    v_rem = tensors.vol_1m[d_i, c_i, ms0:IDX_1457 + 1]
                    ok_rem = (v_rem > 0.0) & (
                        (tensors.high_1m[d_i, c_i, ms0:IDX_1457 + 1] > lim_dn[idx] + LIMIT_EPS)
                        if is_buy_pos
                        else (tensors.low_1m[d_i, c_i, ms0:IDX_1457 + 1] < lim_up[idx] - LIMIT_EPS)
                    )
                    if ok_rem.any():
                        m_hit = ms0 + int(np.argmax(ok_rem))
                        out_px[idx] = float(tensors.amt_1m[d_i, c_i, m_hit]) / float(tensors.vol_1m[d_i, c_i, m_hit])
                        out_dc[idx] = d_i
                        out_clk[idx] = int(CLOCK_NS[m_hit])
                        found_same = True
                if not found_same:
                    nd = int(next_day_tbl[d_i, c_i])
                    if nd < n_days and np.isfinite(next_px_tbl[d_i, c_i]):
                        out_px[idx] = float(next_px_tbl[d_i, c_i]) / float(adj_cur[idx])
                        out_dc[idx] = nd
                        out_clk[idx] = int(next_clk_tbl[d_i, c_i])

    _resolve_f5_side(
        np.flatnonzero((~exit_bid_ok) | lock_out_buy_pos),
        tensors.same_day_f5_sell_min, tensors.next_f5_sell_day, tensors.next_f5_sell_clk_ns,
        tensors.next_f5_sell_vwap_adj, f5_buy_px, f5_buy_day_code, f5_buy_clk, True,
    )
    _resolve_f5_side(
        np.flatnonzero((~exit_ask_ok) | lock_out_sell_pos),
        tensors.same_day_f5_buy_min, tensors.next_f5_buy_day, tensors.next_f5_buy_clk_ns,
        tensors.next_f5_buy_vwap_adj, f5_sell_px, f5_sell_day_code, f5_sell_clk, False,
    )

    return {
        "halted": ec["halted"],
        "pre_bid1": ec["pre_bid1"],
        "pre_ask1": ec["pre_ask1"],
        "pre_two_sided_ok": ec["pre_two_sided_ok"],
        "prior_half_spread_bp": ec["prior_half_spread_bp"],
        "entry_1m_vwap": ec["entry_1m_vwap"],
        "entry_1m_volume": ec["entry_1m_volume"],
        "entry_1m_locked_buy": ec["entry_1m_locked_buy"],
        "entry_1m_locked_sell": ec["entry_1m_locked_sell"],
        "exit_bid1": exit_bid1,
        "exit_ask1": exit_ask1,
        "exit_bid_ok": exit_bid_ok,
        "exit_ask_ok": exit_ask_ok,
        "exit_1m_vwap": vwap_out_1m,
        "exit_1m_volume": v_out_1m,
        "exit_1m_locked_buy_pos": lock_out_buy_pos,
        "exit_1m_locked_sell_pos": lock_out_sell_pos,
        "f5_buy_px": f5_buy_px,
        "f5_buy_day_code": f5_buy_day_code,
        "f5_buy_clk": f5_buy_clk,
        "f5_sell_px": f5_sell_px,
        "f5_sell_day_code": f5_sell_day_code,
        "f5_sell_clk": f5_sell_clk,
        "terminal_mark_px": term_px,
    }


def compute_prior_20d_3m_turnover_median_for_events(
    amt_1m: np.ndarray,
    lag_amount: np.ndarray,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
) -> np.ndarray:
    n = len(day_idx)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    d_i64 = np.asarray(day_idx, dtype=np.int64)
    c_i64 = np.asarray(code_idx, dtype=np.int64)
    m_i64 = np.asarray(m_in_arr, dtype=np.int64)
    keys = (d_i64 << 24) | (c_i64 << 8) | m_i64
    uniq_keys, inv = np.unique(keys, return_inverse=True)
    k_tot = len(uniq_keys)
    ud = (uniq_keys >> 24).astype(np.intp)
    uc = ((uniq_keys >> 8) & 0xFFFF).astype(np.intp)
    um = (uniq_keys & 0xFF).astype(np.intp)

    med_uniq = np.zeros(k_tot, dtype=np.float64)
    d0_mask = ud == 0
    if np.any(d0_mask):
        med_uniq[d0_mask] = np.maximum(0.0, lag_amount[0, uc[d0_mask]]) * (3.0 / 240.0)
    pos_idx = np.flatnonzero(~d0_mask)
    if len(pos_idx):
        offs = np.arange(1, 21, dtype=np.intp)[None, :]
        chunk = 100_000
        for start in range(0, len(pos_idx), chunk):
            sub_p = pos_idx[start:start + chunk]
            d_sub, c_sub = ud[sub_p], uc[sub_p]
            ms_sub = np.minimum(um[sub_p] + 1, 237)
            d_grid = d_sub[:, None] - offs
            valid_d = d_grid >= 0
            d_clip = np.maximum(d_grid, 0)
            c_col, ms_col = c_sub[:, None], ms_sub[:, None]
            s0 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col].astype(np.float64), nan=0.0), 0.0)
            s1 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col + 1].astype(np.float64), nan=0.0), 0.0)
            s2 = np.maximum(np.nan_to_num(amt_1m[d_clip, c_col, ms_col + 2].astype(np.float64), nan=0.0), 0.0)
            h3 = s0 + s1 + s2
            h3_pos = np.where(valid_d & (h3 > 0.0), h3, np.nan)
            has_any = np.any(np.isfinite(h3_pos), axis=1)
            out_chunk = np.zeros(len(sub_p), dtype=np.float64)
            if np.any(has_any):
                out_chunk[has_any] = np.nanmedian(h3_pos[has_any], axis=1)
            med_uniq[sub_p] = out_chunk
    return med_uniq[inv]


def _compute_morning_0935_aux_matrix(
    *,
    c_open5: np.ndarray, l_open5: np.ndarray, h_open5: np.ndarray,
    vol_open5: np.ndarray, amt_open5: np.ndarray, l2_open6: np.ndarray,
    l1_open: np.ndarray, l1_prev_c: np.ndarray, lim_up: np.ndarray, lim_dn: np.ndarray,
    lag_amt: np.ndarray, lag_mcap: np.ndarray, p20_open5m: np.ndarray,
    prev_1d: np.ndarray, prev_5d: np.ndarray, prev_5d_vol: np.ndarray, prev_intra: np.ndarray,
    ind_codes: np.ndarray, pool_idx: np.ndarray,
    fut_open_ret_0935: np.ndarray, fut_settle_ret_0935: np.ndarray,
    prior_half_spread_0935: np.ndarray,
) -> np.ndarray:
    n = len(l1_open)
    out = np.zeros((n, len(MORNING_AUX_FEATURES)), dtype=np.float64)
    c_935_raw = np.where(np.isfinite(c_open5[:, 4]) & (c_open5[:, 4] > 0), c_open5[:, 4], l1_open)
    safe_p = np.maximum(np.where(np.isfinite(c_935_raw) & (c_935_raw > 0), c_935_raw, 1e-6), 1e-6)
    c_934 = np.where(np.isfinite(c_open5[:, 3]) & (c_open5[:, 3] > 0), c_open5[:, 3], safe_p)
    c_932 = np.where(np.isfinite(c_open5[:, 1]) & (c_open5[:, 1] > 0), c_open5[:, 1], np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p))
    safe_op = np.maximum(np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_prev_c) & (l1_prev_c > 0), l1_prev_c, safe_op), 1e-6)

    out[:, 0] = np.clip(1e4 * (safe_p / np.maximum(c_934, 1e-6) - 1.0), -1500.0, 1500.0)
    out[:, 1] = np.clip(1e4 * (safe_p / np.maximum(c_932, 1e-6) - 1.0), -2000.0, 2000.0)
    out[:, 2] = np.clip(1e4 * (safe_p / safe_op - 1.0), -2500.0, 2500.0)
    out[:, 3] = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)
    hi5 = np.max(np.where(np.isfinite(h_open5) & (h_open5 > 0), h_open5, safe_p[:, None]), axis=1)
    lo5 = np.min(np.where(np.isfinite(l_open5) & (l_open5 > 0), l_open5, safe_p[:, None]), axis=1)
    out[:, 4] = np.clip(1e4 * np.maximum(0.0, hi5 - lo5) / safe_p, 0.0, 3000.0)
    vol5 = np.sum(np.maximum(np.nan_to_num(vol_open5, nan=0.0), 0.0), axis=1)
    amt5 = np.sum(np.maximum(np.nan_to_num(amt_open5, nan=0.0), 0.0), axis=1)
    vwap5 = np.divide(amt5, vol5, out=safe_p.copy(), where=vol5 > 0.0)
    out[:, 5] = np.clip(1e4 * (vwap5 / safe_p - 1.0), -1000.0, 1000.0)
    out[:, 6] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(p20_open5m, 0.0) + 1.0)))
    out[:, 7] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(lag_amt, 0.0) / 48.0 + 1.0)))
    has_lu = np.isfinite(lim_up) & (lim_up > 0)
    has_ld = np.isfinite(lim_dn) & (lim_dn > 0)
    out[:, 8] = np.clip(np.where(has_lu, 1e4 * (lim_up / safe_p - 1.0), 2000.0), -50.0, 3000.0)
    out[:, 9] = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0), -50.0, 3000.0)

    ord_cum = np.sum(l2_open6[:, :, 0], axis=1)
    trd_cum = np.sum(l2_open6[:, :, 1], axis=1)
    can_cum = np.sum(l2_open6[:, :, 2], axis=1)
    c1s_cum = np.sum(l2_open6[:, :, 3], axis=1)
    out[:, 10] = can_cum / (ord_cum + 1.0)
    out[:, 11] = trd_cum / (ord_cum + 1.0)
    out[:, 12] = c1s_cum / (can_cum + 1.0)
    can_prev4 = np.mean(l2_open6[:, 1:5, 2], axis=1)
    c1s_prev4 = np.mean(l2_open6[:, 1:5, 3], axis=1)
    out[:, 13] = np.clip(l2_open6[:, 5, 2] / (can_prev4 + 1.0) - 1.0, -5.0, 20.0)
    out[:, 14] = np.clip(l2_open6[:, 5, 3] / (c1s_prev4 + 0.1) - 1.0, -5.0, 20.0)
    out[:, 15] = l2_open6[:, 0, 0] / (ord_cum + 1.0)

    out[:, 16] = np.clip(float(fut_open_ret_0935[0]) - out[:, 2], -2500.0, 2500.0)
    out[:, 17] = np.clip(float(fut_open_ret_0935[1]) - out[:, 2], -2500.0, 2500.0)
    out[:, 18] = np.clip(float(fut_open_ret_0935[2]) - out[:, 2], -2500.0, 2500.0)
    matched_settle = np.where(
        pool_idx == 0, float(fut_settle_ret_0935[0]),
        np.where(pool_idx == 1, float(fut_settle_ret_0935[1]), float(fut_settle_ret_0935[2])),
    )
    out[:, 19] = np.clip(matched_settle - 1e4 * (safe_p / safe_pc - 1.0), -2500.0, 2500.0)
    out[:, 20] = np.clip(np.nan_to_num(prev_1d, nan=0.0), -2500.0, 2500.0)
    out[:, 21] = np.clip(np.nan_to_num(prev_5d, nan=0.0), -5000.0, 5000.0)
    out[:, 22] = np.clip(np.nan_to_num(prev_5d_vol, nan=0.0), 0.0, 2500.0)
    out[:, 23] = np.clip(np.nan_to_num(prev_intra, nan=0.0), -2500.0, 2500.0)
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_mcap, nan=0.0), 0.0))
    out[:, 24] = log_mcap
    peer_ret, idio_ret = barra_residualize_day(out[:, 2], log_mcap, ind_codes)
    out[:, 25] = np.clip(peer_ret, -2500.0, 2500.0)
    out[:, 26] = np.clip(idio_ret, -2500.0, 2500.0)
    out[:, 27] = np.clip(prior_half_spread_0935, 0.0, 100.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


SECTOR_LEADER_BLOCKED_MINUTES = frozenset({0, 1, 2, IDX_1301, IDX_1301 + 1, IDX_1301 + 2})


def compute_sector_top10pct_leader_lead_3m_loo(
    *,
    minute_idx: int,
    cum_prev: np.ndarray,
    r3_now: np.ndarray,
    valid_prev_and_now: np.ndarray,
    valid_now: np.ndarray,
    ind_codes: np.ndarray,
    prior_amount: np.ndarray,
    code_rank: np.ndarray | None = None,
    codes: Sequence[str] | None = None,
    ind_members_map: Mapping[int, np.ndarray] | None = None,
) -> tuple[np.ndarray, int]:
    """计算 `<= m-3` 事前锁定行业前 10% 龙头 3m 领涨差（修复盲审瑕疵 C1 与 C2）：

    - 午休隔离（C2）：`minute_idx in {0, 1, 2, 120, 121, 122}`（09:31..09:33 与 13:01..13:03）
      严禁跨开盘前或跨 `11:30-13:00` 午休窗回看 `mi - 3`，一律硬置 `np.nan`。
    - 确定性打破平局（C2）：按 `(-cum_prev, -prior_amount, code)` 严格全序选取前 `k_top` 龙头，
      与输入数组原始行排布顺序 100% 无关。
    - 单龙头 LOO 语义修正（C1）：当行业有效成分股 `nm >= 2` 致 `k_top == 1` 时，唯一龙头股自身
      严格置 `np.nan`（禁止拿非龙头跟风股均值减自身导致语义反转）；`k_top > 1` 时采用留一龙头均值减自身。

    返回 `(lead_diff_bp, singleton_leader_nan_count)`。
    """
    n = len(cum_prev)
    out = np.full(n, np.nan, dtype=np.float64)
    if int(minute_idx) in SECTOR_LEADER_BLOCKED_MINUTES or n < 2:
        return out, 0

    if code_rank is None:
        if codes is None:
            raise ValueError("compute_sector_top10pct_leader_lead_3m_loo 需要提供 code_rank 或 codes")
        codes_arr = np.asarray(codes, dtype=object)
        sort_idx = np.argsort(codes_arr, kind="mergesort")
        rank_arr = np.empty(n, dtype=np.int32)
        rank_arr[sort_idx] = np.arange(n, dtype=np.int32)
    else:
        rank_arr = np.asarray(code_rank, dtype=np.int32)

    cum_arr = np.asarray(cum_prev, dtype=np.float64)
    r3_arr = np.asarray(r3_now, dtype=np.float64)
    ind_arr = np.asarray(ind_codes, dtype=np.int32)
    amt_arr = np.asarray(prior_amount, dtype=np.float64)
    ok_prev_now = np.asarray(valid_prev_and_now, dtype=bool) & np.isfinite(cum_arr) & np.isfinite(r3_arr)
    ok_now = np.asarray(valid_now, dtype=bool) & np.isfinite(r3_arr)

    ok_idx = np.flatnonzero(ok_prev_now)
    if len(ok_idx) < 2:
        return out, 0

    # 规范化 -0.0 -> 0.0 并对缺失成交额置 -inf，确保确定性三元组次级键排序
    cum_ok = cum_arr[ok_idx] + 0.0
    amt_raw = amt_arr[ok_idx]
    amt_ok = np.where(np.isfinite(amt_raw), amt_raw + 0.0, -np.inf)
    rk_ok = rank_arr[ok_idx]
    ind_ok = ind_arr[ok_idx]

    order = np.lexsort((rk_ok, -amt_ok, -cum_ok, ind_ok))
    sorted_idx = ok_idx[order]
    sorted_ind = ind_ok[order]

    changes = np.flatnonzero(sorted_ind[1:] != sorted_ind[:-1]) + 1 if len(sorted_ind) > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, changes]
    stops = np.r_[changes, len(sorted_ind)]

    if ind_members_map is None:
        uniq_all, inv_all = np.unique(ind_arr, return_inverse=True)
        ind_lookup: dict[int, np.ndarray] = {
            int(u_val): np.flatnonzero(inv_all == gi) for gi, u_val in enumerate(uniq_all.tolist())
        }
    else:
        ind_lookup = dict(ind_members_map)

    singleton_nan_count = 0
    for st, sp in zip(starts.tolist(), stops.tolist()):
        nm = sp - st
        if nm < 2:
            continue
        ind_val = int(sorted_ind[st])
        k_top = max(1, int(math.ceil(0.10 * nm)))
        if k_top >= nm:
            k_top = nm - 1

        leaders = sorted_idx[st : st + k_top]
        r3_lead_sum = float(np.sum(r3_arr[leaders]))
        r3_lead_mean = r3_lead_sum / float(k_top)

        mem = ind_lookup[ind_val]
        mem_act = mem[ok_now[mem]]
        if len(mem_act):
            out[mem_act] = r3_lead_mean - r3_arr[mem_act]

        if k_top > 1:
            out[leaders] = (r3_lead_sum - r3_arr[leaders]) / float(k_top - 1) - r3_arr[leaders]
        else:
            out[leaders[0]] = np.nan
            singleton_nan_count += 1

    return np.clip(out, -2000.0, 2000.0), singleton_nan_count


def compute_morning_0935_prior_scores(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    *,
    executor: ProcessPoolExecutor | None = None,
    fill_missing: float = 0.0,
) -> np.ndarray:
    """生成严格折外 `09:35` 早盘先验净分 `(n_days, n_codes)`（仅用于基座特征 #20 `morning_szse344_prior_score_decayed`，`<09:35` 硬置 0）。"""
    import lightgbm as lgb

    n_days, n_codes = len(tensors.days), len(tensors.codes)
    through_date = max(tensors.days)

    def _extract_day(d_i: int):
        d_str = tensors.days[d_i]
        c_sub, sz_raw = tensors.szse344_by_day[d_str]
        if not len(c_sub):
            return None
        is_cx = tensors.is_chinext[c_sub]
        p_pool = tensors.pool_idx[d_i, c_sub]
        p_in = tensors.close_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        hs_935 = apply_tick_half_spread_floor(spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935), p_in)
        if d_i == 0:
            p20_5m = np.maximum(0.0, tensors.lag_amount[0, c_sub]) * (5.0 / 240.0)
        else:
            lo_d = max(0, d_i - 20)
            p20_5m = np.mean(
                np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[lo_d:d_i][:, c_sub, :5], nan=0.0), 0.0), axis=2),
                axis=0,
            )
        halted = (tensors.l1_volume[d_i, c_sub] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)
        _, _, b_ok, a_ok = build_causal_quote_pair(
            p_in, tensors.vol_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            tensors.low_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            tensors.high_1m[d_i, c_sub, IDX_0935].astype(np.float64),
            tensors.l1_limit_down[d_i, c_sub], tensors.l1_limit_up[d_i, c_sub], hs_935, halted,
        )
        elig = b_ok & a_ok
        if not np.any(elig):
            return None
        aux = _compute_morning_0935_aux_matrix(
            c_open5=tensors.close_1m[d_i, c_sub, :5].astype(np.float64),
            l_open5=tensors.low_1m[d_i, c_sub, :5].astype(np.float64),
            h_open5=tensors.high_1m[d_i, c_sub, :5].astype(np.float64),
            vol_open5=tensors.vol_1m[d_i, c_sub, :5].astype(np.float64),
            amt_open5=tensors.amt_1m[d_i, c_sub, :5].astype(np.float64),
            l2_open6=tensors.l2_inc[d_i, c_sub, :6, :].astype(np.float64),
            l1_open=tensors.l1_open[d_i, c_sub], l1_prev_c=tensors.l1_prev_close[d_i, c_sub],
            lim_up=tensors.l1_limit_up[d_i, c_sub], lim_dn=tensors.l1_limit_down[d_i, c_sub],
            lag_amt=tensors.lag_amount[d_i, c_sub], lag_mcap=tensors.lag_mcap[d_i, c_sub],
            p20_open5m=p20_5m, prev_1d=tensors.prev_1d_ret_bp[d_i, c_sub],
            prev_5d=tensors.prev_5d_ret_bp[d_i, c_sub], prev_5d_vol=tensors.prev_5d_vol_bp[d_i, c_sub],
            prev_intra=tensors.prev_intraday_bp[d_i, c_sub], ind_codes=tensors.ind_code_idx[d_i, c_sub],
            pool_idx=p_pool, fut_open_ret_0935=tensors.fut_open_ret_0935_bp[d_i],
            fut_settle_ret_0935=tensors.fut_settle_ret_0935_bp[d_i], prior_half_spread_0935=hs_935,
        )
        c_keep = c_sub[elig]
        x_day = np.hstack((np.nan_to_num(sz_raw[elig], nan=0.0, posinf=0.0, neginf=0.0), aux[elig].astype(np.float32)))
        return np.full(len(c_keep), d_i, dtype=np.int32), c_keep, x_day

    if n_days >= 8:
        with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
            outs = list(pool.map(_extract_day, range(n_days)))
    else:
        outs = [_extract_day(d_i) for d_i in range(n_days)]
    valid_outs = [o for o in outs if o is not None]
    if not valid_outs:
        return np.full((n_days, n_codes), float(fill_missing), dtype=np.float64)

    all_day_i = np.concatenate([o[0] for o in valid_outs])
    all_code_j = np.concatenate([o[1] for o in valid_outs])
    all_x = np.vstack([o[2] for o in valid_outs])
    del outs, valid_outs

    n_tot = len(all_day_i)
    days_arr = np.asarray(tensors.days, dtype="<U10")
    all_dates = days_arr[all_day_i]
    all_m_in = np.full(n_tot, IDX_0935, dtype=np.int32)
    all_ind = tensors.ind_code_idx[all_day_i, all_code_j]
    all_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[all_day_i, all_code_j], 0.0))
    all_cx = tensors.is_chinext[all_code_j]

    ec = resolve_entry_vectors(tensors, spread_table, all_day_i, all_code_j, all_m_in)
    m_out_15 = np.full(n_tot, exit_minute_for_horizon(IDX_0935, PRIMARY_HORIZON), dtype=np.int32)
    qf_15 = resolve_exit_and_f5_vectors(tensors, spread_table, all_day_i, all_code_j, all_m_in, m_out_15, entry_cache=ec)

    prior_net = np.full((n_days, n_codes), float(fill_missing), dtype=np.float64)
    params = dict(lgb_params, force_col_wise=True, num_threads=min(16, int(lgb_params.get("num_threads", 16))))

    for b_sel in (~all_cx, all_cx):
        b_rows = np.flatnonzero(b_sel)
        if len(b_rows) < 100:
            continue
        bd_i = all_day_i[b_rows]
        bc_j = all_code_j[b_rows]
        bd = all_dates[b_rows]
        bx = all_x[b_rows]
        bind = all_ind[b_rows]
        bmcap = all_mcap[b_rows]
        b_ec = {k: v[b_rows] for k, v in ec.items() if not k.startswith("_")}
        b_qf = {PRIMARY_HORIZON: {k: v[b_rows] for k, v in qf_15.items()}}
        b_slot = np.full(len(b_rows), GRID_18_SLOT_KEYS[1], dtype=object)
        b_buck = np.ones(len(b_rows), dtype=np.int16)

        t_map = _compute_board_clean_labels_shm(
            day_idx=bd_i, ind_id=bind, log_mcap=bmcap, bucket_id=b_buck,
            days_tuple=tensors.days, entry_cache=b_ec, through_date=through_date,
            dates_shared=bd, slot_keys_shared=b_slot, executor=executor,
            horizons=(PRIMARY_HORIZON,), qf_by_h=b_qf,
        )
        layout = build_board_section_layout(bd_i, b_buck, tensors.days, BUCKET_SLOT_KEYS)
        blocks = _folds_from_sorted_day_idx(bd_i, tensors.days)
        f_idx = {k: CleanLabelFoldIndex(lbl, log_mcap=bmcap, industry_codes=bind, layout=layout) for k, lbl in t_map.items()}
        preds_s: dict[str, np.ndarray] = {s: np.full(len(b_rows), float(fill_missing), dtype=np.float64) for s in SIDES}
        predicted_mask = np.zeros(len(b_rows), dtype=bool)

        for blk in blocks[1:]:
            fd = blk[0][0]
            va_s, va_e = int(blk[0][1].start), int(blk[-1][1].stop)
            pe_0, _, _, _, _ = f_idx[f"{PRIMARY_HORIZON}__buy"].matured_train_overrides(fd)
            if pe_0 < max(20, int(params.get("min_data_in_leaf", 20))):
                continue
            p_fold = dict(params, min_data_in_leaf=min(int(params.get("min_data_in_leaf", 300)), max(20, pe_0 // 15)))
            base_ds = lgb.Dataset(bx[:pe_0], params=p_fold, free_raw_data=False).construct()
            for s in SIDES:
                tk = f"{PRIMARY_HORIZON}__{s}"
                lbl = t_map[tk]
                pe, excl, ov_r, _, ov_std = f_idx[tk].matured_train_overrides(fd)
                y_pre = lbl.standardized_label[:pe].copy()
                if len(ov_r):
                    y_pre[ov_r] = ov_std
                if len(excl):
                    keep = np.ones(pe, dtype=bool)
                    keep[excl] = False
                    tr_i = np.flatnonzero(keep).astype(np.int32)
                    ds = base_ds.subset(tr_i, params=p_fold).construct()
                    ds.set_label(np.clip(y_pre[tr_i], -STD_LABEL_CLIP, STD_LABEL_CLIP))
                else:
                    ds = base_ds
                    ds.set_label(np.clip(y_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP))
                booster = lgb.train(p_fold, ds, num_boost_round=lgb_rounds)
                preds_s[s][va_s:va_e] = _predict(booster, bx[va_s:va_e]) * lbl.hist20d_slot_vol_bp[va_s:va_e]
            predicted_mask[va_s:va_e] = True
            del base_ds
        if np.any(predicted_mask):
            prior_net[bd_i[predicted_mask], bc_j[predicted_mask]] = 0.5 * (
                preds_s["buy"][predicted_mask] - preds_s["sell"][predicted_mask]
            )

    return prior_net


def extract_track_c_day_candidates_fast(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_i: int,
    morning_prior_day: np.ndarray,
) -> dict[str, dict[str, np.ndarray]]:
    """单日单遍矩阵化提取轨道 C 全部 18 截点 + 严格因果唤醒行的：
    - `x_base42` (float32): 原波次 1 42 维基座特征（col 41 含 1 分钱 Tick 半价差地板）
    - `x_alpha22` (float32): 规格卡前 22 项多源正交候选原子特征（`< 09:35` 当日 G2/SZSE344 硬置 NaN；`< 14:35` 尾盘特征硬置 NaN）
    - `x_haz_buy` / `x_haz_sell` (float32): 规格卡后 4 项分侧波动/锁死 Hazard 特征 (`#23..#26`)
    """
    d_str = tensors.days[day_i]
    c_sub, _ = tensors.szse344_by_day[d_str]
    empty_b = {
        "code_j": np.empty(0, dtype=np.int32),
        "m_in": np.empty(0, dtype=np.int32),
        "is_wake": np.empty(0, dtype=bool),
        "x_base42": np.empty((0, len(BASE_42_FEATURES)), dtype=np.float32),
        "x_alpha22": np.empty((0, len(ALPHA_22_FEATURES)), dtype=np.float32),
        "x_haz_buy": np.empty((0, len(HAZARD_NEW_4_FEATURES)), dtype=np.float32),
        "x_haz_sell": np.empty((0, len(HAZARD_NEW_4_FEATURES)), dtype=np.float32),
    }
    if not len(c_sub):
        return {"00": dict(empty_b), "300": dict(empty_b)}

    n_sub = len(c_sub)
    is_cx = tensors.is_chinext[c_sub]
    p_pool = tensors.pool_idx[day_i, c_sub]
    l1_op = tensors.l1_open[day_i, c_sub]
    l1_pc = tensors.l1_prev_close[day_i, c_sub]
    lu = tensors.l1_limit_up[day_i, c_sub]
    ld = tensors.l1_limit_down[day_i, c_sub]
    l1_vol = tensors.l1_volume[day_i, c_sub]
    lag_a = tensors.lag_amount[day_i, c_sub]
    lag_m = tensors.lag_mcap[day_i, c_sub]
    p1 = tensors.prev_1d_ret_bp[day_i, c_sub]
    p5 = tensors.prev_5d_ret_bp[day_i, c_sub]
    p5v = tensors.prev_5d_vol_bp[day_i, c_sub]
    ind_c = tensors.ind_code_idx[day_i, c_sub]
    fut_beta = tensors.ex_ante_fut_beta[day_i, c_sub].astype(np.float64)
    pr_0935 = np.nan_to_num(morning_prior_day[c_sub], nan=0.0)

    c_day = tensors.close_1m[day_i, c_sub].astype(np.float64)
    l_day = tensors.low_1m[day_i, c_sub].astype(np.float64)
    h_day = tensors.high_1m[day_i, c_sub].astype(np.float64)
    v_day = np.maximum(np.nan_to_num(tensors.vol_1m[day_i, c_sub].astype(np.float64), nan=0.0), 0.0)
    a_day = np.maximum(np.nan_to_num(tensors.amt_1m[day_i, c_sub].astype(np.float64), nan=0.0), 0.0)
    l2_day = tensors.l2_inc[day_i, c_sub].astype(np.float64)
    mu20_day = tensors.mu20_amt_1m[day_i, c_sub].astype(np.float64)
    sd20_day = tensors.sd20_amt_1m[day_i, c_sub].astype(np.float64)
    z_t2o_day = tensors.l2_z_t2o[day_i, c_sub].astype(np.float64)
    z_c2o_day = tensors.l2_z_c2o[day_i, c_sub].astype(np.float64)
    z_f1s_day = tensors.l2_z_f1s[day_i, c_sub].astype(np.float64)
    z_flow_day = tensors.l2_z_flow[day_i, c_sub].astype(np.float64)
    base_ami_day = tensors.base20_amihud_15m[day_i, c_sub].astype(np.float64)
    g18_vol_day = tensors.grid18_vol20_15m_bp[day_i, c_sub].astype(np.float64)  # (n_sub, 18)

    c_ok = np.isfinite(c_day) & (c_day > 0.0)
    p_now = np.where(c_ok, c_day, l1_op[:, None])
    safe_p = np.maximum(np.where(np.isfinite(p_now) & (p_now > 0.0), p_now, 1e-6), 1e-6)
    has_op = np.isfinite(l1_op) & (l1_op > 0.0)
    safe_op = np.maximum(np.where(has_op[:, None], l1_op[:, None], safe_p), 1e-6)
    has_pc = np.isfinite(l1_pc) & (l1_pc > 0.0)
    safe_pc = np.maximum(np.where(has_pc[:, None], l1_pc[:, None], safe_op), 1e-6)

    def _lag_ref(lag: int) -> np.ndarray:
        ref = safe_op.copy()
        cand = c_day[:, :-lag]
        ok_c = c_ok[:, :-lag]
        ref[:, lag:] = np.maximum(np.where(ok_c, cand, safe_op[:, lag:]), 1e-6)
        return ref

    raw_r1_240 = 1e4 * (safe_p / _lag_ref(1) - 1.0)
    r1_240 = np.clip(raw_r1_240, -2000.0, 2000.0)
    r3_240 = np.clip(1e4 * (safe_p / _lag_ref(3) - 1.0), -2500.0, 2500.0)
    r5_240 = np.clip(1e4 * (safe_p / _lag_ref(5) - 1.0), -3000.0, 3000.0)
    r15_240 = np.clip(1e4 * (safe_p / _lag_ref(15) - 1.0), -3500.0, 3500.0)
    r_open_240 = np.clip(1e4 * (safe_p / safe_op - 1.0), -3500.0, 3500.0)
    r_gap_vec = np.clip(1e4 * (safe_op[:, 0] / safe_pc[:, 0] - 1.0), -2500.0, 2500.0)

    m_all = ALLOWED_TRACK_C_MINUTES
    n_allow = len(m_all)
    r1_allow = r1_240[:, m_all]
    r5_allow = r5_240[:, m_all]
    rop_allow = r_open_240[:, m_all]
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_m, nan=0.0), 0.0))

    # 单日一次 SVD 同时求解 r1_allow / r5_allow / post_open_path 全市场截面 Barra 残差（先全截面后切唤醒）
    y_triple = np.hstack((r1_allow, r5_allow, rop_allow))
    peer_tri, idio_tri = _barra_residualize_day_matrix(y_triple, log_mcap, ind_c)
    peer_1m_allow = np.clip(peer_tri[:, :n_allow], -2000.0, 2000.0)
    peer_5m_allow = np.clip(peer_tri[:, n_allow:2 * n_allow], -3000.0, 3000.0)
    idio_1m_allow = np.clip(idio_tri[:, :n_allow], -2000.0, 2000.0)
    idio_5m_allow = np.clip(idio_tri[:, n_allow:2 * n_allow], -3000.0, 3000.0)
    path_barra_allow = np.clip(idio_tri[:, 2 * n_allow:], -3500.0, 3500.0)

    # #9 隔夜跳空 Barra 残差：严格仅在 09:31 已有合法开盘价且非停牌股票截面上拟合（杜绝借午盘复牌价泄漏）
    valid_open_931 = has_op & has_pc & c_ok[:, 0]
    gap_barra_vec = np.full(n_sub, np.nan, dtype=np.float64)
    if int(valid_open_931.sum()) >= 5:
        _, g_res = barra_residualize_day(r_gap_vec[valid_open_931], log_mcap[valid_open_931], ind_c[valid_open_931])
        gap_barra_vec[valid_open_931] = np.clip(g_res, -2500.0, 2500.0)
    r_gap_rank = _centered_rank_1d(gap_barra_vec)

    # 先在全市场允许分钟上算 #16 (<=m-3 锁定行业前10%龙头 3m 领涨差) 与 #17 (LOO 行业涨停传染率)
    uniq_ind, inv_ind, cnt_ind = np.unique(ind_c, return_inverse=True, return_counts=True)
    n_ind = len(uniq_ind)
    ind_oh = np.zeros((n_ind, n_sub), dtype=np.float64)
    ind_oh[inv_ind, np.arange(n_sub)] = 1.0

    p_allow = c_day[:, m_all]
    active_allow = c_ok[:, m_all].astype(np.float64)
    lu_col = lu[:, None]
    ld_col = ld[:, None]
    has_lu = np.isfinite(lu) & (lu > 0.0)
    has_ld = np.isfinite(ld) & (ld > 0.0)
    is_at_lu_allow = (c_ok[:, m_all] & has_lu[:, None] & (p_allow >= lu_col - LIMIT_EPS)).astype(np.float64)

    # #17 严格 Leave-One-Out 行业涨停传染率
    ind_lu_sums = ind_oh @ is_at_lu_allow
    ind_act_sums = ind_oh @ active_allow
    loo_lu_num = ind_lu_sums[inv_ind] - is_at_lu_allow
    loo_lu_den = ind_act_sums[inv_ind] - active_allow
    contagion_loo_allow = np.where(loo_lu_den > 0.0, loo_lu_num / np.maximum(loo_lu_den, 1.0), 0.0)

    # 可交易资格与严格因果唤醒掩码（rq1m turnover z>3.0 OR exact L2 cutoff arrival flow z>3.0，单股单日<=12）
    v_allow = v_day[:, m_all]
    l_allow = l_day[:, m_all]
    h_allow = h_day[:, m_all]
    a_allow = a_day[:, m_all]
    mu_allow = mu20_day[:, m_all]
    sd_allow = sd20_day[:, m_all]

    halted_allow = (l1_vol[:, None] <= 0.0) | (~np.isfinite(p_allow)) | (p_allow <= 0.0)
    valid_base = (
        (~halted_allow) & np.isfinite(p_allow) & (p_allow > 0.0)
        & np.isfinite(ld_col) & np.isfinite(lu_col) & (ld_col > 0.0) & (lu_col > ld_col)
    )
    is_lim_up = valid_base & (p_allow >= lu_col - LIMIT_EPS) & ((v_allow <= 0.0) | (l_allow >= lu_col - LIMIT_EPS))
    is_lim_dn = valid_base & (~is_lim_up) & (p_allow <= ld_col + LIMIT_EPS) & ((v_allow <= 0.0) | (h_allow <= ld_col + LIMIT_EPS))
    elig_allow = valid_base & (~is_lim_up) & (~is_lim_dn)

    traded_allow = np.isfinite(v_allow) & (v_allow > 0.0)
    to_z_allow = np.where(
        sd_allow > 1.0,
        (a_allow - np.maximum(mu_allow, 0.0)) / np.where(sd_allow > 1.0, sd_allow, 1.0),
        0.0,
    )
    l2_flow_z_allow = z_flow_day[:, _ALLOWED_L2_IDX]
    l2_wake_allow = _ALLOWED_EXACT_L2[None, :] & (l2_flow_z_allow > WAKEUP_Z_THRESHOLD)
    raw_wake_allow = (~_ALLOWED_IS_GRID[None, :]) & elig_allow & traded_allow & ((to_z_allow > WAKEUP_Z_THRESHOLD) | l2_wake_allow)
    # 严格按时间因果序截断单股单日最多 12 次唤醒
    wake_cum = np.cumsum(raw_wake_allow.astype(np.int16), axis=1)
    is_wake_allow = raw_wake_allow & (wake_cum <= MAX_WAKEUPS_PER_STOCK_DAY)
    sel_allow = elig_allow & (_ALLOWED_IS_GRID[None, :] | is_wake_allow)

    a_pos, s_pos = np.nonzero(sel_allow.T)
    if not len(a_pos):
        return {"00": dict(empty_b), "300": dict(empty_b)}

    n_hits = len(a_pos)
    m_hit = m_all[a_pos]
    is_wake_hit = is_wake_allow[s_pos, a_pos]

    # 按需仅对实际有命中的分钟计算 #16 行业前10%龙头(<=m-3事前锁定) 3m领涨差与 #11 路径秩交互
    leader_lead_hit = np.full(n_hits, np.nan, dtype=np.float64)
    path_rank_hit = np.zeros(n_hits, dtype=np.float64)
    ind_members_map = {int(uniq_ind[g_i]): np.flatnonzero(inv_ind == g_i) for g_i in range(n_ind)}
    sub_code_rank = np.argsort(np.argsort(np.asarray([tensors.codes[j] for j in c_sub.tolist()], dtype=object), kind="mergesort")).astype(np.int32)

    hit_a_changes = np.flatnonzero(a_pos[1:] != a_pos[:-1]) + 1 if n_hits > 1 else np.empty(0, dtype=np.intp)
    h_starts = np.r_[0, hit_a_changes]
    h_stops = np.r_[hit_a_changes, n_hits]

    for st_h, sp_h in zip(h_starts.tolist(), h_stops.tolist()):
        ai = int(a_pos[st_h])
        mi = int(m_all[ai])
        sp_slice = s_pos[st_h:sp_h]

        # 全市场当前分钟有效截面路径秩（保证 #11 唤醒与网格同口径）
        act_m = c_ok[:, mi]
        p_rk_full = np.full(n_sub, np.nan, dtype=np.float64)
        if int(act_m.sum()) >= 2:
            p_rk_full[act_m] = _centered_rank_1d(path_barra_allow[act_m, ai])
        path_rank_hit[st_h:sp_h] = p_rk_full[sp_slice]

        if mi not in SECTOR_LEADER_BLOCKED_MINUTES:
            cum_prev = 1e4 * (safe_p[:, mi - 3] / safe_pc[:, mi - 3] - 1.0)
            lead_diff_full, _ = compute_sector_top10pct_leader_lead_3m_loo(
                minute_idx=mi,
                cum_prev=cum_prev,
                r3_now=r3_240[:, mi],
                valid_prev_and_now=c_ok[:, mi - 3] & c_ok[:, mi],
                valid_now=c_ok[:, mi],
                ind_codes=ind_c,
                prior_amount=lag_a,
                code_rank=sub_code_rank,
                ind_members_map=ind_members_map,
            )
            leader_lead_hit[st_h:sp_h] = lead_diff_full[sp_slice]

    # 前缀和：成交额、成交量与 L2 累计
    cum_amt_240 = np.cumsum(a_day, axis=1)
    cum_vol_240 = np.cumsum(v_day, axis=1)
    cum_l2_ord = np.cumsum(l2_day[:, :, 0], axis=1)
    cum_l2_can = np.cumsum(l2_day[:, :, 2], axis=1)
    cum_l2_c1s = np.cumsum(l2_day[:, :, 3], axis=1)

    # 1) 组装原 42 维基座特征 (x_base42)
    base42 = np.zeros((n_hits, len(BASE_42_FEATURES)), dtype=np.float64)
    sp_h = safe_p[s_pos, m_hit]
    sop_h = safe_op[s_pos, m_hit]
    spc_h = safe_pc[s_pos, m_hit]
    r1_h = r1_allow[s_pos, a_pos]
    r3_h = r3_240[s_pos, m_hit]
    r5_h = r5_allow[s_pos, a_pos]
    r15_h = r15_240[s_pos, m_hit]

    base42[:, 0] = r1_h
    base42[:, 1] = r3_h
    base42[:, 2] = r5_h
    base42[:, 3] = r15_h
    base42[:, 4] = r_open_240[s_pos, m_hit]
    base42[:, 5] = r_gap_vec[s_pos]

    trd_h = traded_allow[s_pos, a_pos]
    h_h = h_allow[s_pos, a_pos]
    l_h = l_allow[s_pos, a_pos]
    v_h = v_allow[s_pos, a_pos]
    a_h = a_allow[s_pos, a_pos]
    mu_h = mu_allow[s_pos, a_pos]

    hl_h = np.where(trd_h & np.isfinite(h_h) & np.isfinite(l_h) & (h_h >= l_h), 1e4 * (h_h - l_h) / sp_h, 0.0)
    vwap_h = np.divide(a_h, np.maximum(v_h, 0.0), out=sp_h.copy(), where=trd_h)
    vdev_h = np.where(trd_h, 1e4 * (vwap_h / sp_h - 1.0), 0.0)
    to_ratio_h = a_h / (np.maximum(mu_h, 0.0) + 1.0)
    base42[:, 6] = np.clip(hl_h, 0.0, 2500.0)
    base42[:, 7] = np.clip(vdev_h, -1000.0, 1000.0)
    base42[:, 8] = np.clip(np.log1p(np.maximum(0.0, to_ratio_h)), 0.0, 10.0)

    lu_h = lu[s_pos]
    ld_h = ld[s_pos]
    dist_up_h = np.clip(np.where(has_lu[s_pos], 1e4 * (lu_h / sp_h - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn_h = np.clip(np.where(has_ld[s_pos], 1e4 * (sp_h / np.maximum(ld_h, 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    base42[:, 9] = dist_up_h
    base42[:, 10] = dist_dn_h

    # 期指 +5s 送达缓冲：m_hit == 0 (09:31:00) 严格置 0.0；m_hit >= 1 读 m_hit - 1 期指 bar
    has_fut_h = m_hit > 0
    p_h = p_pool[s_pos]
    if np.any(has_fut_h):
        fm = np.maximum(0, m_hit - 1)
        f1_day = tensors.fut_ret_1m_bp[day_i]
        f5_day = tensors.fut_ret_5m_bp[day_i]
        matched_f5 = np.where(p_h == 0, f5_day[0, fm], np.where(p_h == 1, f5_day[1, fm], f5_day[2, fm]))
        base42[:, 11] = np.where(has_fut_h, np.clip(f1_day[0, fm] - r1_h, -2000.0, 2000.0), 0.0)
        base42[:, 12] = np.where(has_fut_h, np.clip(f1_day[1, fm] - r1_h, -2000.0, 2000.0), 0.0)
        base42[:, 13] = np.where(has_fut_h, np.clip(f1_day[2, fm] - r1_h, -2000.0, 2000.0), 0.0)
        base42[:, 14] = np.where(has_fut_h, np.clip(matched_f5 - r5_h, -3000.0, 3000.0), 0.0)

    base42[:, 15] = peer_1m_allow[s_pos, a_pos]
    base42[:, 16] = peer_5m_allow[s_pos, a_pos]
    base42[:, 17] = is_cx[s_pos].astype(np.float64)
    base42[:, 18] = _ALLOWED_SIN[a_pos]
    base42[:, 19] = _ALLOWED_COS[a_pos]

    ge_935 = m_hit >= IDX_0935
    decay_h = np.where(ge_935, np.exp(-np.maximum(0.0, (m_hit - IDX_0935).astype(np.float64)) / MORNING_PRIOR_DECAY_TAU_MIN), 0.0)
    base42[:, 20] = pr_0935[s_pos] * decay_h

    k_h = _ALLOWED_L2_IDX[a_pos]
    dt_h = CUTOFF_DURATION_MIN[k_h]
    inc_ord_h = l2_day[s_pos, k_h, 0]
    inc_trd_h = l2_day[s_pos, k_h, 1]
    inc_can_h = l2_day[s_pos, k_h, 2]
    inc_c1s_h = l2_day[s_pos, k_h, 3]
    cum_ord_h = cum_l2_ord[s_pos, k_h]
    cum_can_h = cum_l2_can[s_pos, k_h]

    base42[:, 21] = inc_can_h / (inc_ord_h + 1.0)
    base42[:, 22] = inc_trd_h / (inc_ord_h + 1.0)
    base42[:, 23] = inc_c1s_h / (inc_can_h + 1.0)
    base42[:, 24] = inc_c1s_h / (inc_ord_h + 1.0)
    base42[:, 25] = cum_can_h / (cum_ord_h + 1.0)

    km1 = np.maximum(0, k_h - 1)
    prev_mins_h = np.maximum(_CUTOFF_PREV_MINS[k_h], 1.0)
    ge_k2 = k_h >= 2
    prev_can_rate_h = np.where(ge_k2, (cum_l2_can[s_pos, km1] - l2_day[s_pos, 0, 2]) / prev_mins_h, l2_day[s_pos, 0, 2] / 5.0)
    prev_c1s_rate_h = np.where(ge_k2, (cum_l2_c1s[s_pos, km1] - l2_day[s_pos, 0, 3]) / prev_mins_h, l2_day[s_pos, 0, 3] / 5.0)
    can_accel_h = np.clip((inc_can_h / dt_h) / (prev_can_rate_h + 1.0) - 1.0, -5.0, 25.0)
    c1s_accel_h = np.clip((inc_c1s_h / dt_h) / (prev_c1s_rate_h + 0.1) - 1.0, -5.0, 25.0)
    base42[:, 26] = can_accel_h
    base42[:, 27] = c1s_accel_h
    lag_a_h = lag_a[s_pos]
    base42[:, 28] = np.log1p(np.maximum(0.0, (inc_ord_h / dt_h) / (np.maximum(lag_a_h, 0.0) / 1e7 + 0.1)))
    base42[:, 29] = np.clip(to_z_allow[s_pos, a_pos], -5.0, 25.0)
    base42[:, 30] = is_wake_hit.astype(np.float64)
    base42[:, 31] = np.clip(cum_amt_240[s_pos, m_hit] / (np.maximum(lag_a_h, 0.0) + 1.0), 0.0, 10.0)

    rvol_h = np.abs(r1_h)
    ge4 = m_hit >= 4
    if np.any(ge4):
        sg4, mg4 = s_pos[ge4], m_hit[ge4]
        win5 = raw_r1_240[sg4[:, None], mg4[:, None] + np.arange(-4, 1, dtype=np.int32)[None, :]]
        rvol_h[ge4] = np.std(win5, axis=1)
    eq3 = m_hit == 3
    if np.any(eq3):
        rvol_h[eq3] = np.std(raw_r1_240[s_pos[eq3], :4], axis=1)
    eq2 = m_hit == 2
    if np.any(eq2):
        rvol_h[eq2] = np.std(raw_r1_240[s_pos[eq2], :3], axis=1)
    base42[:, 32] = np.clip(rvol_h, 0.0, 2000.0)
    base42[:, 33] = idio_1m_allow[s_pos, a_pos]
    base42[:, 34] = idio_5m_allow[s_pos, a_pos]
    base42[:, 35] = np.clip(np.nan_to_num(p1[s_pos], nan=0.0), -2500.0, 2500.0)
    base42[:, 36] = np.clip(np.nan_to_num(p5[s_pos], nan=0.0), -5000.0, 5000.0)
    base42[:, 37] = np.clip(np.nan_to_num(p5v[s_pos], nan=0.0), 0.0, 2500.0)
    base42[:, 38] = log_mcap[s_pos]
    base42[:, 39] = np.clip(np.exp(-np.maximum(0.0, dist_up_h) / 200.0) * can_accel_h, -25.0, 25.0)
    base42[:, 40] = np.clip(np.minimum(0.0, r1_h) * base42[:, 8], -5000.0, 0.0)
    hs_stage0_h = spread_table.lookup_minute_vec(is_cx[s_pos], p_h, m_hit)
    hs_eff_h = apply_tick_half_spread_floor(hs_stage0_h, sp_h)
    base42[:, 41] = np.clip(hs_eff_h, 0.0, 200.0)
    base42_f32 = np.nan_to_num(base42, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    # 2) 组装规格卡前 22 项多源正交候选原子特征 (x_alpha22，保留严格 NaN 因果掩码)
    alpha22 = np.full((n_hits, len(ALPHA_22_FEATURES)), np.nan, dtype=np.float64)
    c_hit = c_sub[s_pos]

    # #1..#4 G2 28 列（严格 < 09:35:00 硬置 NaN）
    alpha22[:, 0] = np.where(ge_935, tensors.g2_auction_imb[day_i, c_hit], np.nan)
    alpha22[:, 1] = np.where(ge_935, tensors.g2_auction_rev[day_i, c_hit], np.nan)
    alpha22[:, 2] = np.where(ge_935, tensors.g2_prev_closeauc[day_i, c_hit], np.nan)
    alpha22[:, 3] = np.where(ge_935, tensors.g2_tplusone_gainmass[day_i, c_hit], np.nan)

    # #5..#8 SZSE344 分侧微观投影（>=09:35）、20 日体质（<=T-1 全天含 09:31 可用）与当日惊喜（>=09:35）
    alpha22[:, 4] = np.where(ge_935, tensors.szse344_dir_taker[day_i, c_hit], np.nan)
    alpha22[:, 5] = np.where(ge_935, tensors.szse344_dir_cph[day_i, c_hit], np.nan)
    alpha22[:, 6] = tensors.szse344_trait20d[day_i, c_hit]
    alpha22[:, 7] = np.where(ge_935, tensors.szse344_surprise[day_i, c_hit], np.nan)

    # #9..#11 隔夜跳空 vs 开盘后路径 Barra 残差及秩交互
    alpha22[:, 8] = gap_barra_vec[s_pos]
    alpha22[:, 9] = path_barra_allow[s_pos, a_pos]
    g_rk_h = r_gap_rank[s_pos]
    alpha22[:, 10] = np.where(np.isfinite(g_rk_h) & np.isfinite(path_rank_hit), g_rk_h * (-path_rank_hit), np.nan)

    # #12..#15 88 截点 L2 增量比率 z20d 与乘同窗价格符号的扫撤不对称度
    zt2o_h = z_t2o_day[s_pos, k_h]
    zc2o_h = z_c2o_day[s_pos, k_h]
    zf1s_h = z_f1s_day[s_pos, k_h]
    alpha22[:, 11] = zt2o_h
    alpha22[:, 12] = zc2o_h
    alpha22[:, 13] = zf1s_h

    m_end_k = np.minimum(_L2_CUTOFF_END_MIN[k_h], m_hit)
    m_prev_k = _L2_CUTOFF_PREV_MIN[k_h]
    p_end_k = safe_p[s_pos, m_end_k]
    p_prev_k = np.where(k_h <= 1, sop_h, safe_p[s_pos, m_prev_k])
    win_ret_k_bp = np.clip(1e4 * (p_end_k / np.maximum(p_prev_k, 1e-6) - 1.0), -2000.0, 2000.0)
    alpha22[:, 14] = np.tanh(win_ret_k_bp / 20.0) * (zt2o_h - zc2o_h)

    # #16 行业前 10% 龙头 (<=m-3 事前锁定) 3m 领涨差；#17 LOO 行业涨停传染率
    alpha22[:, 15] = leader_lead_hit
    alpha22[:, 16] = contagion_loo_allow[s_pos, a_pos]

    # #18 期指 +5s 送达延迟 Beta 匹配 3m 领滞（09:31..09:34 严格置 0.0，>=09:35 读 m-1 期指 3m 收益）
    ge_935_fut = m_hit >= 4
    f3_day = tensors.fut_ret_3m_bp[day_i]
    fm3 = np.maximum(0, m_hit - 1)
    matched_f3 = np.where(p_h == 0, f3_day[0, fm3], np.where(p_h == 1, f3_day[1, fm3], f3_day[2, fm3]))
    beta_h = fut_beta[s_pos]
    alpha22[:, 17] = np.where(ge_935_fut, np.clip(beta_h * matched_f3 - r3_h, -2500.0, 2500.0), 0.0)

    # #19..#22 Tick 负担比、累计 VWAP 偏离、Amihud 冲击、14:35..14:50 尾盘流动性失衡
    g_pos_h = _MIN_TO_GRID_POS[m_hit]
    stock_vol_h = np.maximum(g18_vol_day[s_pos, g_pos_h], 3.0)
    alpha22[:, 18] = np.clip((50.0 / sp_h) / stock_vol_h, 0.0, 5.0)

    cum_a_h = cum_amt_240[s_pos, m_hit]
    cum_v_h = cum_vol_240[s_pos, m_hit]
    cum_vwap_h = np.divide(cum_a_h, cum_v_h, out=sp_h.copy(), where=cum_v_h > 0.0)
    alpha22[:, 19] = np.clip(1e4 * (sp_h / np.maximum(cum_vwap_h, 1e-6) - 1.0) / stock_vol_h, -10.0, 10.0)

    m_m15 = np.maximum(0, m_hit - 15)
    amt15_h = np.where(m_hit >= 15, cum_a_h - cum_amt_240[s_pos, m_m15], cum_a_h)
    ami_cur = np.abs(r15_h) / (amt15_h + 1e4)
    ami_base = np.maximum(base_ami_day[s_pos, m_hit], 0.0)
    ami_ratio = np.divide(ami_cur, ami_base, out=np.zeros_like(ami_cur), where=ami_base > 1e-12)
    alpha22[:, 20] = np.clip(np.sign(r15_h) * np.log1p(np.maximum(0.0, ami_ratio)), -10.0, 10.0)

    is_late_pm = m_hit >= IDX_1435
    if np.any(is_late_pm):
        lp_idx = np.flatnonzero(is_late_pm)
        slp, mlp = s_pos[lp_idx], m_hit[lp_idx]
        m_m5 = np.maximum(0, mlp - 5)
        amt5_lp = cum_amt_240[slp, mlp] - cum_amt_240[slp, m_m5]
        # 事前 20 日同 5 分钟成交额和
        p20_5_lp = np.sum(
            mu20_day[slp[:, None], np.maximum(0, mlp[:, None] - np.arange(0, 5, dtype=np.int32)[None, :])],
            axis=1,
        )
        lp_val = np.tanh(r5_h[lp_idx] / 30.0) * np.log1p(np.maximum(0.0, amt5_lp / (np.maximum(p20_5_lp, 0.0) + 1.0))) * (
            1.0 + np.clip(zt2o_h[lp_idx] - zc2o_h[lp_idx], -5.0, 5.0) * 0.2
        )
        alpha22[lp_idx, 21] = np.clip(lp_val, -15.0, 15.0)

    # 3) 组装后 4 项分侧波动/锁死 Hazard 特征 (#23..#26，高值 = 更高锁死风险)
    haz_buy = np.zeros((n_hits, len(HAZARD_NEW_4_FEATURES)), dtype=np.float64)
    haz_sell = np.zeros((n_hits, len(HAZARD_NEW_4_FEATURES)), dtype=np.float64)

    haz_buy[:, 0] = stock_vol_h
    haz_sell[:, 0] = stock_vol_h
    # #24 signed_dist_to_adverse_limit_vol_units：负的逆向板距/个股波动率（越逼近逆向板值越接近 0、越大 -> 锁死 AUC>0.8）
    haz_buy[:, 1] = np.clip(-dist_dn_h / stock_vol_h, -30.0, 2.0)
    haz_sell[:, 1] = np.clip(-dist_up_h / stock_vol_h, -30.0, 2.0)
    # #25 hazard_limit_chase_velocity_5m：5 分钟冲向逆向板速度 / 剩余板距
    haz_buy[:, 2] = np.clip(np.maximum(0.0, -r5_h) / np.maximum(dist_dn_h + 10.0, 10.0), 0.0, 20.0)
    haz_sell[:, 2] = np.clip(np.maximum(0.0, r5_h) / np.maximum(dist_up_h + 10.0, 10.0), 0.0, 20.0)
    # #26 hazard_l2_squeeze_signed_asymmetry：临板指数衰减 × 逆向 L2 挤兑撤单压力
    l2_press = 1.0 + np.maximum(0.0, zt2o_h) + np.maximum(0.0, zc2o_h) + np.maximum(0.0, can_accel_h) * 0.25
    haz_buy[:, 3] = np.clip(np.exp(-np.maximum(0.0, dist_dn_h) / 150.0) * l2_press * np.where(r5_h <= 0.0, 1.0, 0.25), 0.0, 30.0)
    haz_sell[:, 3] = np.clip(np.exp(-np.maximum(0.0, dist_up_h) / 150.0) * l2_press * np.where(r5_h >= 0.0, 1.0, 0.25), 0.0, 30.0)

    alpha22_f32 = np.where(np.isfinite(alpha22), alpha22, np.nan).astype(np.float32)
    haz_buy_f32 = np.nan_to_num(haz_buy, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    haz_sell_f32 = np.nan_to_num(haz_sell, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    cx_hit = is_cx[s_pos]
    out: dict[str, dict[str, np.ndarray]] = {}
    for b_str, b_sel in (("00", ~cx_hit), ("300", cx_hit)):
        if np.any(b_sel):
            out[b_str] = {
                "code_j": c_hit[b_sel].astype(np.int32, copy=False),
                "m_in": m_hit[b_sel].astype(np.int32, copy=False),
                "is_wake": is_wake_hit[b_sel].astype(bool, copy=False),
                "x_base42": base42_f32[b_sel],
                "x_alpha22": alpha22_f32[b_sel],
                "x_haz_buy": haz_buy_f32[b_sel],
                "x_haz_sell": haz_sell_f32[b_sel],
            }
        else:
            out[b_str] = dict(empty_b)
    return out


# =============================================================================
# 单日因果市场包与 3 代表日 × 6 截点 (09:31/09:35/10:35/13:50/14:45/14:50) 不变性自检
# =============================================================================

def build_day_causal_market_bundle_track_c(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_i: int,
    *,
    morning_prior_by_code: np.ndarray,
) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """组装轨道 C 全多源单日因果长表（严格纳秒 `available_at_ns`）：
    - `row_kind == 0`: `<= 09:30:00` 事前静态、开盘价、T-1 特征、`trait20d` 与 18 槽位事前波动率
    - `row_kind == 1`: 股票 `rq1m` 分钟线 (`available_at_ns = CLOCK_NS[m]`)
    - `row_kind == 2`: 88 截点 L2 增量与事前 z20d (`available_at_ns = CUTOFF_NS[k]`)
    - `row_kind == 3`: 期指 `IF/IC/IM` 1m 收益 (`available_at_ns = CLOCK_NS[m] + 5s`)
    - `row_kind == 4`: 当日 `09:35` SZSE344 分侧微观与早盘先验 (`available_at_ns = 09:35:00`)
    - `row_kind == 5`: 当日 `09:35` G2 28 列四组先验 (`available_at_ns = 09:35:00`)
    """
    d_str = tensors.days[day_i]
    code_sub, _ = tensors.szse344_by_day[d_str]
    n_sub = len(code_sub)
    is_cx = tensors.is_chinext[code_sub]
    p_pool = tensors.pool_idx[day_i, code_sub]
    local_s = np.arange(n_sub, dtype=np.int32)
    z_vec = np.zeros(n_sub, dtype=np.float64)
    t_pre = 9 * 3600 * SECOND
    t_0935 = int(CLOCK_NS[IDX_0935])

    parts: dict[str, list[np.ndarray]] = {k: [] for k in ("available_at_ns", "row_kind", "stock_idx", "sub_idx", "v0", "v1", "v2", "v3", "v4")}

    def _add(av, kd: int, si, mi, a0, a1, a2, a3, a4) -> None:
        n_k = len(si)
        parts["available_at_ns"].append(np.asarray(av, dtype=np.int64))
        parts["row_kind"].append(np.full(n_k, kd, dtype=np.int32))
        parts["stock_idx"].append(np.asarray(si, dtype=np.int32))
        parts["sub_idx"].append(np.asarray(mi, dtype=np.int32))
        parts["v0"].append(np.asarray(a0, dtype=np.float64))
        parts["v1"].append(np.asarray(a1, dtype=np.float64))
        parts["v2"].append(np.asarray(a2, dtype=np.float64))
        parts["v3"].append(np.asarray(a3, dtype=np.float64))
        parts["v4"].append(np.asarray(a4, dtype=np.float64))

    _add(np.full(n_sub, int(CLOCK_NS[0] - MINUTE), dtype=np.int64), 0, local_s, np.zeros(n_sub, dtype=np.int32),
         tensors.l1_open[day_i, code_sub], tensors.l1_prev_close[day_i, code_sub],
         tensors.l1_limit_up[day_i, code_sub], tensors.l1_limit_down[day_i, code_sub], is_cx.astype(np.float64))
    _add(np.full(n_sub, t_pre, dtype=np.int64), 0, local_s, np.ones(n_sub, dtype=np.int32),
         tensors.lag_amount[day_i, code_sub], tensors.lag_mcap[day_i, code_sub],
         tensors.ex_ante_fut_beta[day_i, code_sub], tensors.ind_code_idx[day_i, code_sub].astype(np.float64), p_pool.astype(np.float64))
    _add(np.full(n_sub, t_pre, dtype=np.int64), 0, local_s, np.full(n_sub, 2, dtype=np.int32),
         tensors.prev_1d_ret_bp[day_i, code_sub], tensors.prev_5d_ret_bp[day_i, code_sub],
         tensors.prev_5d_vol_bp[day_i, code_sub], np.nan_to_num(tensors.szse344_trait20d[day_i, code_sub], nan=0.0), z_vec)

    # 18 槽位事前个股波动率 (sub_idx = 300..317)
    g18_v = tensors.grid18_vol20_15m_bp[day_i, code_sub]
    _add(np.full(n_sub * N_GRID_SLOTS, t_pre, dtype=np.int64), 0,
         np.tile(local_s, N_GRID_SLOTS), np.repeat(np.arange(300, 300 + N_GRID_SLOTS, dtype=np.int32), n_sub),
         g18_v.T.reshape(-1), np.zeros(n_sub * N_GRID_SLOTS), np.zeros(n_sub * N_GRID_SLOTS),
         np.zeros(n_sub * N_GRID_SLOTS), np.zeros(n_sub * N_GRID_SLOTS))

    # 240 分钟事前均值/标准差/半价差/Amihud 基准 (sub_idx = 10..249)
    s_grid_240 = np.tile(local_s, 240)
    m_grid_240 = np.repeat(np.arange(240, dtype=np.int32), n_sub)
    sp_m = spread_table.minute_spread_bp[is_cx.astype(np.intp), p_pool.astype(np.intp), :].T.reshape(-1)
    _add(np.full(n_sub * 240, t_pre, dtype=np.int64), 0, s_grid_240, m_grid_240 + 10,
         tensors.mu20_amt_1m[day_i, code_sub].T.reshape(-1), tensors.sd20_amt_1m[day_i, code_sub].T.reshape(-1),
         sp_m, tensors.base20_amihud_15m[day_i, code_sub].T.reshape(-1), np.zeros(n_sub * 240))

    # row_kind == 1: 股票 rq1m 240 分钟线
    _add(np.repeat(CLOCK_NS, n_sub), 1, s_grid_240, m_grid_240,
         tensors.close_1m[day_i, code_sub].T.reshape(-1), tensors.low_1m[day_i, code_sub].T.reshape(-1),
         tensors.high_1m[day_i, code_sub].T.reshape(-1), tensors.vol_1m[day_i, code_sub].T.reshape(-1),
         tensors.amt_1m[day_i, code_sub].T.reshape(-1))

    # row_kind == 2: L2 88 截点增量与 z20d（available_at_ns == CUTOFF_NS[k]）
    l2_d = tensors.l2_inc[day_i, code_sub]
    s_grid_88 = np.tile(local_s, 88)
    k_grid_88 = np.repeat(np.arange(88, dtype=np.int32), n_sub)
    _add(np.repeat(CUTOFF_NS, n_sub), 2, s_grid_88, k_grid_88,
         l2_d[:, :, 0].T.reshape(-1), l2_d[:, :, 1].T.reshape(-1),
         l2_d[:, :, 2].T.reshape(-1), l2_d[:, :, 3].T.reshape(-1),
         tensors.l2_z_flow[day_i, code_sub].T.reshape(-1))
    _add(np.repeat(CUTOFF_NS, n_sub), 2, s_grid_88, k_grid_88 + 100,
         tensors.l2_z_t2o[day_i, code_sub].T.reshape(-1), tensors.l2_z_c2o[day_i, code_sub].T.reshape(-1),
         tensors.l2_z_f1s[day_i, code_sub].T.reshape(-1), np.zeros(n_sub * 88), np.zeros(n_sub * 88))

    # row_kind == 3: 期指 IF/IC/IM 1m 收益（available_at_ns == CLOCK_NS[m] + 5s）
    _add(np.repeat(CLOCK_NS + FUTURES_1M_DELIVERY_LAG_NS, 3), 3,
         np.tile(np.arange(3, dtype=np.int32), 240), np.repeat(np.arange(240, dtype=np.int32), 3),
         tensors.fut_ret_1m_bp[day_i].T.reshape(-1), tensors.fut_ret_3m_bp[day_i].T.reshape(-1),
         tensors.fut_ret_5m_bp[day_i].T.reshape(-1), np.zeros(720), np.zeros(720))

    # row_kind == 4: 当日 09:35 SZSE344 分侧先验与 09:35 净分（available_at_ns == 09:35:00）
    _add(np.full(n_sub, t_0935, dtype=np.int64), 4, local_s, np.zeros(n_sub, dtype=np.int32),
         np.nan_to_num(morning_prior_by_code[code_sub], nan=0.0),
         np.nan_to_num(tensors.szse344_dir_taker[day_i, code_sub], nan=0.0),
         np.nan_to_num(tensors.szse344_dir_cph[day_i, code_sub], nan=0.0),
         np.nan_to_num(tensors.szse344_surprise[day_i, code_sub], nan=0.0), z_vec)

    # row_kind == 5: 当日 09:35 G2 28 列四组先验（available_at_ns == 09:35:00）
    _add(np.full(n_sub, t_0935, dtype=np.int64), 5, local_s, np.zeros(n_sub, dtype=np.int32),
         np.nan_to_num(tensors.g2_auction_imb[day_i, code_sub], nan=0.0),
         np.nan_to_num(tensors.g2_auction_rev[day_i, code_sub], nan=0.0),
         np.nan_to_num(tensors.g2_prev_closeauc[day_i, code_sub], nan=0.0),
         np.nan_to_num(tensors.g2_tplusone_gainmass[day_i, code_sub], nan=0.0), z_vec)

    return {k: np.concatenate(v) for k, v in parts.items()}, code_sub


def extract_track_c_slot_features_from_causal_bundle(
    market_bundle: Mapping[str, np.ndarray],
    decision_at_ns: int,
    *,
    side: str = "sell",
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """严格仅从 `available_at_ns <= decision_at_ns` 的数据包构造单截点 `(base42, alpha22, haz4)` 全市场特征矩阵。"""
    avail_ns = np.asarray(market_bundle["available_at_ns"], dtype=np.int64)
    row_kind = np.asarray(market_bundle["row_kind"], dtype=np.int32)
    stock_idx = np.asarray(market_bundle["stock_idx"], dtype=np.int32)
    sub_idx = np.asarray(market_bundle["sub_idx"], dtype=np.int32)
    v0 = np.asarray(market_bundle["v0"], dtype=np.float64)
    v1 = np.asarray(market_bundle["v1"], dtype=np.float64)
    v2 = np.asarray(market_bundle["v2"], dtype=np.float64)
    v3 = np.asarray(market_bundle["v3"], dtype=np.float64)
    v4 = np.asarray(market_bundle["v4"], dtype=np.float64)

    keep = avail_ns <= int(decision_at_ns)
    rk, sk, mk = row_kind[keep], stock_idx[keep], sub_idx[keep]
    v0k, v1k, v2k, v3k, v4k = v0[keep], v1[keep], v2[keep], v3[keep], v4[keep]

    t0_mask = rk == 0
    n_s = int(np.max(sk[t0_mask])) + 1 if np.any(t0_mask) else 0
    if n_s == 0:
        raise ValueError("缺少事前 T-1 基础证券池记录")

    pos_m = int(np.searchsorted(CLOCK_NS, int(decision_at_ns), side="right")) - 1
    if pos_m < 0:
        raise ValueError("decision_at_ns 早于 09:31")
    m_in = min(pos_m, 239)

    l1_op = np.zeros(n_s); l1_pc = np.zeros(n_s); lu = np.zeros(n_s); ld = np.zeros(n_s); is_cx = np.zeros(n_s)
    lag_a = np.zeros(n_s); lag_m = np.zeros(n_s); fut_beta = np.ones(n_s); ind_c = np.zeros(n_s, dtype=np.int32); p_pool = np.full(n_s, POOL_TO_IDX["other"], dtype=np.int32)
    p1 = np.zeros(n_s); p5 = np.zeros(n_s); p5v = np.zeros(n_s); trait20d = np.zeros(n_s)
    g_pos = int(_MIN_TO_GRID_POS[m_in])
    stock_vol = np.full(n_s, 100.0)
    mu20_slot = np.zeros(n_s); sd20_slot = np.zeros(n_s); hs_stage0 = np.full(n_s, 8.0); base_ami = np.zeros(n_s)

    for code_m in (0, 1, 2, 10 + m_in, 300 + g_pos):
        sel = t0_mask & (mk == code_m)
        if not np.any(sel):
            continue
        si = sk[sel]
        if code_m == 0:
            l1_op[si], l1_pc[si], lu[si], ld[si], is_cx[si] = v0k[sel], v1k[sel], v2k[sel], v3k[sel], v4k[sel]
        elif code_m == 1:
            lag_a[si], lag_m[si], fut_beta[si] = v0k[sel], v1k[sel], v2k[sel]
            ind_c[si], p_pool[si] = np.round(v3k[sel]).astype(np.int32), np.round(v4k[sel]).astype(np.int32)
        elif code_m == 2:
            p1[si], p5[si], p5v[si], trait20d[si] = v0k[sel], v1k[sel], v2k[sel], v3k[sel]
        elif code_m == 10 + m_in:
            mu20_slot[si], sd20_slot[si], hs_stage0[si], base_ami[si] = v0k[sel], v1k[sel], v2k[sel], v3k[sel]
        else:
            stock_vol[si] = np.maximum(v0k[sel], 3.0)

    c_mat = np.full((n_s, m_in + 1), np.nan); l_mat = np.full((n_s, m_in + 1), np.nan); h_mat = np.full((n_s, m_in + 1), np.nan)
    v_mat = np.zeros((n_s, m_in + 1)); a_mat = np.zeros((n_s, m_in + 1))
    bar_sel = (rk == 1) & (mk >= 0) & (mk <= m_in)
    if np.any(bar_sel):
        bs, bm = sk[bar_sel], mk[bar_sel]
        c_mat[bs, bm], l_mat[bs, bm], h_mat[bs, bm], v_mat[bs, bm], a_mat[bs, bm] = v0k[bar_sel], v1k[bar_sel], v2k[bar_sel], v3k[bar_sel], v4k[bar_sel]

    k_l2 = int(MINUTE_TO_L2_IDX[m_in])
    l2_mat = np.zeros((n_s, k_l2 + 1, 4))
    z_flow_k = np.zeros(n_s); z_t2o_k = np.zeros(n_s); z_c2o_k = np.zeros(n_s); z_f1s_k = np.zeros(n_s)
    l2_s1 = (rk == 2) & (mk >= 0) & (mk <= k_l2)
    if np.any(l2_s1):
        ls, lm = sk[l2_s1], mk[l2_s1]
        l2_mat[ls, lm, 0], l2_mat[ls, lm, 1], l2_mat[ls, lm, 2], l2_mat[ls, lm, 3] = v0k[l2_s1], v1k[l2_s1], v2k[l2_s1], v3k[l2_s1]
        cur_f = l2_s1 & (mk == k_l2)
        if np.any(cur_f):
            z_flow_k[sk[cur_f]] = v4k[cur_f]
    l2_s2 = (rk == 2) & (mk == 100 + k_l2)
    if np.any(l2_s2):
        z_t2o_k[sk[l2_s2]], z_c2o_k[sk[l2_s2]], z_f1s_k[sk[l2_s2]] = v0k[l2_s2], v1k[l2_s2], v2k[l2_s2]

    # 期指 +5s 送达缓冲：仅取 available_at_ns <= decision_at_ns 的最新已送达 bar
    fut_r1 = np.zeros(3); fut_r3 = np.zeros(3); fut_r5 = np.zeros(3)
    fut_sel = rk == 3
    has_fut = bool(np.any(fut_sel))
    latest_fm = -1
    if has_fut:
        latest_fm = int(np.max(mk[fut_sel]))
        lat = fut_sel & (mk == latest_fm)
        for sym_i, r1v, r3v, r5v in zip(sk[lat], v0k[lat], v1k[lat], v2k[lat]):
            if 0 <= sym_i < 3:
                fut_r1[sym_i], fut_r3[sym_i], fut_r5[sym_i] = r1v, r3v, r5v

    # 当日 09:35 SZSE344 与 G2：若 decision_at_ns < 09:35:00，rk==4/5 已被物理截断，硬置 0.0 / NaN
    has_0935_sz = bool(np.any(rk == 4)) and (m_in >= IDX_0935)
    has_0935_g2 = bool(np.any(rk == 5)) and (m_in >= IDX_0935)
    pr_0935 = np.zeros(n_s)
    sz_taker = np.full(n_s, np.nan); sz_cph = np.full(n_s, np.nan); sz_surp = np.full(n_s, np.nan)
    g2_imb = np.full(n_s, np.nan); g2_rev = np.full(n_s, np.nan); g2_pca = np.full(n_s, np.nan); g2_t1 = np.full(n_s, np.nan)
    if has_0935_sz:
        sel4 = rk == 4
        pr_0935[sk[sel4]] = v0k[sel4]
        sz_taker[sk[sel4]], sz_cph[sk[sel4]], sz_surp[sk[sel4]] = v1k[sel4], v2k[sel4], v3k[sel4]
    if has_0935_g2:
        sel5 = rk == 5
        g2_imb[sk[sel5]], g2_rev[sk[sel5]], g2_pca[sk[sel5]], g2_t1[sk[sel5]] = v0k[sel5], v1k[sel5], v2k[sel5], v3k[sel5]

    c_ok = np.isfinite(c_mat) & (c_mat > 0.0)
    p_now = np.where(c_ok[:, m_in], c_mat[:, m_in], l1_op)
    safe_p = np.maximum(np.where(np.isfinite(p_now) & (p_now > 0.0), p_now, 1e-6), 1e-6)
    safe_op = np.maximum(np.where(np.isfinite(l1_op) & (l1_op > 0.0), l1_op, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_pc) & (l1_pc > 0.0), l1_pc, safe_op), 1e-6)

    def _ref(lag: int) -> np.ndarray:
        if m_in >= lag:
            cand = c_mat[:, m_in - lag]
            return np.maximum(np.where(np.isfinite(cand) & (cand > 0.0), cand, safe_op), 1e-6)
        return safe_op

    r1 = np.clip(1e4 * (safe_p / _ref(1) - 1.0), -2000.0, 2000.0)
    r3 = np.clip(1e4 * (safe_p / _ref(3) - 1.0), -2500.0, 2500.0)
    r5 = np.clip(1e4 * (safe_p / _ref(5) - 1.0), -3000.0, 3000.0)
    r15 = np.clip(1e4 * (safe_p / _ref(15) - 1.0), -3500.0, 3500.0)
    r_op = np.clip(1e4 * (safe_p / safe_op - 1.0), -3500.0, 3500.0)
    r_gap = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)

    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_m, nan=0.0), 0.0))
    peer_1m, idio_1m = barra_residualize_day(r1, log_mcap, ind_c)
    peer_5m, idio_5m = barra_residualize_day(r5, log_mcap, ind_c)
    _, path_barra = barra_residualize_day(r_op, log_mcap, ind_c)

    valid_open_931 = np.isfinite(l1_op) & (l1_op > 0.0) & np.isfinite(l1_pc) & (l1_pc > 0.0) & c_ok[:, 0]
    gap_barra = np.full(n_s, np.nan)
    if int(valid_open_931.sum()) >= 5:
        _, gb = barra_residualize_day(r_gap[valid_open_931], log_mcap[valid_open_931], ind_c[valid_open_931])
        gap_barra[valid_open_931] = np.clip(gb, -2500.0, 2500.0)

    base42 = np.zeros((n_s, len(BASE_42_FEATURES)), dtype=np.float64)
    base42[:, 0], base42[:, 1], base42[:, 2], base42[:, 3], base42[:, 4], base42[:, 5] = r1, r3, r5, r15, r_op, r_gap
    traded_now = np.isfinite(v_mat[:, m_in]) & (v_mat[:, m_in] > 0.0)
    h_t, l_t = h_mat[:, m_in], l_mat[:, m_in]
    v_t = np.maximum(np.nan_to_num(v_mat[:, m_in], nan=0.0), 0.0)
    a_t = np.maximum(np.nan_to_num(a_mat[:, m_in], nan=0.0), 0.0)
    hl_t = np.where(traded_now & np.isfinite(h_t) & np.isfinite(l_t) & (h_t >= l_t), 1e4 * (h_t - l_t) / safe_p, 0.0)
    vwap_t = np.divide(a_t, v_t, out=safe_p.copy(), where=traded_now & (v_t > 0.0))
    vdev_t = np.where(traded_now, 1e4 * (vwap_t / safe_p - 1.0), 0.0)
    base42[:, 6] = np.clip(hl_t, 0.0, 2500.0)
    base42[:, 7] = np.clip(vdev_t, -1000.0, 1000.0)
    to_z = np.where(sd20_slot > 1.0, (a_t - np.maximum(mu20_slot, 0.0)) / np.where(sd20_slot > 1.0, sd20_slot, 1.0), 0.0)
    has_lu = np.isfinite(lu) & (lu > 0.0)
    has_ld = np.isfinite(ld) & (ld > 0.0)
    dist_up = np.clip(np.where(has_lu, 1e4 * (lu / safe_p - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(ld, 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    base42[:, 8] = np.clip(np.log1p(np.maximum(0.0, a_t / (np.maximum(mu20_slot, 0.0) + 1.0))), 0.0, 10.0)
    base42[:, 9], base42[:, 10] = dist_up, dist_dn
    if has_fut and m_in > 0:
        matched_f5 = np.where(p_pool == 0, fut_r5[0], np.where(p_pool == 1, fut_r5[1], fut_r5[2]))
        base42[:, 11] = np.clip(fut_r1[0] - r1, -2000.0, 2000.0)
        base42[:, 12] = np.clip(fut_r1[1] - r1, -2000.0, 2000.0)
        base42[:, 13] = np.clip(fut_r1[2] - r1, -2000.0, 2000.0)
        base42[:, 14] = np.clip(matched_f5 - r5, -3000.0, 3000.0)
    base42[:, 15], base42[:, 16] = np.clip(peer_1m, -2000.0, 2000.0), np.clip(peer_5m, -3000.0, 3000.0)
    base42[:, 17] = is_cx
    base42[:, 18] = math.sin(2.0 * math.pi * m_in / 240.0)
    base42[:, 19] = math.cos(2.0 * math.pi * m_in / 240.0)
    base42[:, 20] = (pr_0935 * math.exp(-float(m_in - IDX_0935) / MORNING_PRIOR_DECAY_TAU_MIN)) if m_in >= IDX_0935 else 0.0

    dt_cur = float(CUTOFF_DURATION_MIN[k_l2])
    inc_ord, inc_trd, inc_can, inc_c1s = l2_mat[:, k_l2, 0], l2_mat[:, k_l2, 1], l2_mat[:, k_l2, 2], l2_mat[:, k_l2, 3]
    base42[:, 21] = inc_can / (inc_ord + 1.0)
    base42[:, 22] = inc_trd / (inc_ord + 1.0)
    base42[:, 23] = inc_c1s / (inc_can + 1.0)
    base42[:, 24] = inc_c1s / (inc_ord + 1.0)
    base42[:, 25] = np.sum(l2_mat[:, :, 2], axis=1) / (np.sum(l2_mat[:, :, 0], axis=1) + 1.0)
    prev_dur = max(float(np.sum(CUTOFF_DURATION_MIN[1:k_l2])), 1.0) if k_l2 >= 2 else 5.0
    prev_can = (np.sum(l2_mat[:, 1:k_l2, 2], axis=1) / prev_dur) if k_l2 >= 2 else (l2_mat[:, 0, 2] / 5.0)
    prev_c1s = (np.sum(l2_mat[:, 1:k_l2, 3], axis=1) / prev_dur) if k_l2 >= 2 else (l2_mat[:, 0, 3] / 5.0)
    can_accel = np.clip((inc_can / dt_cur) / (prev_can + 1.0) - 1.0, -5.0, 25.0)
    c1s_accel = np.clip((inc_c1s / dt_cur) / (prev_c1s + 0.1) - 1.0, -5.0, 25.0)
    base42[:, 26] = can_accel
    base42[:, 27] = c1s_accel
    base42[:, 28] = np.log1p(np.maximum(0.0, (inc_ord / dt_cur) / (np.maximum(lag_a, 0.0) / 1e7 + 0.1)))
    base42[:, 29] = np.clip(to_z, -5.0, 25.0)
    l2_wk = (z_flow_k > WAKEUP_Z_THRESHOLD) if bool(IS_EXACT_L2_CUTOFF_240[m_in]) else np.zeros(n_s, dtype=bool)
    base42[:, 30] = ((m_in not in GRID_18_SET) & traded_now & ((to_z > WAKEUP_Z_THRESHOLD) | l2_wk)).astype(np.float64)
    ca_now = np.sum(np.maximum(np.nan_to_num(a_mat, nan=0.0), 0.0), axis=1)
    base42[:, 31] = np.clip(ca_now / (np.maximum(lag_a, 0.0) + 1.0), 0.0, 10.0)
    if m_in >= 2:
        win_c = np.where(c_ok[:, max(0, m_in - 4):m_in + 1], c_mat[:, max(0, m_in - 4):m_in + 1], safe_op[:, None])
        win_prev = np.where(
            c_ok[:, max(0, m_in - 5):m_in],
            c_mat[:, max(0, m_in - 5):m_in],
            safe_op[:, None],
        ) if m_in >= 5 else np.hstack((safe_op[:, None], win_c[:, :-1]))
        base42[:, 32] = np.clip(np.std(1e4 * (win_c / np.maximum(win_prev, 1e-6) - 1.0), axis=1), 0.0, 2000.0)
    else:
        base42[:, 32] = np.clip(np.abs(r1), 0.0, 2000.0)
    base42[:, 33], base42[:, 34] = np.clip(idio_1m, -2000.0, 2000.0), np.clip(idio_5m, -3000.0, 3000.0)
    base42[:, 35], base42[:, 36], base42[:, 37], base42[:, 38] = p1, p5, p5v, log_mcap
    base42[:, 39] = np.clip(np.exp(-np.maximum(0.0, dist_up) / 200.0) * can_accel, -25.0, 25.0)
    base42[:, 40] = np.clip(np.minimum(0.0, r1) * base42[:, 8], -5000.0, 0.0)
    base42[:, 41] = np.clip(apply_tick_half_spread_floor(hs_stage0, safe_p), 0.0, 200.0)

    alpha22 = np.full((n_s, len(ALPHA_22_FEATURES)), np.nan, dtype=np.float64)
    alpha22[:, 0], alpha22[:, 1], alpha22[:, 2], alpha22[:, 3] = g2_imb, g2_rev, g2_pca, g2_t1
    alpha22[:, 4], alpha22[:, 5], alpha22[:, 6], alpha22[:, 7] = sz_taker, sz_cph, trait20d, sz_surp
    alpha22[:, 8] = gap_barra
    alpha22[:, 9] = np.clip(path_barra, -3500.0, 3500.0)
    rk_g = _centered_rank_1d(gap_barra)
    rk_p = _centered_rank_1d(alpha22[:, 9])
    alpha22[:, 10] = np.where(np.isfinite(rk_g) & np.isfinite(rk_p), rk_g * (-rk_p), np.nan)
    alpha22[:, 11], alpha22[:, 12], alpha22[:, 13] = z_t2o_k, z_c2o_k, z_f1s_k
    m_end_k = min(int(_L2_CUTOFF_END_MIN[k_l2]), m_in)
    m_prev_k = int(_L2_CUTOFF_PREV_MIN[k_l2])
    p_ek = np.where(c_ok[:, m_end_k], c_mat[:, m_end_k], safe_op)
    p_pk = safe_op if k_l2 <= 1 else np.where(c_ok[:, m_prev_k], c_mat[:, m_prev_k], safe_op)
    alpha22[:, 14] = np.tanh(np.clip(1e4 * (p_ek / np.maximum(p_pk, 1e-6) - 1.0), -2000.0, 2000.0) / 20.0) * (z_t2o_k - z_c2o_k)

    # #16 <=m-3 行业前10%龙头 3m 领涨差 & #17 LOO 行业涨停传染率
    uniq_i, inv_i = np.unique(ind_c, return_inverse=True)
    is_lu_m = (c_ok[:, m_in] & has_lu & (c_mat[:, m_in] >= lu - LIMIT_EPS)).astype(np.float64)
    act_m_f = c_ok[:, m_in].astype(np.float64)
    lu_sum_i = np.bincount(inv_i, weights=is_lu_m, minlength=len(uniq_i))
    act_sum_i = np.bincount(inv_i, weights=act_m_f, minlength=len(uniq_i))
    loo_den = act_sum_i[inv_i] - act_m_f
    alpha22[:, 16] = np.where(loo_den > 0.0, (lu_sum_i[inv_i] - is_lu_m) / np.maximum(loo_den, 1.0), 0.0)

    if m_in not in SECTOR_LEADER_BLOCKED_MINUTES:
        cum_prev = 1e4 * (np.where(c_ok[:, m_in - 3], c_mat[:, m_in - 3], safe_op) / safe_pc - 1.0)
        lead_diff, _ = compute_sector_top10pct_leader_lead_3m_loo(
            minute_idx=m_in,
            cum_prev=cum_prev,
            r3_now=r3,
            valid_prev_and_now=c_ok[:, m_in - 3] & c_ok[:, m_in],
            valid_now=c_ok[:, m_in],
            ind_codes=ind_c,
            prior_amount=lag_a,
            code_rank=np.arange(n_s, dtype=np.int32),
        )
        alpha22[:, 15] = lead_diff

    # #18 期指 +5s 延迟 Beta 匹配 3m 领滞 (m_in >= 4 且 latest_fm >= 3)
    if has_fut and m_in >= 4 and latest_fm >= 3:
        matched_f3 = np.where(p_pool == 0, fut_r3[0], np.where(p_pool == 1, fut_r3[1], fut_r3[2]))
        alpha22[:, 17] = np.clip(fut_beta * matched_f3 - r3, -2500.0, 2500.0)
    else:
        alpha22[:, 17] = 0.0

    alpha22[:, 18] = np.clip((50.0 / safe_p) / stock_vol, 0.0, 5.0)
    ca = np.sum(np.maximum(np.nan_to_num(a_mat, nan=0.0), 0.0), axis=1)
    cv = np.sum(np.maximum(np.nan_to_num(v_mat, nan=0.0), 0.0), axis=1)
    cvwap = np.divide(ca, cv, out=safe_p.copy(), where=cv > 0.0)
    alpha22[:, 19] = np.clip(1e4 * (safe_p / np.maximum(cvwap, 1e-6) - 1.0) / stock_vol, -10.0, 10.0)
    amt15 = np.sum(np.maximum(np.nan_to_num(a_mat[:, max(0, m_in - 14):m_in + 1], nan=0.0), 0.0), axis=1)
    ami_num = np.abs(r15) / (amt15 + 1e4)
    ami_r = np.divide(ami_num, base_ami, out=np.zeros_like(ami_num), where=base_ami > 1e-12)
    alpha22[:, 20] = np.clip(np.sign(r15) * np.log1p(np.maximum(0.0, ami_r)), -10.0, 10.0)
    if m_in >= IDX_1435:
        amt5 = np.sum(np.maximum(np.nan_to_num(a_mat[:, max(0, m_in - 4):m_in + 1], nan=0.0), 0.0), axis=1)
        alpha22[:, 21] = np.clip(np.tanh(r5 / 30.0) * np.log1p(amt5 / (np.maximum(mu20_slot * 5.0, 0.0) + 1.0)) * (1.0 + np.clip(z_t2o_k - z_c2o_k, -5.0, 5.0) * 0.2), -15.0, 15.0)

    haz4 = np.zeros((n_s, len(HAZARD_NEW_4_FEATURES)), dtype=np.float64)
    haz4[:, 0] = stock_vol
    l2_press = 1.0 + np.maximum(0.0, z_t2o_k) + np.maximum(0.0, z_c2o_k) + np.maximum(0.0, can_accel) * 0.25
    if side == "buy":
        haz4[:, 1] = np.clip(-dist_dn / stock_vol, -30.0, 2.0)
        haz4[:, 2] = np.clip(np.maximum(0.0, -r5) / np.maximum(dist_dn + 10.0, 10.0), 0.0, 20.0)
        haz4[:, 3] = np.clip(np.exp(-np.maximum(0.0, dist_dn) / 150.0) * l2_press * np.where(r5 <= 0.0, 1.0, 0.25), 0.0, 30.0)
    else:
        haz4[:, 1] = np.clip(-dist_up / stock_vol, -30.0, 2.0)
        haz4[:, 2] = np.clip(np.maximum(0.0, r5) / np.maximum(dist_up + 10.0, 10.0), 0.0, 20.0)
        haz4[:, 3] = np.clip(np.exp(-np.maximum(0.0, dist_up) / 150.0) * l2_press * np.where(r5 >= 0.0, 1.0, 0.25), 0.0, 30.0)

    return np.nan_to_num(base42, nan=0.0, posinf=0.0, neginf=0.0), alpha22, np.nan_to_num(haz4, nan=0.0, posinf=0.0, neginf=0.0)


def run_three_day_causal_invariance_suite_track_c(
    tensors: LoadedTrackCMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    pilot_days: Sequence[str] = PILOT,
) -> dict[str, Any]:
    """在 3 个分层代表日跨早盘 (`09:31/09:35`)、盘中 (`10:35/13:50`) 与新增尾盘 (`14:45/14:50`)
    上运行冻结 `eval_kernel.assert_causal_invariance` 未来截断差 == 0、扰动差 == 0 与 1-tick 投毒负控自检，
    并显式断言 `09:31` 零当日 SZSE344/G2 与零期指泄漏。
    """
    day_to_i = {d: i for i, d in enumerate(tensors.days)}
    rng = np.random.default_rng(20261223)
    dim_tot = len(BASE_42_FEATURES) + len(ALPHA_22_FEATURES) + len(HAZARD_NEW_4_FEATURES)
    w_vec = rng.standard_normal(dim_tot) / math.sqrt(dim_tot)
    w_vec[11:15] = 0.5
    w_vec[20] = 0.75
    w_vec[len(BASE_42_FEATURES):len(BASE_42_FEATURES) + 8] = 0.6
    w_vec[len(BASE_42_FEATURES) + 17] = 0.5
    synth_prior = np.linspace(-25.0, 25.0, len(tensors.codes), dtype=np.float64)

    def _check_day(d: str) -> tuple[str, dict[str, Any], dict[str, bool]]:
        if d not in day_to_i:
            raise ValueError(f"代表日 {d} 不在已加载日历中")
        d_i = day_to_i[d]
        bundle, _ = build_day_causal_market_bundle_track_c(tensors, spread_table, d_i, morning_prior_by_code=synth_prior)

        def _pred(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            b42, a22, h4 = extract_track_c_slot_features_from_causal_bundle(data, cut_ns, side="sell")
            feat = np.hstack((b42, np.nan_to_num(a22, nan=0.0, posinf=0.0, neginf=0.0), h4))
            return feat @ w_vec

        # 显式断言 09:31:00 零当日 SZSE344/G2 与零期指泄漏
        b42_931, a22_931, _ = extract_track_c_slot_features_from_causal_bundle(bundle, int(CLOCK_NS[IDX_0931]), side="sell")
        sz_g2_masked = bool(np.all(np.isnan(a22_931[:, list(TODAY_0935_ONLY_ALPHA_INDICES)])))
        fut_931_zero = bool(np.all(b42_931[:, 11:15] == 0.0) and np.all(a22_931[:, FUT_LEAD_3M_ALPHA_IDX] == 0.0))
        prior_931_zero = bool(np.all(b42_931[:, 20] == 0.0))
        if not (sz_g2_masked and fut_931_zero and prior_931_zero):
            raise CausalLeakageError(
                f"{d} 09:31 早盘因果断言失败: sz_g2_masked={sz_g2_masked}, fut_931_zero={fut_931_zero}, prior_931_zero={prior_931_zero}"
            )

        cut_receipts: dict[str, Any] = {}
        for cut_lbl in CAUSAL_CHECK_CUTOFFS:
            cut_ns = int(CLOCK_NS[LABEL_TO_MIN_IDX[cut_lbl]])
            cut_receipts[cut_lbl] = assert_causal_invariance(
                _pred, bundle, cut_ns,
                time_col="available_at_ns",
                value_cols=("v0", "v1", "v2", "v3", "v4"),
            )
        return d, cut_receipts, {
            "at_0931_today_szse344_and_g2_hard_masked": sz_g2_masked,
            "at_0931_futures_strictly_zero": fut_931_zero,
            "at_0931_morning_prior_strictly_zero": prior_931_zero,
        }

    checks_by_day: dict[str, Any] = {}
    early_mask_by_day: dict[str, Any] = {}
    if len(pilot_days) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(pilot_days))) as pool:
            day_outs = list(pool.map(_check_day, pilot_days))
    else:
        day_outs = [_check_day(d) for d in pilot_days]

    for d, cut_rec, em_rec in day_outs:
        checks_by_day[d] = cut_rec
        early_mask_by_day[d] = em_rec

    proof = {
        "schema": "t0fp.track_c_xshe.causal_invariance_proof.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": max(pilot_days),
        "representative_days": list(pilot_days),
        "checked_cutoffs": list(CAUSAL_CHECK_CUTOFFS),
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "early_0931_mask_assertions": early_mask_by_day,
        "multiclock_checks": checks_by_day,
        "all_passed": True,
    }
    assert_zero_security_codes(proof)
    return proof


# =============================================================================
# Part 3: 分体制 PAVA、概率守恒 Hazard、折内严格因果准入 + Ridge + 浅树残差融合、
#         独立 308 日 FactorScreenLedger 与双锚并行评估主管道
# =============================================================================

# 22 项方向性 Alpha 候选特征到 4 组严格嵌套激活掩码的映射：
# g0: 全部允许分钟 (m >= 0)
# g1: m >= 3 (#16 行业龙头 3m 领涨差)
# g2: m >= 4 == IDX_0935 (#1..#6/#8 当日 G2/SZSE344 与 #18 期指 +5s 3m 领滞)
# g3: m >= 214 == IDX_1435 (#22 尾盘 14:35..14:50 流动性失衡)
ALPHA_22_MASK_GROUP: tuple[int, ...] = tuple(
    2 if c in TODAY_0935_ONLY_ALPHA_INDICES or c == FUT_LEAD_3M_ALPHA_IDX
    else (1 if c == SECTOR_LEADER_3M_ALPHA_IDX else (3 if c == LATE_PM_1435_ALPHA_IDX else 0))
    for c in range(len(ALPHA_22_FEATURES))
)
MASK_GROUP_MIN_MINUTE: tuple[int, ...] = (0, 3, IDX_0935, IDX_1435)
N_MASK_GROUPS = len(MASK_GROUP_MIN_MINUTE)


def _fit_binned_pava_curve(
    x_tr: np.ndarray,
    y_tr: np.ndarray,
    *,
    n_bins: int = 50,
    clamp_unit: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """在严格事前已成熟样本 `(x_tr, y_tr)` 上拟合分位分箱单调非降 PAVA 曲线。

    返回 `(edges, x_knots, y_knots, step_lookup)`：
    - `step_lookup[np.searchsorted(edges, x, side='right')]` 在训练集上保持精确均值守恒 (`~1e-15`)；
    - `np.interp(x, x_knots, y_knots)` 提供连续平滑单调插值。
    """
    x = np.asarray(x_tr, dtype=np.float64)
    y = np.asarray(y_tr, dtype=np.float64)
    ok = np.isfinite(x) & np.isfinite(y)
    x = x[ok]
    y = y[ok]
    n = len(x)
    if n == 0:
        z = np.array([0.0], dtype=np.float64)
        return np.empty(0, dtype=np.float64), z, z, z
    mean_y = float(np.mean(y))
    if clamp_unit:
        mean_y = float(np.clip(mean_y, 0.0, 1.0))
    if n < 5 or float(np.max(x) - np.min(x)) <= 1e-12:
        xm = np.array([float(np.mean(x))], dtype=np.float64)
        ym = np.array([mean_y], dtype=np.float64)
        return np.empty(0, dtype=np.float64), xm, ym, ym

    eff_bins = min(int(n_bins), max(2, n // 25))
    q_grid = np.linspace(0.0, 1.0, eff_bins + 1)
    edges = np.unique(np.quantile(x, q_grid)[1:-1])
    n_slots = len(edges) + 1
    b_id = np.searchsorted(edges, x, side="right")
    cnt = np.bincount(b_id, minlength=n_slots).astype(np.float64)
    y_sum = np.bincount(b_id, weights=y, minlength=n_slots)
    x_sum = np.bincount(b_id, weights=x, minlength=n_slots)

    non_empty = np.flatnonzero(cnt > 0.0)
    y_means = y_sum[non_empty] / cnt[non_empty]
    x_means = x_sum[non_empty] / cnt[non_empty]
    y_iso = pava_nondecreasing(y_means, cnt[non_empty])
    if clamp_unit:
        y_iso = np.clip(y_iso, 0.0, 1.0)

    # 填充极罕见空分箱使 step_lookup 覆盖全部 n_slots 下标
    step_lookup = np.empty(n_slots, dtype=np.float64)
    step_lookup[non_empty] = y_iso
    if len(non_empty) < n_slots:
        empty_pos = np.flatnonzero(cnt == 0.0)
        ins = np.clip(np.searchsorted(non_empty, empty_pos, side="left"), 0, len(non_empty) - 1)
        step_lookup[empty_pos] = y_iso[ins]

    return edges, x_means, y_iso, step_lookup


def _eval_binned_pava_step(edges: np.ndarray, step_lookup: np.ndarray, x_eval: np.ndarray) -> np.ndarray:
    if len(edges) == 0:
        return np.full(len(x_eval), float(step_lookup[0]), dtype=np.float64)
    idx = np.clip(np.searchsorted(edges, x_eval, side="right"), 0, len(step_lookup) - 1)
    return step_lookup[idx]


def _eval_binned_pava_interp(x_knots: np.ndarray, y_knots: np.ndarray, x_eval: np.ndarray) -> np.ndarray:
    if len(x_knots) <= 1:
        return np.full(len(x_eval), float(y_knots[0]), dtype=np.float64)
    return np.interp(x_eval, x_knots, y_knots)


def calibrate_split_regime_pava_z(
    dates: np.ndarray,
    is_wake: np.ndarray,
    raw_z_pred: np.ndarray,
    std_y_base: np.ndarray,
    *,
    fold_index: CleanLabelFoldIndex,
    blocks: Sequence[Sequence[tuple[str, slice]]],
    n_bins: int = 60,
    min_regime_rows: int = 50,
) -> tuple[np.ndarray, dict[str, int]]:
    """`grid` 与 `wake` 分两条独立单调 PAVA 曲线在无量纲标准化标签 `z_y` 上严格因果在线校准。

    每折 `first_day_k` 仅读取 `date < first_day_k` 且 `maturity_date < first_day_k` 的历史折外预测，
    并在边界日应用 `CleanLabelFoldIndex` 的 `ov_std` 覆写，严禁混池校准或读未来样本。
    """
    n = len(dates)
    cal_z = np.full(n, np.nan, dtype=np.float64)
    w_arr = np.asarray(is_wake, dtype=bool)
    raw = np.asarray(raw_z_pred, dtype=np.float64)
    y_all = np.asarray(std_y_base, dtype=np.float64)

    diag = {
        "grid_pava_fits": 0,
        "wake_pava_fits": 0,
        "wake_fallback_to_grid_folds": 0,
        "raw_passthrough_folds": 0,
    }

    for block in blocks:
        first_day = block[0][0]
        if first_day < OOF:
            continue
        va_start = int(block[0][1].start)
        va_stop = int(block[-1][1].stop)
        va_raw = raw[va_start:va_stop]
        if not np.any(np.isfinite(va_raw)):
            continue

        pe, excl, ov_r, _, ov_std = fold_index.matured_train_overrides(first_day)
        if pe <= 0:
            cal_z[va_start:va_stop] = va_raw
            diag["raw_passthrough_folds"] += 1
            continue

        valid = np.isfinite(raw[:pe]) & np.isfinite(y_all[:pe])
        if len(excl):
            valid[excl] = False

        y_pre = y_all[:pe].copy()
        if len(ov_r):
            y_pre[ov_r] = ov_std
        np.clip(y_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP, out=y_pre)

        g_tr = valid & (~w_arr[:pe])
        w_tr = valid & w_arr[:pe]
        n_g = int(np.sum(g_tr))
        n_w = int(np.sum(w_tr))

        va_is_w = w_arr[va_start:va_stop]
        out_blk = va_raw.copy()

        g_curve: tuple[np.ndarray, np.ndarray] | None = None
        if n_g >= min_regime_rows:
            _, gx, gy, _ = _fit_binned_pava_curve(raw[:pe][g_tr], y_pre[g_tr], n_bins=n_bins, clamp_unit=False)
            g_curve = (gx, gy)
            diag["grid_pava_fits"] += 1
            va_g = (~va_is_w) & np.isfinite(va_raw)
            if np.any(va_g):
                out_blk[va_g] = _eval_binned_pava_interp(gx, gy, va_raw[va_g])
        else:
            diag["raw_passthrough_folds"] += 1

        va_w = va_is_w & np.isfinite(va_raw)
        if np.any(va_w):
            if n_w >= min_regime_rows:
                _, wx, wy, _ = _fit_binned_pava_curve(raw[:pe][w_tr], y_pre[w_tr], n_bins=n_bins, clamp_unit=False)
                out_blk[va_w] = _eval_binned_pava_interp(wx, wy, va_raw[va_w])
                diag["wake_pava_fits"] += 1
            elif g_curve is not None:
                out_blk[va_w] = _eval_binned_pava_interp(g_curve[0], g_curve[1], va_raw[va_w])
                diag["wake_fallback_to_grid_folds"] += 1

        cal_z[va_start:va_stop] = out_blk

    return cal_z, diag


# =============================================================================
# 无类权重 L2-Logistic (Newton-IRLS) + 内部子折 PAVA 涨跌停锁死 Hazard 校准
# =============================================================================

def _sigmoid_safe(z: np.ndarray) -> np.ndarray:
    zc = np.clip(z, -35.0, 35.0)
    return 1.0 / (1.0 + np.exp(-zc))


def _fit_l2_logistic_irls(
    x_std: np.ndarray,
    y_bin: np.ndarray,
    *,
    l2_reg: float = 10.0,
    max_iter: int = 16,
    tol: float = 1e-5,
    init_b0: float | None = None,
    init_w: np.ndarray | None = None,
    skip_range: tuple[int, int] | None = None,
    chunk_size: int = 250_000,
) -> tuple[float, np.ndarray]:
    """分块无类权重 (`class_weight=None`) L2-Logistic 精确 Newton-IRLS 求解器（支持 `skip_range` 零拷贝子折留出，截距不惩罚保证概率守恒）。"""
    n, p = x_std.shape
    y = np.asarray(y_bin, dtype=np.float64)
    if skip_range is None:
        spans = [(0, n)]
    else:
        s0, s1 = int(skip_range[0]), int(skip_range[1])
        spans = [(a, b) for a, b in ((0, s0), (s1, n)) if b > a]

    if init_b0 is None or init_w is None:
        n_eff = sum(b - a for a, b in spans)
        y_sum = sum(float(np.sum(y[a:b])) for a, b in spans)
        p_bar = float(np.clip(y_sum / max(1, n_eff), 1e-6, 1.0 - 1e-6))
        b0 = math.log(p_bar / (1.0 - p_bar))
        w = np.zeros(p, dtype=np.float64)
    else:
        b0 = float(init_b0)
        w = np.asarray(init_w, dtype=np.float64).copy()

    def _eval_loss_grad_hess(cur_b0: float, cur_w: np.ndarray, need_gh: bool = True):
        loss = 0.5 * float(l2_reg) * float(np.dot(cur_w, cur_w))
        grad = np.zeros(p + 1, dtype=np.float64) if need_gh else None
        hess = np.zeros((p + 1, p + 1), dtype=np.float64) if need_gh else None
        for seg_a, seg_b in spans:
            for st in range(seg_a, seg_b, chunk_size):
                sp = min(seg_b, st + chunk_size)
                xc = x_std[st:sp].astype(np.float64, copy=False)
                yc = y[st:sp]
                eta = cur_b0 + xc @ cur_w
                loss += float(np.sum(np.logaddexp(0.0, eta) - yc * eta))
                if need_gh:
                    pr = _sigmoid_safe(eta)
                    diff = pr - yc
                    wt = np.maximum(pr * (1.0 - pr), 1e-9)
                    grad[0] += float(np.sum(diff))
                    grad[1:] += xc.T @ diff
                    hess[0, 0] += float(np.sum(wt))
                    wx = xc * wt[:, None]
                    s_wx = np.sum(wx, axis=0)
                    hess[0, 1:] += s_wx
                    hess[1:, 0] += s_wx
                    hess[1:, 1:] += xc.T @ wx
        if need_gh:
            grad[1:] += float(l2_reg) * cur_w
            hess[1:, 1:] += (float(l2_reg) + 1e-6) * np.eye(p, dtype=np.float64)
            hess[0, 0] += 1e-6
        return loss, grad, hess

    cur_loss, grad, hess = _eval_loss_grad_hess(b0, w, need_gh=True)
    for _ in range(max_iter):
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            step, *_ = np.linalg.lstsq(hess, grad, rcond=1e-10)
        max_step = float(np.max(np.abs(step)))
        if max_step < tol:
            break
        alpha = 1.0
        accepted = False
        for _ls in range(8):
            cand_b0 = b0 - alpha * float(step[0])
            cand_w = w - alpha * step[1:]
            cand_loss, _, _ = _eval_loss_grad_hess(cand_b0, cand_w, need_gh=False)
            if cand_loss <= cur_loss + 1e-9:
                b0, w, cur_loss = cand_b0, cand_w, cand_loss
                accepted = True
                break
            alpha *= 0.5
        if not accepted:
            break
        if alpha * max_step < tol:
            break
        cur_loss, grad, hess = _eval_loss_grad_hess(b0, w, need_gh=True)

    return float(b0), w


def _standardize_haz_matrix_f32(
    x_raw: np.ndarray,
    mean_tr: np.ndarray,
    sd_tr: np.ndarray,
    *,
    chunk_size: int = 250_000,
) -> np.ndarray:
    n, p = x_raw.shape
    out = np.empty((n, p), dtype=np.float32)
    inv_sd = (1.0 / sd_tr).astype(np.float64)
    for st in range(0, n, chunk_size):
        sp = min(n, st + chunk_size)
        xc = (x_raw[st:sp].astype(np.float64, copy=False) - mean_tr) * inv_sd
        np.nan_to_num(xc, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        np.clip(xc, -10.0, 10.0, out=xc)
        out[st:sp] = xc.astype(np.float32)
    return out


def _predict_l2_logistic_logit_std(
    x_std: np.ndarray,
    b0: float,
    w: np.ndarray,
    *,
    chunk_size: int = 250_000,
) -> np.ndarray:
    n = x_std.shape[0]
    out = np.empty(n, dtype=np.float64)
    for st in range(0, n, chunk_size):
        sp = min(n, st + chunk_size)
        out[st:sp] = b0 + x_std[st:sp].astype(np.float64, copy=False) @ w
    return out


def _binary_auc_fast(scores: np.ndarray, labels: np.ndarray) -> float | None:
    y = np.asarray(labels, dtype=bool)
    n_pos = int(np.sum(y))
    n_neg = len(y) - n_pos
    if n_pos == 0 or n_neg == 0:
        return None
    ranks = rankdata(np.asarray(scores, dtype=np.float64), method="average")
    sum_pos = float(np.sum(ranks[y]))
    return float((sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def _ece_10bin(probs: np.ndarray, labels: np.ndarray, n_bins: int = 10) -> float:
    p = np.clip(np.asarray(probs, dtype=np.float64), 0.0, 1.0)
    y = np.asarray(labels, dtype=np.float64)
    n = len(p)
    if n == 0:
        return 0.0
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        m = (p >= lo) & (p <= hi if i == n_bins - 1 else p < hi)
        cnt = int(np.sum(m))
        if cnt > 0:
            ece += (cnt / n) * abs(float(np.mean(p[m])) - float(np.mean(y[m])))
    return float(ece)


def fit_predict_hazard_fold_causal(
    x_haz: np.ndarray,
    f5_deferred: np.ndarray,
    gross_clean_bp: np.ndarray,
    *,
    fold_index: CleanLabelFoldIndex,
    blocks: Sequence[Sequence[tuple[str, slice]]],
    oof_mask: np.ndarray,
    l2_reg: float = 10.0,
    n_subfolds: int = 3,
    n_bins: int = 40,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """按月滚动严格因果无类权重 (`class_weight=None`) L2-Logistic + 内部子折 PAVA 锁死概率校准器：

    1) 每折 `first_day_k` 仅用 `date < first_day_k` 且 `maturity_date < first_day_k` 的成熟样本；
    2) 在 `< first_day_k` 内部按时间切成 `K` 个连续子块产生全训练集内部折外 logit，拟合单调 PAVA 校准映射，
       严格保证训练集概率守恒误差 `< 0.002`（无 class_weight 膨胀失真）；
    3) 分 `(board, side)` 统计同折成熟 `f5_deferred` 条件尾损 `max(150.0 bp, E[-gross_clean_bp | f5_deferred])`。
    """
    n, p = x_haz.shape
    f5_b = np.asarray(f5_deferred, dtype=bool)
    gross = np.asarray(gross_clean_bp, dtype=np.float64)
    p_lock_out = np.zeros(n, dtype=np.float64)
    cond_loss_out = np.full(n, HAZARD_COND_LOSS_FLOOR_BP, dtype=np.float64)

    fold_records: list[dict[str, Any]] = []
    max_inner_err = 0.0
    max_full_err = 0.0

    for block in blocks:
        first_day = block[0][0]
        # 仅在 OOF 折 (>= 2024-07-01) 上执行锁死概率预测与审计，跳过未使用的预热折（0-ULP 等价）
        if first_day < OOF:
            continue
        va_start = int(block[0][1].start)
        va_stop = int(block[-1][1].stop)

        pe, excl, _, _, _ = fold_index.matured_train_overrides(first_day)
        if pe < 30:
            p_lock_out[va_start:va_stop] = 0.0
            cond_loss_out[va_start:va_stop] = HAZARD_COND_LOSS_FLOOR_BP
            continue

        if len(excl):
            keep = np.ones(pe, dtype=bool)
            keep[excl] = False
            tr_idx = np.flatnonzero(keep)
            del keep
        else:
            tr_idx = np.arange(pe, dtype=np.intp)

        n_tr = len(tr_idx)
        y_tr = f5_b[tr_idx].astype(np.float64)
        n_pos = int(np.sum(y_tr))
        emp_rate = float(n_pos) / float(n_tr) if n_tr > 0 else 0.0

        # 严格事前成熟 F5 条件尾损下界 150 bp
        if n_pos >= 10:
            f5_rows = tr_idx[f5_b[tr_idx]]
            raw_loss = float(np.mean(-gross[f5_rows]))
        elif n_pos > 0:
            f5_rows = tr_idx[f5_b[tr_idx]]
            raw_loss = (n_pos * float(np.mean(-gross[f5_rows])) + 5.0 * HAZARD_COND_LOSS_FLOOR_BP) / (n_pos + 5.0)
        else:
            raw_loss = HAZARD_COND_LOSS_FLOOR_BP
        cond_loss = max(HAZARD_COND_LOSS_FLOOR_BP, raw_loss if math.isfinite(raw_loss) else HAZARD_COND_LOSS_FLOOR_BP)
        cond_loss_out[va_start:va_stop] = cond_loss

        if n_pos < 10 or (n_tr - n_pos) < 10:
            p_lock_out[va_start:va_stop] = emp_rate
            fold_records.append({
                "first_day": first_day,
                "n_train": n_tr,
                "n_f5_train": n_pos,
                "train_empirical_rate": emp_rate,
                "train_inner_oof_cal_mean": emp_rate,
                "train_full_cal_mean": emp_rate,
                "train_inner_prob_conservation_err": 0.0,
                "train_full_prob_conservation_err": 0.0,
                "cond_loss_bp": cond_loss,
                "constant_fallback": True,
            })
            continue

        # 按折严格事前一次性标准化（单次遍历，后续全部 Newton 迭代零重复标准化）
        x_tr_view = x_haz[:pe] if len(excl) == 0 else x_haz[tr_idx]
        s_sum = np.zeros(p, dtype=np.float64)
        s_sq = np.zeros(p, dtype=np.float64)
        chunk = 250_000
        for st in range(0, n_tr, chunk):
            xc = np.nan_to_num(x_tr_view[st:min(n_tr, st + chunk)].astype(np.float64, copy=False), nan=0.0, posinf=0.0, neginf=0.0)
            s_sum += np.sum(xc, axis=0)
            s_sq += np.sum(xc * xc, axis=0)
        mu_tr = s_sum / float(n_tr)
        var_tr = np.maximum(0.0, s_sq / float(n_tr) - mu_tr * mu_tr)
        sd_tr = np.where(var_tr > 1e-12, np.sqrt(var_tr), 1.0)
        x_tr_std = _standardize_haz_matrix_f32(x_tr_view, mu_tr, sd_tr)
        x_va_std = _standardize_haz_matrix_f32(x_haz[va_start:va_stop], mu_tr, sd_tr)

        # 内部时间连续 K 块交叉折外 logit（全部严格 < first_day，暖启动加速收敛）
        k_sub = min(int(n_subfolds), max(2, n_tr // 200))
        edges_sub = np.linspace(0, n_tr, k_sub + 1, dtype=np.intp)
        eta_inner_oof = np.empty(n_tr, dtype=np.float64)
        all_pos_ok = True
        sub_b0s: list[float] = []
        sub_ws: list[np.ndarray] = []
        for j in range(k_sub):
            s0, s1 = int(edges_sub[j]), int(edges_sub[j + 1])
            n_oth = n_tr - (s1 - s0)
            pos_oth = n_pos - int(np.sum(y_tr[s0:s1]))
            if pos_oth < 3 or pos_oth > n_oth - 3:
                all_pos_ok = False
                break
            b0_j, w_j = _fit_l2_logistic_irls(
                x_tr_std, y_tr, l2_reg=l2_reg,
                skip_range=(s0, s1),
                init_b0=(sub_b0s[-1] if sub_b0s else None),
                init_w=(sub_ws[-1] if sub_ws else None),
            )
            sub_b0s.append(b0_j)
            sub_ws.append(w_j)
            eta_inner_oof[s0:s1] = _predict_l2_logistic_logit_std(x_tr_std[s0:s1], b0_j, w_j)

        warm_b0 = float(np.mean(sub_b0s)) if sub_b0s else None
        warm_w = np.mean(sub_ws, axis=0) if sub_ws else None
        b0_full, w_full = _fit_l2_logistic_irls(x_tr_std, y_tr, l2_reg=l2_reg, init_b0=warm_b0, init_w=warm_w)
        eta_tr_full = _predict_l2_logistic_logit_std(x_tr_std, b0_full, w_full)
        eta_va = _predict_l2_logistic_logit_std(x_va_std, b0_full, w_full)
        del x_tr_std, x_va_std

        cal_src = eta_inner_oof if all_pos_ok else eta_tr_full
        p_edges, _, _, p_step = _fit_binned_pava_curve(cal_src, y_tr, n_bins=n_bins, clamp_unit=True)
        p_cal_inner = _eval_binned_pava_step(p_edges, p_step, cal_src)
        p_cal_full = _eval_binned_pava_step(p_edges, p_step, eta_tr_full)
        inner_err = abs(float(np.mean(p_cal_inner)) - emp_rate)
        full_err = abs(float(np.mean(p_cal_full)) - emp_rate)
        if full_err >= HAZARD_MAX_PROB_CONSERVATION_ERR:
            p_edges, _, _, p_step = _fit_binned_pava_curve(eta_tr_full, y_tr, n_bins=n_bins, clamp_unit=True)
            p_cal_full = _eval_binned_pava_step(p_edges, p_step, eta_tr_full)
            full_err = abs(float(np.mean(p_cal_full)) - emp_rate)

        p_lock_va = np.clip(_eval_binned_pava_step(p_edges, p_step, eta_va), 0.0, 1.0)
        p_lock_out[va_start:va_stop] = p_lock_va

        max_inner_err = max(max_inner_err, inner_err)
        max_full_err = max(max_full_err, full_err)
        fold_records.append({
            "first_day": first_day,
            "n_train": n_tr,
            "n_f5_train": n_pos,
            "train_empirical_rate": emp_rate,
            "train_inner_oof_cal_mean": float(np.mean(p_cal_inner)),
            "train_full_cal_mean": float(np.mean(p_cal_full)),
            "train_inner_prob_conservation_err": inner_err,
            "train_full_prob_conservation_err": full_err,
            "cond_loss_bp": cond_loss,
            "constant_fallback": False,
        })

    if max(max_inner_err, max_full_err) >= HAZARD_MAX_PROB_CONSERVATION_ERR:
        raise RuntimeError(
            f"Hazard 训练集概率守恒误差超限: inner={max_inner_err:.6f}, full={max_full_err:.6f} >= {HAZARD_MAX_PROB_CONSERVATION_ERR}"
        )

    oof_sel = np.asarray(oof_mask, dtype=bool)
    p_oof = p_lock_out[oof_sel]
    y_oof = f5_b[oof_sel]
    y_oof_f = y_oof.astype(np.float64)
    emp_oof = float(np.mean(y_oof_f)) if len(y_oof_f) else 0.0
    pred_oof = float(np.mean(p_oof)) if len(p_oof) else 0.0
    brier = float(np.mean((p_oof - y_oof_f) ** 2)) if len(p_oof) else 0.0
    ece = _ece_10bin(p_oof, y_oof_f)
    auc = _binary_auc_fast(p_oof, y_oof)
    if len(p_oof) >= 10 and emp_oof > 0.0:
        k10 = max(1, len(p_oof) // 10)
        top10 = np.argpartition(p_oof, len(p_oof) - k10)[len(p_oof) - k10:]
        top_lift: float | None = float(np.mean(y_oof_f[top10]) / emp_oof)
    else:
        top_lift = None

    audit = {
        "class_weight": None,
        "l2_reg": float(l2_reg),
        "n_subfolds": int(n_subfolds),
        "n_oof_rows": int(len(p_oof)),
        "n_oof_f5_locked": int(np.sum(y_oof)),
        "oof_empirical_lock_rate": emp_oof,
        "oof_predicted_mean_p_lock": pred_oof,
        "oof_prob_conservation_gap": abs(pred_oof - emp_oof),
        "max_train_inner_prob_conservation_err": max_inner_err,
        "max_train_full_prob_conservation_err": max_full_err,
        "train_prob_conservation_passed": bool(max(max_inner_err, max_full_err) < HAZARD_MAX_PROB_CONSERVATION_ERR),
        "oof_brier_score": brier,
        "oof_ece_10bin": ece,
        "oof_auc": auc,
        "oof_top_decile_lift": top_lift,
        "mean_cond_loss_bp": float(np.mean(cond_loss_out[oof_sel])) if np.any(oof_sel) else HAZARD_COND_LOSS_FLOOR_BP,
        "min_cond_loss_bp": float(np.min(cond_loss_out[oof_sel])) if np.any(oof_sel) else HAZARD_COND_LOSS_FLOOR_BP,
        "oof_fold_count": len(fold_records),
        "oof_folds": fold_records,
    }
    return p_lock_out, cond_loss_out, audit


def _hazard_shm_worker(task: tuple[Any, ...]) -> tuple[str, str, str, np.ndarray, np.ndarray, dict[str, Any]]:
    arm_tag, h_key, side, n_rows, n_cols, shm_x_name, shm_f5_name, shm_gross_name, t_idx, n_targets, oof_idx, fold_specs, l2_reg = task
    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        x_haz = _open(shm_x_name, (n_rows, n_cols), np.float32)
        f5_b = _open(shm_f5_name, (n_targets, n_rows), np.bool_)[t_idx]
        gross = _open(shm_gross_name, (n_targets, n_rows), np.float64)[t_idx]

        class _StaticFoldProxy:
            def __init__(self, spec_map: Mapping[str, tuple[int, np.ndarray]]):
                self._m = spec_map
            def matured_train_overrides(self, fd: str):
                pe, excl = self._m[fd]
                e_i = np.empty(0, dtype=np.int32)
                e_f = np.empty(0, dtype=np.float64)
                return pe, excl, e_i, e_f, e_f

        spec_map = {fd: (pe, excl) for fd, _vs, _ve, pe, excl in fold_specs}
        blocks = [[(fd, slice(vs, ve))] for fd, vs, ve, _pe, _excl in fold_specs]
        oof_mask = np.zeros(n_rows, dtype=bool)
        oof_mask[oof_idx] = True

        with _single_thread_blas_ctx():
            p_lk, cl, aud = fit_predict_hazard_fold_causal(
                x_haz, f5_b, gross,
                fold_index=_StaticFoldProxy(spec_map),  # type: ignore[arg-type]
                blocks=blocks, oof_mask=oof_mask, l2_reg=l2_reg,
            )
        return arm_tag, h_key, side, p_lk[oof_idx].copy(), cl[oof_idx].copy(), aud
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass
        gc.collect()
        _malloc_trim()


def _fit_board_hazards_shm_parallel(
    *,
    x_haz_c0: np.ndarray,
    x_haz_c1_buy: np.ndarray,
    x_haz_c1_sell: np.ndarray,
    targets_b: Mapping[str, _CompactCleanLabel],
    fold_idx_b: Mapping[str, CleanLabelFoldIndex],
    b_blocks: Sequence[Sequence[tuple[str, slice]]],
    b_oof_idx: np.ndarray,
    b_oof_mask: np.ndarray,
    executor: ProcessPoolExecutor | None,
    l2_reg: float = 10.0,
) -> tuple[
    dict[tuple[str, str, str], np.ndarray],
    dict[tuple[str, str, str], np.ndarray],
    dict[tuple[str, str, str], dict[str, Any]],
]:
    """经 16 进程 SharedMemory 并行完成单板全部 20 项 (arm, horizon, side) 无类权重 L2-Logistic + PAVA Hazard 校准。"""
    p_oof_map: dict[tuple[str, str, str], np.ndarray] = {}
    cl_oof_map: dict[tuple[str, str, str], np.ndarray] = {}
    aud_map: dict[tuple[str, str, str], dict[str, Any]] = {}

    jobs = [(h_key, s) for h_key in HORIZON_KEYS for s in SIDES]
    if executor is None or os.name != "posix":
        for h_key, s in jobs:
            tk = f"{h_key}__{s}"
            lbl = targets_b[tk]
            fi = fold_idx_b[tk]
            p0, c0, a0 = fit_predict_hazard_fold_causal(x_haz_c0, lbl.f5_deferred, lbl.gross_clean_bp, fold_index=fi, blocks=b_blocks, oof_mask=b_oof_mask, l2_reg=l2_reg)
            xh1 = x_haz_c1_buy if s == "buy" else x_haz_c1_sell
            p1, c1, a1 = fit_predict_hazard_fold_causal(xh1, lbl.f5_deferred, lbl.gross_clean_bp, fold_index=fi, blocks=b_blocks, oof_mask=b_oof_mask, l2_reg=l2_reg)
            p_oof_map[("c0", h_key, s)], cl_oof_map[("c0", h_key, s)], aud_map[("c0", h_key, s)] = p0[b_oof_idx], c0[b_oof_idx], a0
            p_oof_map[("c1", h_key, s)], cl_oof_map[("c1", h_key, s)], aud_map[("c1", h_key, s)] = p1[b_oof_idx], c1[b_oof_idx], a1
        return p_oof_map, cl_oof_map, aud_map

    n_rows = x_haz_c0.shape[0]
    n_targets = len(jobs)
    shms: list[shared_memory.SharedMemory] = []

    def _put(arr: np.ndarray) -> shared_memory.SharedMemory:
        src = np.ascontiguousarray(arr)
        s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
        shms.append(s)
        np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
        return s

    try:
        shm_x0 = _put(x_haz_c0)
        shm_x1b = _put(x_haz_c1_buy)
        shm_x1s = _put(x_haz_c1_sell)
        shm_f5 = shared_memory.SharedMemory(create=True, size=max(1, n_targets * n_rows))
        shms.append(shm_f5)
        f5_view = np.ndarray((n_targets, n_rows), dtype=np.bool_, buffer=shm_f5.buf)
        shm_gr = shared_memory.SharedMemory(create=True, size=max(1, n_targets * n_rows * 8))
        shms.append(shm_gr)
        gr_view = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_gr.buf)

        oof_blocks = [blk for blk in b_blocks if blk[0][0] >= OOF]
        tasks: list[tuple[Any, ...]] = []
        for t_i, (h_key, s) in enumerate(jobs):
            tk = f"{h_key}__{s}"
            lbl = targets_b[tk]
            fi = fold_idx_b[tk]
            f5_view[t_i] = lbl.f5_deferred
            gr_view[t_i] = lbl.gross_clean_bp
            fspecs = []
            for blk in oof_blocks:
                fd = blk[0][0]
                pe, excl, _, _, _ = fi.matured_train_overrides(fd)
                fspecs.append((fd, int(blk[0][1].start), int(blk[-1][1].stop), pe, excl))
            tasks.append(("c1", h_key, s, n_rows, x_haz_c1_buy.shape[1], (shm_x1b.name if s == "buy" else shm_x1s.name), shm_f5.name, shm_gr.name, t_i, n_targets, b_oof_idx, fspecs, l2_reg))
            tasks.append(("c0", h_key, s, n_rows, x_haz_c0.shape[1], shm_x0.name, shm_f5.name, shm_gr.name, t_i, n_targets, b_oof_idx, fspecs, l2_reg))

        max_in_flight = 8 if n_rows > 2_000_000 else min(16, len(tasks))
        in_flight_h = set()
        it_h = iter(tasks)
        for _ in range(min(max_in_flight, len(tasks))):
            in_flight_h.add(executor.submit(_hazard_shm_worker, next(it_h)))
        while in_flight_h:
            done_f = next(as_completed(in_flight_h))
            in_flight_h.remove(done_f)
            arm_t, hk, sd, po, co, au = done_f.result()
            p_oof_map[(arm_t, hk, sd)] = po
            cl_oof_map[(arm_t, hk, sd)] = co
            aud_map[(arm_t, hk, sd)] = au
            try:
                in_flight_h.add(executor.submit(_hazard_shm_worker, next(it_h)))
            except StopIteration:
                pass
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass
            try:
                s.unlink()
            except Exception:
                pass
    return p_oof_map, cl_oof_map, aud_map


# =============================================================================
# 严格折内事前正交 BH-FDR 准入 + 嵌套子折 Ridge 先行 + 浅树残差加法融合 (Arm C0 & C1)
# =============================================================================

def _ranks_stats_shm_chunk_worker(task: tuple[Any, ...]) -> list[tuple[int, int, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    day_items, n_rows, n_b, n_f, n_targets, shm_names = task
    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        if "x_all" in shm_names:
            x_all_v = _open(shm_names["x_all"], (n_rows, n_b + n_f), np.float32)
            x_b = x_all_v[:, :n_b]
            x_f = x_all_v[:, n_b:]
        else:
            x_b = _open(shm_names["xb"], (n_rows, n_b), np.float32)
            x_f = _open(shm_names["xf"], (n_rows, n_f), np.float32)
        buck = _open(shm_names["buck"], (n_rows,), np.int16)
        m_in = _open(shm_names["m_in"], (n_rows,), np.int16)
        y_all = _open(shm_names["y_all"], (n_targets, n_rows), np.float64)
        b_out = _open(shm_names["br"], (n_rows, n_b), np.float32)
        f_out = _open(shm_names["fr"], (n_rows, n_f), np.float32)

        results = []
        with _single_thread_blas_ctx():
            for dc, st, sp in day_items:
                m_d = sp - st
                if m_d == 0:
                    continue
                buck_d = buck[st:sp]
                ord_b = np.argsort(buck_d, kind="stable")
                bs = buck_d[ord_b]
                ch = np.flatnonzero(bs[1:] != bs[:-1]) + 1 if m_d > 1 else np.empty(0, dtype=np.intp)
                b_sts, b_sps = np.r_[0, ch], np.r_[ch, m_d]
                sec_idx = [ord_b[int(a):int(b)] for a, b in zip(b_sts.tolist(), b_sps.tolist())]

                br_d = centered_uniform_ranks_by_sections(x_b[st:sp], sec_idx, out_dtype=np.float32)
                fr_d = centered_uniform_ranks_by_sections(x_f[st:sp], sec_idx, out_dtype=np.float32)
                b_out[st:sp] = br_d
                f_out[st:sp] = fr_d

                m_in_d = m_in[st:sp]
                br64 = br_d.astype(np.float64)
                fr64 = fr_d.astype(np.float64)
                y_d_all = np.clip(y_all[:, st:sp], -STD_LABEL_CLIP, STD_LABEL_CLIP)

                dn = np.zeros(N_MASK_GROUPS, dtype=np.int64)
                sbb = np.zeros((N_MASK_GROUPS, n_b, n_b), dtype=np.float64)
                sbf = np.zeros((N_MASK_GROUPS, n_b, n_f), dtype=np.float64)
                sff = np.zeros((N_MASK_GROUPS, n_f, n_f), dtype=np.float64)
                sb = np.zeros((N_MASK_GROUPS, n_b), dtype=np.float64)
                sf = np.zeros((N_MASK_GROUPS, n_f), dtype=np.float64)
                vby = np.zeros((n_targets, N_MASK_GROUPS, n_b), dtype=np.float64)
                vfy = np.zeros((n_targets, N_MASK_GROUPS, n_f), dtype=np.float64)
                yy = np.zeros((n_targets, N_MASK_GROUPS), dtype=np.float64)
                vbry = np.zeros((n_targets, N_MASK_GROUPS, n_b), dtype=np.float64)
                vfry = np.zeros((n_targets, N_MASK_GROUPS, n_f), dtype=np.float64)

                for g_id, min_m in enumerate(MASK_GROUP_MIN_MINUTE):
                    if min_m == 0:
                        bg, fg, yg_all = br64, fr64, y_d_all
                    else:
                        mk = m_in_d >= min_m
                        if not np.any(mk):
                            continue
                        bg, fg, yg_all = br64[mk], fr64[mk], y_d_all[:, mk]
                    ng = len(bg)
                    dn[g_id] = ng
                    sbb[g_id] = bg.T @ bg
                    sbf[g_id] = bg.T @ fg
                    sff[g_id] = fg.T @ fg
                    sb[g_id] = np.sum(bg, axis=0)
                    sf[g_id] = np.sum(fg, axis=0)
                    for ti in range(n_targets):
                        yg = yg_all[ti]
                        vby[ti, g_id] = bg.T @ yg
                        vfy[ti, g_id] = fg.T @ yg
                        yy[ti, g_id] = float(np.dot(yg, yg))
                        if ng >= 10:
                            ry = rankdata(yg, method="average")
                            sy = float(np.std(ry))
                            if sy > 1e-12:
                                ry_z = (ry - float(np.mean(ry))) / sy
                                vbry[ti, g_id] = bg.T @ ry_z
                                vfry[ti, g_id] = fg.T @ ry_z
                results.append((dc, dn, sbb, sbf, sff, sb, sf, vby, vfy, yy, vbry, vfry))
        return results
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass
        gc.collect()
        _malloc_trim()


def _compute_board_ranks_and_daily_sufficient_stats(
    *,
    x_base42: np.ndarray,
    x_alpha22: np.ndarray,
    day_idx: np.ndarray,
    bucket_id: np.ndarray,
    m_in: np.ndarray,
    y_targets_mat: np.ndarray,  # (n_targets, N) float64
    n_days: int,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray], np.ndarray]:
    """一次遍历计算全板 `(date, bucket)` 中心化均匀秩 `B_ranks (N, 42)` / `F_ranks (N, 22)`，
    与按 4 组严格嵌套激活掩码聚合的每日充分统计量（POSIX 下经 16 进程 SharedMemory 绕过 GIL 并行计算）。
    """
    n_rows = len(day_idx)
    n_b = x_base42.shape[1]
    n_f = x_alpha22.shape[1]
    n_targets = y_targets_mat.shape[0]

    d_changes = np.flatnonzero(day_idx[1:] != day_idx[:-1]) + 1 if n_rows > 1 else np.empty(0, dtype=np.intp)
    d_starts = np.r_[0, d_changes]
    d_stops = np.r_[d_changes, n_rows]
    d_codes = day_idx[d_starts]
    day_ranges = [(int(dc), int(st), int(sp)) for dc, st, sp in zip(d_codes.tolist(), d_starts.tolist(), d_stops.tolist())]
    day_range_map = {dc: (st, sp) for dc, st, sp in day_ranges}
    day_bounds = np.zeros((n_days, 2), dtype=np.int64)
    cur_pos = 0
    for dc in range(n_days):
        if dc in day_range_map:
            st_d, sp_d = day_range_map[dc]
            day_bounds[dc, 0] = st_d
            day_bounds[dc, 1] = sp_d
            cur_pos = sp_d
        else:
            day_bounds[dc, 0] = cur_pos
            day_bounds[dc, 1] = cur_pos

    day_n = np.zeros((N_MASK_GROUPS, n_days), dtype=np.int64)
    day_s_bb = np.zeros((N_MASK_GROUPS, n_days, n_b, n_b), dtype=np.float64)
    day_s_bf = np.zeros((N_MASK_GROUPS, n_days, n_b, n_f), dtype=np.float64)
    day_s_ff = np.zeros((N_MASK_GROUPS, n_days, n_f, n_f), dtype=np.float64)
    day_sum_b = np.zeros((N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
    day_sum_f = np.zeros((N_MASK_GROUPS, n_days, n_f), dtype=np.float64)

    day_v_by = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
    day_v_fy = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_f), dtype=np.float64)
    day_yy = np.zeros((n_targets, N_MASK_GROUPS, n_days), dtype=np.float64)
    day_v_bry = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
    day_v_fry = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_f), dtype=np.float64)

    if executor is not None and os.name == "posix" and len(day_ranges) >= 8:
        shms: list[shared_memory.SharedMemory] = []

        def _put(arr: np.ndarray) -> shared_memory.SharedMemory:
            src = np.ascontiguousarray(arr)
            s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
            shms.append(s)
            np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
            return s

        try:
            s_xb = _put(x_base42)
            s_xf = _put(x_alpha22)
            s_bk = _put(bucket_id.astype(np.int16, copy=False))
            s_mi = _put(m_in.astype(np.int16, copy=False))
            s_y = _put(y_targets_mat)
            s_br = shared_memory.SharedMemory(create=True, size=max(1, n_rows * n_b * 4))
            shms.append(s_br)
            s_fr = shared_memory.SharedMemory(create=True, size=max(1, n_rows * n_f * 4))
            shms.append(s_fr)
            shm_names = {
                "xb": s_xb.name, "xf": s_xf.name, "buck": s_bk.name,
                "m_in": s_mi.name, "y_all": s_y.name, "br": s_br.name, "fr": s_fr.name,
            }
            n_chunks = min(16, len(day_ranges))
            chunks = [day_ranges[i::n_chunks] for i in range(n_chunks)]
            futs = [
                executor.submit(_ranks_stats_shm_chunk_worker, (chk, n_rows, n_b, n_f, n_targets, shm_names))
                for chk in chunks if chk
            ]
            for fut in as_completed(futs):
                for dc, dn, sbb, sbf, sff, sb, sf, vby, vfy, yy, vbry, vfry in fut.result():
                    day_n[:, dc] = dn
                    day_s_bb[:, dc] = sbb
                    day_s_bf[:, dc] = sbf
                    day_s_ff[:, dc] = sff
                    day_sum_b[:, dc] = sb
                    day_sum_f[:, dc] = sf
                    day_v_by[:, :, dc] = vby
                    day_v_fy[:, :, dc] = vfy
                    day_yy[:, :, dc] = yy
                    day_v_bry[:, :, dc] = vbry
                    day_v_fry[:, :, dc] = vfry
            b_ranks = np.ndarray((n_rows, n_b), dtype=np.float32, buffer=s_br.buf).copy()
            f_ranks = np.ndarray((n_rows, n_f), dtype=np.float32, buffer=s_fr.buf).copy()
        finally:
            for s in shms:
                try:
                    s.close()
                except Exception:
                    pass
                try:
                    s.unlink()
                except Exception:
                    pass
    else:
        b_ranks = np.zeros((n_rows, n_b), dtype=np.float32)
        f_ranks = np.zeros((n_rows, n_f), dtype=np.float32)

        def _proc_day_range(item: tuple[int, int, int]) -> None:
            dc, st, sp = item
            m_d = sp - st
            if m_d == 0:
                return
            buck_d = bucket_id[st:sp]
            ord_b = np.argsort(buck_d, kind="stable")
            bs = buck_d[ord_b]
            ch = np.flatnonzero(bs[1:] != bs[:-1]) + 1 if m_d > 1 else np.empty(0, dtype=np.intp)
            b_sts, b_sps = np.r_[0, ch], np.r_[ch, m_d]
            sec_idx = [ord_b[int(a):int(b)] for a, b in zip(b_sts.tolist(), b_sps.tolist())]

            br_d = centered_uniform_ranks_by_sections(x_base42[st:sp], sec_idx, out_dtype=np.float32)
            fr_d = centered_uniform_ranks_by_sections(x_alpha22[st:sp], sec_idx, out_dtype=np.float32)
            b_ranks[st:sp] = br_d
            f_ranks[st:sp] = fr_d

            m_in_d = m_in[st:sp]
            br64 = br_d.astype(np.float64)
            fr64 = fr_d.astype(np.float64)
            y_d_all = np.clip(y_targets_mat[:, st:sp], -STD_LABEL_CLIP, STD_LABEL_CLIP)

            for g_id, min_m in enumerate(MASK_GROUP_MIN_MINUTE):
                if min_m == 0:
                    bg, fg, yg_all = br64, fr64, y_d_all
                else:
                    mk = m_in_d >= min_m
                    if not np.any(mk):
                        continue
                    bg, fg, yg_all = br64[mk], fr64[mk], y_d_all[:, mk]
                ng = len(bg)
                day_n[g_id, dc] = ng
                day_s_bb[g_id, dc] = bg.T @ bg
                day_s_bf[g_id, dc] = bg.T @ fg
                day_s_ff[g_id, dc] = fg.T @ fg
                day_sum_b[g_id, dc] = np.sum(bg, axis=0)
                day_sum_f[g_id, dc] = np.sum(fg, axis=0)
                for ti in range(n_targets):
                    yg = yg_all[ti]
                    day_v_by[ti, g_id, dc] = bg.T @ yg
                    day_v_fy[ti, g_id, dc] = fg.T @ yg
                    day_yy[ti, g_id, dc] = float(np.dot(yg, yg))
                    if ng >= 10:
                        ry = rankdata(yg, method="average")
                        sy = float(np.std(ry))
                        if sy > 1e-12:
                            ry_z = (ry - float(np.mean(ry))) / sy
                            day_v_bry[ti, g_id, dc] = bg.T @ ry_z
                            day_v_fry[ti, g_id, dc] = fg.T @ ry_z

        for item in day_ranges:
            _proc_day_range(item)

    stats = {
        "day_n": day_n,
        "day_s_bb": day_s_bb,
        "day_s_bf": day_s_bf,
        "day_s_ff": day_s_ff,
        "day_sum_b": day_sum_b,
        "day_sum_f": day_sum_f,
        "day_v_by": day_v_by,
        "day_v_fy": day_v_fy,
        "day_yy": day_yy,
        "day_v_bry": day_v_bry,
        "day_v_fry": day_v_fry,
    }
    return b_ranks, f_ranks, stats, day_bounds


def _eval_orth_linear_pred_chunked(
    b_ranks: np.ndarray,
    f_ranks: np.ndarray,
    m_in: np.ndarray,
    gamma: np.ndarray,
    admitted_idx: Sequence[int],
    beta: np.ndarray,
    *,
    chunk_size: int = 250_000,
) -> np.ndarray:
    """零全矩阵分配计算正交线性预测 `u^T beta = sum_{c in A} (F_c - B @ Gamma_c) * beta_c * I(active_c)`。"""
    n = len(m_in)
    pred = np.zeros(n, dtype=np.float64)
    if not admitted_idx:
        return pred

    group_plans: list[tuple[int, np.ndarray, np.ndarray, np.ndarray]] = []
    for g_id, min_m in enumerate(MASK_GROUP_MIN_MINUTE):
        pos_in_a = [i for i, c in enumerate(admitted_idx) if ALPHA_22_MASK_GROUP[c] == g_id]
        if not pos_in_a:
            continue
        cols_c = np.asarray([admitted_idx[i] for i in pos_in_a], dtype=np.intp)
        b_sub = np.asarray(beta[pos_in_a], dtype=np.float64)
        g_vec = gamma[:, cols_c] @ b_sub  # (42,)
        group_plans.append((min_m, cols_c, b_sub, g_vec))

    for st in range(0, n, chunk_size):
        sp = min(n, st + chunk_size)
        b_c = b_ranks[st:sp]
        f_c = f_ranks[st:sp]
        m_c = m_in[st:sp]
        p_c = pred[st:sp]
        for min_m, cols_c, b_sub, g_vec in group_plans:
            if min_m == 0:
                p_c += f_c[:, cols_c].astype(np.float64) @ b_sub - b_c.astype(np.float64) @ g_vec
            else:
                mk = m_c >= min_m
                if np.any(mk):
                    p_c[mk] += f_c[mk][:, cols_c].astype(np.float64) @ b_sub - b_c[mk].astype(np.float64) @ g_vec
    return pred


def _fold_ex_ante_admit_and_ridge_from_stats(
    *,
    first_day: str,
    first_day_code: int,
    days_tuple: tuple[str, ...],
    day_bounds: np.ndarray,
    stats: Mapping[str, np.ndarray],
    t_i: int,
    b_ranks_pre: np.ndarray,
    f_ranks_pre: np.ndarray,
    m_in_pre: np.ndarray,
    y_pre_base: np.ndarray,
    excl_ids: np.ndarray,
    ov_rows: np.ndarray,
    ov_std: np.ndarray,
    fdr_q_threshold: float = 0.10,
    min_abs_t: float = 1.96,
    ridge_scale: float = 1e-3,
    lambda_grid: Sequence[float] = DEFAULT_RIDGE_LAMBDA_GRID,
) -> tuple[np.ndarray, list[int], np.ndarray, float | None, dict[str, Any]]:
    """严格仅用 `date < first_day` 且 `maturity_date < first_day` 的成熟充分统计量完成单折：
    1) 带岭正交投影矩阵 `Gamma^(k)`；
    2) 历史逐日正交 RankIC + Newey-West HAC(lag=5) + 折内 BH-FDR (`q<=0.10 & |t|>=1.96`) 准入集 `A_alpha^(k)`；
    3) 严格 `< first_day` 内部按月扩展嵌套子折 CV 选 `lambda_k*` 与精确正交 Ridge 系数 `beta^(k)`。
    """
    n_hist_days = int(first_day_code)
    if n_hist_days < 2:
        p_b = stats["day_sum_b"].shape[2]
        p_f = stats["day_sum_f"].shape[2]
        return np.zeros((p_b, p_f)), [], np.zeros(0), None, {
            "first_day": first_day, "n_history_days": n_hist_days, "admitted_count": 0,
            "admitted_factors": [], "selected_lambda": None, "per_factor": {},
        }

    # 硬断言全部历史交易日严格早于 first_day
    if days_tuple[n_hist_days - 1] >= first_day:
        raise CausalLeakageError(f"折内充分统计量越界: {days_tuple[n_hist_days - 1]} >= {first_day}")

    dn = stats["day_n"][:, :n_hist_days].copy()
    s_bb = stats["day_s_bb"][:, :n_hist_days].copy()
    s_bf = stats["day_s_bf"][:, :n_hist_days].copy()
    s_ff = stats["day_s_ff"][:, :n_hist_days].copy()
    sum_b = stats["day_sum_b"][:, :n_hist_days].copy()
    sum_f = stats["day_sum_f"][:, :n_hist_days].copy()
    v_by = stats["day_v_by"][t_i, :, :n_hist_days].copy()
    v_fy = stats["day_v_fy"][t_i, :, :n_hist_days].copy()
    yy = stats["day_yy"][t_i, :, :n_hist_days].copy()
    v_bry = stats["day_v_bry"][t_i, :, :n_hist_days].copy()
    v_fry = stats["day_v_fry"][t_i, :, :n_hist_days].copy()

    # 若存在跨折未成熟 F5 边界日，精确重算受影响日的全部充分统计量（通常仅 0~2 日，耗时 < 2 ms）
    affected_days: set[int] = set()
    if len(excl_ids) or len(ov_rows):
        b_starts_h = day_bounds[:n_hist_days, 0]
        if len(excl_ids):
            affected_days.update((np.searchsorted(b_starts_h, excl_ids, side="right") - 1).tolist())
        if len(ov_rows):
            affected_days.update((np.searchsorted(b_starts_h, ov_rows, side="right") - 1).tolist())

    if affected_days:
        excl_set = set(excl_ids.tolist())
        ov_map = {int(r): float(v) for r, v in zip(ov_rows.tolist(), ov_std.tolist())}
        for dc in sorted(affected_days):
            if dc < 0 or dc >= n_hist_days:
                continue
            st, sp = int(day_bounds[dc, 0]), int(day_bounds[dc, 1])
            if sp <= st:
                continue
            rows_d = np.arange(st, sp, dtype=np.intp)
            keep_d = np.array([r not in excl_set for r in rows_d.tolist()], dtype=bool)
            if not np.any(keep_d):
                dn[:, dc] = 0
                s_bb[:, dc] = 0.0; s_bf[:, dc] = 0.0; s_ff[:, dc] = 0.0
                sum_b[:, dc] = 0.0; sum_f[:, dc] = 0.0
                v_by[:, dc] = 0.0; v_fy[:, dc] = 0.0; yy[:, dc] = 0.0
                v_bry[:, dc] = 0.0; v_fry[:, dc] = 0.0
                continue
            mat_rows = rows_d[keep_d]
            bd = b_ranks_pre[mat_rows].astype(np.float64)
            fd = f_ranks_pre[mat_rows].astype(np.float64)
            md = m_in_pre[mat_rows]
            yd = y_pre_base[mat_rows].copy()
            for loc_i, r_glob in enumerate(mat_rows.tolist()):
                if r_glob in ov_map:
                    yd[loc_i] = ov_map[r_glob]
            np.clip(yd, -STD_LABEL_CLIP, STD_LABEL_CLIP, out=yd)
            for g_id, min_m in enumerate(MASK_GROUP_MIN_MINUTE):
                if min_m == 0:
                    bg, fg, yg = bd, fd, yd
                else:
                    mk = md >= min_m
                    bg, fg, yg = bd[mk], fd[mk], yd[mk]
                ng = len(bg)
                dn[g_id, dc] = ng
                if ng == 0:
                    s_bb[g_id, dc] = 0.0; s_bf[g_id, dc] = 0.0; s_ff[g_id, dc] = 0.0
                    sum_b[g_id, dc] = 0.0; sum_f[g_id, dc] = 0.0
                    v_by[g_id, dc] = 0.0; v_fy[g_id, dc] = 0.0; yy[g_id, dc] = 0.0
                    v_bry[g_id, dc] = 0.0; v_fry[g_id, dc] = 0.0
                    continue
                s_bb[g_id, dc] = bg.T @ bg
                s_bf[g_id, dc] = bg.T @ fg
                s_ff[g_id, dc] = fg.T @ fg
                sum_b[g_id, dc] = np.sum(bg, axis=0)
                sum_f[g_id, dc] = np.sum(fg, axis=0)
                v_by[g_id, dc] = bg.T @ yg
                v_fy[g_id, dc] = fg.T @ yg
                yy[g_id, dc] = float(np.dot(yg, yg))
                if ng >= 10:
                    ry = rankdata(yg, method="average")
                    sy = float(np.std(ry))
                    if sy > 1e-12:
                        ry_z = (ry - float(np.mean(ry))) / sy
                        v_bry[g_id, dc] = bg.T @ ry_z
                        v_fry[g_id, dc] = fg.T @ ry_z
                    else:
                        v_bry[g_id, dc] = 0.0; v_fry[g_id, dc] = 0.0
                else:
                    v_bry[g_id, dc] = 0.0; v_fry[g_id, dc] = 0.0

    # 1) 按 4 组嵌套激活掩码求解折内带岭正交投影矩阵 Gamma^(k) (42, 22)
    p_b, p_f = sum_b.shape[2], sum_f.shape[2]
    gamma = np.zeros((p_b, p_f), dtype=np.float64)
    for g_id in range(N_MASK_GROUPS):
        cols_g = [c for c in range(p_f) if ALPHA_22_MASK_GROUP[c] == g_id]
        if not cols_g:
            continue
        tot_n = int(np.sum(dn[g_id]))
        if tot_n <= 0:
            continue
        tot_bb = np.sum(s_bb[g_id], axis=0)
        tot_bf = np.sum(s_bf[g_id][:, :, cols_g], axis=0)
        gamma[:, cols_g] = fit_ridge_orthogonal_projector_from_gram(tot_bb, tot_bf, tot_n, ridge_scale=ridge_scale)

    # 2) 计算严格 < first_day 历史每日正交 RankIC 与 HAC(lag=5) + 折内 BH-FDR 准入
    daily_ic = np.full((n_hist_days, p_f), np.nan, dtype=np.float64)
    for c in range(p_f):
        g_id = ALPHA_22_MASK_GROUP[c]
        gc_vec = gamma[:, c]
        n_d = dn[g_id].astype(np.float64)
        ok_d = n_d >= 10.0
        if not np.any(ok_d):
            continue
        # cov_d = (F_c^T ry_z - Gamma_c^T (B^T ry_z)) / n_d
        cov_num = v_fry[g_id, :, c] - v_bry[g_id] @ gc_vec
        # E[U_c^2] = (F_c^T F_c - 2 Gamma_c^T (B^T F_c) + Gamma_c^T (B^T B) Gamma_c) / n_d
        term_bb = np.einsum("i,dij,j->d", gc_vec, s_bb[g_id], gc_vec)
        term_bf = s_bf[g_id, :, :, c] @ gc_vec
        term_ff = s_ff[g_id, :, c, c]
        mean_u = np.divide(sum_f[g_id, :, c] - sum_b[g_id] @ gc_vec, np.maximum(n_d, 1.0))
        var_u = np.divide(term_ff - 2.0 * term_bf + term_bb, np.maximum(n_d, 1.0)) - mean_u * mean_u
        valid_v = ok_d & (var_u > 1e-12)
        ic_c = np.where(valid_v, cov_num / (np.maximum(n_d, 1.0) * np.sqrt(np.maximum(var_u, 1e-12))), np.nan)
        daily_ic[:, c] = ic_c

    means_c = np.zeros(p_f, dtype=np.float64)
    ts_c = np.zeros(p_f, dtype=np.float64)
    ps_c = np.ones(p_f, dtype=np.float64)
    for c in range(p_f):
        m_v, t_v, p_v = _daily_hac_stats_ex_ante(daily_ic[:, c], lag=5)
        means_c[c], ts_c[c], ps_c[c] = m_v, t_v, p_v

    qs_c = benjamini_hochberg_fdr(ps_c.tolist())
    admitted_idx = [
        c for c in range(p_f)
        if float(qs_c[c]) <= float(fdr_q_threshold) and abs(float(ts_c[c])) >= float(min_abs_t)
    ]

    # 3) 在已准入集 A_alpha^(k) 上用严格按月扩展嵌套子折 CV 选 lambda_k* 并解精确正交 Ridge beta^(k)
    beta = np.zeros(len(admitted_idx), dtype=np.float64)
    selected_lambda: float | None = None
    if admitted_idx:
        p_a = len(admitted_idx)
        # 按历史月份分组（全部严格 < first_day）
        hist_months: dict[str, list[int]] = {}
        for dc in range(n_hist_days):
            if dn[0, dc] > 0:
                hist_months.setdefault(days_tuple[dc][:7], []).append(dc)
        month_day_lists = [hist_months[m] for m in sorted(hist_months.keys())]
        n_m = len(month_day_lists)

        def _block_gram_for_days(d_list: list[int]) -> tuple[np.ndarray, np.ndarray, float, int]:
            idx_d = np.asarray(d_list, dtype=np.intp)
            n_tot_blk = int(np.sum(dn[0, idx_d]))
            yy_blk = float(np.sum(yy[0, idx_d]))
            # 按 4 组汇总矩阵
            bb_g = [np.sum(s_bb[g, idx_d], axis=0) for g in range(N_MASK_GROUPS)]
            bf_g = [np.sum(s_bf[g, idx_d], axis=0) for g in range(N_MASK_GROUPS)]
            ff_g = [np.sum(s_ff[g, idx_d], axis=0) for g in range(N_MASK_GROUPS)]
            vby_g = [np.sum(v_by[g, idx_d], axis=0) for g in range(N_MASK_GROUPS)]
            vfy_g = [np.sum(v_fy[g, idx_d], axis=0) for g in range(N_MASK_GROUPS)]

            utu = np.zeros((p_a, p_a), dtype=np.float64)
            uty = np.zeros(p_a, dtype=np.float64)
            for i_a, c_a in enumerate(admitted_idx):
                ga = ALPHA_22_MASK_GROUP[c_a]
                gam_a = gamma[:, c_a]
                uty[i_a] = float(vfy_g[ga][c_a] - np.dot(gam_a, vby_g[ga]))
                for j_a in range(i_a, p_a):
                    c_b = admitted_idx[j_a]
                    g_hi = max(ga, ALPHA_22_MASK_GROUP[c_b])
                    gam_b = gamma[:, c_b]
                    val = (
                        float(ff_g[g_hi][c_a, c_b])
                        - float(np.dot(gam_a, bf_g[g_hi][:, c_b]))
                        - float(np.dot(bf_g[g_hi][:, c_a], gam_b))
                        + float(gam_a @ bb_g[g_hi] @ gam_b)
                    )
                    utu[i_a, j_a] = val
                    utu[j_a, i_a] = val
            return utu, uty, yy_blk, n_tot_blk

        m_grams = [_block_gram_for_days(dl) for dl in month_day_lists]
        eye_a = np.eye(p_a, dtype=np.float64)
        lams = tuple(float(x) for x in lambda_grid)

        if n_m >= 2:
            best_lam = lams[0]
            best_mse = float("inf")
            for lam in lams:
                acc_utu = m_grams[0][0].copy()
                acc_uty = m_grams[0][1].copy()
                sse_tot = 0.0
                n_val_tot = 0
                for mi in range(1, n_m):
                    try:
                        b_cv = np.linalg.solve(acc_utu + lam * eye_a, acc_uty)
                    except np.linalg.LinAlgError:
                        b_cv, *_ = np.linalg.lstsq(acc_utu + lam * eye_a, acc_uty, rcond=1e-10)
                    u_va, uy_va, yy_va, n_va = m_grams[mi]
                    sse_m = yy_va - 2.0 * float(np.dot(b_cv, uy_va)) + float(b_cv @ u_va @ b_cv)
                    sse_tot += max(0.0, sse_m)
                    n_val_tot += n_va
                    acc_utu += u_va
                    acc_uty += uy_va
                mse = sse_tot / max(1, n_val_tot)
                if mse < best_mse:
                    best_mse = mse
                    best_lam = lam
            selected_lambda = best_lam
        else:
            selected_lambda = float(lams[len(lams) // 2])

        tot_utu = sum((g[0] for g in m_grams), np.zeros((p_a, p_a), dtype=np.float64))
        tot_uty = sum((g[1] for g in m_grams), np.zeros(p_a, dtype=np.float64))
        try:
            beta = np.linalg.solve(tot_utu + selected_lambda * eye_a, tot_uty)
        except np.linalg.LinAlgError:
            beta, *_ = np.linalg.lstsq(tot_utu + selected_lambda * eye_a, tot_uty, rcond=1e-10)

    admitted_set = set(admitted_idx)
    audit_entry = {
        "first_day": first_day,
        "n_history_days": n_hist_days,
        "admitted_count": len(admitted_idx),
        "admitted_factors": [ALPHA_22_FEATURES[c] for c in admitted_idx],
        "selected_lambda": selected_lambda,
        "per_factor": {
            ALPHA_22_FEATURES[c]: {
                "orth_rank_ic_mean": round(float(means_c[c]), 6),
                "orth_rank_ic_t": round(float(ts_c[c]), 4),
                "orth_rank_ic_p": round(float(ps_c[c]), 6),
                "fold_fdr_q": round(float(qs_c[c]), 6),
                "admitted": bool(c in admitted_set),
            }
            for c in range(p_f)
        },
    }
    return gamma, admitted_idx, beta, selected_lambda, audit_entry


def _pack_stats_dict_into_shm(
    stats: Mapping[str, np.ndarray],
) -> tuple[shared_memory.SharedMemory, dict[str, tuple[int, tuple[int, ...], str]]]:
    meta: dict[str, tuple[int, tuple[int, ...], str]] = {}
    cursor = 0
    for k, arr in stats.items():
        cursor = (cursor + 7) & ~7
        src = np.ascontiguousarray(arr)
        meta[k] = (cursor, src.shape, str(src.dtype))
        cursor += src.nbytes
    shm = shared_memory.SharedMemory(create=True, size=max(1, cursor))
    for k, arr in stats.items():
        off, shp, dt_s = meta[k]
        np.ndarray(shp, dtype=np.dtype(dt_s), buffer=shm.buf, offset=off)[:] = np.ascontiguousarray(arr)
    return shm, meta


def _track_c_fold_shm_worker(
    task: tuple[Any, ...],
) -> tuple[str, int, int, dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray], dict[str, dict[str, Any]]]:
    """折级并行双臂工兵：在单折 `first_day_k` 上对称训练 Arm C0（基座 42 特征浅树）与
    Arm C1（严格 `< first_day_k` 正交 BH-FDR 准入 + 嵌套 CV 线性 Ridge 先行 + `[Base42 ∪ A_alpha]` 受控浅树拟合残差）。

    严禁将样本内 `ridge_pred` 作为特征列输入 LightGBM；预测期采用显式加法合成 `z_hat = u^T beta + r_hat_tree`。
    """
    import lightgbm as lgb

    (
        first_day,
        first_day_code,
        days_tuple,
        day_bounds,
        shm_stats_name,
        stats_meta,
        shm_names,
        n_rows,
        n_targets,
        pre_end,
        va_start,
        va_stop,
        compact_target_specs,
        lgb_params_fold,
        num_boost_round,
        fdr_q_threshold,
        min_abs_t,
    ) = task

    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        shm_st = _open_shm_untracked(shm_stats_name)
        shms.append(shm_st)
        stats = {
            k: np.ndarray(shp, dtype=np.dtype(dt_s), buffer=shm_st.buf, offset=off)
            for k, (off, shp, dt_s) in stats_meta.items()
        }
        x_all = _open(shm_names["x_all"], (n_rows, len(BASE_42_FEATURES) + len(ALPHA_22_FEATURES)), np.float32)
        b_ranks = _open(shm_names["b_ranks"], (n_rows, len(BASE_42_FEATURES)), np.float32)
        f_ranks = _open(shm_names["f_ranks"], (n_rows, len(ALPHA_22_FEATURES)), np.float32)
        m_in_all = _open(shm_names["m_in"], (n_rows,), np.int16)
        y_base = _open(shm_names["y_base"], (n_targets, n_rows), np.float64)

        n_b = len(BASE_42_FEATURES)
        n_tot_c = n_b + len(ALPHA_22_FEATURES)
        x_pre_all = x_all[:pre_end]
        x_va_all = x_all[va_start:va_stop]
        b_pre = b_ranks[:pre_end]
        f_pre = f_ranks[:pre_end]
        m_pre = m_in_all[:pre_end]
        b_va = b_ranks[va_start:va_stop]
        f_va = f_ranks[va_start:va_stop]
        m_va = m_in_all[va_start:va_stop]

        is_oof_fold = first_day >= OOF
        min_leaf_req = int(lgb_params_fold.get("min_data_in_leaf", 1000))
        eff_min_leaf = min_leaf_req if pre_end >= 20_000 else min(min_leaf_req, max(20, pre_end // 15))
        params = dict(lgb_params_fold, min_data_in_leaf=eff_min_leaf, force_col_wise=True)

        preds_c0: dict[str, np.ndarray] = {}
        preds_c1: dict[str, np.ndarray] = {}
        gains_c0: dict[str, np.ndarray] = {}
        gains_c1: dict[str, np.ndarray] = {}
        admit_audits: dict[str, dict[str, Any]] = {}

        # 按相同的稀疏 excl_ids 聚类，全折仅构箱 1 次 64 列 Dataset，经 interaction_constraints 零拷贝零泄漏隔离 C0 与 C1 各目标特征集
        grouped: list[tuple[np.ndarray, list[tuple[int, str, np.ndarray, np.ndarray]]]] = []
        for t_i, key, excl_ids, ov_rows, ov_std in compact_target_specs:
            n_mat = pre_end - len(excl_ids)
            if n_mat < max(20, eff_min_leaf):
                if is_oof_fold:
                    raise ValueError(f"目标 {key} 在 OOF 折 {first_day} 已成熟训练样本不足 ({n_mat})")
                continue
            placed = False
            for g_excl, g_items in grouped:
                if len(g_excl) == len(excl_ids) and (len(excl_ids) == 0 or np.array_equal(g_excl, excl_ids)):
                    g_items.append((t_i, key, ov_rows, ov_std))
                    placed = True
                    break
            if not placed:
                grouped.append((excl_ids, [(t_i, key, ov_rows, ov_std)]))

        if not grouped:
            return first_day, va_start, va_stop, preds_c0, preds_c1, gains_c0, gains_c1, admit_audits

        p_c0 = dict(params, interaction_constraints=[list(range(n_b))])
        # free_raw_data=True 在 construct() 后立即释放原始 float32 引用，后续 subset() 走 C++ 已分箱 uint8 零拷贝（实测 0-ULP 等价，单工兵降载 >3GiB 且提速 2.5x）
        base_ds_all = lgb.Dataset(x_pre_all, params=params, free_raw_data=True).construct()
        try:
            for excl_ids, g_items in grouped:
                if len(excl_ids) == 0:
                    ds = base_ds_all
                    sub_ds = None
                    tr_i32 = None
                else:
                    keep = np.ones(pre_end, dtype=bool)
                    keep[excl_ids] = False
                    tr_i32 = np.flatnonzero(keep).astype(np.int32)
                    del keep
                    sub_ds = base_ds_all.subset(tr_i32, params=params).construct()
                    ds = sub_ds
                try:
                    for t_i, key, ov_rows, ov_std in g_items:
                        y_pre = y_base[t_i, :pre_end].copy() if len(ov_rows) else y_base[t_i, :pre_end]
                        if len(ov_rows):
                            y_pre[ov_rows] = ov_std
                        y_pre_cl = np.clip(y_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP)
                        y_tr = y_pre_cl if tr_i32 is None else y_pre_cl[tr_i32]

                        # Arm C0（仅 Base 42 列，硬断言列 42..63 增益严格为 0.0）
                        ds.set_label(y_tr)
                        b0 = lgb.train(p_c0, ds, num_boost_round=num_boost_round)
                        g0_all = b0.feature_importance("gain").astype(np.float64)
                        if float(np.sum(g0_all[n_b:])) != 0.0:
                            raise RuntimeError(f"Arm C0 interaction_constraints 违约: non_base_gain={float(np.sum(g0_all[n_b:]))}")
                        preds_c0[key] = _predict(b0, x_va_all)
                        if is_oof_fold:
                            gains_c0[key] = g0_all[:n_b].copy()
                        del b0

                        # Arm C1（折内事前正交 BH-FDR 准入 + 线性 Ridge 先行 + [Base42 ∪ A_alpha] 浅树拟合残差）
                        gamma, admitted_idx, beta, _lam, audit_e = _fold_ex_ante_admit_and_ridge_from_stats(
                            first_day=first_day, first_day_code=first_day_code, days_tuple=days_tuple,
                            day_bounds=day_bounds, stats=stats, t_i=t_i,
                            b_ranks_pre=b_pre, f_ranks_pre=f_pre, m_in_pre=m_pre,
                            y_pre_base=y_base[t_i, :pre_end], excl_ids=excl_ids, ov_rows=ov_rows, ov_std=ov_std,
                            fdr_q_threshold=fdr_q_threshold, min_abs_t=min_abs_t,
                        )
                        if is_oof_fold:
                            admit_audits[key] = audit_e

                        if not admitted_idx:
                            preds_c1[key] = preds_c0[key].copy()
                            if is_oof_fold:
                                g_full = np.zeros(n_tot_c, dtype=np.float64)
                                g_full[:n_b] = g0_all[:n_b]
                                gains_c1[key] = g_full
                            continue

                        col_ids = list(range(n_b)) + [n_b + c for c in admitted_idx]
                        p_c1 = dict(params, interaction_constraints=[col_ids])
                        ridge_pre = _eval_orth_linear_pred_chunked(b_pre, f_pre, m_pre, gamma, admitted_idx, beta)
                        r_y_full = np.clip(y_pre_cl - ridge_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP)
                        del ridge_pre
                        r_y_tr = r_y_full if tr_i32 is None else r_y_full[tr_i32]
                        ds.set_label(r_y_tr)
                        del r_y_full, r_y_tr

                        b1 = lgb.train(p_c1, ds, num_boost_round=num_boost_round)
                        g1_all = b1.feature_importance("gain").astype(np.float64)
                        allowed_mask = np.zeros(n_tot_c, dtype=bool)
                        allowed_mask[col_ids] = True
                        if float(np.sum(g1_all[~allowed_mask])) != 0.0:
                            raise RuntimeError(f"Arm C1 interaction_constraints 违约: disallowed_gain={float(np.sum(g1_all[~allowed_mask]))}")
                        ridge_va = _eval_orth_linear_pred_chunked(b_va, f_va, m_va, gamma, admitted_idx, beta)
                        preds_c1[key] = ridge_va + _predict(b1, x_va_all)
                        if is_oof_fold:
                            gains_c1[key] = g1_all
                        del b1
                finally:
                    if sub_ds is not None:
                        del sub_ds
                    if tr_i32 is not None:
                        del tr_i32
        finally:
            del base_ds_all

        gc.collect()
        _malloc_trim()
        return first_day, va_start, va_stop, preds_c0, preds_c1, gains_c0, gains_c1, admit_audits
    finally:
        for s_obj in shms:
            try:
                s_obj.close()
            except Exception:
                pass


def fit_board_arm_c0_c1_oof(
    *,
    board_str: str,
    dates: np.ndarray,
    day_idx: np.ndarray,
    bucket_id: np.ndarray,
    m_in: np.ndarray,
    days_tuple: tuple[str, ...],
    blocks: Sequence[Sequence[tuple[str, slice]]],
    x_base42: np.ndarray,
    x_alpha22: np.ndarray,
    targets: Mapping[str, _CompactCleanLabel],
    fold_indices: Mapping[str, CleanLabelFoldIndex],
    lgb_params: Mapping[str, Any],
    num_boost_round: int,
    min_warmup_blocks: int = 2,
    fdr_q_threshold: float = 0.10,
    min_abs_t: float = 1.96,
    executor: ProcessPoolExecutor | None = None,
    x_holder: dict[str, np.ndarray] | None = None,
) -> tuple[
    dict[str, np.ndarray],
    dict[str, np.ndarray],
    dict[str, np.ndarray],
    dict[str, np.ndarray],
    dict[str, list[dict[str, Any]]],
]:
    """按单板调度月度扩展折外 Arm C0 + Arm C1 并行训练（4×4t 大样本低内存峰值 / 16×1t 预检），零全期台账读取。"""
    n_rows = len(day_idx)
    n_b = x_base42.shape[1]
    n_f = x_alpha22.shape[1]
    target_keys = list(targets.keys())
    n_targets = len(target_keys)
    day_to_code = {d: i for i, d in enumerate(days_tuple)}

    preds_c0 = {k: np.full(n_rows, np.nan, dtype=np.float64) for k in target_keys}
    preds_c1 = {k: np.full(n_rows, np.nan, dtype=np.float64) for k in target_keys}
    gains_c0 = {k: np.zeros(n_b, dtype=np.float64) for k in target_keys}
    gains_c1 = {k: np.zeros(n_b + n_f, dtype=np.float64) for k in target_keys}
    admit_audits: dict[str, list[dict[str, Any]]] = {k: [] for k in target_keys}

    active_blocks = blocks[min_warmup_blocks:]
    if not active_blocks:
        return preds_c0, preds_c1, gains_c0, gains_c1, admit_audits

    params = dict(lgb_params, force_col_wise=True)
    # 强制浅树受控门禁上限
    if int(params.get("num_leaves", 15)) > 15 or int(params.get("max_depth", 4)) > 4:
        raise ValueError(f"Arm C0/C1 违反受控浅树上限 (num_leaves<=15, max_depth<=4): {params}")

    total_threads = int(params.get("num_threads", 16))
    use_shm_pool = executor is not None and os.name == "posix" and total_threads >= 4 and len(active_blocks) >= 2

    if not use_shm_pool:
        import lightgbm as lgb

        y_mat = np.vstack([np.asarray(targets[k].standardized_label, dtype=np.float64) for k in target_keys])
        b_ranks, f_ranks, stats, day_bounds = _compute_board_ranks_and_daily_sufficient_stats(
            x_base42=x_base42,
            x_alpha22=x_alpha22,
            day_idx=day_idx,
            bucket_id=bucket_id,
            m_in=m_in,
            y_targets_mat=y_mat,
            n_days=len(days_tuple),
            executor=executor,
        )
        x_all = np.hstack((x_base42, x_alpha22)).astype(np.float32, copy=False)
        for blk in active_blocks:
            first_day = blk[0][0]
            first_day_code = day_to_code[first_day]
            va_start = int(blk[0][1].start)
            va_stop = int(blk[-1][1].stop)
            pe_ref = int(fold_indices[target_keys[0]].matured_train_overrides(first_day)[0])
            if pe_ref < 30:
                continue
            is_oof_fold = first_day >= OOF
            min_leaf_req = int(params.get("min_data_in_leaf", 1000))
            eff_min_leaf = min_leaf_req if pe_ref >= 20_000 else min(min_leaf_req, max(20, pe_ref // 15))
            p_f = dict(params, min_data_in_leaf=eff_min_leaf)

            for t_i, key in enumerate(target_keys):
                pe, excl_ids, ov_rows, _, ov_std = fold_indices[key].matured_train_overrides(first_day)
                n_mat = pe - len(excl_ids)
                if n_mat < max(20, eff_min_leaf):
                    continue
                keep = np.ones(pe, dtype=bool)
                if len(excl_ids):
                    keep[excl_ids] = False
                tr_idx = np.flatnonzero(keep)
                y_pre = y_mat[t_i, :pe].copy()
                if len(ov_rows):
                    y_pre[ov_rows] = ov_std
                y_pre_cl = np.clip(y_pre, -STD_LABEL_CLIP, STD_LABEL_CLIP)

                ds0 = lgb.Dataset(x_all[tr_idx, :n_b], label=y_pre_cl[tr_idx], params=p_f, free_raw_data=True)
                b0 = lgb.train(p_f, ds0, num_boost_round=num_boost_round)
                p0_va = _predict(b0, x_all[va_start:va_stop, :n_b])
                preds_c0[key][va_start:va_stop] = p0_va
                if is_oof_fold:
                    gains_c0[key] += b0.feature_importance("gain").astype(np.float64)

                gamma, adm_idx, beta, _lam, audit_e = _fold_ex_ante_admit_and_ridge_from_stats(
                    first_day=first_day, first_day_code=first_day_code, days_tuple=days_tuple,
                    day_bounds=day_bounds, stats=stats, t_i=t_i,
                    b_ranks_pre=b_ranks[:pe], f_ranks_pre=f_ranks[:pe], m_in_pre=m_in[:pe],
                    y_pre_base=y_mat[t_i, :pe], excl_ids=excl_ids, ov_rows=ov_rows, ov_std=ov_std,
                    fdr_q_threshold=fdr_q_threshold, min_abs_t=min_abs_t,
                )
                if is_oof_fold:
                    admit_audits[key].append(audit_e)
                if not adm_idx:
                    preds_c1[key][va_start:va_stop] = p0_va
                    if is_oof_fold:
                        gains_c1[key][:n_b] += b0.feature_importance("gain").astype(np.float64)
                else:
                    cols_c1 = list(range(n_b)) + [n_b + c for c in adm_idx]
                    ridge_pre = _eval_orth_linear_pred_chunked(b_ranks[:pe], f_ranks[:pe], m_in[:pe], gamma, adm_idx, beta)
                    r_y_tr = np.clip(y_pre_cl[tr_idx] - ridge_pre[tr_idx], -STD_LABEL_CLIP, STD_LABEL_CLIP)
                    ds1 = lgb.Dataset(x_all[tr_idx][:, cols_c1], label=r_y_tr, params=p_f, free_raw_data=True)
                    b1 = lgb.train(p_f, ds1, num_boost_round=num_boost_round)
                    ridge_va = _eval_orth_linear_pred_chunked(
                        b_ranks[va_start:va_stop], f_ranks[va_start:va_stop], m_in[va_start:va_stop], gamma, adm_idx, beta
                    )
                    preds_c1[key][va_start:va_stop] = ridge_va + _predict(b1, x_all[va_start:va_stop][:, cols_c1])
                    if is_oof_fold:
                        g_raw = b1.feature_importance("gain").astype(np.float64)
                        gains_c1[key][cols_c1] += g_raw
        return preds_c0, preds_c1, gains_c0, gains_c1, admit_audits

    shms: list[shared_memory.SharedMemory] = []

    def _put_shm(arr: np.ndarray) -> shared_memory.SharedMemory:
        src = np.ascontiguousarray(arr)
        s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
        shms.append(s)
        np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
        return s

    try:
        # 一次性分配单份 SHM（供排秩统计量 + 折级 LightGBM 共享复用，杜绝父进程双份拷贝）
        n_cols_tot = n_b + n_f
        shm_x = shared_memory.SharedMemory(create=True, size=max(1, n_rows * n_cols_tot * 4))
        shms.append(shm_x)
        x_view = np.ndarray((n_rows, n_cols_tot), dtype=np.float32, buffer=shm_x.buf)
        x_view[:, :n_b] = x_base42
        x_view[:, n_b:] = x_alpha22
        del x_view, x_base42, x_alpha22
        if x_holder is not None:
            x_holder.clear()

        shm_mi = _put_shm(m_in.astype(np.int16, copy=False))
        shm_bk = _put_shm(bucket_id.astype(np.int16, copy=False))
        shm_y = shared_memory.SharedMemory(create=True, size=max(1, n_targets * n_rows * 8))
        shms.append(shm_y)
        y_view = np.ndarray((n_targets, n_rows), dtype=np.float64, buffer=shm_y.buf)
        for ti, k_t in enumerate(target_keys):
            y_view[ti] = np.asarray(targets[k_t].standardized_label, dtype=np.float64)
        del y_view

        shm_br = shared_memory.SharedMemory(create=True, size=max(1, n_rows * n_b * 4))
        shms.append(shm_br)
        shm_fr = shared_memory.SharedMemory(create=True, size=max(1, n_rows * n_f * 4))
        shms.append(shm_fr)
        gc.collect()
        _malloc_trim()

        # 就地在 SHM 上并行计算日内横截面秩 (shm_br / shm_fr) 与每日充分统计量（零回拷父进程）
        n_days = len(days_tuple)
        d_changes = np.flatnonzero(day_idx[1:] != day_idx[:-1]) + 1 if n_rows > 1 else np.empty(0, dtype=np.intp)
        d_starts = np.r_[0, d_changes]
        d_stops = np.r_[d_changes, n_rows]
        d_codes = day_idx[d_starts]
        day_ranges = [(int(dc), int(st), int(sp)) for dc, st, sp in zip(d_codes.tolist(), d_starts.tolist(), d_stops.tolist())]
        day_range_map = {dc: (st, sp) for dc, st, sp in day_ranges}
        day_bounds = np.zeros((n_days, 2), dtype=np.int64)
        cur_pos = 0
        for dc in range(n_days):
            if dc in day_range_map:
                st_d, sp_d = day_range_map[dc]
                day_bounds[dc, 0] = st_d
                day_bounds[dc, 1] = sp_d
                cur_pos = sp_d
            else:
                day_bounds[dc, 0] = cur_pos
                day_bounds[dc, 1] = cur_pos

        day_n = np.zeros((N_MASK_GROUPS, n_days), dtype=np.int64)
        day_s_bb = np.zeros((N_MASK_GROUPS, n_days, n_b, n_b), dtype=np.float64)
        day_s_bf = np.zeros((N_MASK_GROUPS, n_days, n_b, n_f), dtype=np.float64)
        day_s_ff = np.zeros((N_MASK_GROUPS, n_days, n_f, n_f), dtype=np.float64)
        day_sum_b = np.zeros((N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
        day_sum_f = np.zeros((N_MASK_GROUPS, n_days, n_f), dtype=np.float64)
        day_v_by = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
        day_v_fy = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_f), dtype=np.float64)
        day_yy = np.zeros((n_targets, N_MASK_GROUPS, n_days), dtype=np.float64)
        day_v_bry = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_b), dtype=np.float64)
        day_v_fry = np.zeros((n_targets, N_MASK_GROUPS, n_days, n_f), dtype=np.float64)

        rank_shm_names = {
            "x_all": shm_x.name, "buck": shm_bk.name, "m_in": shm_mi.name,
            "y_all": shm_y.name, "br": shm_br.name, "fr": shm_fr.name,
        }
        n_chunks = min(16, len(day_ranges))
        chunks = [day_ranges[i::n_chunks] for i in range(n_chunks)]
        assert executor is not None
        r_futs = [
            executor.submit(_ranks_stats_shm_chunk_worker, (chk, n_rows, n_b, n_f, n_targets, rank_shm_names))
            for chk in chunks if chk
        ]
        for fut in as_completed(r_futs):
            for dc, dn, sbb, sbf, sff, sb, sf, vby, vfy, yy, vbry, vfry in fut.result():
                day_n[:, dc] = dn
                day_s_bb[:, dc] = sbb
                day_s_bf[:, dc] = sbf
                day_s_ff[:, dc] = sff
                day_sum_b[:, dc] = sb
                day_sum_f[:, dc] = sf
                day_v_by[:, :, dc] = vby
                day_v_fy[:, :, dc] = vfy
                day_yy[:, :, dc] = yy
                day_v_bry[:, :, dc] = vbry
                day_v_fry[:, :, dc] = vfry

        # 排秩结束后立即释放不再需要的 shm_bk
        try:
            shm_bk.close()
        except Exception:
            pass
        try:
            shm_bk.unlink()
        except Exception:
            pass
        shms.remove(shm_bk)

        stats = {
            "day_n": day_n, "day_s_bb": day_s_bb, "day_s_bf": day_s_bf, "day_s_ff": day_s_ff,
            "day_sum_b": day_sum_b, "day_sum_f": day_sum_f, "day_v_by": day_v_by,
            "day_v_fy": day_v_fy, "day_yy": day_yy, "day_v_bry": day_v_bry, "day_v_fry": day_v_fry,
        }
        shm_st, stats_meta = _pack_stats_dict_into_shm(stats)
        shms.append(shm_st)
        del stats, day_n, day_s_bb, day_s_bf, day_s_ff, day_sum_b, day_sum_f, day_v_by, day_v_fy, day_yy, day_v_bry, day_v_fry
        gc.collect()
        _malloc_trim()

        shm_names = {
            "x_all": shm_x.name, "b_ranks": shm_br.name,
            "f_ranks": shm_fr.name, "m_in": shm_mi.name, "y_base": shm_y.name,
        }

        raw_tasks: list[tuple[int, tuple[Any, ...]]] = []
        for blk in active_blocks:
            first_day = blk[0][0]
            first_day_code = day_to_code[first_day]
            va_start = int(blk[0][1].start)
            va_stop = int(blk[-1][1].stop)
            specs = []
            pre_end = None
            for t_i, key in enumerate(target_keys):
                pe_k, excl_ids, ov_rows, _, ov_std = fold_indices[key].matured_train_overrides(first_day)
                pre_end = pe_k if pre_end is None else pre_end
                specs.append((t_i, key, excl_ids, ov_rows, ov_std))
            assert pre_end is not None
            raw_tasks.append((
                pre_end,
                (
                    first_day, first_day_code, days_tuple, day_bounds, shm_st.name, stats_meta,
                    shm_names, n_rows, n_targets, pre_end, va_start, va_stop, specs,
                ),
            ))

        raw_tasks.sort(key=lambda it: -it[0])
        high_mem_mode = n_rows > 2_000_000 and total_threads >= 8
        # 大样本 (>2M 行，如 425d 15M 行) 用 4×4t 满载 16 核同时将并发 Dataset 峰值压至 ~11 GiB；
        # 小样本 (<=2M 行且折数少，如 16d 预检 4 折) 按 buy/sell 二分折为 8×2t 消除长尾折核闲置（0-ULP 等价）
        target_workers = min(4, max(1, total_threads // 4)) if high_mem_mode else min(16, total_threads)
        expanded_tasks: list[tuple[int, tuple[Any, ...]]] = []
        if (not high_mem_mode) and len(raw_tasks) * 2 <= target_workers:
            for pe_w, base_t in raw_tasks:
                specs_t = base_t[-1]
                buy_sp = [sp for sp in specs_t if sp[1].endswith("__buy")]
                sell_sp = [sp for sp in specs_t if sp[1].endswith("__sell")]
                if buy_sp and sell_sp and len(buy_sp) + len(sell_sp) == len(specs_t):
                    expanded_tasks.append((pe_w * len(buy_sp), (*base_t[:-1], buy_sp)))
                    expanded_tasks.append((pe_w * len(sell_sp), (*base_t[:-1], sell_sp)))
                else:
                    expanded_tasks.append((pe_w * len(specs_t), base_t))
            expanded_tasks.sort(key=lambda it: -it[0])
        else:
            expanded_tasks = raw_tasks

        n_par = min(target_workers, len(expanded_tasks))
        per_worker_threads = max(1, total_threads // n_par)
        worker_params = dict(params, num_threads=per_worker_threads, force_col_wise=True)

        payloads = [
            (*base_t, worker_params, num_boost_round, fdr_q_threshold, min_abs_t)
            for _, base_t in expanded_tasks
        ]

        in_flight = set()
        it = iter(payloads)
        for _ in range(min(n_par, len(payloads))):
            in_flight.add(executor.submit(_track_c_fold_shm_worker, next(it)))

        fold_audit_by_day: dict[str, dict[str, dict[str, Any]]] = {}
        while in_flight:
            done_fut = next(as_completed(in_flight))
            in_flight.remove(done_fut)
            fd_str, va_start, va_stop, fp0, fp1, fg0, fg1, fad = done_fut.result()
            for key, arr in fp0.items():
                preds_c0[key][va_start:va_stop] = arr
            for key, arr in fp1.items():
                preds_c1[key][va_start:va_stop] = arr
            for key, gv in fg0.items():
                gains_c0[key] += gv
            for key, gv in fg1.items():
                gains_c1[key] += gv
            if fad:
                fold_audit_by_day.setdefault(fd_str, {}).update(fad)
            try:
                in_flight.add(executor.submit(_track_c_fold_shm_worker, next(it)))
            except StopIteration:
                pass

        for fd_str in sorted(fold_audit_by_day.keys()):
            for key, ae in fold_audit_by_day[fd_str].items():
                admit_audits[key].append(ae)
    finally:
        for s_obj in shms:
            try:
                s_obj.close()
            except Exception:
                pass
            try:
                s_obj.unlink()
            except Exception:
                pass

    oof_mask = dates >= OOF
    for key in target_keys:
        if oof_mask.any():
            if not np.isfinite(preds_c0[key][oof_mask]).all() or not np.isfinite(preds_c1[key][oof_mask]).all():
                raise ValueError(f"板块 {board_str} 目标 {key} 折外预测未完整覆盖全部 OOF 样本")

    return preds_c0, preds_c1, gains_c0, gains_c1, admit_audits


# =============================================================================
# 事件紧凑数组打包、18截点+尾盘切片 SharedMemory 双锚评估与 OOF RankIC
# =============================================================================

_EVENT_ARRAY_SPECS: tuple[tuple[str, Any], ...] = (
    ("day_i", np.int32),
    ("code_j", np.int32),
    ("is_buy", np.bool_),
    ("is_chinext", np.bool_),
    ("is_wake", np.bool_),
    ("score", np.float64),
    ("m_in", np.int16),
    ("m_out", np.int16),
    ("pre_bid1", np.float64),
    ("pre_ask1", np.float64),
    ("liq", np.float64),
    ("halted", np.bool_),
    ("entry_vwap", np.float64),
    ("entry_vol", np.float64),
    ("entry_lock", np.bool_),
    ("exit_vwap", np.float64),
    ("exit_vol", np.float64),
    ("exit_lock", np.bool_),
    ("exit_bid1", np.float64),
    ("exit_ask1", np.float64),
    ("f5_px", np.float64),
    ("f5_dc", np.int16),
    ("f5_clk", np.int64),
    ("term_px", np.float64),
)

TRACK_C_SLICE_NAMES = (
    "am_open_0931_0945",
    "am_mid_0955_1120",
    "pm_1305_1435",
    "late_pm_1445_1450",
    "grid_18_only",
    "wakeup_only",
)


def _pack_events_arrays_for_block(
    *,
    tensors: LoadedTrackCMarketTensors,
    oof_set: set[str],
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    qf: Mapping[str, np.ndarray],
    net_edge_buy: np.ndarray,
    net_edge_sell: np.ndarray,
    is_wakeup_arr: np.ndarray,
    precomputed_liq: np.ndarray,
) -> dict[str, np.ndarray]:
    oof_day_flags = np.array([d in oof_set for d in tensors.days], dtype=bool)
    oof_row_mask = oof_day_flags[day_idx]

    trig_buy = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_buy) & (net_edge_buy > 0.0))
    trig_sell = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_sell) & (net_edge_sell > 0.0))
    # 硬断言双向互斥后同一行索引不共现
    if len(trig_buy) and len(trig_sell):
        if len(np.intersect1d(trig_buy, trig_sell)) != 0:
            raise RuntimeError("打包事件时发现同股同刻买卖双向冲突未清零")

    n_b, n_s = len(trig_buy), len(trig_sell)
    n_tot = n_b + n_s
    if n_tot == 0:
        return {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}

    rows = np.concatenate((trig_buy, trig_sell))
    is_buy = np.zeros(n_tot, dtype=np.bool_)
    is_buy[:n_b] = True

    d_ev = day_idx[rows].astype(np.int32, copy=False)
    c_ev = code_idx[rows].astype(np.int32, copy=False)
    score = np.concatenate((net_edge_buy[trig_buy], net_edge_sell[trig_sell])).astype(np.float64, copy=False)

    return {
        "day_i": d_ev,
        "code_j": c_ev,
        "is_buy": is_buy,
        "is_chinext": tensors.is_chinext[c_ev].astype(np.bool_, copy=False),
        "is_wake": is_wakeup_arr[rows].astype(np.bool_, copy=False),
        "score": score,
        "m_in": m_in_arr[rows].astype(np.int16, copy=False),
        "m_out": m_out_arr[rows].astype(np.int16, copy=False),
        "pre_bid1": qf["pre_bid1"][rows].astype(np.float64, copy=False),
        "pre_ask1": qf["pre_ask1"][rows].astype(np.float64, copy=False),
        "liq": precomputed_liq[rows].astype(np.float64, copy=False),
        "halted": qf["halted"][rows].astype(np.bool_, copy=False),
        "entry_vwap": qf["entry_1m_vwap"][rows].astype(np.float64, copy=False),
        "entry_vol": qf["entry_1m_volume"][rows].astype(np.float64, copy=False),
        "entry_lock": np.concatenate((qf["entry_1m_locked_buy"][trig_buy], qf["entry_1m_locked_sell"][trig_sell])).astype(np.bool_, copy=False),
        "exit_vwap": qf["exit_1m_vwap"][rows].astype(np.float64, copy=False),
        "exit_vol": qf["exit_1m_volume"][rows].astype(np.float64, copy=False),
        "exit_lock": np.concatenate((qf["exit_1m_locked_buy_pos"][trig_buy], qf["exit_1m_locked_sell_pos"][trig_sell])).astype(np.bool_, copy=False),
        "exit_bid1": qf["exit_bid1"][rows].astype(np.float64, copy=False),
        "exit_ask1": qf["exit_ask1"][rows].astype(np.float64, copy=False),
        "f5_px": np.concatenate((qf["f5_buy_px"][trig_buy], qf["f5_sell_px"][trig_sell])).astype(np.float64, copy=False),
        "f5_dc": np.concatenate((qf["f5_buy_day_code"][trig_buy], qf["f5_sell_day_code"][trig_sell])).astype(np.int16, copy=False),
        "f5_clk": np.concatenate((qf["f5_buy_clk"][trig_buy], qf["f5_sell_clk"][trig_sell])).astype(np.int64, copy=False),
        "term_px": qf["terminal_mark_px"][rows].astype(np.float64, copy=False),
    }


def _concat_event_array_dicts(parts: Sequence[Mapping[str, np.ndarray]]) -> dict[str, np.ndarray]:
    non_empty = [p for p in parts if len(p["day_i"]) > 0]
    if not non_empty:
        return {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}
    if len(non_empty) == 1:
        return {name: non_empty[0][name] for name, _ in _EVENT_ARRAY_SPECS}
    return {name: np.concatenate([p[name] for p in non_empty]) for name, _ in _EVENT_ARRAY_SPECS}


def _slice_mask_for_tag(cols: Mapping[str, np.ndarray], tag: str) -> np.ndarray | None:
    if tag == "all":
        return None
    if tag == "board_00":
        return ~cols["is_chinext"]
    if tag == "board_300":
        return cols["is_chinext"]
    if tag == "side_buy":
        return cols["is_buy"]
    if tag == "side_sell":
        return ~cols["is_buy"]
    if tag == "cell_00_buy":
        return (~cols["is_chinext"]) & cols["is_buy"]
    if tag == "cell_00_sell":
        return (~cols["is_chinext"]) & (~cols["is_buy"])
    if tag == "cell_300_buy":
        return cols["is_chinext"] & cols["is_buy"]
    if tag == "cell_300_sell":
        return cols["is_chinext"] & (~cols["is_buy"])
    if tag == "slice_am_open_0931_0945":
        return cols["m_in"] <= LABEL_TO_MIN_IDX["09:45"]
    if tag == "slice_am_mid_0955_1120":
        m_in = cols["m_in"]
        return (m_in > LABEL_TO_MIN_IDX["09:45"]) & (m_in <= IDX_1120)
    if tag == "slice_pm_1305_1435":
        m_in = cols["m_in"]
        return (m_in >= IDX_1301) & (m_in <= IDX_1435)
    if tag == "slice_late_pm_1445_1450":
        return cols["m_in"] > IDX_1435
    if tag == "slice_grid_18_only":
        return ~cols["is_wake"]
    if tag == "slice_wakeup_only":
        return cols["is_wake"]
    raise ValueError(f"未知双锚切片标签: {tag!r}")


def _materialize_signal_events_from_arrays(
    cols: Mapping[str, np.ndarray],
    days_tuple: tuple[str, ...],
    codes_tuple: tuple[str, ...],
    mask: np.ndarray | None = None,
) -> list[SignalEvent]:
    if mask is None:
        if len(cols["day_i"]) == 0:
            return []
        sel = None
    else:
        sel = np.flatnonzero(mask)
        if len(sel) == 0:
            return []

    def _get(name: str) -> list[Any]:
        arr = cols[name]
        return arr.tolist() if sel is None else arr[sel].tolist()

    clk_list = CLOCK_NS.tolist()
    ev_cls = SignalEvent
    return [
        ev_cls(
            date=days_tuple[di], code=codes_tuple[cj], side="buy" if ib else "sell", score=sc,
            max_feature_available_at_ns=clk_list[mi], decision_at_ns=clk_list[mi],
            exec_window_start_ns=clk_list[mi] + 1, exec_window_end_ns=clk_list[mi + 1],
            exit_decision_at_ns=clk_list[mo],
            pre_bid1=pb, pre_ask1=pa, prior_20d_3m_turnover_median_rmb=lq, pre_halted=hl,
            board="300" if icx else "00",
            entry_1m_vwap=evw, entry_1m_volume=evo, entry_1m_locked=elk,
            exit_1m_vwap=xvw, exit_1m_volume=xvo, exit_1m_locked=xlk,
            exit_bid1=xb, exit_ask1=xa, exit_halted=hl, adj_ratio=1.0,
            f5_exit_price=fpx, f5_exit_date=days_tuple[fdc] if fdc >= 0 else "open",
            f5_exit_clock_ns=fclk, delisted=False, terminal_mark_price=tpx,
        )
        for (
            di, cj, ib, icx, sc, mi, mo, pb, pa, lq, hl,
            evw, evo, elk, xvw, xvo, xlk, xb, xa, fpx, fdc, fclk, tpx,
        ) in zip(
            _get("day_i"), _get("code_j"), _get("is_buy"), _get("is_chinext"), _get("score"),
            _get("m_in"), _get("m_out"), _get("pre_bid1"), _get("pre_ask1"), _get("liq"), _get("halted"),
            _get("entry_vwap"), _get("entry_vol"), _get("entry_lock"),
            _get("exit_vwap"), _get("exit_vol"), _get("exit_lock"),
            _get("exit_bid1"), _get("exit_ask1"), _get("f5_px"), _get("f5_dc"), _get("f5_clk"), _get("term_px"),
        )
    ]


def _pack_event_columns_into_single_shm(
    cols: Mapping[str, np.ndarray],
) -> tuple[shared_memory.SharedMemory, dict[str, int]]:
    n_ev = int(len(cols["day_i"]))
    offsets: dict[str, int] = {}
    cursor = 0
    for name, dt in _EVENT_ARRAY_SPECS:
        cursor = (cursor + 7) & ~7
        offsets[name] = cursor
        cursor += n_ev * np.dtype(dt).itemsize
    shm = shared_memory.SharedMemory(create=True, size=max(1, cursor))
    for name, dt in _EVENT_ARRAY_SPECS:
        src = np.ascontiguousarray(cols[name], dtype=dt)
        np.ndarray((n_ev,), dtype=dt, buffer=shm.buf, offset=offsets[name])[:] = src
    return shm, offsets


def _eval_shm_slice_worker(task: tuple[Any, ...]) -> tuple[str, str, list[tuple[str, DualAnchorReport]]]:
    h_key, tag, modes, n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date = task
    if n_ev == 0:
        with _single_thread_blas_ctx():
            reps = [
                (mode, evaluate_dual_anchor([], oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date))
                for mode in modes
            ]
        return h_key, tag, reps

    shm = _open_shm_untracked(shm_name)
    try:
        cols = {
            name: np.ndarray((n_ev,), dtype=dt, buffer=shm.buf, offset=col_offsets[name])
            for name, dt in _EVENT_ARRAY_SPECS
        }
        mask = _slice_mask_for_tag(cols, tag)
        ev_list = _materialize_signal_events_from_arrays(cols, days_tuple, codes_tuple, mask)
    finally:
        try:
            shm.close()
        except Exception:
            pass

    with _single_thread_blas_ctx():
        reps = [
            (mode, evaluate_dual_anchor(ev_list, oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date))
            for mode in modes
        ]
    del ev_list
    _malloc_trim()
    return h_key, tag, reps


def _combine_disjoint_stage3_anchor(a: AnchorEvalResult, b: AnchorEvalResult) -> AnchorEvalResult:
    assert a.account_daily_pnl_bp is not None and b.account_daily_pnl_bp is not None
    oof_dates = a.oof_dates
    acct_arr = np.asarray(a.account_daily_pnl_bp, dtype=np.float64) + np.asarray(b.account_daily_pnl_bp, dtype=np.float64)
    acct_hac = summarize_daily_series(oof_dates, acct_arr)
    months = sorted({d[:7] for d in oof_dates})
    m_arr = np.array([d[:7] for d in oof_dates], dtype=object)
    by_m = {m: float(acct_arr[m_arr == m].mean()) for m in months}
    worst_3m = dict(sorted(by_m.items(), key=lambda kv: (kv[1], kv[0]))[:3])
    return AnchorEvalResult(
        anchor_name=a.anchor_name, position_mode=a.position_mode, oof_dates=oof_dates,
        daily_net_bp=tuple(0.0 for _ in oof_dates), daily_hac=acct_hac,
        daily_total_net_bp=tuple(float(x) for x in acct_arr), daily_total_hac=acct_hac,
        total_triggers=a.total_triggers + b.total_triggers,
        filled_trades=a.filled_trades + b.filled_trades,
        active_days=int(np.sum(acct_arr != 0.0)),
        blocked_overlap_count=a.blocked_overlap_count + b.blocked_overlap_count,
        blocked_entry_lock_count=a.blocked_entry_lock_count + b.blocked_entry_lock_count,
        blocked_no_volume_count=a.blocked_no_volume_count + b.blocked_no_volume_count,
        skipped_below_20k_count=a.skipped_below_20k_count + b.skipped_below_20k_count,
        f5_deferred_count=a.f5_deferred_count + b.f5_deferred_count,
        by_side={}, by_board={}, worst_3_months=worst_3m,
        principal_rmb=a.principal_rmb,
        total_notional_rmb=(a.total_notional_rmb or 0.0) + (b.total_notional_rmb or 0.0),
        total_pnl_rmb=(a.total_pnl_rmb or 0.0) + (b.total_pnl_rmb or 0.0),
        avg_daily_turnover_pct=(a.avg_daily_turnover_pct or 0.0) + (b.avg_daily_turnover_pct or 0.0),
        account_daily_pnl_bp=tuple(float(x) for x in acct_arr),
        account_daily_hac=acct_hac,
    )


def _combine_disjoint_stage3_reports(r_a: DualAnchorReport, r_b: DualAnchorReport) -> DualAnchorReport:
    return DualAnchorReport(
        position_mode="stage3_100k_compromise",
        oof_dates=r_a.oof_dates,
        neutral_vwap=_combine_disjoint_stage3_anchor(r_a.neutral_vwap, r_b.neutral_vwap),
        pessimistic_touch=_combine_disjoint_stage3_anchor(r_a.pessimistic_touch, r_b.pessimistic_touch),
        kernel_sha256=r_a.kernel_sha256,
        database_queries=0,
    )


def _evaluate_horizons_shm_parallel(
    event_arrays_by_h: Mapping[str, Mapping[str, np.ndarray]],
    *,
    days_tuple: tuple[str, ...],
    codes_tuple: tuple[str, ...],
    oof_dates: tuple[str, ...],
    book_depth: BookDepthTable,
    through_date: str,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, DualAnchorReport]]]:
    base_tags = (
        "all", "board_00", "board_300", "side_buy", "side_sell",
        "cell_00_buy", "cell_00_sell", "cell_300_buy", "cell_300_sell",
    )
    all_tags = base_tags + tuple(f"slice_{s}" for s in TRACK_C_SLICE_NAMES)
    stage2_only_tags = frozenset({"board_00", "board_300", "side_buy", "side_sell"})
    split_mode_tags = frozenset({"all", "slice_grid_18_only", "slice_wakeup_only"})

    raw_by_h: dict[str, dict[str, DualAnchorReport]] = {h: {} for h in HORIZON_KEYS}

    if executor is None or os.name != "posix":
        for h_key in HORIZON_KEYS:
            cols = event_arrays_by_h[h_key]
            for tag in all_tags:
                mask = _slice_mask_for_tag(cols, tag)
                ev_list = _materialize_signal_events_from_arrays(cols, days_tuple, codes_tuple, mask)
                modes = ("stage2_unit",) if tag in stage2_only_tags else ("stage2_unit", "stage3_100k_compromise")
                for mode in modes:
                    rep = evaluate_dual_anchor(
                        ev_list, oof_dates=oof_dates, book_depth=book_depth,
                        position_mode=mode, through_date=through_date,
                    )
                    raw_by_h[h_key][mode if tag == "all" else f"{tag}_{mode}"] = rep
    else:
        all_shms: list[shared_memory.SharedMemory] = []
        try:
            tasks: list[tuple[int, int, tuple[Any, ...]]] = []
            for h_key in HORIZON_KEYS:
                cols = event_arrays_by_h[h_key]
                n_ev = int(len(cols["day_i"]))
                shm_name = ""
                col_offsets: dict[str, int] = {}
                if n_ev > 0:
                    shm_obj, col_offsets = _pack_event_columns_into_single_shm(cols)
                    all_shms.append(shm_obj)
                    shm_name = shm_obj.name
                for tag in all_tags:
                    if n_ev == 0:
                        est_cnt = 0
                    elif tag == "all":
                        est_cnt = n_ev
                    else:
                        m = _slice_mask_for_tag(cols, tag)
                        est_cnt = int(np.sum(m)) if m is not None else n_ev
                    if tag in stage2_only_tags:
                        tasks.append((est_cnt, est_cnt, (h_key, tag, ("stage2_unit",), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))
                    elif tag in split_mode_tags and est_cnt >= 150_000:
                        for mode in ("stage2_unit", "stage3_100k_compromise"):
                            tasks.append((est_cnt, est_cnt, (h_key, tag, (mode,), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))
                    else:
                        tasks.append((est_cnt * 2, est_cnt, (h_key, tag, ("stage2_unit", "stage3_100k_compromise"), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))

            tasks.sort(key=lambda it: -it[0])
            max_workers_cap = min(16, os.cpu_count() or 16)
            max_in_flight_events = 16_000_000
            pending = list(tasks)
            in_flight_map: dict[Any, int] = {}
            in_flight_events = 0

            def _dispatch() -> None:
                nonlocal in_flight_events
                idx_p = 0
                while idx_p < len(pending) and len(in_flight_map) < max_workers_cap:
                    _, ev_cnt, payload = pending[idx_p]
                    if (not in_flight_map) or (in_flight_events + ev_cnt <= max_in_flight_events):
                        pending.pop(idx_p)
                        in_flight_map[executor.submit(_eval_shm_slice_worker, payload)] = ev_cnt
                        in_flight_events += ev_cnt
                    else:
                        idx_p += 1

            _dispatch()
            while in_flight_map:
                done_fut = next(as_completed(in_flight_map))
                in_flight_events -= in_flight_map.pop(done_fut)
                h_key, tag, reps = done_fut.result()
                for mode, rep in reps:
                    raw_by_h[h_key][mode if tag == "all" else f"{tag}_{mode}"] = rep
                _dispatch()
        finally:
            for s in all_shms:
                try:
                    s.close()
                except Exception:
                    pass
                try:
                    s.unlink()
                except Exception:
                    pass

    for h_key in HORIZON_KEYS:
        rr = raw_by_h[h_key]
        rr["board_00_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_buy_stage3_100k_compromise"], rr["cell_00_sell_stage3_100k_compromise"]
        )
        rr["board_300_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_300_buy_stage3_100k_compromise"], rr["cell_300_sell_stage3_100k_compromise"]
        )
        rr["side_buy_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_buy_stage3_100k_compromise"], rr["cell_300_buy_stage3_100k_compromise"]
        )
        rr["side_sell_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
            rr["cell_00_sell_stage3_100k_compromise"], rr["cell_300_sell_stage3_100k_compromise"]
        )

    docs_by_h: dict[str, dict[str, Any]] = {}
    for h_key in HORIZON_KEYS:
        rr = raw_by_h[h_key]
        docs_by_h[h_key] = {
            "stage2_unit": rr["stage2_unit"].to_dict(),
            "stage3_100k_compromise": rr["stage3_100k_compromise"].to_dict(),
            "board_x_side_cells": {
                f"{b}_{s}": {
                    "stage2_unit": rr[f"cell_{b}_{s}_stage2_unit"].to_dict(),
                    "stage3_100k_compromise": rr[f"cell_{b}_{s}_stage3_100k_compromise"].to_dict(),
                }
                for b in XSHE_BOARDS
                for s in SIDES
            },
            "session_and_trigger_slices": {
                sl_name: {
                    "stage2_unit": rr[f"slice_{sl_name}_stage2_unit"].to_dict(),
                    "stage3_100k_compromise": rr[f"slice_{sl_name}_stage3_100k_compromise"].to_dict(),
                }
                for sl_name in TRACK_C_SLICE_NAMES
            },
        }
    return docs_by_h, raw_by_h


def _eval_shm_slice_worker_arm(task: tuple[Any, ...]) -> tuple[str, str, str, list[tuple[str, DualAnchorReport]]]:
    arm_id, h_key, tag, modes, n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date = task
    _, _, reps = _eval_shm_slice_worker(
        (h_key, tag, modes, n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)
    )
    return arm_id, h_key, tag, reps


def _evaluate_two_arms_horizons_shm_parallel(
    arms_events: Mapping[str, Mapping[str, Mapping[str, np.ndarray]]],
    *,
    days_tuple: tuple[str, ...],
    codes_tuple: tuple[str, ...],
    oof_dates: tuple[str, ...],
    book_depth: BookDepthTable,
    through_date: str,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, dict[str, DualAnchorReport]]]]:
    """合并 Arm C0 与 Arm C1 全部 5 期限 × 15 切片至单一 LPT 16 核 SharedMemory 波次，消除串行尾障。"""
    if executor is None or os.name != "posix":
        docs_out: dict[str, dict[str, dict[str, Any]]] = {}
        raw_out: dict[str, dict[str, dict[str, DualAnchorReport]]] = {}
        for arm_id, ev_by_h in arms_events.items():
            docs_out[arm_id], raw_out[arm_id] = _evaluate_horizons_shm_parallel(
                ev_by_h, days_tuple=days_tuple, codes_tuple=codes_tuple,
                oof_dates=oof_dates, book_depth=book_depth, through_date=through_date, executor=None,
            )
        return docs_out, raw_out

    base_tags = (
        "all", "board_00", "board_300", "side_buy", "side_sell",
        "cell_00_buy", "cell_00_sell", "cell_300_buy", "cell_300_sell",
    )
    all_tags = base_tags + tuple(f"slice_{s}" for s in TRACK_C_SLICE_NAMES)
    stage2_only_tags = frozenset({"board_00", "board_300", "side_buy", "side_sell"})
    split_mode_tags = frozenset({"all", "slice_grid_18_only", "slice_wakeup_only"})

    raw_by_arm: dict[str, dict[str, dict[str, DualAnchorReport]]] = {
        arm_id: {h: {} for h in HORIZON_KEYS} for arm_id in arms_events
    }
    all_shms: list[shared_memory.SharedMemory] = []
    try:
        tasks: list[tuple[int, int, tuple[Any, ...]]] = []
        for arm_id, ev_by_h in arms_events.items():
            for h_key in HORIZON_KEYS:
                cols = ev_by_h[h_key]
                n_ev = int(len(cols["day_i"]))
                shm_name = ""
                col_offsets: dict[str, int] = {}
                if n_ev > 0:
                    shm_obj, col_offsets = _pack_event_columns_into_single_shm(cols)
                    all_shms.append(shm_obj)
                    shm_name = shm_obj.name
                for tag in all_tags:
                    if n_ev == 0:
                        est_cnt = 0
                    elif tag == "all":
                        est_cnt = n_ev
                    else:
                        m = _slice_mask_for_tag(cols, tag)
                        est_cnt = int(np.sum(m)) if m is not None else n_ev
                    if tag in stage2_only_tags:
                        tasks.append((est_cnt, est_cnt, (arm_id, h_key, tag, ("stage2_unit",), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))
                    elif tag in split_mode_tags and est_cnt >= 150_000:
                        for mode in ("stage2_unit", "stage3_100k_compromise"):
                            tasks.append((est_cnt, est_cnt, (arm_id, h_key, tag, (mode,), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))
                    else:
                        tasks.append((est_cnt * 2, est_cnt, (arm_id, h_key, tag, ("stage2_unit", "stage3_100k_compromise"), n_ev, shm_name, col_offsets, days_tuple, codes_tuple, oof_dates, book_depth, through_date)))

        tasks.sort(key=lambda it: -it[0])
        max_workers_cap = min(16, os.cpu_count() or 16)
        max_in_flight_events = 12_000_000
        pending = list(tasks)
        in_flight_map: dict[Any, int] = {}
        in_flight_events = 0

        def _dispatch() -> None:
            nonlocal in_flight_events
            idx_p = 0
            while idx_p < len(pending) and len(in_flight_map) < max_workers_cap:
                _, ev_cnt, payload = pending[idx_p]
                if (not in_flight_map) or (in_flight_events + ev_cnt <= max_in_flight_events):
                    pending.pop(idx_p)
                    in_flight_map[executor.submit(_eval_shm_slice_worker_arm, payload)] = ev_cnt
                    in_flight_events += ev_cnt
                else:
                    idx_p += 1

        _dispatch()
        while in_flight_map:
            done_fut = next(as_completed(in_flight_map))
            in_flight_events -= in_flight_map.pop(done_fut)
            arm_id, h_key, tag, reps = done_fut.result()
            for mode, rep in reps:
                raw_by_arm[arm_id][h_key][mode if tag == "all" else f"{tag}_{mode}"] = rep
            _dispatch()
    finally:
        for s in all_shms:
            try:
                s.close()
            except Exception:
                pass
            try:
                s.unlink()
            except Exception:
                pass

    docs_by_arm: dict[str, dict[str, dict[str, Any]]] = {}
    for arm_id in arms_events:
        docs_by_h: dict[str, dict[str, Any]] = {}
        for h_key in HORIZON_KEYS:
            rr = raw_by_arm[arm_id][h_key]
            rr["board_00_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
                rr["cell_00_buy_stage3_100k_compromise"], rr["cell_00_sell_stage3_100k_compromise"]
            )
            rr["board_300_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
                rr["cell_300_buy_stage3_100k_compromise"], rr["cell_300_sell_stage3_100k_compromise"]
            )
            rr["side_buy_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
                rr["cell_00_buy_stage3_100k_compromise"], rr["cell_300_buy_stage3_100k_compromise"]
            )
            rr["side_sell_stage3_100k_compromise"] = _combine_disjoint_stage3_reports(
                rr["cell_00_sell_stage3_100k_compromise"], rr["cell_300_sell_stage3_100k_compromise"]
            )
            docs_by_h[h_key] = {
                "stage2_unit": rr["stage2_unit"].to_dict(),
                "stage3_100k_compromise": rr["stage3_100k_compromise"].to_dict(),
                "board_x_side_cells": {
                    f"{b}_{s}": {
                        "stage2_unit": rr[f"cell_{b}_{s}_stage2_unit"].to_dict(),
                        "stage3_100k_compromise": rr[f"cell_{b}_{s}_stage3_100k_compromise"].to_dict(),
                    }
                    for b in XSHE_BOARDS
                    for s in SIDES
                },
                "session_and_trigger_slices": {
                    sl_name: {
                        "stage2_unit": rr[f"slice_{sl_name}_stage2_unit"].to_dict(),
                        "stage3_100k_compromise": rr[f"slice_{sl_name}_stage3_100k_compromise"].to_dict(),
                    }
                    for sl_name in TRACK_C_SLICE_NAMES
                },
            }
        docs_by_arm[arm_id] = docs_by_h
    return docs_by_arm, raw_by_arm


def _compute_oof_daily_rank_ic_hac(
    day_slices: Mapping[str, slice],
    oof_dates: Sequence[str],
    scores: np.ndarray,
    realized_bp: np.ndarray,
) -> dict[str, Any]:
    ic_vals = np.zeros(len(oof_dates), dtype=np.float64)
    for i, d in enumerate(oof_dates):
        sl = day_slices.get(d)
        if sl is None or (sl.stop - sl.start) < 5:
            continue
        s = scores[sl]
        y = realized_bp[sl]
        ok = np.isfinite(s) & np.isfinite(y)
        if int(ok.sum()) < 5:
            continue
        so, yo = s[ok], y[ok]
        if float(np.ptp(so)) <= 1e-12 or float(np.ptp(yo)) <= 1e-12:
            continue
        c = float(np.corrcoef(rankdata(so, method="average"), rankdata(yo, method="average"))[0, 1])
        ic_vals[i] = c if math.isfinite(c) else 0.0
    st = summarize_daily_series(oof_dates, ic_vals)
    return {
        "n_days": st["n_days"],
        "lag": st["lag"],
        "mean_ic": st["mean_bp"],
        "se_ic": st["se_bp"],
        "t_stat": st["t_stat"],
        "ci95_low_ic": st["ci95_low_bp"],
        "ci95_high_ic": st["ci95_high_bp"],
        "annualized_ic_ir": st["annualized_sharpe"],
        "positive_days_rate": st["win_days_rate"],
    }


def _release_heavy_tensors_post_extract(tensors: LoadedTrackCMarketTensors) -> None:
    tensors.mu20_amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.sd20_amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.l2_inc = np.empty((0, 0, 0, 0), dtype=np.int32)
    tensors.l2_z_t2o = np.empty((0, 0, 0), dtype=np.float32)
    tensors.l2_z_c2o = np.empty((0, 0, 0), dtype=np.float32)
    tensors.l2_z_f1s = np.empty((0, 0, 0), dtype=np.float32)
    tensors.l2_z_flow = np.empty((0, 0, 0), dtype=np.float32)
    tensors.base20_amihud_15m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.grid18_vol20_15m_bp = np.empty((0, 0, 0), dtype=np.float32)
    tensors.g2_auction_imb = np.empty((0, 0), dtype=np.float32)
    tensors.g2_auction_rev = np.empty((0, 0), dtype=np.float32)
    tensors.g2_prev_closeauc = np.empty((0, 0), dtype=np.float32)
    tensors.g2_tplusone_gainmass = np.empty((0, 0), dtype=np.float32)
    tensors.szse344_dir_taker = np.empty((0, 0), dtype=np.float32)
    tensors.szse344_dir_cph = np.empty((0, 0), dtype=np.float32)
    tensors.szse344_trait20d = np.empty((0, 0), dtype=np.float32)
    tensors.szse344_surprise = np.empty((0, 0), dtype=np.float32)
    tensors.szse344_by_day.clear()
    gc.collect()
    _malloc_trim()


def _release_remaining_tensors_pre_eval(tensors: LoadedTrackCMarketTensors) -> None:
    tensors.close_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.low_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.high_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.vol_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.amt_1m = np.empty((0, 0, 0), dtype=np.float32)
    tensors.same_day_f5_sell_min = None
    tensors.same_day_f5_buy_min = None
    gc.collect()
    _malloc_trim()


def _factor_screen_shm_worker(task: tuple[Any, ...]) -> dict[str, Any]:
    """按互不相交日期切片并行调用 `accumulate_orthogonal_factor_sections`，单工兵仅读 ~19 天零全表拷贝。"""
    row_start, row_stop, n_rows, shm_names, oof_dates, slot_vocab = task
    shms: list[shared_memory.SharedMemory] = []

    def _open(name: str, shape: tuple[int, ...], dtype: Any) -> np.ndarray:
        s = _open_shm_untracked(name)
        shms.append(s)
        return np.ndarray(shape, dtype=dtype, buffer=s.buf)

    try:
        sl = slice(int(row_start), int(row_stop))
        d_idx = _open(shm_names["d_idx"], (n_rows,), np.int16)[sl]
        s_idx = _open(shm_names["s_idx"], (n_rows,), np.int16)[sl]
        m_in = _open(shm_names["m_in"], (n_rows,), np.int16)[sl]
        x_base42 = _open(shm_names["x_base42"], (n_rows, len(BASE_42_FEATURES)), np.float32)[sl]
        x_cand26 = _open(shm_names["x_cand26"], (n_rows, len(TRACK_C_26_FEATURES)), np.float32)[sl]
        liq = _open(shm_names["liq"], (n_rows,), np.float32)[sl]
        hs_eff = _open(shm_names["hs_eff"], (n_rows,), np.float32)[sl]
        f5_sell = _open(shm_names["f5_sell"], (n_rows,), np.bool_)[sl]
        y_all = _open(shm_names["y_all"], (len(HORIZON_KEYS), n_rows), np.float32)[:, sl]

        oof_arr = np.asarray(oof_dates, dtype="<U10")
        slot_arr = np.asarray(slot_vocab, dtype="<U16")
        dates_s = oof_arr[d_idx]
        slots_s = slot_arr[s_idx]
        dec_ns = CLOCK_NS[m_in.astype(np.intp)]

        cand_map = {TRACK_C_26_FEATURES[i]: x_cand26[:, i] for i in range(len(TRACK_C_26_FEATURES))}
        mask_ge_935 = m_in >= IDX_0935
        mask_ge_3 = m_in >= 3
        mask_ge_1435 = m_in >= IDX_1435
        active_masks: dict[str, np.ndarray] = {}
        for i in TODAY_0935_ONLY_ALPHA_INDICES:
            active_masks[ALPHA_22_FEATURES[i]] = mask_ge_935
        active_masks[ALPHA_22_FEATURES[SECTOR_LEADER_3M_ALPHA_IDX]] = mask_ge_3
        active_masks[ALPHA_22_FEATURES[FUT_LEAD_3M_ALPHA_IDX]] = mask_ge_935
        active_masks[ALPHA_22_FEATURES[LATE_PM_1435_ALPHA_IDX]] = mask_ge_1435

        clean_by_h = {h: y_all[hi] for hi, h in enumerate(HORIZON_KEYS)}
        with _single_thread_blas_ctx():
            acc = accumulate_orthogonal_factor_sections(
                dates=dates_s,
                slot_keys=slots_s,
                feature_available_at_ns=dec_ns,
                decision_at_ns=dec_ns,
                candidate_factors=cand_map,
                clean_residual_bp_by_horizon=clean_by_h,
                arrival_half_spread_bp=hs_eff,
                prior_liquidity_rmb=liq,
                base_factors=x_base42,
                f5_lock_flags=f5_sell,
                oof_dates=oof_dates,
                active_row_masks=active_masks,
            )
        return acc
    finally:
        for s in shms:
            try:
                s.close()
            except Exception:
                pass
        gc.collect()
        _malloc_trim()


def run_independent_factor_screen_ledger(
    oof_board_dumps: Sequence[Path],
    *,
    oof_dates: tuple[str, ...],
    ledger_path: Path,
    batch_id: str = "factor_screen_xshe_batch1",
    executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """物理单向隔离的独立全 OOF 多期限正交因子海选（仅在 Arm C0/C1 策略全部预测完毕后运行）：

    逐板流式读取暂存 OOF 特征（每板截面 `00_*` / `300_*` 严格互斥，峰值内存 < 8 GiB），
    按 OOF 日期切分为 16 路并行调用 `factor_factory.accumulate_orthogonal_factor_sections`
    并经 `finalize_orthogonal_factor_batch` 精确汇总全部 26 项候选原子特征的正交衰减谱与锁死 Hazard AUC，
    持久化登记至 `factor_screen_ledger.json`。
    """
    valid_dumps = [p for p in oof_board_dumps if p.is_file()]
    if not valid_dumps:
        raise RuntimeError("独立 FactorScreenLedger 缺少 OOF 特征缓存")

    day_to_i = {d: i for i, d in enumerate(oof_dates)}
    all_accs: list[dict[str, Any]] = []
    buy_xh_parts: list[np.ndarray] = []
    buy_f5_parts: list[np.ndarray] = []

    for dump_p in valid_dumps:
        with np.load(dump_p, allow_pickle=False) as z:
            dates_b = z["dates"]
            slot_keys_b = z["slot_keys"]
            m_in_b = z["m_in"].astype(np.int16, copy=False)
            x_base42_b = z["x_base42"].astype(np.float32, copy=False)
            x_alpha22_b = z["x_alpha22"].astype(np.float32, copy=False)
            x_haz_sell_b = z["x_haz_sell"].astype(np.float32, copy=False)
            buy_xh_parts.append(z["x_haz_buy"].astype(np.float32, copy=True))
            buy_f5_parts.append(z["f5_buy_15m"].astype(bool, copy=True))
            liq_b = z["liq"].astype(np.float32, copy=False)
            hs_eff_b = z["hs_eff"].astype(np.float32, copy=False)
            f5_sell_b = z["f5_sell_15m"].astype(bool, copy=False)
            y_mat_b = np.vstack([z[f"y_signed_{h}"].astype(np.float32, copy=False) for h in HORIZON_KEYS])

        n_b_rows = len(m_in_b)
        if n_b_rows == 0:
            continue

        uniq_d_b, d_inv_b = np.unique(dates_b, return_inverse=True)
        d_map_b = np.array([day_to_i[str(d)] for d in uniq_d_b.tolist()], dtype=np.int16)
        d_idx_b = d_map_b[d_inv_b]
        is_mono_d = (n_b_rows <= 1) or bool(np.all(d_idx_b[:-1] <= d_idx_b[1:]))

        if executor is not None and os.name == "posix" and n_b_rows >= 5_000 and is_mono_d:
            uniq_slots, s_inv = np.unique(slot_keys_b, return_inverse=True)
            slot_vocab = tuple(str(s) for s in uniq_slots.tolist())
            s_idx_b = s_inv.astype(np.int16)
            x_cand26_b = np.hstack((x_alpha22_b, x_haz_sell_b)).astype(np.float32, copy=False)
            del dates_b, slot_keys_b, x_alpha22_b, x_haz_sell_b

            # 找到全部连续交易日边界并划分为最多 16 个连续日期分片（同日永不被拆开）
            ch = np.flatnonzero(d_idx_b[1:] != d_idx_b[:-1]) + 1 if n_b_rows > 1 else np.empty(0, dtype=np.intp)
            day_starts = np.r_[0, ch]
            day_stops = np.r_[ch, n_b_rows]
            n_present_days = len(day_starts)
            n_shards = min(16, max(1, n_present_days))
            shard_edges = np.linspace(0, n_present_days, n_shards + 1, dtype=np.intp)
            row_spans = [
                (int(day_starts[int(shard_edges[i])]), int(day_stops[int(shard_edges[i + 1]) - 1]))
                for i in range(n_shards)
                if int(shard_edges[i + 1]) > int(shard_edges[i])
            ]

            shms: list[shared_memory.SharedMemory] = []

            def _put(arr: np.ndarray) -> shared_memory.SharedMemory:
                src = np.ascontiguousarray(arr)
                s = shared_memory.SharedMemory(create=True, size=max(1, src.nbytes))
                shms.append(s)
                np.ndarray(src.shape, dtype=src.dtype, buffer=s.buf)[:] = src
                return s

            try:
                shm_names = {
                    "d_idx": _put(d_idx_b).name,
                    "s_idx": _put(s_idx_b).name,
                    "m_in": _put(m_in_b).name,
                    "x_base42": _put(x_base42_b).name,
                    "x_cand26": _put(x_cand26_b).name,
                    "liq": _put(liq_b).name,
                    "hs_eff": _put(hs_eff_b).name,
                    "f5_sell": _put(f5_sell_b).name,
                    "y_all": _put(y_mat_b).name,
                }
                del d_idx_b, s_idx_b, m_in_b, x_base42_b, x_cand26_b, liq_b, hs_eff_b, f5_sell_b, y_mat_b
                gc.collect()
                _malloc_trim()

                futs = [
                    executor.submit(_factor_screen_shm_worker, (r0, r1, n_b_rows, shm_names, oof_dates, slot_vocab))
                    for r0, r1 in row_spans
                ]
                for fut in as_completed(futs):
                    all_accs.append(fut.result())
            finally:
                for s in shms:
                    try:
                        s.close()
                    except Exception:
                        pass
                    try:
                        s.unlink()
                    except Exception:
                        pass
        else:
            cand_map: dict[str, np.ndarray] = {}
            for c_i, cname in enumerate(ALPHA_22_FEATURES):
                cand_map[cname] = x_alpha22_b[:, c_i]
            for h_i, hname in enumerate(HAZARD_NEW_4_FEATURES):
                cand_map[hname] = x_haz_sell_b[:, h_i]
            mask_ge_935 = m_in_b >= IDX_0935
            mask_ge_3 = m_in_b >= 3
            mask_ge_1435 = m_in_b >= IDX_1435
            active_masks: dict[str, np.ndarray] = {}
            for c_i in TODAY_0935_ONLY_ALPHA_INDICES:
                active_masks[ALPHA_22_FEATURES[c_i]] = mask_ge_935
            active_masks[ALPHA_22_FEATURES[SECTOR_LEADER_3M_ALPHA_IDX]] = mask_ge_3
            active_masks[ALPHA_22_FEATURES[FUT_LEAD_3M_ALPHA_IDX]] = mask_ge_935
            active_masks[ALPHA_22_FEATURES[LATE_PM_1435_ALPHA_IDX]] = mask_ge_1435

            dec_ns = CLOCK_NS[m_in_b.astype(np.intp)]
            clean_by_h = {h: y_mat_b[hi] for hi, h in enumerate(HORIZON_KEYS)}
            all_accs.append(
                accumulate_orthogonal_factor_sections(
                    dates=dates_b,
                    slot_keys=slot_keys_b,
                    feature_available_at_ns=dec_ns,
                    decision_at_ns=dec_ns,
                    candidate_factors=cand_map,
                    clean_residual_bp_by_horizon=clean_by_h,
                    arrival_half_spread_bp=hs_eff_b,
                    prior_liquidity_rmb=liq_b,
                    base_factors=x_base42_b,
                    f5_lock_flags=f5_sell_b,
                    oof_dates=oof_dates,
                    active_row_masks=active_masks,
                )
            )
            del dates_b, slot_keys_b, m_in_b, x_base42_b, x_alpha22_b, x_haz_sell_b, clean_by_h, y_mat_b
        gc.collect()
        _malloc_trim()

    # 补充买侧 Hazard 4 特征对买侧跌停 F5 锁死的单因子 AUC（写入 hazard_calibration_audit.json）
    x_haz_buy_all = np.vstack(buy_xh_parts)
    f5_buy_all = np.concatenate(buy_f5_parts)
    del buy_xh_parts, buy_f5_parts
    buy_haz_aucs: dict[str, float | None] = {}
    for h_i, hname in enumerate(HAZARD_NEW_4_FEATURES):
        buy_haz_aucs[hname] = _binary_auc_fast(x_haz_buy_all[:, h_i], f5_buy_all)
    del x_haz_buy_all, f5_buy_all

    batch_rep = finalize_orthogonal_factor_batch(all_accs)
    ledger = FactorScreenLedger(ledger_path, market="XSHE")
    ledger_doc = ledger.record_batch(batch_id, batch_rep)
    gc.collect()
    _malloc_trim()
    return ledger_doc, {"batch_report": batch_rep, "buy_side_hazard_15m_auc": buy_haz_aucs}


def build_track_c_paired_delta_and_attribution(
    arm_c0_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm_c1_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm_c0_doc: Mapping[str, Any],
    arm_c1_doc: Mapping[str, Any],
    spec: WaveSpec,
    *,
    wave1_reference_dir: Path | None = None,
) -> dict[str, Any]:
    """调用冻结 `eval_kernel.compare_dual_anchor_reports`（含 `assert_symmetric_arm_gating` 硬校验）
    计算 Arm C1 相对对称基线 Arm C0 的整户日总净收益增量与全切片拆账，并附 Wave 1 机制修复历史对账桥。
    """
    gating = spec.arm_gating_contract
    assert gating is not None
    b_gate = gating["baseline_gating"]
    c_gate = gating["candidate_gating"]
    v_dim = str(gating["varied_dimension"])
    assert_symmetric_arm_gating(b_gate, c_gate, varied_dimension=v_dim)

    by_horizon: dict[str, Any] = {}
    for h_key in HORIZON_KEYS:
        r0 = arm_c0_raw[h_key]
        r1 = arm_c1_raw[h_key]

        comp_unit = compare_dual_anchor_reports(
            r0["stage2_unit"], r1["stage2_unit"],
            baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
        )
        comp_100k = compare_dual_anchor_reports(
            r0["stage3_100k_compromise"], r1["stage3_100k_compromise"],
            baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
        )
        comp_100k["neutral_vwap_account_daily_pnl_delta"] = comp_100k["neutral_vwap_delta"]
        comp_100k["pessimistic_touch_account_daily_pnl_delta"] = comp_100k["pessimistic_touch_delta"]
        comp_100k["trade_weighted_daily_net_bp_delta"] = {
            "neutral_vwap": paired_daily_hac(
                r0["stage3_100k_compromise"].oof_dates,
                r0["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
                r1["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
            ),
            "pessimistic_touch": paired_daily_hac(
                r0["stage3_100k_compromise"].oof_dates,
                r0["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
                r1["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
            ),
        }

        by_board = {
            b: {
                mode: compare_dual_anchor_reports(
                    r0[f"board_{b}_{mode}"], r1[f"board_{b}_{mode}"],
                    baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
                )
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
        }
        by_side = {
            s: {
                mode: compare_dual_anchor_reports(
                    r0[f"side_{s}_{mode}"], r1[f"side_{s}_{mode}"],
                    baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
                )
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for s in SIDES
        }
        by_cell = {
            f"{b}_{s}": {
                mode: compare_dual_anchor_reports(
                    r0[f"cell_{b}_{s}_{mode}"], r1[f"cell_{b}_{s}_{mode}"],
                    baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
                )
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
            for s in SIDES
        }
        by_slice = {
            sl_name: {
                mode: compare_dual_anchor_reports(
                    r0[f"slice_{sl_name}_{mode}"], r1[f"slice_{sl_name}_{mode}"],
                    baseline_gating=b_gate, candidate_gating=c_gate, varied_dimension=v_dim,
                )
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for sl_name in TRACK_C_SLICE_NAMES
        }
        wakeup_vs_grid18_c0 = {
            mode: compare_dual_anchor_reports(r0[f"slice_grid_18_only_{mode}"], r0[mode])
            for mode in ("stage2_unit", "stage3_100k_compromise")
        }
        wakeup_vs_grid18_c1 = {
            mode: compare_dual_anchor_reports(r1[f"slice_grid_18_only_{mode}"], r1[mode])
            for mode in ("stage2_unit", "stage3_100k_compromise")
        }

        by_horizon[h_key] = {
            "stage2_unit": comp_unit,
            "stage3_100k_compromise": comp_100k,
            "by_board": by_board,
            "by_side": by_side,
            "by_board_x_side": by_cell,
            "by_session_and_trigger_slice": by_slice,
            "c0_wakeup_incremental_over_grid18": wakeup_vs_grid18_c0,
            "c1_wakeup_incremental_over_grid18": wakeup_vs_grid18_c1,
        }

    # 历史桥接对账：Arm C0 / Arm C1 vs Wave 1 Arm 1A / Arm 1B（仅只读加载波次 1 已封存汇总）
    wave1_bridge: dict[str, Any] = {"available": False}
    if wave1_reference_dir is not None:
        p1a = wave1_reference_dir / "arm1a_baseline.json"
        p1b = wave1_reference_dir / "arm1b_fullday.json"
        if p1a.is_file() and p1b.is_file():
            d1a = json.loads(p1a.read_text(encoding="utf-8"))
            d1b = json.loads(p1b.read_text(encoding="utf-8"))

            def _extract_snap(arm_d: Mapping[str, Any], h_k: str) -> dict[str, Any]:
                hd = arm_d["horizons"][h_k]
                s3n = hd["stage3_100k_compromise"]["neutral_vwap"]
                s3p = hd["stage3_100k_compromise"]["pessimistic_touch"]
                s2n = hd["stage2_unit"]["neutral_vwap"]
                sl = hd.get("session_and_trigger_slices", {})
                g_key = "grid_18_only" if "grid_18_only" in sl else "grid_16_only"
                return {
                    "s3_neutral_acct_mean_bp": s3n["account_daily_hac"]["mean_bp"],
                    "s3_neutral_acct_t": s3n["account_daily_hac"]["t_stat"],
                    "s3_neutral_acct_ci95_low_bp": s3n["account_daily_hac"]["ci95_low_bp"],
                    "s3_pessimistic_acct_mean_bp": s3p["account_daily_hac"]["mean_bp"],
                    "s3_neutral_turnover_pct": s3n["avg_daily_turnover_pct"],
                    "s3_neutral_filled_trades": s3n["filled_trades"],
                    "s3_neutral_f5_deferred": s3n["f5_deferred_count"],
                    "s3_neutral_buy_acct_bp": s3n["by_side"]["buy"]["account_daily_hac"]["mean_bp"],
                    "s3_neutral_sell_acct_bp": s3n["by_side"]["sell"]["account_daily_hac"]["mean_bp"],
                    "s2_neutral_net_bp": s2n["net_bp"],
                    "s2_neutral_t": s2n["daily_hac"]["t_stat"],
                    "s3_neutral_grid_only_acct_bp": (
                        sl[g_key]["stage3_100k_compromise"]["neutral_vwap"]["account_daily_hac"]["mean_bp"]
                        if g_key in sl else None
                    ),
                    "s3_neutral_wakeup_only_acct_bp": (
                        sl["wakeup_only"]["stage3_100k_compromise"]["neutral_vwap"]["account_daily_hac"]["mean_bp"]
                        if "wakeup_only" in sl else None
                    ),
                }

            wave1_bridge = {
                "available": True,
                "wave1_arm1a_sha256": file_sha256(p1a),
                "wave1_arm1b_sha256": file_sha256(p1b),
                "by_horizon": {
                    hk: {
                        "wave1_arm1a": _extract_snap(d1a, hk),
                        "wave1_arm1b": _extract_snap(d1b, hk),
                        "track_c_arm_c0": _extract_snap(arm_c0_doc, hk),
                        "track_c_arm_c1": _extract_snap(arm_c1_doc, hk),
                    }
                    for hk in ("15m", "session_end")
                    if hk in d1a.get("horizons", {}) and hk in d1b.get("horizons", {})
                },
            }

    prim_oof_days = arm_c0_raw[PRIMARY_HORIZON]["stage3_100k_compromise"].oof_dates
    prim_s3 = by_horizon[PRIMARY_HORIZON]["stage3_100k_compromise"]
    prim_s2 = by_horizon[PRIMARY_HORIZON]["stage2_unit"]

    doc = {
        "schema": "t0fp.track_c_xshe.paired_delta_attribution.v1",
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "max_date": max(prim_oof_days),
        "oof_days": len(prim_oof_days),
        "symmetric_arm_gating_asserted": True,
        "arm_gating_contract": dict(gating),
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "primary_horizon_for_ledger": PRIMARY_HORIZON,
        "primary_position_mode_for_ledger": "stage3_100k_compromise",
        "neutral_vwap_account_daily_pnl_delta": prim_s3["neutral_vwap_account_daily_pnl_delta"],
        "pessimistic_touch_account_daily_pnl_delta": prim_s3["pessimistic_touch_account_daily_pnl_delta"],
        "primary_stage3_100k_compromise_delta": prim_s3,
        "primary_stage2_unit_delta": prim_s2,
        "by_horizon": by_horizon,
        "wave1_mechanism_fix_bridge": wave1_bridge,
    }
    assert_zero_security_codes(doc)
    return doc


def _write_pretty_json(path: Path, payload: Mapping[str, Any]) -> None:
    assert_zero_security_codes(payload)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    if sha256(path.read_bytes()).hexdigest() != sha256(raw).hexdigest():
        raise RuntimeError(f"{path} 落盘回读 SHA-256 校验不一致")


def execute_track_c_xshe_pipeline(
    *,
    request: Mapping[str, Any],
    out_dir: Path,
    mode: str = "full",
) -> dict[str, Any]:
    """执行深市 XSHE 轨道 C 速度门预检 (`mode='pilot_gate'`) 或全开发期实证 (`mode='full'`)。"""
    t0 = time.perf_counter()
    _limit_blas_threads()

    book_path = Path(request["book_json_path"])
    spec_path = Path(request["wave_spec_path"])
    catalog_manifest_path = Path(request["catalog_manifest_path"])
    base_ledger_path = Path(request["base_trial_ledger_path"])

    identities = assert_frozen_identities(
        book_path,
        enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)),
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    if mode == "full":
        working_ledger_path = out_dir / "trial_ledger.json"
        if working_ledger_path.exists():
            raise FileExistsError(f"目标输出目录已存在台账 {working_ledger_path}，禁止覆盖或 unlink")
        shutil.copyfile(base_ledger_path, working_ledger_path)
        ledger = TrialLedger(working_ledger_path, market="XSHE")
    else:
        ledger = TrialLedger(base_ledger_path, market="XSHE")

    if ledger.trial_count != 4:
        raise ValueError(f"启动前深市 trial_ledger.json trial_count 必须为 4，当前为 {ledger.trial_count}")

    raw_spec_doc = json.loads(spec_path.read_text(encoding="utf-8"))
    spec: WaveSpec = load_and_validate_wave_spec(
        spec_path,
        min_expected_trials=ledger.trial_count,
        tripped_families=ledger.tripped_families,
    )
    if list(spec.features_added) != list(TRACK_C_26_FEATURES):
        raise ValueError("规格卡 features_added 与 TRACK_C_26_FEATURES 未逐字对齐")
    if raw_spec_doc.get("primary_horizon") != PRIMARY_HORIZON or raw_spec_doc.get("primary_anchor") != "neutral_vwap":
        raise ValueError(
            f"规格卡主期限/主锚点不符: {raw_spec_doc.get('primary_horizon')}, {raw_spec_doc.get('primary_anchor')}"
        )

    book_doc = json.loads(book_path.read_text(encoding="utf-8"))
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    spread_table = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=catalog_manifest_path)

    prev_sigterm = None
    if hasattr(signal, "SIGTERM"):
        def _on_sigterm(_signum: int, _frame: Any) -> None:
            raise SystemExit(143)
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
        except Exception:
            prev_sigterm = None

    n_pool_workers = min(16, os.cpu_count() or 4)
    pool_exec = (
        ProcessPoolExecutor(
            max_workers=n_pool_workers,
            mp_context=_get_safe_mp_context(),
            initializer=_limit_blas_threads,
        )
        if os.name == "posix"
        else None
    )
    if pool_exec is not None:
        _prefork_pool_workers(pool_exec, n_pool_workers)

    scratch_dir = out_dir / "_scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    oof_dump_paths: list[Path] = []

    try:
        t_io_start = time.perf_counter()
        tensors, io_breakdown = load_xshe_track_c_market_tensors(
            request, scratch_dir, catalog=catalog, pilot_only=(mode == "pilot_gate")
        )
        io_seconds = time.perf_counter() - t_io_start
        _log_stage_progress(f"io_done(days={len(tensors.days)})", t0)

        # 1) 3 代表日 × 6 截点 (09:31/09:35/10:35/13:50/14:45/14:50) 因果不变性与 1-tick 投毒负控
        t_causal_start = time.perf_counter()
        causal_proof = run_three_day_causal_invariance_suite_track_c(tensors, spread_table, pilot_days=PILOT)
        causal_proof["frozen_identities"] = identities
        causal_proof["wave_spec_validation"] = {
            "wave_id": spec.wave_id,
            "hypothesis_family": spec.hypothesis_family,
            "market": spec.market,
            "boards": list(spec.boards),
            "inherited_trial_count": spec.inherited_trial_count,
            "features_added_count": len(spec.features_added),
            "passed": True,
        }
        assert_zero_security_codes(causal_proof)
        causal_seconds = time.perf_counter() - t_causal_start

        # 2) 生成 09:35 轻量先验（供原 42 维基座 #20 特征），随后立即释放 szse344 原始矩阵
        t_prior_start = time.perf_counter()
        raw_params = dict(request.get("parameters", {}))
        prior_params = dict(
            raw_params,
            num_leaves=min(15, int(raw_params.get("num_leaves", 15))),
            max_depth=min(4, int(raw_params.get("max_depth", 4))),
            min_data_in_leaf=min(300, int(raw_params.get("prior_min_data_in_leaf", 300))),
            num_threads=int(raw_params.get("num_threads", 16)),
            force_col_wise=True,
        )
        prior_rounds = int(request.get("prior_rounds", 50))
        morning_prior_net = compute_morning_0935_prior_scores(
            tensors, spread_table, prior_params, prior_rounds, executor=pool_exec
        )
        for d_k in list(tensors.szse344_by_day.keys()):
            c_idx_k, _ = tensors.szse344_by_day[d_k]
            tensors.szse344_by_day[d_k] = (c_idx_k, np.empty((0, 0), dtype=np.float32))
        gc.collect()
        _malloc_trim()
        prior_seconds = time.perf_counter() - t_prior_start

        # 3) 单遍提取全开发期 18 截点 + 严格因果唤醒行的 Base42 + Alpha22 + Hazard4 特征
        t_ext_start = time.perf_counter()
        n_days = len(tensors.days)
        oof_dates = tensors.oof_days
        oof_set = set(oof_dates)
        through_date = max(tensors.days)
        oof_day_start_idx = next((i for i, d in enumerate(tensors.days) if d >= OOF), n_days)

        def _extract_day_tc(d_i: int) -> tuple[int, dict[str, dict[str, np.ndarray]]]:
            return d_i, extract_track_c_day_candidates_fast(tensors, spread_table, d_i, morning_prior_net[d_i])

        if n_days >= 8:
            with ThreadPoolExecutor(max_workers=min(12, n_days)) as pool:
                day_outs = list(pool.map(_extract_day_tc, range(n_days)))
        else:
            day_outs = [_extract_day_tc(d_i) for d_i in range(n_days)]
        morning_prior_net = None

        board_parts: dict[str, dict[str, list[np.ndarray]]] = {
            b: {"day_i": [], "code_j": [], "m_in": [], "is_wake": [], "x_base42": [], "x_alpha22": [], "x_haz_buy": [], "x_haz_sell": []}
            for b in XSHE_BOARDS
        }
        for d_i, d_out in day_outs:
            for b_str in XSHE_BOARDS:
                part = d_out[b_str]
                nk = len(part["code_j"])
                if nk:
                    bp = board_parts[b_str]
                    bp["day_i"].append(np.full(nk, d_i, dtype=np.int32))
                    for k_arr in ("code_j", "m_in", "is_wake", "x_base42", "x_alpha22", "x_haz_buy", "x_haz_sell"):
                        bp[k_arr].append(part[k_arr])
        del day_outs
        _release_heavy_tensors_post_extract(tensors)
        extract_seconds = time.perf_counter() - t_ext_start
        _log_stage_progress("extract_done", t0)

        # 4) 按板块串行流式训练 Arm C0 与 Arm C1（防双板驻留 OOM），并落盘 OOF 切片供事后独立 FactorScreenLedger
        t_train_start = time.perf_counter()
        days_str_arr = np.asarray(tensors.days, dtype="<U10")
        c_lgb_params = dict(
            raw_params,
            num_leaves=min(15, int(raw_params.get("num_leaves", 15))),
            max_depth=min(4, int(raw_params.get("max_depth", 4))),
            min_data_in_leaf=max(1000, int(raw_params.get("min_data_in_leaf", 1000))),
            learning_rate=float(raw_params.get("learning_rate", 0.08)),
            max_bin=int(raw_params.get("max_bin", 63)),
            lambda_l2=float(raw_params.get("lambda_l2", 100.0)),
            feature_fraction=float(raw_params.get("feature_fraction", 0.85)),
            num_threads=int(raw_params.get("num_threads", 16)),
            force_col_wise=True,
            deterministic=True,
            verbosity=-1,
        )
        c_lgb_rounds = int(request.get("rounds", 60))
        min_warmup_blocks = int(request.get("min_warmup_blocks", 2))
        fdr_q_thr = float(request.get("fold_fdr_q_threshold", 0.10))
        min_abs_t = float(request.get("fold_min_abs_t", 1.96))

        row_stats = {b: {"dev_grid_18": 0, "dev_wakeup": 0, "oof_grid_18": 0, "oof_wakeup": 0} for b in XSHE_BOARDS}
        vol_diag_all: dict[str, dict[str, Any]] = {}
        pava_diag_c0: dict[str, dict[str, Any]] = {}
        pava_diag_c1: dict[str, dict[str, Any]] = {}
        conflict_diag_c0: dict[str, dict[str, int]] = {}
        conflict_diag_c1: dict[str, dict[str, int]] = {}
        hazard_audit_c0: dict[str, dict[str, Any]] = {}
        hazard_audit_c1: dict[str, dict[str, Any]] = {}
        fold_admission_all: dict[str, dict[str, list[dict[str, Any]]]] = {}
        gain_c0_primary: dict[str, dict[str, float]] = {}
        gain_c1_primary: dict[str, dict[str, float]] = {}
        ic_c0_by_h: dict[str, dict[str, Any]] = {h: {} for h in HORIZON_KEYS}
        ic_c1_by_h: dict[str, dict[str, Any]] = {h: {} for h in HORIZON_KEYS}
        event_parts_c0: dict[str, list[dict[str, np.ndarray]]] = {h: [] for h in HORIZON_KEYS}
        event_parts_c1: dict[str, list[dict[str, np.ndarray]]] = {h: [] for h in HORIZON_KEYS}

        for b_str in XSHE_BOARDS:
            bp = board_parts.pop(b_str)
            if not bp["day_i"]:
                continue
            b_day_i = np.concatenate(bp["day_i"])
            b_code_j = np.concatenate(bp["code_j"])
            b_m_in = np.concatenate(bp["m_in"])
            b_is_wake = np.concatenate(bp["is_wake"])
            b_x42 = np.vstack(bp["x_base42"])
            b_xa22 = np.vstack(bp["x_alpha22"])
            b_xh_buy = np.vstack(bp["x_haz_buy"])
            b_xh_sell = np.vstack(bp["x_haz_sell"])
            del bp

            b_dates = days_str_arr[b_day_i]
            b_oof_mask = b_dates >= OOF
            b_oof_idx = np.flatnonzero(b_oof_mask)
            row_stats[b_str]["dev_grid_18"] = int(np.sum(~b_is_wake))
            row_stats[b_str]["dev_wakeup"] = int(np.sum(b_is_wake))
            row_stats[b_str]["oof_grid_18"] = int(np.sum((~b_is_wake) & b_oof_mask))
            row_stats[b_str]["oof_wakeup"] = int(np.sum(b_is_wake & b_oof_mask))

            b_bucket_id = _MIN_TO_GRID_POS[b_m_in] + np.where(b_is_wake, np.int16(N_GRID_SLOTS), np.int16(0))
            b_slot_keys = _BUCKET_SLOT_KEYS_ARR[b_bucket_id]
            b_ind_id = tensors.ind_code_idx[b_day_i, b_code_j]
            b_log_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[b_day_i, b_code_j], 0.0))

            entry_cache = resolve_entry_vectors(tensors, spread_table, b_day_i, b_code_j, b_m_in)
            hs_prior = entry_cache["prior_half_spread_bp"].copy()
            m_out_by_h = {h_key: _EXIT_MINUTE_LUT[h_key][b_m_in] for h_key in HORIZON_KEYS}

            def _resolve_h_on_demand(h_key: str) -> dict[str, np.ndarray]:
                return resolve_exit_and_f5_vectors(
                    tensors, spread_table, b_day_i, b_code_j, b_m_in, m_out_by_h[h_key], entry_cache=entry_cache
                )

            targets_b = _compute_board_clean_labels_shm(
                day_idx=b_day_i, ind_id=b_ind_id, log_mcap=b_log_mcap, bucket_id=b_bucket_id,
                days_tuple=tensors.days, entry_cache=entry_cache, through_date=through_date,
                dates_shared=b_dates, slot_keys_shared=b_slot_keys, executor=pool_exec,
                horizons=HORIZON_KEYS, resolve_horizon_fn=_resolve_h_on_demand,
            )
            m_out_by_h = entry_cache = None

            # 立刻将本板 OOF 特征与 5 期限纯净签名残差暂存至 scratch（供策略全部结束后独立运行 FactorScreenLedger）
            oof_dump_p = scratch_dir / f"oof_screen_{b_str}.npz"
            oof_d_i = b_day_i[b_oof_idx]
            oof_c_j = b_code_j[b_oof_idx]
            oof_m_in = b_m_in[b_oof_idx]
            oof_liq_all = compute_prior_20d_3m_turnover_median_for_events(
                tensors.amt_1m, tensors.lag_amount, oof_d_i, oof_c_j, oof_m_in
            )
            dump_payload: dict[str, Any] = {
                "dates": b_dates[b_oof_idx],
                "slot_keys": np.asarray([f"{b_str}_{s}" for s in b_slot_keys[b_oof_idx].tolist()], dtype="<U16"),
                "m_in": oof_m_in.astype(np.int16),
                "x_base42": b_x42[b_oof_idx],
                "x_alpha22": b_xa22[b_oof_idx],
                "x_haz_sell": b_xh_sell[b_oof_idx],
                "x_haz_buy": b_xh_buy[b_oof_idx],
                "liq": oof_liq_all.astype(np.float32),
                "hs_eff": hs_prior[b_oof_idx].astype(np.float32),
                "f5_sell_15m": targets_b[f"{PRIMARY_HORIZON}__sell"].f5_deferred[b_oof_idx],
                "f5_buy_15m": targets_b[f"{PRIMARY_HORIZON}__buy"].f5_deferred[b_oof_idx],
            }
            for h_key in HORIZON_KEYS:
                dump_payload[f"y_signed_{h_key}"] = (
                    0.5 * (targets_b[f"{h_key}__buy"].residual_bp[b_oof_idx] - targets_b[f"{h_key}__sell"].residual_bp[b_oof_idx])
                ).astype(np.float32)
            np.savez(oof_dump_p, **dump_payload)
            oof_dump_paths.append(oof_dump_p)
            del dump_payload, b_slot_keys

            # 构建月度折块与边界重算索引
            b_layout = build_board_section_layout(b_day_i, b_bucket_id, tensors.days, BUCKET_SLOT_KEYS)
            b_blocks = _folds_from_sorted_day_idx(b_day_i, tensors.days)
            all_fold_fds = [blk[0][0] for blk in b_blocks]

            def _build_fidx(item: tuple[str, _CompactCleanLabel]) -> tuple[str, CleanLabelFoldIndex]:
                t_name, lbl = item
                fi = CleanLabelFoldIndex(lbl, log_mcap=b_log_mcap, industry_codes=b_ind_id, layout=b_layout)
                fi.precache_overrides(all_fold_fds, release_source=True)
                return t_name, fi

            with ThreadPoolExecutor(max_workers=min(10, len(targets_b))) as idx_pool:
                fold_idx_b = dict(idx_pool.map(_build_fidx, targets_b.items()))
            b_layout = b_log_mcap = b_ind_id = None

            # 并发计算本板 10 目标的非退化个股 20 日事前残差波动率（grid_00..17 锚定 wake_00..17）
            def _calc_vol_one(item: tuple[str, _CompactCleanLabel]) -> tuple[str, np.ndarray, dict[str, Any]]:
                t_name, lbl = item
                v_arr, v_diag = compute_stock_ex_ante_vol_grid_and_wake(
                    day_idx=b_day_i, code_idx=b_code_j, bucket_id=b_bucket_id,
                    residual_bp=lbl.residual_bp, mat_code=lbl.mat_code,
                    hist20d_slot_vol_bp=lbl.hist20d_slot_vol_bp,
                    days_tuple=tensors.days, n_codes=len(tensors.codes),
                    oof_day_start_idx=oof_day_start_idx,
                    verify_against_kernel=(t_name == f"{PRIMARY_HORIZON}__buy"),
                )
                return t_name, v_arr, v_diag

            stock_vol_oof_b: dict[str, np.ndarray] = {}
            with ThreadPoolExecutor(max_workers=min(10, len(targets_b))) as v_pool:
                for t_name, v_arr, v_diag in v_pool.map(_calc_vol_one, targets_b.items()):
                    stock_vol_oof_b[t_name] = v_arr[b_oof_idx].copy()
                    vol_diag_all[f"{b_str}__{t_name}"] = v_diag
            # 释放后续不再读取的 hist20d_slot_vol_bp / mat_code（单板约 1.5 GiB）
            for lbl in targets_b.values():
                lbl.hist20d_slot_vol_bp = None
                lbl.mat_code = None

            # 在 LightGBM 启动前组装低维 Hazard 矩阵并经 x_holder 释放父进程 3.9 GiB 特征矩阵，降低训练阶段峰值内存
            x_haz_c0 = np.ascontiguousarray(b_x42[:, list(BASE_HAZARD_4_INDICES)], dtype=np.float32)
            contagion_col = np.nan_to_num(b_xa22[:, SECTOR_CONTAGION_ALPHA_IDX:SECTOR_CONTAGION_ALPHA_IDX + 1], nan=0.0)
            tick_col = np.nan_to_num(b_xa22[:, TICK_BURDEN_ALPHA_IDX:TICK_BURDEN_ALPHA_IDX + 1], nan=0.0)
            x_haz_c1_buy = np.ascontiguousarray(np.hstack((x_haz_c0, b_xh_buy, contagion_col, tick_col)), dtype=np.float32)
            x_haz_c1_sell = np.ascontiguousarray(np.hstack((x_haz_c0, b_xh_sell, contagion_col, tick_col)), dtype=np.float32)
            x_holder = {"x_base42": b_x42, "x_alpha22": b_xa22}
            del b_x42, b_xa22, b_xh_buy, b_xh_sell, contagion_col, tick_col
            gc.collect()
            _malloc_trim()
            _log_stage_progress(f"board_{b_str}_pre_lgb(rows={len(b_day_i)})", t0)

            # 训练本板 Arm C0 + Arm C1 (10 目标 × 月度扩展折)
            p_c0_b, p_c1_b, g_c0_b, g_c1_b, adm_b = fit_board_arm_c0_c1_oof(
                board_str=b_str, dates=b_dates, day_idx=b_day_i, bucket_id=b_bucket_id, m_in=b_m_in,
                days_tuple=tensors.days, blocks=b_blocks,
                x_base42=x_holder["x_base42"], x_alpha22=x_holder["x_alpha22"],
                targets=targets_b, fold_indices=fold_idx_b, lgb_params=c_lgb_params,
                num_boost_round=c_lgb_rounds, min_warmup_blocks=min_warmup_blocks,
                fdr_q_threshold=fdr_q_thr, min_abs_t=min_abs_t, executor=pool_exec,
                x_holder=x_holder,
            )
            del x_holder
            gc.collect()
            _malloc_trim()
            _log_stage_progress(f"board_{b_str}_lgb_done", t0)
            fold_admission_all[b_str] = adm_b

            for s in SIDES:
                tk_p = f"{PRIMARY_HORIZON}__{s}"
                g0_v = g_c0_b[tk_p]
                g0_tot = float(np.sum(g0_v))
                gain_c0_primary[f"{b_str}_{s}"] = {
                    fn: float(val / g0_tot) if g0_tot > 0 else 0.0
                    for fn, val in zip(BASE_42_FEATURES, g0_v)
                }
                g1_v = g_c1_b[tk_p]
                g1_tot = float(np.sum(g1_v))
                all_64_names = BASE_42_FEATURES + ALPHA_22_FEATURES
                gain_c1_primary[f"{b_str}_{s}"] = {
                    fn: float(val / g1_tot) if g1_tot > 0 else 0.0
                    for fn, val in zip(all_64_names, g1_v)
                }

            day_slices_b = {d: sl for blk in b_blocks for d, sl in blk if d in oof_set}
            sec_keys_oof = (b_day_i[b_oof_idx].astype(np.int64) * 64 + b_bucket_id[b_oof_idx].astype(np.int64))
            hs_oof = hs_prior[b_oof_idx]

            # 进程池 SharedMemory 并行执行全部 20 项无类权重 L2-Logistic + PAVA Hazard 校准（绕过 GIL 且限流控内存）
            haz_p_oof, haz_cl_oof, haz_aud = _fit_board_hazards_shm_parallel(
                x_haz_c0=x_haz_c0, x_haz_c1_buy=x_haz_c1_buy, x_haz_c1_sell=x_haz_c1_sell,
                targets_b=targets_b, fold_idx_b=fold_idx_b, b_blocks=b_blocks,
                b_oof_idx=b_oof_idx, b_oof_mask=b_oof_mask, executor=pool_exec,
            )
            del x_haz_c0, x_haz_c1_buy, x_haz_c1_sell
            gc.collect()
            _malloc_trim()
            _log_stage_progress(f"board_{b_str}_hazard_done", t0)

            # 并发执行 10 目标的分体制 PAVA + 个股波动率净边际还原 + OOF RankIC
            cal_jobs = [(h_key, s) for h_key in HORIZON_KEYS for s in SIDES]
            ne_c0_oof: dict[tuple[str, str], np.ndarray] = {}
            ne_c1_oof: dict[tuple[str, str], np.ndarray] = {}

            def _cal_restore_one(item: tuple[str, str]):
                h_key, s = item
                tk = f"{h_key}__{s}"
                lbl = targets_b[tk]
                fi = fold_idx_b[tk]
                sv_oof = stock_vol_oof_b[tk]

                cz0, pd0 = calibrate_split_regime_pava_z(
                    b_dates, b_is_wake, p_c0_b[tk], lbl.standardized_label, fold_index=fi, blocks=b_blocks
                )
                cz1, pd1 = calibrate_split_regime_pava_z(
                    b_dates, b_is_wake, p_c1_b[tk], lbl.standardized_label, fold_index=fi, blocks=b_blocks
                )
                e0_oof = restore_stock_net_edge_bp(
                    cz0[b_oof_idx], sv_oof, sec_keys_oof,
                    fee_bp=FEE_BP, half_spread_bp=hs_oof,
                    lock_prob=haz_p_oof[("c0", h_key, s)], lock_cond_loss_bp=haz_cl_oof[("c0", h_key, s)],
                )
                e1_oof = restore_stock_net_edge_bp(
                    cz1[b_oof_idx], sv_oof, sec_keys_oof,
                    fee_bp=FEE_BP, half_spread_bp=hs_oof,
                    lock_prob=haz_p_oof[("c1", h_key, s)], lock_cond_loss_bp=haz_cl_oof[("c1", h_key, s)],
                )

                ic0 = _compute_oof_daily_rank_ic_hac(day_slices_b, oof_dates, p_c0_b[tk], lbl.residual_bp)
                ic1 = _compute_oof_daily_rank_ic_hac(day_slices_b, oof_dates, p_c1_b[tk], lbl.residual_bp)
                return h_key, s, e0_oof, e1_oof, pd0, pd1, ic0, ic1

            with ThreadPoolExecutor(max_workers=min(10, len(cal_jobs))) as c_pool:
                for h_key, s, e0, e1, pd0, pd1, ic0, ic1 in c_pool.map(_cal_restore_one, cal_jobs):
                    tk = f"{b_str}__{h_key}__{s}"
                    ne_c0_oof[(h_key, s)] = e0
                    ne_c1_oof[(h_key, s)] = e1
                    pava_diag_c0[tk] = pd0
                    pava_diag_c1[tk] = pd1
                    hazard_audit_c0[tk] = haz_aud[("c0", h_key, s)]
                    hazard_audit_c1[tk] = haz_aud[("c1", h_key, s)]
                    ic_c0_by_h[h_key][f"{b_str}_{s}"] = ic0
                    ic_c1_by_h[h_key][f"{b_str}_{s}"] = ic1

            haz_p_oof = haz_cl_oof = haz_aud = targets_b = fold_idx_b = stock_vol_oof_b = p_c0_b = p_c1_b = None

            # 强制执行同股同刻买卖双向冲突互斥（仅保留净边际更大且超对侧 >= 3.0 bp 的一侧，否则双撤）
            any_trig = np.zeros(len(b_oof_idx), dtype=bool)
            for h_key in HORIZON_KEYS:
                b0, s0, c0_stat = resolve_same_timestamp_buy_sell_conflict(
                    ne_c0_oof[(h_key, "buy")], ne_c0_oof[(h_key, "sell")], min_margin_bp=CONFLICT_MIN_MARGIN_BP
                )
                b1, s1, c1_stat = resolve_same_timestamp_buy_sell_conflict(
                    ne_c1_oof[(h_key, "buy")], ne_c1_oof[(h_key, "sell")], min_margin_bp=CONFLICT_MIN_MARGIN_BP
                )
                ne_c0_oof[(h_key, "buy")], ne_c0_oof[(h_key, "sell")] = b0, s0
                ne_c1_oof[(h_key, "buy")], ne_c1_oof[(h_key, "sell")] = b1, s1
                conflict_diag_c0[f"{b_str}__{h_key}"] = c0_stat
                conflict_diag_c1[f"{b_str}__{h_key}"] = c1_stat
                for arr_t in (b0, s0, b1, s1):
                    any_trig |= np.isfinite(arr_t) & (arr_t > 0.0)

            trig_rel = np.flatnonzero(any_trig)
            if len(trig_rel):
                d_tr = oof_d_i[trig_rel]
                c_tr = oof_c_j[trig_rel]
                m_tr = oof_m_in[trig_rel]
                w_tr = b_is_wake[b_oof_idx][trig_rel]
                entry_tr = resolve_entry_vectors(tensors, spread_table, d_tr, c_tr, m_tr)
                liq_tr = oof_liq_all[trig_rel]

                def _pack_h_both(h_key: str):
                    m_out_t = _EXIT_MINUTE_LUT[h_key][m_tr]
                    qf_t = resolve_exit_and_f5_vectors(tensors, spread_table, d_tr, c_tr, m_tr, m_out_t, entry_cache=entry_tr)
                    a0 = _pack_events_arrays_for_block(
                        tensors=tensors, oof_set=oof_set, day_idx=d_tr, code_idx=c_tr,
                        m_in_arr=m_tr, m_out_arr=m_out_t, qf=qf_t,
                        net_edge_buy=ne_c0_oof[(h_key, "buy")][trig_rel],
                        net_edge_sell=ne_c0_oof[(h_key, "sell")][trig_rel],
                        is_wakeup_arr=w_tr, precomputed_liq=liq_tr,
                    )
                    a1 = _pack_events_arrays_for_block(
                        tensors=tensors, oof_set=oof_set, day_idx=d_tr, code_idx=c_tr,
                        m_in_arr=m_tr, m_out_arr=m_out_t, qf=qf_t,
                        net_edge_buy=ne_c1_oof[(h_key, "buy")][trig_rel],
                        net_edge_sell=ne_c1_oof[(h_key, "sell")][trig_rel],
                        is_wakeup_arr=w_tr, precomputed_liq=liq_tr,
                    )
                    return h_key, a0, a1

                with ThreadPoolExecutor(max_workers=len(HORIZON_KEYS)) as pk_pool:
                    for h_key, a0, a1 in pk_pool.map(_pack_h_both, HORIZON_KEYS):
                        event_parts_c0[h_key].append(a0)
                        event_parts_c1[h_key].append(a1)
                del entry_tr, liq_tr, d_tr, c_tr, m_tr, w_tr
            else:
                empty_c = {name: np.empty(0, dtype=dt) for name, dt in _EVENT_ARRAY_SPECS}
                for h_key in HORIZON_KEYS:
                    event_parts_c0[h_key].append(empty_c)
                    event_parts_c1[h_key].append(empty_c)

            b_day_i = b_code_j = b_m_in = b_is_wake = b_dates = b_oof_mask = b_oof_idx = b_bucket_id = hs_prior = None
            ne_c0_oof = ne_c1_oof = oof_d_i = oof_c_j = oof_m_in = oof_liq_all = None
            gc.collect()
            _malloc_trim()

        train_seconds = time.perf_counter() - t_train_start

        ev_c0_by_h = {h: _concat_event_array_dicts(event_parts_c0[h]) for h in HORIZON_KEYS}
        ev_c1_by_h = {h: _concat_event_array_dicts(event_parts_c1[h]) for h in HORIZON_KEYS}
        del event_parts_c0, event_parts_c1
        _release_remaining_tensors_pre_eval(tensors)

        # 5) 物理单向隔离：策略全部预测完毕后，独立运行全 OOF 多期限 FactorScreenLedger
        t_screen_start = time.perf_counter()
        ledger_screen_path = out_dir / "factor_screen_ledger.json"
        if ledger_screen_path.exists():
            ledger_screen_path.unlink()
        screen_ledger_doc, screen_extra = run_independent_factor_screen_ledger(
            oof_dump_paths,
            oof_dates=oof_dates,
            ledger_path=ledger_screen_path,
            batch_id=str(raw_spec_doc.get("parallel_factor_track_id") or "factor_screen_xshe_batch1"),
            executor=pool_exec,
        )
        screen_seconds = time.perf_counter() - t_screen_start
        _log_stage_progress("factor_screen_done", t0)

        # 6) 合并 Arm C0 与 Arm C1 至单一 16 核 SharedMemory 波次并行评估全部 5 期限 × 双仓位 × 全切片双锚报告
        t_eval_start = time.perf_counter()
        arms_docs, arms_raw = _evaluate_two_arms_horizons_shm_parallel(
            {"c0": ev_c0_by_h, "c1": ev_c1_by_h},
            days_tuple=tensors.days, codes_tuple=tensors.codes,
            oof_dates=oof_dates, book_depth=book_depth, through_date=through_date, executor=pool_exec,
        )
        c0_horizons_doc, c1_horizons_doc = arms_docs["c0"], arms_docs["c1"]
        c0_raw, c1_raw = arms_raw["c0"], arms_raw["c1"]
        del ev_c0_by_h, ev_c1_by_h, arms_docs, arms_raw
        gc.collect()
        eval_seconds = time.perf_counter() - t_eval_start
        _log_stage_progress("dual_anchor_eval_done", t0)
    finally:
        if pool_exec is not None:
            pool_exec.shutdown(wait=True)
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
        shutil.rmtree(scratch_dir, ignore_errors=True)

    for h_key in HORIZON_KEYS:
        c0_horizons_doc[h_key]["oof_cross_sectional_rank_ic"] = ic_c0_by_h[h_key]
        c1_horizons_doc[h_key]["oof_cross_sectional_rank_ic"] = ic_c1_by_h[h_key]

    # 构建折内事前因子准入审计报告 fold_feature_admission_audit.json
    primary_15m_matrix: dict[str, Any] = {}
    for b_str in XSHE_BOARDS:
        for s in SIDES:
            tk = f"{PRIMARY_HORIZON}__{s}"
            folds_list = fold_admission_all.get(b_str, {}).get(tk, [])
            primary_15m_matrix[f"{b_str}_{s}"] = {
                "oof_fold_count": len(folds_list),
                "fold_first_days": [f["first_day"] for f in folds_list],
                "admitted_counts_by_fold": [int(f["admitted_count"]) for f in folds_list],
                "factor_admission_matrix": {
                    fname: [bool(f["per_factor"].get(fname, {}).get("admitted", False)) for f in folds_list]
                    for fname in ALPHA_22_FEATURES
                },
                "selected_lambdas_by_fold": [f["selected_lambda"] for f in folds_list],
                "folds": folds_list,
            }
    fold_admission_doc = {
        "schema": "t0fp.track_c_xshe.fold_feature_admission_audit.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "max_date": through_date,
        "oof_days": len(oof_dates),
        "strict_ex_ante_isolation": True,
        "reads_full_oof_factor_screen_ledger": False,
        "fdr_q_threshold": fdr_q_thr,
        "min_abs_t": min_abs_t,
        "candidate_alpha_factors": list(ALPHA_22_FEATURES),
        "primary_horizon": PRIMARY_HORIZON,
        "primary_15m_admission_matrix": primary_15m_matrix,
        "all_horizons_summary": {
            f"{b_str}__{tk}": {
                "oof_fold_count": len(flist),
                "mean_admitted_count": float(np.mean([f["admitted_count"] for f in flist])) if flist else 0.0,
                "fold_admitted_counts": [int(f["admitted_count"]) for f in flist],
            }
            for b_str, tmap in fold_admission_all.items()
            for tk, flist in tmap.items()
        },
    }
    assert_zero_security_codes(fold_admission_doc)

    # 构建 Hazard 校准与概率守恒审计报告 hazard_calibration_audit.json
    max_prob_err_all = max(
        [0.0]
        + [max(v["max_train_inner_prob_conservation_err"], v["max_train_full_prob_conservation_err"]) for v in hazard_audit_c0.values()]
        + [max(v["max_train_inner_prob_conservation_err"], v["max_train_full_prob_conservation_err"]) for v in hazard_audit_c1.values()]
    )
    min_cond_loss_all = min(
        [HAZARD_COND_LOSS_FLOOR_BP]
        + [v["min_cond_loss_bp"] for v in hazard_audit_c0.values()]
        + [v["min_cond_loss_bp"] for v in hazard_audit_c1.values()]
    )
    max_wake_zero_rate = max([0.0] + [v["oof_wake_n_obs_zero_rate"] for v in vol_diag_all.values()])
    hazard_audit_doc = {
        "schema": "t0fp.track_c_xshe.hazard_calibration_audit.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "max_date": through_date,
        "oof_days": len(oof_dates),
        "class_weight": None,
        "prob_conservation_threshold": HAZARD_MAX_PROB_CONSERVATION_ERR,
        "max_train_prob_conservation_err": max_prob_err_all,
        "all_train_prob_conservation_passed": bool(max_prob_err_all < HAZARD_MAX_PROB_CONSERVATION_ERR),
        "cond_loss_floor_bp": HAZARD_COND_LOSS_FLOOR_BP,
        "min_observed_cond_loss_bp": min_cond_loss_all,
        "max_oof_wake_vol_zero_obs_rate": max_wake_zero_rate,
        "wake_vol_zero_obs_gate_passed": bool(max_wake_zero_rate < WAKE_ZERO_OBS_MAX_RATE),
        "arm_c0_hazard_features": list(BASE_HAZARD_4_NAMES),
        "arm_c1_hazard_features": list(BASE_HAZARD_4_NAMES) + list(HAZARD_NEW_4_FEATURES) + [
            ALPHA_22_FEATURES[SECTOR_CONTAGION_ALPHA_IDX],
            ALPHA_22_FEATURES[TICK_BURDEN_ALPHA_IDX],
        ],
        "buy_side_hazard_15m_single_factor_auc": screen_extra["buy_side_hazard_15m_auc"],
        "stock_ex_ante_vol_diagnostics": vol_diag_all,
        "arm_c0_by_board_horizon_side": hazard_audit_c0,
        "arm_c1_by_board_horizon_side": hazard_audit_c1,
    }
    assert_zero_security_codes(hazard_audit_doc)

    # 汇总双向冲突硬断言
    rem_c0 = sum(v["remaining_conflicts"] for v in conflict_diag_c0.values())
    rem_c1 = sum(v["remaining_conflicts"] for v in conflict_diag_c1.values())
    if rem_c0 != 0 or rem_c1 != 0:
        raise RuntimeError(f"同股同刻双向冲突保留数非零: c0={rem_c0}, c1={rem_c1}")

    arm_c0_doc = {
        "schema": "t0fp.track_c_xshe.arm_c0_baseline.v1",
        "arm_id": "track_c_arm_c0_mechanism_fixed_42feat_baseline",
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "kernel_sha256": eval_kernel_sha256(),
        "frozen_identities": identities,
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "decision_grid_and_wakeup_summary": {
            "grid_cutoffs": list(GRID_18_LABELS),
            "wakeup_z_threshold": WAKEUP_Z_THRESHOLD,
            "max_wakeups_per_stock_day": MAX_WAKEUPS_PER_STOCK_DAY,
            "candidate_rows_by_board": row_stats,
            "same_timestamp_conflict_resolution": conflict_diag_c0,
            "split_regime_pava_diagnostics": pava_diag_c0,
        },
        "feature_summary": {
            "feature_count": len(BASE_42_FEATURES),
            "feature_names": list(BASE_42_FEATURES),
            "primary_horizon_gain_importance": gain_c0_primary,
        },
        "horizons": c0_horizons_doc,
    }
    assert_zero_security_codes(arm_c0_doc)

    arm_c1_doc = {
        "schema": "t0fp.track_c_xshe.arm_c1_orth_factors_hazard.v1",
        "arm_id": "track_c_arm_c1_orth_factors_ridge_residual_tree_hazard",
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "kernel_sha256": eval_kernel_sha256(),
        "frozen_identities": identities,
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "clock_and_delivery_contract": clock_and_delivery_contract_doc(),
        "decision_grid_and_wakeup_summary": {
            "grid_cutoffs": list(GRID_18_LABELS),
            "wakeup_z_threshold": WAKEUP_Z_THRESHOLD,
            "max_wakeups_per_stock_day": MAX_WAKEUPS_PER_STOCK_DAY,
            "candidate_rows_by_board": row_stats,
            "same_timestamp_conflict_resolution": conflict_diag_c1,
            "split_regime_pava_diagnostics": pava_diag_c1,
        },
        "feature_summary": {
            "base_feature_count": len(BASE_42_FEATURES),
            "candidate_alpha_feature_count": len(ALPHA_22_FEATURES),
            "hazard_new_feature_count": len(HAZARD_NEW_4_FEATURES),
            "total_spec_added_features": len(TRACK_C_26_FEATURES),
            "spec_added_feature_names": list(TRACK_C_26_FEATURES),
            "in_sample_ridge_pred_fed_to_tree": False,
            "primary_horizon_gain_importance": gain_c1_primary,
        },
        "horizons": c1_horizons_doc,
    }
    assert_zero_security_codes(arm_c1_doc)

    parent_vm_hwm_mb = _read_linux_vm_hwm_mb()
    if mode == "pilot_gate":
        scale_days = 425.0 / max(1, n_days)
        proj_io = (
            io_breakdown["fixed_meta_and_factors_seconds"] * 1.5
            + (io_breakdown["intraday_bars_and_l2_seconds"] + io_breakdown["post_tensor_prep_seconds"]) * scale_days
        )
        proj_compute = (prior_seconds + extract_seconds + train_seconds + screen_seconds + eval_seconds) * scale_days
        proj_seconds = proj_io + causal_seconds + proj_compute
        ceiling = min(float(request.get("speed_gate_ceiling_seconds", DEFAULT_SPEED_GATE_CEILING_SECONDS)), DEFAULT_SPEED_GATE_CEILING_SECONDS)
        gate_doc = {
            "schema": "t0fp.track_c_xshe.speed_gate.v1",
            "mode": "pilot_gate",
            "kernel_sha256": eval_kernel_sha256(),
            "frozen_identities": identities,
            "database_queries": 0,
            "max_date": through_date,
            "sampled_dev_days": n_days,
            "sampled_oof_days": len(oof_dates),
            "io_seconds": round(io_seconds, 3),
            "io_breakdown": io_breakdown,
            "causal_invariance_3day_seconds": round(causal_seconds, 3),
            "prior_0935_seconds": round(prior_seconds, 3),
            "extract_seconds": round(extract_seconds, 3),
            "train_c0_c1_and_hazard_seconds": round(train_seconds, 3),
            "factor_screen_ledger_seconds": round(screen_seconds, 3),
            "dual_anchor_eval_seconds": round(eval_seconds, 3),
            "elapsed_wall_seconds": round(time.perf_counter() - t0, 3),
            "projected_full_425d_seconds": round(proj_seconds, 3),
            "speed_gate_ceiling_seconds": ceiling,
            "parent_vm_hwm_mb": parent_vm_hwm_mb,
            "pool_workers": n_pool_workers if os.name == "posix" else 1,
            "max_train_prob_conservation_err": max_prob_err_all,
            "max_oof_wake_vol_zero_obs_rate": max_wake_zero_rate,
            "remaining_same_timestamp_conflicts": int(rem_c0 + rem_c1),
            "factor_screen_candidates_evaluated": int(screen_ledger_doc["total_factors_screened"]),
            "causal_invariance_passed": True,
            "passed": bool(
                proj_seconds <= ceiling
                and max_prob_err_all < HAZARD_MAX_PROB_CONSERVATION_ERR
                and max_wake_zero_rate < WAKE_ZERO_OBS_MAX_RATE
                and (rem_c0 + rem_c1) == 0
            ),
        }
        _write_pretty_json(out_dir / "speed_gate_pilot.json", gate_doc)
        _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
        _write_pretty_json(out_dir / "fold_feature_admission_audit.json", fold_admission_doc)
        _write_pretty_json(out_dir / "hazard_calibration_audit.json", hazard_audit_doc)
        if not gate_doc["passed"]:
            raise RuntimeError(
                f"轨道 C 工程速度门未通过: 外推全期 {proj_seconds:.1f}s > 上限 {ceiling:.1f}s"
            )
        return {k: v for k, v in gate_doc.items() if k != "mode"}

    if n_days != 425 or len(oof_dates) != 308 or through_date != DEV_MAX_DATE:
        raise RuntimeError(f"正式运行日历分母不符: dev_days={n_days}, oof_days={len(oof_dates)}, max={through_date}")

    wave1_ref = Path(request["wave1_reference_dir"]) if request.get("wave1_reference_dir") else None
    paired_doc = build_track_c_paired_delta_and_attribution(
        c0_raw, c1_raw, arm_c0_doc, arm_c1_doc, spec, wave1_reference_dir=wave1_ref
    )
    paired_doc["frozen_identities"] = identities
    paired_doc["runtime_profile"] = {
        "io_seconds": round(io_seconds, 3),
        "io_breakdown": io_breakdown,
        "causal_invariance_seconds": round(causal_seconds, 3),
        "prior_0935_seconds": round(prior_seconds, 3),
        "extract_seconds": round(extract_seconds, 3),
        "train_c0_c1_and_hazard_seconds": round(train_seconds, 3),
        "factor_screen_ledger_seconds": round(screen_seconds, 3),
        "dual_anchor_eval_seconds": round(eval_seconds, 3),
        "total_wall_seconds": round(time.perf_counter() - t0, 3),
        "parent_vm_hwm_mb": parent_vm_hwm_mb,
    }
    assert_zero_security_codes(paired_doc)

    # 更新 trial_ledger.json (4 -> 5)，按主期限 15m 整户资金日净收益增量登记
    ledger.record_wave(
        wave_id=spec.wave_id,
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=paired_doc["neutral_vwap_account_daily_pnl_delta"],
        pessimistic_hac=paired_doc["pessimistic_touch_account_daily_pnl_delta"],
        scope_expanded=True,
        metric_aggregation="daily_total",
    )
    if ledger.trial_count != 5:
        raise RuntimeError(f"trial_ledger 更新后 trial_count 应为 5，实际为 {ledger.trial_count}")

    _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
    _write_pretty_json(out_dir / "arm_c0_baseline.json", arm_c0_doc)
    _write_pretty_json(out_dir / "arm_c1_orth_factors_hazard.json", arm_c1_doc)
    _write_pretty_json(out_dir / "paired_delta_attribution.json", paired_doc)
    _write_pretty_json(out_dir / "fold_feature_admission_audit.json", fold_admission_doc)
    _write_pretty_json(out_dir / "hazard_calibration_audit.json", hazard_audit_doc)

    for fname in (
        "arm_c0_baseline.json",
        "arm_c1_orth_factors_hazard.json",
        "causal_invariance_proof.json",
        "factor_screen_ledger.json",
        "fold_feature_admission_audit.json",
        "hazard_calibration_audit.json",
        "paired_delta_attribution.json",
        "trial_ledger.json",
    ):
        assert_zero_security_codes(json.loads((out_dir / fname).read_text(encoding="utf-8")))

    return {
        "passed": True,
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "primary_ledger_horizon": PRIMARY_HORIZON,
        "trial_count": ledger.trial_count,
        "max_train_prob_conservation_err": max_prob_err_all,
        "max_oof_wake_vol_zero_obs_rate": max_wake_zero_rate,
        "remaining_same_timestamp_conflicts": 0,
        "wall_seconds": round(time.perf_counter() - t0, 3),
    }
