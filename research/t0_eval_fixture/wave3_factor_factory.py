"""波次 3 轨 A 预热期硬防火墙正交因子筛选与按折准入算子。

严格遵守 P7 预热期标签硬防火墙与冻结内核契约：
1. 阶段 1 一切标签 Y 评估、6 期限 IC/t 值统计、lock_hazard_auc 与 P9 去真克隆（|corr|>=0.95）+
   正交残差/Hazard 增量准入（[0.70, 0.95)）必须通过 `assert_phase1_warmup_label_firewall`
   硬断言 `max(label_eval_dates) <= '2024-06-28'` (`oof_label_days_touched == 0`) 并固化 `warmup_dates_sha256`；
2. 导出 Opus A1 纯函数列级可得时钟门禁 `apply_wave3_feature_availability_gate`、`column_unlock_ns_map`
   及分钟/期指 mi-1 对齐校验器 `align_wave3_minute_features_to_decisions`；
3. 零字节复用冻结 `eval_kernel.py`、`dev_catalog.py`、`wave_spec_schema.py` 与 `book.json`；
4. 导出供 Step 4 联合运行时调用的纯函数 `fold_admission_fn(train_dates < first_day_k - purge)`。
"""
from __future__ import annotations

from hashlib import sha256
import math
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.stats import rankdata

from .dev_catalog import assert_zero_security_codes
from .eval_kernel import (
    BookDepthTable,
    CausalLeakageError,
    HAC_DEFAULT_LAG,
    _as_int64_timestamps,
    eval_kernel_sha256,
)
from .execution import dev
from .factor_factory import (
    _binary_auc_1d,
    _build_orthogonal_basis,
    _daily_hac_stats_ex_ante,
    _orthogonalize_section,
    benjamini_hochberg_fdr,
    classify_signal_half_life,
    fit_ridge_orthogonal_projector,
)
from .terrain import CLOCK, POOLS
from .track_c_xshe import (
    ALLOWED_TRACK_C_MINUTES,
    CLOCK_NS,
    IDX_1129,
    IDX_1301,
    IDX_1456,
    exit_minute_for_horizon,
)

WARMUP_CUTOFF_DATE = "2024-06-28"
EXPECTED_WARMUP_DAYS = 117
OOF_FIRST_DATE = "2024-07-01"
WAVE3_EVAL_HORIZONS: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
WAVE3_WARMUP_LEDGER_SCHEMA = "t0fp.wave3.warmup_factor_screen_ledger.v2"

DEFAULT_CLONE_DROP_ABS_CORR = 0.95
DEFAULT_ORTH_CHECK_MIN_ABS_CORR = 0.70
DEFAULT_MAX_ABS_PAIRWISE_CORR = DEFAULT_CLONE_DROP_ABS_CORR
DEFAULT_FDR_Q_THRESHOLD = 0.05
DEFAULT_MIN_ABS_T = 2.0
DEFAULT_RESID_MIN_ABS_T = 2.0
DEFAULT_RESID_FDR_Q_THRESHOLD = 0.05
DEFAULT_HAZARD_MIN_AUC = 0.55
DEFAULT_HAZARD_RESCUE_MIN_LIFT = 2.0
DEFAULT_HAZARD_RESCUE_MIN_AUC = 0.65
DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC = 0.005
DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT = 0.25

# Opus A1 显式列级可得时钟常量（纳秒，自北京当日 00:00:00 起算）
UNLOCK_NS_PREV_DAY = 0
UNLOCK_NS_AUCTION_0925 = 34_200_000_000_000        # 09:30:00
PANEL_V2_EARLIEST_CUTOFF_NS = 34_260_000_000_000   # 09:31:00
UNLOCK_NS_OPEN5M_0935_PLUS5S = 34_505_000_000_000  # 09:35:05（含 +5s 计算交付时延，遮蔽 09:31:00 与 09:35:00）
FUTURES_LAG1_OFFSET_NS = 60_000_000_000            # 第 mi 行期指项使用 mi-1 bar，故真实可得刻为 fut_avail_ns - 60s

W3_MINUTE_STOCK_COLS: tuple[str, ...] = (
    "w3_f1_ind_megacap_to_small_spillover_5m_loo_bp",
    "w3_f1_concept_corr_cluster_spillover_5m_loo_bp",
    "w3_f1_sector_smallcap_catchup_gap_15m_loo_bp",
    "w3_f2_active_flow_persistence_15m_vs_pulse",
    "w3_f2_signed_run_consistency_5m_vs_1m_pulse",
    "w3_f2_cutoff_intensity_persistence_vs_pulse",
    "w3_f3_shock_wick_replenishment_resilience_3m",
    "w3_f3_post_shock_vol_absorption_elasticity_5m",
    "w3_f3_volume_recovery_vs_price_decay_5m",
    "w3_f4_intraday_vol_regime_reversal_interaction",
)
W3_MINUTE_FUTURES_COLS: tuple[str, ...] = (
    "w3_f4_mkt_crash_beta_overshoot_5m_bp",
    "w3_f4_limit_squeeze_vol_hazard",
)
W3_MINUTE_ALL_COLS: tuple[str, ...] = W3_MINUTE_STOCK_COLS + W3_MINUTE_FUTURES_COLS

# 一手对照 PLAN/factor_preregister_candidates_*.yaml 核定的全量列级可得时钟表（92 列：18 日频 + 74 连续 raw130）
column_unlock_ns_map: dict[str, int] = {
    # --- Tier 0: 纯 T-1 列（unlock_ns = 0）---
    "beta_20d_mkt": UNLOCK_NS_PREV_DAY,
    "beta_h_3m": UNLOCK_NS_PREV_DAY,
    "beta_h_5m": UNLOCK_NS_PREV_DAY,
    "beta_h_15m": UNLOCK_NS_PREV_DAY,
    "beta_h_30m": UNLOCK_NS_PREV_DAY,
    "beta_h_60m": UNLOCK_NS_PREV_DAY,
    "beta_h_session_end": UNLOCK_NS_PREV_DAY,
    "overnight_gap_barra_resid_bp": UNLOCK_NS_PREV_DAY,
    "w3_d130_activity_attention_grain_t1": UNLOCK_NS_PREV_DAY,
    "w3_d130_capacity_float_tick_t1": UNLOCK_NS_PREV_DAY,
    "w3_d130_prev_path_limit_vol_t1": UNLOCK_NS_PREV_DAY,
    "w3_d130_prev_closeauc_conc_t1": UNLOCK_NS_PREV_DAY,
    # 纯 T-1 raw130 单变体（44 列）
    "w3_raw130_var_activity_attention_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_attention_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_attention_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_attention_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_capacity_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_capacity_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_capacity_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_capacity_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_capacity_001_07": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_grain_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_grain_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_grain_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_grain_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_activity_grain_001_05": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_05": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_close_concentration_001_06": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_closeauc_resid_002_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_closeauc_resid_002_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_closeauc_resid_002_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_closeauc_resid_002_05": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_float_supply_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_float_supply_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_float_supply_001_08": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_close_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_close_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_close_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_limit_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_limit_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_04": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_05": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_prev_path_001_06": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_tick_discreteness_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_tick_discreteness_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_vol_state_001_01": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_vol_state_001_02": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_vol_state_001_03": UNLOCK_NS_PREV_DAY,
    "w3_raw130_var_vol_state_001_05": UNLOCK_NS_PREV_DAY,
    # --- Tier 1: 纯 09:25 集合竞价列（unlock_ns = 34_200_000_000_000, 09:30:00）---
    "w3_raw130_var_auction_imbalance_001_01": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_imbalance_001_02": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_imbalance_001_03": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_imbalance_001_05": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_imbalance_001_06": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_imbalance_001_07": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_revision_001_01": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_revision_001_02": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_revision_001_03": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_revision_001_04": UNLOCK_NS_AUCTION_0925,
    "w3_raw130_var_auction_revision_001_05": UNLOCK_NS_AUCTION_0925,
    # --- Tier 2: 依赖 09:30-09:35 或 09:35 确认状态列（unlock_ns = 34_505_000_000_000, 09:35:05）---
    "w3_d130_regime_reopen_age_t1": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_d130_auction_imb_rev_0925": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_d130_tplusone_gainmass_0935": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_d130_etf_lead_pressure_0935": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_d130_ind_liqcommon_0935": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_d130_mkt_stress_x_stock_vol_0935": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_auction_imbalance_001_04": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_tplusone_gainmass_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_tplusone_gainmass_001_02": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_tplusone_gainmass_001_03": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_tplusone_gainmass_001_04": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_tplusone_gainmass_001_05": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_lead_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_lead_001_02": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_lead_001_03": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_pressure_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_pressure_001_02": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_etf_pressure_001_03": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_regime_listingage_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_regime_reopen_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_regime_reopen_001_02": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_event_age_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_gap_state_001_01": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_gap_state_001_02": UNLOCK_NS_OPEN5M_0935_PLUS5S,
    "w3_raw130_var_gap_state_001_03": UNLOCK_NS_OPEN5M_0935_PLUS5S,
}

W3_COLUMN_UNLOCK_AUDIT_NOTES: dict[str, str] = {
    "w3_d130_auction_imb_rev_0925": (
        "已发布 v1 daily_priors 中的该复合列均值纳入了 VAR-AUCTION-IMBALANCE-001-04，"
        "其预注册公式分母依赖 T 日 [09:30,09:35) 三秒网格前五档深度，故保守锁在 09:35:05 (34_505_000_000_000 ns) 解锁。"
    ),
    "w3_raw130_var_auction_imbalance_001_04": (
        "分母依赖 T 日 [09:30,09:35) 三秒网格前五档挂单股数中位数，保守锁在 09:35:05 (34_505_000_000_000 ns) 解锁。"
    ),
    "w3_d130_regime_reopen_age_t1": (
        "含 T 日 09:35 已确认复牌/公告状态（VAR-REGIME-REOPEN / VAR-EVENT-AGE），保守锁在 09:35:05 解锁。"
    ),
    "w3_raw130_var_gap_state_001_01": (
        "预注册定义要求 T 日日线 open 须在 09:35 前形成且实际收到，保守锁在 09:35:05 解锁。"
    ),
    "w3_raw130_var_gap_state_001_02": (
        "预注册定义要求 T 日日线 open 须在 09:35 前形成且实际收到，保守锁在 09:35:05 解锁。"
    ),
    "w3_raw130_var_gap_state_001_03": (
        "预注册定义要求 T 日日线 open 须在 09:35 前形成且实际收到，保守锁在 09:35:05 解锁。"
    ),
}

SUPPORTED_MARKETS = ("XSHE", "XSHG")
_MARKET_BOARD_MAP: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "XSHE": (("00", "XSHE.main"), ("300", "XSHE.chinext")),
    "XSHG": (("60", "XSHG.main"), ("688", "XSHG.star")),
}


class WarmupLabelFirewallError(CausalLeakageError):
    """P7 预热期标签防火墙违约：阶段 1 标签评估触碰 >= 2024-07-01 样本外日期。"""


def assert_phase1_warmup_label_firewall(
    label_eval_dates: Sequence[str] | np.ndarray,
    *,
    require_exact_117_days: bool = False,
) -> dict[str, Any]:
    """硬断言阶段 1 全部标签评估日期严格 `<= '2024-06-28'` 且零触碰样本外日期。"""
    raw_list = np.asarray(label_eval_dates).ravel().tolist()
    if not raw_list:
        raise WarmupLabelFirewallError("label_eval_dates 不能为空")

    validated = sorted({dev(str(d)[:10]) for d in raw_list})
    oof_touched = [d for d in validated if d >= OOF_FIRST_DATE or d > WARMUP_CUTOFF_DATE]
    if oof_touched:
        raise WarmupLabelFirewallError(
            f"P7 预热期标签防火墙拦截：检测到 {len(oof_touched)} 个越界日期 "
            f"(min_violation={oof_touched[0]}, max_violation={oof_touched[-1]}, cutoff={WARMUP_CUTOFF_DATE})"
        )
    if max(validated) > WARMUP_CUTOFF_DATE:
        raise WarmupLabelFirewallError(
            f"P7 预热期标签防火墙拦截：max(label_eval_dates)={max(validated)} > {WARMUP_CUTOFF_DATE}"
        )
    if require_exact_117_days and len(validated) != EXPECTED_WARMUP_DAYS:
        raise WarmupLabelFirewallError(
            f"P7 预热期交易日计数不符：observed={len(validated)} != expected={EXPECTED_WARMUP_DAYS}"
        )

    dates_sha = sha256(("\n".join(validated) + "\n").encode("utf-8")).hexdigest()
    return {
        "min_date": validated[0],
        "max_label_eval_date": validated[-1],
        "warmup_days": len(validated),
        "oof_label_days_touched": 0,
        "warmup_dates_sha256": dates_sha,
    }


def exit_minute_for_horizon_w3(entry_min_idx: int, horizon_key: str) -> int:
    """波次 3 全 6 期限退出分钟映射（在波次 2 基础上扩展 `60m`，连续竞价退出严格 `<= 14:56`）。"""
    if horizon_key == "60m":
        idx = int(entry_min_idx)
        allowed = (0 <= idx <= 109) or (IDX_1301 <= idx <= 229)
        if not allowed:
            raise ValueError(f"建仓分钟索引超出允许区间 [09:31..11:20] U [13:01..14:50]: {entry_min_idx}")
        raw_out = min(idx + 60, IDX_1456)
        if raw_out == 119:
            raw_out = IDX_1129 if idx + 1 < IDX_1129 else IDX_1301
        if raw_out <= idx + 1 or raw_out > IDX_1456:
            raise ValueError(f"60m 退出时点非法: entry={idx}, exit={raw_out}")
        return int(raw_out)
    if horizon_key not in WAVE3_EVAL_HORIZONS:
        raise ValueError(f"未知波次 3 持有期标识: {horizon_key!r}")
    return exit_minute_for_horizon(int(entry_min_idx), horizon_key)


class Stage0MarketHalfSpreadTable:
    """支持深市 (`XSHE`: 00/300) 与沪市 (`XSHG`: 60/688) 的 Stage0 `book.json` 事前半价差查询表。"""

    def __init__(self, market: str, cutoffs_ns: Sequence[int], spread_bp: np.ndarray) -> None:
        if market not in SUPPORTED_MARKETS:
            raise ValueError(f"不支持的市场: {market!r}")
        self.market = market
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
    def from_stage0_book_json(cls, book_doc: Mapping[str, Any], *, market: str) -> Stage0MarketHalfSpreadTable:
        if market not in SUPPORTED_MARKETS:
            raise ValueError(f"不支持的市场: {market!r}")
        cutoffs_str = book_doc["cutoffs"]
        cutoffs_ns = [BookDepthTable._hhmm_to_ns(c) for c in cutoffs_str]
        n_bins = len(cutoffs_ns)
        scale = float(book_doc.get("scale", 1_000_000))
        pool_key_map = {"300": "csi300", "500": "csi500", "1000": "csi1000", "2000": "csi2000", "other": "other"}
        board_specs = _MARKET_BOARD_MAP[market]
        spread_bp = np.full((2, len(POOLS), n_bins), np.nan, dtype=np.float64)
        groups = book_doc.get("groups", {})
        for b_idx, (_, g_pref) in enumerate(board_specs):
            for p_idx, p_name in enumerate(POOLS):
                g_name = f"{g_pref}.{pool_key_map[p_name]}"
                if g_name not in groups:
                    raise ValueError(f"Stage0 book.json 缺少分组 {g_name}")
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
        return cls(market, cutoffs_ns, spread_bp)

    def lookup_minute_vec(
        self,
        is_alt_board: np.ndarray,
        pool_idx: np.ndarray,
        minute_idx: np.ndarray | int,
    ) -> np.ndarray:
        """`XSHE`: is_alt_board=is_chinext(300); `XSHG`: is_alt_board=is_star(688)。"""
        return self.minute_spread_bp[
            np.asarray(is_alt_board, dtype=np.intp),
            np.asarray(pool_idx, dtype=np.intp),
            np.asarray(minute_idx, dtype=np.intp),
        ]


def compute_pairwise_factor_corr_matrix(
    dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray,
    factor_map: Mapping[str, Sequence[float] | np.ndarray],
    *,
    active_row_masks: Mapping[str, Sequence[bool] | np.ndarray] | None = None,
) -> tuple[list[str], np.ndarray]:
    """计算候选因子对的保守两两 Spearman 相关矩阵。

    同步计算（1）`(date, slot)` 截面平均 Spearman 相关 `c_sec` 与（2）全样本中心化秩相关 `c_pool`，
    非对角元取 `sign * max(|c_sec|, |c_pool|)`，确保后续 `|corr| < 0.70` 去重在两种口径下均成立。
    """
    names = [str(k) for k in factor_map.keys()]
    p = len(names)
    if p == 0:
        return [], np.zeros((0, 0), dtype=np.float64)

    d_arr = np.asarray(dates)
    s_arr = np.asarray(slot_keys)
    n = len(d_arr)
    if s_arr.shape != (n,):
        raise ValueError("dates 与 slot_keys 长度不一致")

    cols: list[np.ndarray] = []
    valid_mat = np.zeros((n, p), dtype=bool)
    for j, name in enumerate(names):
        arr = np.asarray(factor_map[name], dtype=np.float64)
        if arr.shape != (n,):
            raise ValueError(f"因子 {name!r} 长度 {arr.shape} != {(n,)}")
        ok = np.isfinite(arr)
        if active_row_masks is not None and name in active_row_masks:
            ok = ok & np.asarray(active_row_masks[name], dtype=bool)
        cols.append(arr)
        valid_mat[:, j] = ok

    if p == 1:
        return names, np.ones((1, 1), dtype=np.float64)

    # 先按 (date, slot) 稳定分块，构造截面中心化均匀秩并累加截面 Pearson 相关矩阵
    _, d_inv = np.unique(d_arr, return_inverse=True)
    uniq_s, s_inv = np.unique(s_arr, return_inverse=True)
    n_s = max(1, len(uniq_s))
    sec_key = d_inv.astype(np.int64) * n_s + s_inv.astype(np.int64)
    order = np.argsort(sec_key, kind="stable")
    sk_sorted = sec_key[order]
    ch = np.flatnonzero(sk_sorted[1:] != sk_sorted[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, n]

    pooled_z = np.zeros((n, p), dtype=np.float64)
    sec_corr_sum = np.zeros((p, p), dtype=np.float64)
    sec_corr_cnt = np.zeros((p, p), dtype=np.int64)

    for st, sp in zip(starts.tolist(), stops.tolist()):
        idx = order[st:sp]
        m = len(idx)
        if m < 5:
            continue
        r_blk = np.zeros((m, p), dtype=np.float64)
        act_blk = np.zeros((m, p), dtype=np.float64)
        for j in range(p):
            ok = valid_mat[idx, j]
            cnt = int(ok.sum())
            if cnt < 5:
                continue
            vals = cols[j][idx[ok]]
            if float(np.std(vals)) <= 1e-12:
                continue
            r_raw = rankdata(vals, method="average")
            r = r_raw - float(np.mean(r_raw))
            norm_r = float(np.linalg.norm(r))
            if norm_r <= 1e-12:
                continue
            r_blk[ok, j] = (r_raw - 0.5) / float(cnt)
            act_blk[ok, j] = 1.0
            pooled_z[idx[ok], j] = r / norm_r * math.sqrt(float(cnt))

        # 向量化 BLAS 计算单截面共同有效子集秩相关矩阵（零 Python 双重循环）
        n_ij = act_blk.T @ act_blk
        sx = r_blk.T @ act_blk
        sy = sx.T
        sxx = (r_blk * r_blk).T @ act_blk
        syy = sxx.T
        sxy = r_blk.T @ r_blk
        safe_n = np.maximum(n_ij, 1.0)
        cov = sxy - (sx * sy) / safe_n
        vx = np.maximum(0.0, sxx - (sx * sx) / safe_n)
        vy = np.maximum(0.0, syy - (sy * sy) / safe_n)
        den = np.sqrt(vx * vy)
        pair_ok = n_ij >= 5.0
        c_mat = np.where(
            pair_ok & (den > 1e-12),
            np.clip(cov / np.where(den > 1e-12, den, 1.0), -1.0, 1.0),
            0.0,
        )
        np.fill_diagonal(c_mat, 1.0)
        sec_corr_sum += np.where(pair_ok, c_mat, 0.0)
        sec_corr_cnt += pair_ok.astype(np.int64)

    # 全样本中心化秩相关矩阵（处理跨截面恒定因子或稀疏覆盖因子对）
    norms_p = np.linalg.norm(pooled_z, axis=0)
    nz_p = norms_p > 1e-12
    pz_norm = np.zeros_like(pooled_z)
    pz_norm[:, nz_p] = pooled_z[:, nz_p] / norms_p[None, nz_p]
    pool_corr = np.clip(pz_norm.T @ pz_norm, -1.0, 1.0)

    corr_mat = np.eye(p, dtype=np.float64)
    for i in range(p):
        for j in range(i + 1, p):
            c_sec = (sec_corr_sum[i, j] / float(sec_corr_cnt[i, j])) if sec_corr_cnt[i, j] > 0 else 0.0
            c_pl = float(pool_corr[i, j])
            chosen = c_sec if abs(c_sec) >= abs(c_pl) else c_pl
            chosen = float(np.clip(chosen, -1.0, 1.0))
            corr_mat[i, j] = chosen
            corr_mat[j, i] = chosen
    return names, corr_mat


def _compute_pairwise_corr_from_matrix(
    cand_ranks: np.ndarray,
    *,
    active_masks_2d: np.ndarray | None = None,
) -> np.ndarray:
    """对二维候选秩矩阵 `(n_rows, p)` 高速计算保守两两相关矩阵（无 NaN 安全掩码）。"""
    x = np.asarray(cand_ranks, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    n, p = x.shape
    if p == 0:
        return np.zeros((0, 0), dtype=np.float64)
    if p == 1:
        return np.ones((1, 1), dtype=np.float64)

    ok = np.isfinite(x)
    if active_masks_2d is not None:
        ok = ok & np.asarray(active_masks_2d, dtype=bool)
    x_clean = np.where(ok, x, 0.0)
    all_ok = bool(ok.all())

    if all_ok:
        xc = x_clean - np.mean(x_clean, axis=0, keepdims=True)
        norms = np.linalg.norm(xc, axis=0)
        good = norms > 1e-12
        xn = np.zeros_like(xc)
        xn[:, good] = xc[:, good] / norms[None, good]
        corr = np.clip(xn.T @ xn, -1.0, 1.0)
        np.fill_diagonal(corr, 1.0)
        return corr

    corr = np.eye(p, dtype=np.float64)
    for i in range(p):
        for j in range(i + 1, p):
            both = ok[:, i] & ok[:, j]
            if int(both.sum()) < 5:
                continue
            xi = x_clean[both, i]
            xj = x_clean[both, j]
            xi_c = xi - float(np.mean(xi))
            xj_c = xj - float(np.mean(xj))
            den = float(np.linalg.norm(xi_c) * np.linalg.norm(xj_c))
            val = float(np.clip(np.dot(xi_c, xj_c) / den, -1.0, 1.0)) if den > 1e-12 else 0.0
            corr[i, j] = val
            corr[j, i] = val
    return corr


def resolve_wave3_column_unlock_ns(
    col_name: str,
    unlock_ns_map: Mapping[str, int] | None = None,
    *,
    strict: bool = True,
) -> int:
    """解析波次 3 日频/d130/raw130 特征列的显式可得解锁时钟（纳秒）。"""
    lookup = column_unlock_ns_map if unlock_ns_map is None else unlock_ns_map
    if col_name in lookup:
        return int(lookup[col_name])
    if strict:
        raise CausalLeakageError(f"未登记可得时钟的特征列: {col_name!r}")
    if col_name.endswith("_0925"):
        return UNLOCK_NS_AUCTION_0925
    return UNLOCK_NS_OPEN5M_0935_PLUS5S


def build_wave3_column_unlock_ns_map(
    columns: Sequence[str] | None = None,
) -> dict[str, int]:
    """返回按键排序的波次 3 列级可得时钟字典（可按指定非分钟列子集校验并裁剪）。"""
    if columns is None:
        return {k: int(column_unlock_ns_map[k]) for k in sorted(column_unlock_ns_map)}
    out: dict[str, int] = {}
    for col in sorted(set(str(c) for c in columns)):
        if col in W3_MINUTE_ALL_COLS:
            continue
        out[col] = resolve_wave3_column_unlock_ns(col, column_unlock_ns_map, strict=True)
    return out


def apply_wave3_feature_availability_gate(
    features: Mapping[str, Sequence[float] | np.ndarray],
    decision_at_ns: int | Sequence[int] | np.ndarray,
    *,
    unlock_ns_map: Mapping[str, int] | None = None,
    feature_available_at_ns: Mapping[str, int | Sequence[int] | np.ndarray] | None = None,
    minute_bar_end_ns: Sequence[int] | np.ndarray | None = None,
    minute_fut_avail_ns: Sequence[int] | np.ndarray | None = None,
    decision_mode: str = "grid",
    is_grid_row_mask: Sequence[bool] | np.ndarray | None = None,
    strict_unknown_columns: bool = True,
    assert_pre_masked: bool = False,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """Opus A1 纯函数列级可得时钟门禁（不修改输入数组，防 09:31:00 与同秒 09:35:00 前视）。

    规则：
    1. 若显式传入 `feature_available_at_ns[col]`，任意有限值满足 `avail > decision_at_ns` 即抛 `CausalLeakageError`；
    2. 分钟特征：网格截点硬断言 `bar_end_ns == decision_at_ns`；异步唤醒硬断言 `bar_end_ns <= decision_at_ns`；
       期指派生项（`w3_f4_mkt_crash_beta_overshoot_5m_bp`, `w3_f4_limit_squeeze_vol_hazard`）
       因第 `mi` 行期指采用 `mi-1` bar，硬断言 `fut_avail_ns - 60_000_000_000 <= decision_at_ns`；
    3. 日频/d130/raw130 列：查 `column_unlock_ns_map`，凡 `decision_at_ns < unlock_ns` 一律硬置 `NaN`
       （`assert_pre_masked=True` 时若发现仍为有限值则直接抛 `CausalLeakageError`）。
    """
    if decision_mode not in ("grid", "wakeup", "mixed"):
        raise ValueError(f"不支持的 decision_mode: {decision_mode!r}")

    dec_raw = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    in_len: int | None = None
    arrays_copy: dict[str, np.ndarray] = {}
    for col, raw_vals in features.items():
        arr = np.array(raw_vals, dtype=np.float64, copy=True)
        if arr.ndim != 1:
            raise ValueError(f"特征列 {col!r} 必须为一维数组，收到 shape={arr.shape}")
        if in_len is None:
            in_len = len(arr)
        elif len(arr) != in_len:
            raise ValueError(f"特征列 {col!r} 长度 {len(arr)} != {in_len}")
        arrays_copy[str(col)] = arr

    n = int(dec_raw.shape[0]) if in_len is None else in_len
    if dec_raw.ndim != 1:
        raise ValueError("decision_at_ns 必须为一维或标量")
    if dec_raw.shape[0] == 1 and n > 1:
        dec_ns = np.full(n, int(dec_raw[0]), dtype=np.int64)
    elif dec_raw.shape[0] == n:
        dec_ns = dec_raw
    else:
        raise ValueError(f"decision_at_ns 长度 {dec_raw.shape[0]} 与特征行数 {n} 不一致")

    if decision_mode == "grid":
        grid_mask = np.ones(n, dtype=bool)
    elif decision_mode == "wakeup":
        grid_mask = np.zeros(n, dtype=bool)
    else:
        if is_grid_row_mask is None:
            raise ValueError("decision_mode='mixed' 时必须提供 is_grid_row_mask")
        grid_mask = np.asarray(is_grid_row_mask, dtype=bool)
        if grid_mask.shape != (n,):
            raise ValueError(f"is_grid_row_mask 形状 {grid_mask.shape} != {(n,)}")
    wake_mask = ~grid_mask

    has_minute_col = any(col in W3_MINUTE_ALL_COLS for col in arrays_copy)
    has_fut_col = any(col in W3_MINUTE_FUTURES_COLS for col in arrays_copy)

    minute_align_verified = False
    futures_lag1_verified = False
    if has_minute_col and n > 0:
        if minute_bar_end_ns is None:
            raise CausalLeakageError("存在分钟特征列但缺少 minute_bar_end_ns 对齐时钟")
        bar_ns = _as_int64_timestamps(minute_bar_end_ns, "minute_bar_end_ns")
        if bar_ns.shape != (n,):
            raise ValueError(f"minute_bar_end_ns 长度 {bar_ns.shape[0]} != {n}")
        bad_grid = np.flatnonzero(grid_mask & (bar_ns != dec_ns))
        if len(bad_grid):
            i = int(bad_grid[0])
            raise CausalLeakageError(
                f"分钟特征网格对齐违规 (row={i}: bar_end_ns={int(bar_ns[i])} != decision_at_ns={int(dec_ns[i])})"
            )
        bad_wake = np.flatnonzero(wake_mask & (bar_ns > dec_ns))
        if len(bad_wake):
            i = int(bad_wake[0])
            raise CausalLeakageError(
                f"分钟特征唤醒前视违规 (row={i}: bar_end_ns={int(bar_ns[i])} > decision_at_ns={int(dec_ns[i])})"
            )
        minute_align_verified = True

    if has_fut_col and n > 0:
        if minute_fut_avail_ns is None:
            raise CausalLeakageError("存在期指派生分钟特征列但缺少 minute_fut_avail_ns")
        fut_ns = _as_int64_timestamps(minute_fut_avail_ns, "minute_fut_avail_ns")
        if fut_ns.shape != (n,):
            raise ValueError(f"minute_fut_avail_ns 长度 {fut_ns.shape[0]} != {n}")
        effective_fut_avail = fut_ns - FUTURES_LAG1_OFFSET_NS
        bad_fut = np.flatnonzero(effective_fut_avail > dec_ns)
        if len(bad_fut):
            i = int(bad_fut[0])
            raise CausalLeakageError(
                f"期指派生特征 mi-1 可得时钟前视违规 (row={i}: "
                f"fut_avail_ns-60s={int(effective_fut_avail[i])} > decision_at_ns={int(dec_ns[i])})"
            )
        futures_lag1_verified = True

    effective_map = column_unlock_ns_map if unlock_ns_map is None else unlock_ns_map
    per_col_unlock: dict[str, int | str] = {}
    per_col_masked: dict[str, int] = {}

    for col, vals in arrays_copy.items():
        if feature_available_at_ns is not None and col in feature_available_at_ns:
            col_avail = _as_int64_timestamps(feature_available_at_ns[col], f"feature_available_at_ns[{col}]")
            if col_avail.shape[0] == 1 and n > 1:
                col_avail = np.full(n, int(col_avail[0]), dtype=np.int64)
            elif col_avail.shape != (n,):
                raise ValueError(f"feature_available_at_ns[{col}] 长度 {col_avail.shape[0]} != {n}")
            bad_inj = np.flatnonzero(np.isfinite(vals) & (col_avail > dec_ns))
            if len(bad_inj):
                i = int(bad_inj[0])
                raise CausalLeakageError(
                    f"特征 {col!r} 检测到未来可用时戳 (row={i}: avail={int(col_avail[i])} > decision_at_ns={int(dec_ns[i])})"
                )

        if col in W3_MINUTE_ALL_COLS:
            per_col_unlock[col] = (
                "minute_bar_end_and_fut_avail_minus_60s"
                if col in W3_MINUTE_FUTURES_COLS
                else "minute_bar_end"
            )
            per_col_masked[col] = 0
            continue

        unlock_ns = resolve_wave3_column_unlock_ns(col, effective_map, strict=strict_unknown_columns)
        per_col_unlock[col] = int(unlock_ns)
        blocked = dec_ns < unlock_ns
        if assert_pre_masked:
            leaked = np.flatnonzero(blocked & np.isfinite(vals))
            if len(leaked):
                i = int(leaked[0])
                raise CausalLeakageError(
                    f"特征 {col!r} 未按可得时钟预先遮蔽 (row={i}: "
                    f"decision_at_ns={int(dec_ns[i])} < unlock_ns={int(unlock_ns)})"
                )
        n_masked = int(np.sum(blocked & np.isfinite(vals)))
        vals[blocked] = np.nan
        per_col_masked[col] = n_masked

    audit = {
        "decision_mode": decision_mode,
        "row_count": n,
        "minute_alignment_verified": minute_align_verified,
        "futures_lag1_verified": futures_lag1_verified,
        "per_column_unlock_ns": per_col_unlock,
        "per_column_masked_count": per_col_masked,
    }
    return arrays_copy, audit


def align_wave3_minute_features_to_decisions(
    *,
    bar_end_ns: Sequence[int] | np.ndarray,
    fut_avail_ns: Sequence[int] | np.ndarray,
    minute_features: Mapping[str, Sequence[float] | np.ndarray],
    decision_at_ns: Sequence[int] | np.ndarray,
    decision_mode: str,
) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray, dict[str, Any]]:
    """按单股当日排序分钟轴将波次 3 分钟特征对齐至网格或唤醒决策时刻，并经门禁核验。

    - `grid`: 严格取 `bar_end_ns == decision_at_ns`（缺失填 `NaN`）；
    - `wakeup`: 严格取 `max(bar_end_ns <= decision_at_ns)`（无可用 bar 填 `NaN`）。
    """
    if decision_mode not in ("grid", "wakeup"):
        raise ValueError(f"decision_mode 必须为 'grid' 或 'wakeup': {decision_mode!r}")

    b_ns = _as_int64_timestamps(bar_end_ns, "bar_end_ns")
    f_ns = _as_int64_timestamps(fut_avail_ns, "fut_avail_ns")
    d_ns = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    if b_ns.ndim != 1 or f_ns.shape != b_ns.shape or len(b_ns) == 0:
        raise ValueError("bar_end_ns / fut_avail_ns 必须为等长非空一维数组")
    if np.any(np.diff(b_ns) <= 0):
        raise ValueError("bar_end_ns 必须严格递增")

    n_dec = len(d_ns)
    pos = np.searchsorted(b_ns, d_ns, side="right") - 1
    if decision_mode == "grid":
        hit = (pos >= 0) & (b_ns[np.maximum(pos, 0)] == d_ns)
        aligned_b = d_ns.copy()
        aligned_f = np.where(hit, f_ns[np.maximum(pos, 0)], d_ns + 5_000_000_000)
    else:
        hit = pos >= 0
        aligned_b = np.where(hit, b_ns[np.maximum(pos, 0)], d_ns)
        aligned_f = np.where(hit, f_ns[np.maximum(pos, 0)], d_ns + 5_000_000_000)

    aligned_feats: dict[str, np.ndarray] = {}
    safe_pos = np.maximum(pos, 0)
    for col, raw_vals in minute_features.items():
        src = np.asarray(raw_vals, dtype=np.float64)
        if src.shape != b_ns.shape:
            raise ValueError(f"分钟特征列 {col!r} 长度 {src.shape} != {b_ns.shape}")
        aligned_feats[str(col)] = np.where(hit, src[safe_pos], np.nan)

    gated, audit = apply_wave3_feature_availability_gate(
        aligned_feats,
        d_ns,
        minute_bar_end_ns=aligned_b,
        minute_fut_avail_ns=aligned_f,
        decision_mode=decision_mode,
    )
    return gated, aligned_b, aligned_f, audit


def _is_same_unit_raw_diff_applicable(left_name: str, right_name: str) -> bool:
    """判断两特征是否处于同一量纲，可供下游树模型直接使用显式差值 `left - right`。"""
    if left_name.startswith(("w3_d130_", "w3_raw130_")) and right_name.startswith(("w3_d130_", "w3_raw130_")):
        return True
    for suffix in ("_bp", "_pulse", "_resilience_3m", "_elasticity_5m", "_decay_5m"):
        if left_name.endswith(suffix) and right_name.endswith(suffix):
            return True
    return False


def _evaluate_orthogonal_residual_pair(
    *,
    cand_arr: np.ndarray,
    nearest_arr: np.ndarray,
    cand_act_mask: np.ndarray | None,
    nearest_act_mask: np.ndarray | None,
    sections: Sequence[tuple[int, np.ndarray, np.ndarray]],
    n_days: int,
    h_keys: Sequence[str],
    y_by_h: Mapping[str, np.ndarray],
    base_mat: np.ndarray | None,
    hac_lag: int,
    sec_q_cache: dict[tuple[int, bytes], np.ndarray | None] | None = None,
    sec_yr_cache: dict[tuple[int, bytes], list[np.ndarray | None]] | None = None,
) -> dict[str, Any]:
    """按截面计算 `X_cand - beta_ols * X_nearest` 对 `base_mat` 正交化后的多期限 HAC 残差显著性。"""
    n_h = len(h_keys)
    day_resid_ic = np.zeros((n_h, n_days), dtype=np.float64)
    day_sec_cnt = np.zeros((n_h, n_days), dtype=np.int64)
    betas: list[float] = []

    for sec_i, (d_idx, idx, _) in enumerate(sections):
        m_sec = len(idx)
        if m_sec < 10:
            continue
        c_sec = cand_arr[idx]
        n_sec = nearest_arr[idx]
        valid = np.isfinite(c_sec) & np.isfinite(n_sec)
        if cand_act_mask is not None:
            valid = valid & cand_act_mask[idx]
        if nearest_act_mask is not None:
            valid = valid & nearest_act_mask[idx]
        n_val = int(valid.sum())
        if n_val < 10:
            continue
        all_v = n_val == m_sec
        fc = c_sec if all_v else c_sec[valid]
        fn = n_sec if all_v else n_sec[valid]
        xc = fc - float(np.mean(fc))
        xn = fn - float(np.mean(fn))
        denom = float(np.dot(xn, xn))
        if denom <= 1e-12:
            continue
        beta_sec = float(np.dot(xc, xn) / denom)
        x_resid = xc - beta_sec * xn
        if float(np.std(x_resid)) <= 1e-12:
            continue
        betas.append(beta_sec)

        sig = b"ALL" if all_v else np.packbits(valid).tobytes()
        if base_mat is not None:
            key_c = (sec_i, sig)
            if sec_q_cache is not None and key_c in sec_q_cache:
                q_basis = sec_q_cache[key_c]
            else:
                b_sub = base_mat[idx] if all_v else base_mat[idx][valid]
                q_basis = _build_orthogonal_basis(b_sub, n_val)
                if sec_q_cache is not None and len(sec_q_cache) < 2048:
                    sec_q_cache[key_c] = q_basis
            x_orth = _orthogonalize_section(x_resid, None, basis_q=q_basis)
        else:
            x_orth = x_resid - float(np.mean(x_resid))

        rx = rankdata(x_orth, method="average")
        sx = float(np.std(rx))
        if sx <= 1e-12:
            continue
        rx_z = (rx - float(np.mean(rx))) / sx

        key_y = (sec_i, sig)
        yr_list = sec_yr_cache.get(key_y) if sec_yr_cache is not None else None
        if yr_list is None:
            yr_list = []
            for h in h_keys:
                yc = y_by_h[h][idx] if all_v else y_by_h[h][idx][valid]
                ry = rankdata(yc, method="average")
                sy = float(np.std(ry))
                yr_list.append((ry - float(np.mean(ry))) / sy if sy > 1e-12 else None)
            if sec_yr_cache is not None and len(sec_yr_cache) < 2048:
                sec_yr_cache[key_y] = yr_list

        for hi in range(n_h):
            ry_z = yr_list[hi]
            if ry_z is None:
                continue
            ric = float(np.dot(rx_z, ry_z) / n_val)
            if math.isfinite(ric):
                day_resid_ic[hi, d_idx] += ric
                day_sec_cnt[hi, d_idx] += 1

    by_h: dict[str, dict[str, Any]] = {}
    best_h = str(h_keys[0])
    best_p = 1.0
    best_abs_t = -1.0
    best_m = 0.0
    best_t = 0.0
    for hi, h in enumerate(h_keys):
        cnt_h = day_sec_cnt[hi]
        act = cnt_h > 0
        if not np.any(act):
            by_h[str(h)] = {"n_days": 0, "resid_ic_mean": 0.0, "resid_t": 0.0, "resid_p": 1.0}
            continue
        daily_s = day_resid_ic[hi][act] / cnt_h[act]
        m_v, t_v, p_v = _daily_hac_stats_ex_ante(daily_s, lag=hac_lag)
        by_h[str(h)] = {
            "n_days": int(np.sum(act)),
            "resid_ic_mean": round(float(m_v), 6),
            "resid_t": round(float(t_v), 4),
            "resid_p": float(p_v),
        }
        if (p_v < best_p) or (p_v == best_p and abs(t_v) > best_abs_t):
            best_h = str(h)
            best_p = float(p_v)
            best_t = float(t_v)
            best_abs_t = abs(float(t_v))
            best_m = float(m_v)

    beta_mean = float(np.mean(betas)) if betas else 0.0
    beta_std = float(np.std(betas)) if len(betas) >= 2 else 0.0
    return {
        "beta_ols_mean": round(beta_mean, 6),
        "beta_ols_std": round(beta_std, 6),
        "n_sections": len(betas),
        "peak_horizon": best_h,
        "resid_ic_mean": round(best_m, 6),
        "resid_t": round(best_t, 4),
        "resid_p": float(best_p),
        "by_horizon": by_h,
    }


def _check_hazard_incremental_rescue(
    cand_stat: Mapping[str, Any],
    nearest_stat: Mapping[str, Any],
    *,
    hazard_rescue_min_lift: float = DEFAULT_HAZARD_RESCUE_MIN_LIFT,
    hazard_rescue_min_auc: float = DEFAULT_HAZARD_RESCUE_MIN_AUC,
    hazard_rescue_min_delta_auc: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
    hazard_rescue_min_delta_lift: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
) -> tuple[bool, dict[str, float | None]]:
    """判定 `[0.70, 0.95)` 候选相对最近邻已选因子是否具备涨跌停锁死预警增量。"""
    c_auc_raw = cand_stat.get("lock_hazard_auc_mean")
    n_auc_raw = nearest_stat.get("lock_hazard_auc_mean")
    c_lift_raw = cand_stat.get("lock_top_decile_lift")
    n_lift_raw = nearest_stat.get("lock_top_decile_lift")
    cand_auc = float(c_auc_raw) if c_auc_raw is not None and math.isfinite(float(c_auc_raw)) else None
    near_auc = float(n_auc_raw) if n_auc_raw is not None and math.isfinite(float(n_auc_raw)) else None
    cand_lift = float(c_lift_raw) if c_lift_raw is not None and math.isfinite(float(c_lift_raw)) else None
    near_lift = float(n_lift_raw) if n_lift_raw is not None and math.isfinite(float(n_lift_raw)) else None

    delta_auc = (cand_auc - near_auc) if (cand_auc is not None and near_auc is not None) else None
    delta_lift = (cand_lift - near_lift) if (cand_lift is not None and near_lift is not None) else None
    hazard_bar_met = (
        (cand_lift is not None and cand_lift >= float(hazard_rescue_min_lift))
        or (cand_auc is not None and cand_auc >= float(hazard_rescue_min_auc))
    )
    hazard_inc_met = (
        (delta_auc is not None and delta_auc >= float(hazard_rescue_min_delta_auc))
        or (
            delta_lift is not None
            and delta_lift >= float(hazard_rescue_min_delta_lift)
            and (delta_auc is None or delta_auc >= 0.0)
        )
    )
    ok = bool(hazard_bar_met and hazard_inc_met)
    return ok, {
        "cand_lock_hazard_auc": round(cand_auc, 6) if cand_auc is not None else None,
        "nearest_lock_hazard_auc": round(near_auc, 6) if near_auc is not None else None,
        "delta_lock_hazard_auc": round(delta_auc, 6) if delta_auc is not None else None,
        "cand_lock_top_decile_lift": round(cand_lift, 4) if cand_lift is not None else None,
        "nearest_lock_top_decile_lift": round(near_lift, 4) if near_lift is not None else None,
        "delta_lock_top_decile_lift": round(delta_lift, 4) if delta_lift is not None else None,
    }


def select_orthogonal_factors_p9(
    factor_stats: Mapping[str, Mapping[str, Any]],
    corr_names: Sequence[str],
    corr_mat: np.ndarray,
    *,
    residual_evaluator: Any,
    fdr_q_threshold: float = DEFAULT_FDR_Q_THRESHOLD,
    min_abs_t: float = DEFAULT_MIN_ABS_T,
    clone_corr_threshold: float = DEFAULT_CLONE_DROP_ABS_CORR,
    orth_check_corr_low: float = DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    resid_min_abs_t: float = DEFAULT_RESID_MIN_ABS_T,
    resid_fdr_q_threshold: float = DEFAULT_RESID_FDR_Q_THRESHOLD,
    hazard_min_auc: float = DEFAULT_HAZARD_MIN_AUC,
    hazard_rescue_min_lift: float = DEFAULT_HAZARD_RESCUE_MIN_LIFT,
    hazard_rescue_min_auc: float = DEFAULT_HAZARD_RESCUE_MIN_AUC,
    hazard_rescue_min_delta_auc: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
    hazard_rescue_min_delta_lift: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
) -> dict[str, Any]:
    """P9 去真克隆 + 正交残差/Hazard 增量准入（多轮不动点收敛至精确 `q_resid` BH-FDR）。"""
    if not (0.0 < float(orth_check_corr_low) < float(clone_corr_threshold) <= 1.0):
        raise ValueError(
            f"P9 相关区间参数非法: orth_check_corr_low={orth_check_corr_low}, clone_corr_threshold={clone_corr_threshold}"
        )

    name_to_idx = {str(nm): i for i, nm in enumerate(corr_names)}
    cmat = np.asarray(corr_mat, dtype=np.float64)
    if cmat.shape != (len(corr_names), len(corr_names)):
        raise ValueError("corr_mat 维度与 corr_names 不一致")

    eligible: list[tuple[float, float, str, str]] = []
    for fname, st in factor_stats.items():
        if fname not in name_to_idx:
            raise KeyError(f"因子 {fname!r} 不在 corr_names 中")
        q_val = float(st.get("fdr_q_value_peak", 1.0))
        peak_h = str(st.get("peak_horizon", ""))
        if "by_horizon" in st and peak_h in st["by_horizon"]:
            abs_t = abs(float(st["by_horizon"][peak_h].get("orth_rank_ic_t") or 0.0))
        else:
            abs_t = abs(float(st.get("orth_rank_ic_t") or 0.0))
        cov = float(st.get("coverage_rate", 1.0))
        auc = st.get("lock_hazard_auc_mean")
        auc_f = float(auc) if auc is not None else 0.0
        alpha_ok = (q_val <= float(fdr_q_threshold)) and (abs_t >= float(min_abs_t))
        haz_ok = (st.get("role") == "hazard") and (auc_f >= float(hazard_min_auc))
        if alpha_ok or haz_ok:
            score_rank = abs_t if alpha_ok else (10.0 * max(0.0, auc_f - 0.5))
            reason = "alpha_fdr" if alpha_ok else "hazard_auc"
            eligible.append((score_rank, cov, str(fname), reason))

    eligible.sort(key=lambda item: (-item[0], -item[1], item[2]))

    band_cache: dict[tuple[str, str], dict[str, Any]] = {}
    q_resid_map: dict[str, float] = {}
    prev_band_pairs: list[tuple[str, str]] | None = None
    prev_selected: list[str] | None = None

    selected: list[str] = []
    selected_idx: list[int] = []
    admission_details: dict[str, dict[str, Any]] = {}
    rejected_clones: list[dict[str, Any]] = []
    rejected_band_no_increment: list[dict[str, Any]] = []
    correlated_pair_metadata: list[dict[str, Any]] = []

    for pass_idx in range(4):
        selected = []
        selected_idx = []
        admission_details = {}
        rejected_clones = []
        rejected_band_no_increment = []
        correlated_pair_metadata = []
        band_pairs_this_pass: list[tuple[str, str]] = []
        needs_recompute = False

        for _, _, fname, reason in eligible:
            idx = name_to_idx[fname]
            if not selected:
                selected.append(fname)
                selected_idx.append(idx)
                admission_details[fname] = {
                    "mode": "direct_low_corr",
                    "nearest_admitted": None,
                    "pairwise_corr": 0.0,
                    "candidate_reason": reason,
                }
                continue

            # 定位与当前已选集合绝对相关性最大的最近邻因子
            nearest_name = selected[0]
            nearest_corr = float(cmat[idx, selected_idx[0]])
            for s_name, s_idx in zip(selected[1:], selected_idx[1:]):
                cv = float(cmat[idx, s_idx])
                if abs(cv) > abs(nearest_corr):
                    nearest_name = s_name
                    nearest_corr = cv

            abs_nc = abs(nearest_corr)
            if abs_nc < float(orth_check_corr_low):
                selected.append(fname)
                selected_idx.append(idx)
                admission_details[fname] = {
                    "mode": "direct_low_corr",
                    "nearest_admitted": nearest_name,
                    "pairwise_corr": round(nearest_corr, 6),
                    "candidate_reason": reason,
                }
                continue

            if abs_nc >= float(clone_corr_threshold):
                rejected_clones.append({
                    "factor_name": fname,
                    "blocked_by": nearest_name,
                    "pairwise_corr": round(nearest_corr, 6),
                    "candidate_reason": reason,
                    "rejection_reason": "true_clone_ge_0.95",
                })
                continue

            pair_key = (fname, nearest_name)
            if pair_key not in band_cache:
                band_cache[pair_key] = residual_evaluator(fname, nearest_name)
            res_eval = band_cache[pair_key]
            band_pairs_this_pass.append(pair_key)

            resid_t = float(res_eval["resid_t"])
            resid_p = float(res_eval["resid_p"])
            if fname in q_resid_map:
                q_resid = float(q_resid_map[fname])
            else:
                q_resid = resid_p
                needs_recompute = True

            alpha_resid_ok = (abs(resid_t) >= float(resid_min_abs_t)) and (q_resid <= float(resid_fdr_q_threshold))
            haz_rescue_ok, haz_meta = _check_hazard_incremental_rescue(
                factor_stats[fname],
                factor_stats[nearest_name],
                hazard_rescue_min_lift=hazard_rescue_min_lift,
                hazard_rescue_min_auc=hazard_rescue_min_auc,
                hazard_rescue_min_delta_auc=hazard_rescue_min_delta_auc,
                hazard_rescue_min_delta_lift=hazard_rescue_min_delta_lift,
            )

            if alpha_resid_ok or haz_rescue_ok:
                if alpha_resid_ok and haz_rescue_ok:
                    adm_mode = "residual_and_hazard_rescue"
                elif alpha_resid_ok:
                    adm_mode = "orthogonal_residual_rescue"
                else:
                    adm_mode = "hazard_incremental_rescue"
                selected.append(fname)
                selected_idx.append(idx)
                admission_details[fname] = {
                    "mode": adm_mode,
                    "nearest_admitted": nearest_name,
                    "pairwise_corr": round(nearest_corr, 6),
                    "candidate_reason": reason,
                    "residual_t": round(resid_t, 4),
                    "residual_fdr_q_value": round(q_resid, 8),
                }
                beta_ols = float(res_eval["beta_ols_mean"])
                correlated_pair_metadata.append({
                    "candidate_factor": fname,
                    "nearest_admitted_factor": nearest_name,
                    "pairwise_corr": round(nearest_corr, 6),
                    "admission_mode": adm_mode,
                    "ols_beta_mean": round(beta_ols, 6),
                    "ols_beta_std": round(float(res_eval["beta_ols_std"]), 6),
                    "ols_beta_n_sections": int(res_eval["n_sections"]),
                    "residual_peak_horizon": str(res_eval["peak_horizon"]),
                    "residual_orth_rank_ic_mean": round(float(res_eval["resid_ic_mean"]), 6),
                    "residual_orth_rank_ic_t": round(resid_t, 4),
                    "residual_orth_rank_ic_p": float(resid_p),
                    "residual_fdr_q_value": round(q_resid, 8),
                    **haz_meta,
                    "suggested_spread_descriptor": {
                        "name": f"{fname}__resid_vs__{nearest_name}",
                        "formula": f"{fname} - ({beta_ols:.4f}) * {nearest_name}",
                        "raw_diff_formula": f"{fname} - {nearest_name}",
                        "same_unit_raw_diff_applicable": _is_same_unit_raw_diff_applicable(fname, nearest_name),
                        "left_factor": fname,
                        "right_factor": nearest_name,
                        "warmup_ols_beta": round(beta_ols, 6),
                    },
                })
            else:
                rejected_band_no_increment.append({
                    "factor_name": fname,
                    "blocked_by": nearest_name,
                    "pairwise_corr": round(nearest_corr, 6),
                    "candidate_reason": reason,
                    "rejection_reason": "band_no_residual_or_hazard_increment",
                    "residual_peak_horizon": str(res_eval["peak_horizon"]),
                    "residual_orth_rank_ic_t": round(resid_t, 4),
                    "residual_orth_rank_ic_p": float(resid_p),
                    "residual_fdr_q_value": round(q_resid, 8),
                    **haz_meta,
                })

        if band_pairs_this_pass:
            p_vec = [float(band_cache[pk]["resid_p"]) for pk in band_pairs_this_pass]
            q_vec = benjamini_hochberg_fdr(p_vec)
            new_q_map = {pk[0]: float(qv) for pk, qv in zip(band_pairs_this_pass, q_vec.tolist())}
        else:
            new_q_map = {}

        if (
            pass_idx >= 1
            and not needs_recompute
            and band_pairs_this_pass == prev_band_pairs
            and selected == prev_selected
        ):
            break
        q_resid_map = new_q_map
        prev_band_pairs = band_pairs_this_pass
        prev_selected = list(selected)

    max_obs_corr = 0.0
    sub_corr: dict[str, dict[str, float]] = {}
    for a_i, a_name in enumerate(selected):
        row_map: dict[str, float] = {}
        ia = selected_idx[a_i]
        for b_i, b_name in enumerate(selected):
            ib = selected_idx[b_i]
            val = 1.0 if a_i == b_i else float(cmat[ia, ib])
            row_map[b_name] = round(val, 6)
            if a_i != b_i:
                max_obs_corr = max(max_obs_corr, abs(val))
        sub_corr[a_name] = row_map

    if len(selected) >= 2 and max_obs_corr >= float(clone_corr_threshold):
        raise RuntimeError(
            f"P9 去克隆后仍存在真克隆相关性: max|corr|={max_obs_corr:.6f} >= {clone_corr_threshold}"
        )

    rejected_collinear = [*rejected_clones, *rejected_band_no_increment]
    return {
        "admitted_factors": selected,
        "admission_details": admission_details,
        "rejected_clones": rejected_clones,
        "rejected_band_no_increment": rejected_band_no_increment,
        "rejected_collinear": rejected_collinear,
        "correlated_pair_metadata": correlated_pair_metadata,
        "selected_max_abs_pairwise_corr": round(max_obs_corr, 6),
        "selected_pairwise_corr_matrix": sub_corr,
    }


def select_orthogonal_factors_max_corr(
    factor_stats: Mapping[str, Mapping[str, Any]],
    corr_names: Sequence[str],
    corr_mat: np.ndarray,
    *,
    fdr_q_threshold: float = DEFAULT_FDR_Q_THRESHOLD,
    min_abs_t: float = DEFAULT_MIN_ABS_T,
    max_abs_corr: float = DEFAULT_MAX_ABS_PAIRWISE_CORR,
    orth_check_corr_low: float = DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    hazard_min_auc: float = DEFAULT_HAZARD_MIN_AUC,
    residual_evaluator: Any = None,
    resid_min_abs_t: float = DEFAULT_RESID_MIN_ABS_T,
    resid_fdr_q_threshold: float = DEFAULT_RESID_FDR_Q_THRESHOLD,
    hazard_rescue_min_lift: float = DEFAULT_HAZARD_RESCUE_MIN_LIFT,
    hazard_rescue_min_auc: float = DEFAULT_HAZARD_RESCUE_MIN_AUC,
    hazard_rescue_min_delta_auc: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
    hazard_rescue_min_delta_lift: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
) -> dict[str, Any]:
    """按显著性确定性排序；提供 `residual_evaluator` 时走 P9 去克隆与残差/Hazard 增量准入。"""
    if residual_evaluator is not None and float(max_abs_corr) > float(orth_check_corr_low):
        return select_orthogonal_factors_p9(
            factor_stats,
            corr_names,
            corr_mat,
            residual_evaluator=residual_evaluator,
            fdr_q_threshold=fdr_q_threshold,
            min_abs_t=min_abs_t,
            clone_corr_threshold=max_abs_corr,
            orth_check_corr_low=orth_check_corr_low,
            resid_min_abs_t=resid_min_abs_t,
            resid_fdr_q_threshold=resid_fdr_q_threshold,
            hazard_min_auc=hazard_min_auc,
            hazard_rescue_min_lift=hazard_rescue_min_lift,
            hazard_rescue_min_auc=hazard_rescue_min_auc,
            hazard_rescue_min_delta_auc=hazard_rescue_min_delta_auc,
            hazard_rescue_min_delta_lift=hazard_rescue_min_delta_lift,
        )

    name_to_idx = {str(nm): i for i, nm in enumerate(corr_names)}
    cmat = np.asarray(corr_mat, dtype=np.float64)
    if cmat.shape != (len(corr_names), len(corr_names)):
        raise ValueError("corr_mat 维度与 corr_names 不一致")

    eligible: list[tuple[float, float, str, str]] = []
    for fname, st in factor_stats.items():
        if fname not in name_to_idx:
            raise KeyError(f"因子 {fname!r} 不在 corr_names 中")
        q_val = float(st.get("fdr_q_value_peak", 1.0))
        peak_h = str(st.get("peak_horizon", ""))
        if "by_horizon" in st and peak_h in st["by_horizon"]:
            abs_t = abs(float(st["by_horizon"][peak_h].get("orth_rank_ic_t") or 0.0))
        else:
            abs_t = abs(float(st.get("orth_rank_ic_t") or 0.0))
        cov = float(st.get("coverage_rate", 1.0))
        auc = st.get("lock_hazard_auc_mean")
        auc_f = float(auc) if auc is not None else 0.0
        alpha_ok = (q_val <= float(fdr_q_threshold)) and (abs_t >= float(min_abs_t))
        haz_ok = (st.get("role") == "hazard") and (auc_f >= float(hazard_min_auc))
        if alpha_ok or haz_ok:
            score_rank = abs_t if alpha_ok else (10.0 * max(0.0, auc_f - 0.5))
            reason = "alpha_fdr" if alpha_ok else "hazard_auc"
            eligible.append((score_rank, cov, str(fname), reason))

    eligible.sort(key=lambda item: (-item[0], -item[1], item[2]))

    selected: list[str] = []
    selected_idx: list[int] = []
    admission_details: dict[str, dict[str, Any]] = {}
    rejected_collinear: list[dict[str, Any]] = []
    for _, _, fname, reason in eligible:
        idx = name_to_idx[fname]
        conflict_name: str | None = None
        conflict_corr = 0.0
        for s_name, s_idx in zip(selected, selected_idx):
            cv = float(cmat[idx, s_idx])
            if abs(cv) >= float(max_abs_corr):
                conflict_name = s_name
                conflict_corr = cv
                break
        if conflict_name is not None:
            rejected_collinear.append({
                "factor_name": fname,
                "blocked_by": conflict_name,
                "pairwise_corr": round(conflict_corr, 6),
                "candidate_reason": reason,
                "rejection_reason": "hard_max_abs_corr",
            })
        else:
            selected.append(fname)
            selected_idx.append(idx)
            admission_details[fname] = {
                "mode": "direct_low_corr",
                "nearest_admitted": None,
                "pairwise_corr": 0.0,
                "candidate_reason": reason,
            }

    max_obs_corr = 0.0
    sub_corr: dict[str, dict[str, float]] = {}
    for a_i, a_name in enumerate(selected):
        row_map: dict[str, float] = {}
        ia = selected_idx[a_i]
        for b_i, b_name in enumerate(selected):
            ib = selected_idx[b_i]
            val = 1.0 if a_i == b_i else float(cmat[ia, ib])
            row_map[b_name] = round(val, 6)
            if a_i != b_i:
                max_obs_corr = max(max_obs_corr, abs(val))
        sub_corr[a_name] = row_map

    if len(selected) >= 2 and max_obs_corr >= float(max_abs_corr):
        raise RuntimeError(
            f"正交去重后仍存在越界相关性: max|corr|={max_obs_corr:.6f} >= {max_abs_corr}"
        )

    return {
        "admitted_factors": selected,
        "admission_details": admission_details,
        "rejected_clones": [],
        "rejected_band_no_increment": rejected_collinear,
        "rejected_collinear": rejected_collinear,
        "correlated_pair_metadata": [],
        "selected_max_abs_pairwise_corr": round(max_obs_corr, 6),
        "selected_pairwise_corr_matrix": sub_corr,
    }


def screen_warmup_orthogonal_factors(
    *,
    market: str,
    dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray,
    feature_available_at_ns: int | Sequence[int] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    candidate_factors: Mapping[str, Sequence[float] | np.ndarray],
    clean_residual_bp_by_horizon: Mapping[str, Sequence[float] | np.ndarray],
    arrival_half_spread_bp: Sequence[float] | np.ndarray,
    prior_liquidity_rmb: Sequence[float] | np.ndarray,
    base_factors: np.ndarray | None = None,
    f5_lock_flags: Sequence[bool] | np.ndarray | None = None,
    active_row_masks: Mapping[str, Sequence[bool] | np.ndarray] | None = None,
    factor_family_map: Mapping[str, str] | None = None,
    factor_role_map: Mapping[str, str] | None = None,
    min_coverage_rate: float = 0.05,
    fdr_q_threshold: float = DEFAULT_FDR_Q_THRESHOLD,
    min_abs_t: float = DEFAULT_MIN_ABS_T,
    max_abs_corr: float = DEFAULT_CLONE_DROP_ABS_CORR,
    orth_check_corr_low: float = DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    resid_min_abs_t: float = DEFAULT_RESID_MIN_ABS_T,
    resid_fdr_q_threshold: float = DEFAULT_RESID_FDR_Q_THRESHOLD,
    hazard_min_auc: float = DEFAULT_HAZARD_MIN_AUC,
    hazard_rescue_min_lift: float = DEFAULT_HAZARD_RESCUE_MIN_LIFT,
    hazard_rescue_min_auc: float = DEFAULT_HAZARD_RESCUE_MIN_AUC,
    hazard_rescue_min_delta_auc: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_AUC,
    hazard_rescue_min_delta_lift: float = DEFAULT_HAZARD_RESCUE_MIN_DELTA_LIFT,
    require_exact_117_days: bool = False,
    hac_lag: int = HAC_DEFAULT_LAG,
) -> dict[str, Any]:
    """阶段 1 预热期 6 期限正交新因子筛选器（P7 硬防火墙锁定 `<= '2024-06-28'`，零 OOF 标签触碰）。"""
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"不支持的市场: {market!r}")
    if not candidate_factors:
        raise ValueError("candidate_factors 不能为空")
    if not clean_residual_bp_by_horizon:
        raise ValueError("clean_residual_bp_by_horizon 不能为空")

    d_arr = np.asarray([str(d)[:10] for d in np.asarray(dates).ravel().tolist()], dtype=object)
    n = len(d_arr)
    if n == 0:
        raise ValueError("样本行数不能为空")

    # P7 预热期标签硬防火墙（必须在任何标签统计前最先触发）
    firewall = assert_phase1_warmup_label_firewall(
        d_arr, require_exact_117_days=require_exact_117_days
    )

    t_feat = _as_int64_timestamps(feature_available_at_ns, "feature_available_at_ns")
    t_dec = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    t_feat_b, t_dec_b = np.broadcast_arrays(t_feat, t_dec)
    if len(t_feat_b) != n:
        raise ValueError("时戳数组长度与样本行数不一致")
    bad_ts = np.flatnonzero(t_feat_b > t_dec_b)
    if len(bad_ts):
        i = int(bad_ts[0])
        raise CausalLeakageError(
            f"新因子可用时戳越过决策时点 (row={i}: {int(t_feat_b[i])} > {int(t_dec_b[i])})"
        )

    s_arr = np.asarray(slot_keys)
    half_sp = np.asarray(arrival_half_spread_bp, dtype=np.float64)
    liq = np.asarray(prior_liquidity_rmb, dtype=np.float64)
    if s_arr.shape != (n,) or half_sp.shape != (n,) or liq.shape != (n,):
        raise ValueError("slot_keys / arrival_half_spread_bp / prior_liquidity_rmb 长度不一致")

    h_keys = [str(h) for h in clean_residual_bp_by_horizon.keys()]
    y_by_h: dict[str, np.ndarray] = {}
    for h in h_keys:
        yv = np.asarray(clean_residual_bp_by_horizon[h], dtype=np.float64)
        if yv.shape != (n,) or not np.isfinite(yv).all():
            raise ValueError(f"期限 {h!r} 的纯净残差标签长度不符或含 NaN/Inf")
        y_by_h[h] = yv

    base_mat: np.ndarray | None = None
    if base_factors is not None:
        b_raw = np.asarray(base_factors, dtype=np.float64)
        base_mat = b_raw[:, None] if b_raw.ndim == 1 else b_raw
        if base_mat.shape[0] != n:
            raise ValueError("base_factors 行数与样本行数不一致")

    lock_arr = None if f5_lock_flags is None else np.asarray(f5_lock_flags, dtype=bool)
    if lock_arr is not None and lock_arr.shape != (n,):
        raise ValueError("f5_lock_flags 长度与样本行数不一致")

    checked_days = sorted(set(d_arr.tolist()))
    day_to_idx = {d: i for i, d in enumerate(checked_days)}
    n_days = len(checked_days)
    d_code = np.array([day_to_idx[d] for d in d_arr.tolist()], dtype=np.int32)

    uniq_slots, s_inv = np.unique(s_arr, return_inverse=True)
    n_slots = max(1, len(uniq_slots))
    sec_key = d_code.astype(np.int64) * n_slots + s_inv.astype(np.int64)
    order = np.argsort(sec_key, kind="stable")
    sk_sorted = sec_key[order]
    ch = np.flatnonzero(sk_sorted[1:] != sk_sorted[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, n]

    sections: list[tuple[int, np.ndarray, np.ndarray]] = []
    for st, sp in zip(starts.tolist(), stops.tolist()):
        idx = order[st:sp]
        d_idx = int(sk_sorted[st] // n_slots)
        if len(idx) >= 10:
            liq_sec = liq[idx]
            pct = (rankdata(np.where(np.isfinite(liq_sec), liq_sec, 0.0), method="average") - 0.5) / len(idx)
            w_local = (pct >= 0.10) & (pct < 0.90)
        else:
            w_local = np.ones(len(idx), dtype=bool)
        sections.append((d_idx, idx, w_local))

    cand_names = [str(k) for k in candidate_factors.keys()]
    n_cands = len(cand_names)
    n_h = len(h_keys)
    cand_arrays: list[np.ndarray] = []
    act_masks_list: list[np.ndarray | None] = []
    act_counts = np.zeros(n_cands, dtype=np.int64)
    fin_counts = np.zeros(n_cands, dtype=np.int64)

    for ci, fname in enumerate(cand_names):
        f_arr = np.asarray(candidate_factors[fname], dtype=np.float64)
        if f_arr.shape != (n,):
            raise ValueError(f"候选因子 {fname!r} 长度 {f_arr.shape} != {(n,)}")
        cand_arrays.append(f_arr)
        fin = np.isfinite(f_arr)
        if active_row_masks is not None and fname in active_row_masks:
            act_m = np.asarray(active_row_masks[fname], dtype=bool)
            if act_m.shape != (n,):
                raise ValueError(f"候选因子 {fname!r} active_row_masks 长度不符")
            act_masks_list.append(act_m)
            act_counts[ci] = int(np.sum(act_m))
            fin_counts[ci] = int(np.sum(fin & act_m))
        else:
            act_masks_list.append(None)
            act_counts[ci] = n
            fin_counts[ci] = int(np.sum(fin))

    day_raw_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_waist_orth_ic = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_buy_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sell_top10_bp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_top_half_sp = np.zeros((n_cands, n_h, n_days), dtype=np.float64)
    day_sec_cnt = np.zeros((n_cands, n_h, n_days), dtype=np.int64)
    auc_sum = np.zeros(n_cands, dtype=np.float64)
    auc_cnt = np.zeros(n_cands, dtype=np.int64)
    lift_sum = np.zeros(n_cands, dtype=np.float64)
    lift_cnt = np.zeros(n_cands, dtype=np.float64)

    for d_idx, idx, w_local in sections:
        m_sec = len(idx)
        if m_sec < 10:
            continue
        q_cache: dict[bytes, np.ndarray | None] = {}
        yr_cache: dict[bytes, list[tuple[np.ndarray | None, np.ndarray | None]]] = {}
        y_sec = [y_by_h[h][idx] for h in h_keys]
        hs_sec = half_sp[idx]
        l_sec = None if lock_arr is None else lock_arr[idx]
        base_sec = None if base_mat is None else base_mat[idx]

        for ci in range(n_cands):
            f_sec = cand_arrays[ci][idx]
            valid = np.isfinite(f_sec)
            act_m = act_masks_list[ci]
            if act_m is not None:
                valid = valid & act_m[idx]
            n_val = int(valid.sum())
            if n_val < 10:
                continue
            all_v = n_val == m_sec
            f_sub = f_sec if all_v else f_sec[valid]

            if l_sec is not None:
                l_sub = l_sec if all_v else l_sec[valid]
                base_rate = float(np.mean(l_sub))
                if 0.0 < base_rate < 1.0 and float(np.std(f_sub)) > 1e-12:
                    auc_v = _binary_auc_1d(f_sub, l_sub)
                    if math.isfinite(auc_v):
                        auc_sum[ci] += max(auc_v, 1.0 - auc_v) if (factor_role_map and factor_role_map.get(cand_names[ci]) == "hazard_unsigned") else auc_v
                        auc_cnt[ci] += 1
                    k_t = max(1, n_val // 10)
                    top_idx = np.argsort(f_sub)[-k_t:]
                    lift_sum[ci] += float(np.mean(l_sub[top_idx])) / base_rate
                    lift_cnt[ci] += 1

            if float(np.std(f_sub)) <= 1e-12:
                continue

            sig = b"ALL" if all_v else np.packbits(valid).tobytes()
            if base_sec is not None:
                if sig in q_cache:
                    q_basis = q_cache[sig]
                else:
                    q_basis = _build_orthogonal_basis(base_sec if all_v else base_sec[valid], n_val)
                    if len(q_cache) < 64:
                        q_cache[sig] = q_basis
                f_orth = _orthogonalize_section(f_sub, None, basis_q=q_basis)
            else:
                f_orth = f_sub - float(np.mean(f_sub))

            rf_sub = rankdata(f_sub, method="average")
            rf_orth = rankdata(f_orth, method="average")
            sf_sub = float(np.std(rf_sub))
            sf_orth = float(np.std(rf_orth))
            rf_sub_z = (rf_sub - float(np.mean(rf_sub))) / sf_sub if sf_sub > 1e-12 else None
            rf_orth_z = (rf_orth - float(np.mean(rf_orth))) / sf_orth if sf_orth > 1e-12 else None

            w_valid = w_local if all_v else w_local[valid]
            n_wv = int(w_valid.sum())
            if n_wv >= 8:
                rf_w = rankdata(f_orth[w_valid], method="average")
                sf_w = float(np.std(rf_w))
                rf_w_z = (rf_w - float(np.mean(rf_w))) / sf_w if sf_w > 1e-12 else None
            else:
                rf_w_z = None

            k_tail = max(1, n_val // 10)
            ord_orth = np.argsort(f_orth)
            top_hi = ord_orth[-k_tail:]
            top_lo = ord_orth[:k_tail]
            hs_sub = hs_sec if all_v else hs_sec[valid]
            sp_tail = float(0.5 * (np.mean(hs_sub[top_hi]) + np.mean(hs_sub[top_lo])))

            yr_list = yr_cache.get(sig)
            if yr_list is None:
                yr_list = []
                for hi in range(n_h):
                    yc = y_sec[hi] if all_v else y_sec[hi][valid]
                    ry = rankdata(yc, method="average")
                    sy = float(np.std(ry))
                    ry_z = (ry - float(np.mean(ry))) / sy if sy > 1e-12 else None
                    if n_wv >= 8:
                        ryw = rankdata(yc[w_valid], method="average")
                        syw = float(np.std(ryw))
                        ryw_z = (ryw - float(np.mean(ryw))) / syw if syw > 1e-12 else None
                    else:
                        ryw_z = None
                    yr_list.append((ry_z, ryw_z))
                if len(yr_cache) < 64:
                    yr_cache[sig] = yr_list

            for hi in range(n_h):
                yc = y_sec[hi] if all_v else y_sec[hi][valid]
                ry_z, ryw_z = yr_list[hi]
                if ry_z is None:
                    ric, oic = 0.0, 0.0
                else:
                    ric = float(np.dot(rf_sub_z, ry_z) / n_val) if rf_sub_z is not None else 0.0
                    oic = float(np.dot(rf_orth_z, ry_z) / n_val) if rf_orth_z is not None else 0.0
                if not (math.isfinite(ric) and math.isfinite(oic)):
                    continue
                if n_wv >= 8:
                    wic = float(np.dot(rf_w_z, ryw_z) / n_wv) if (ryw_z is not None and rf_w_z is not None) else 0.0
                else:
                    wic = oic

                day_raw_ic[ci, hi, d_idx] += ric
                day_orth_ic[ci, hi, d_idx] += oic
                day_waist_orth_ic[ci, hi, d_idx] += wic if math.isfinite(wic) else 0.0
                day_buy_top10_bp[ci, hi, d_idx] += float(np.mean(yc[top_hi]))
                day_sell_top10_bp[ci, hi, d_idx] += float(-np.mean(yc[top_lo]))
                day_top_half_sp[ci, hi, d_idx] += sp_tail
                day_sec_cnt[ci, hi, d_idx] += 1

    raw_records: dict[str, dict[str, Any]] = {}
    peak_p_vals: list[float] = []
    skipped_low_cov: list[dict[str, Any]] = []
    eval_names: list[str] = []

    for ci, fname in enumerate(cand_names):
        denom = int(act_counts[ci])
        cov = (float(fin_counts[ci]) / float(denom)) if denom > 0 else 0.0
        if denom == 0 or cov < min_coverage_rate:
            skipped_low_cov.append({"factor_name": fname, "coverage_rate": round(cov, 6)})
            continue

        by_h_out: dict[str, dict[str, Any]] = {}
        orth_t_map: dict[str, float] = {}
        best_p = 1.0
        for hi, h in enumerate(h_keys):
            cnt_h = day_sec_cnt[ci, hi]
            act = cnt_h > 0
            if not np.any(act):
                orth_t_map[h] = 0.0
                by_h_out[h] = {
                    "n_days": 0,
                    "raw_rank_ic_mean": 0.0,
                    "raw_rank_ic_t": 0.0,
                    "orth_rank_ic_mean": 0.0,
                    "orth_rank_ic_t": 0.0,
                    "orth_rank_ic_p": 1.0,
                    "waist_80pct_orth_ic_mean": 0.0,
                    "waist_80pct_orth_ic_t": 0.0,
                    "top10pct_buy_gross_bp": 0.0,
                    "top10pct_sell_gross_bp": 0.0,
                    "arrival_half_spread_bp": 0.0,
                    "buy_besm": None,
                    "sell_besm": None,
                }
                continue

            raw_s = day_raw_ic[ci, hi][act] / cnt_h[act]
            orth_s = day_orth_ic[ci, hi][act] / cnt_h[act]
            waist_s = day_waist_orth_ic[ci, hi][act] / cnt_h[act]
            buy_s = day_buy_top10_bp[ci, hi][act] / cnt_h[act]
            sell_s = day_sell_top10_bp[ci, hi][act] / cnt_h[act]
            sp_mean = float(np.mean(day_top_half_sp[ci, hi][act] / cnt_h[act]))

            r_m, r_t, _ = _daily_hac_stats_ex_ante(raw_s, lag=hac_lag)
            o_m, o_t, o_p = _daily_hac_stats_ex_ante(orth_s, lag=hac_lag)
            w_m, w_t, _ = _daily_hac_stats_ex_ante(waist_s, lag=hac_lag)

            sign = 1.0 if o_m >= 0.0 else -1.0
            dir_buy = float(np.mean(buy_s)) if sign >= 0 else float(-np.mean(sell_s))
            dir_sell = float(np.mean(sell_s)) if sign >= 0 else float(-np.mean(buy_s))

            orth_t_map[h] = o_t
            best_p = min(best_p, o_p)
            by_h_out[h] = {
                "n_days": int(np.sum(act)),
                "raw_rank_ic_mean": round(r_m, 6),
                "raw_rank_ic_t": round(r_t, 4),
                "orth_rank_ic_mean": round(o_m, 6),
                "orth_rank_ic_t": round(o_t, 4),
                "orth_rank_ic_p": float(o_p),
                "waist_80pct_orth_ic_mean": round(w_m, 6),
                "waist_80pct_orth_ic_t": round(w_t, 4),
                "top10pct_buy_gross_bp": round(dir_buy, 4),
                "top10pct_sell_gross_bp": round(dir_sell, 4),
                "arrival_half_spread_bp": round(sp_mean, 4),
                "buy_besm": round(dir_buy / sp_mean, 4) if sp_mean > 1e-9 else None,
                "sell_besm": round(dir_sell / sp_mean, 4) if sp_mean > 1e-9 else None,
            }

        speed_cls, peak_h, rec_anchor = classify_signal_half_life(orth_t_map)
        auc_mean = float(auc_sum[ci] / auc_cnt[ci]) if int(auc_cnt[ci]) > 0 else None
        lift_mean = float(lift_sum[ci] / lift_cnt[ci]) if int(lift_cnt[ci]) > 0 else None

        eval_names.append(fname)
        peak_p_vals.append(best_p)
        raw_records[fname] = {
            "factor_name": fname,
            "family": (factor_family_map.get(fname, "general") if factor_family_map else "general"),
            "role": (factor_role_map.get(fname, "alpha") if factor_role_map else "alpha"),
            "coverage_rate": round(cov, 6),
            "natural_speed_class": speed_cls,
            "peak_horizon": peak_h,
            "recommended_anchor": rec_anchor,
            "peak_p_value": float(best_p),
            "lock_hazard_auc_mean": round(auc_mean, 6) if auc_mean is not None else None,
            "lock_top_decile_lift": round(lift_mean, 4) if lift_mean is not None else None,
            "by_horizon": by_h_out,
        }

    if not eval_names:
        raise ValueError("所有候选因子覆盖率均低于最低门禁")

    q_vals = benjamini_hochberg_fdr(peak_p_vals)
    for fname, qv in zip(eval_names, q_vals.tolist()):
        raw_records[fname]["fdr_q_value_peak"] = round(float(qv), 8)

    corr_subset = {nm: candidate_factors[nm] for nm in eval_names}
    mask_subset = (
        {nm: active_row_masks[nm] for nm in eval_names if nm in active_row_masks}
        if active_row_masks is not None
        else None
    )
    corr_names, corr_mat = compute_pairwise_factor_corr_matrix(
        d_arr, s_arr, corr_subset, active_row_masks=mask_subset
    )
    cand_name_to_ci = {nm: ci for ci, nm in enumerate(cand_names)}
    sec_q_cache_p9: dict[tuple[int, bytes], np.ndarray | None] = {}
    sec_yr_cache_p9: dict[tuple[int, bytes], list[np.ndarray | None]] = {}

    def _p9_resid_eval(c_name: str, n_name: str) -> dict[str, Any]:
        ci_c = cand_name_to_ci[c_name]
        ci_n = cand_name_to_ci[n_name]
        return _evaluate_orthogonal_residual_pair(
            cand_arr=cand_arrays[ci_c],
            nearest_arr=cand_arrays[ci_n],
            cand_act_mask=act_masks_list[ci_c],
            nearest_act_mask=act_masks_list[ci_n],
            sections=sections,
            n_days=n_days,
            h_keys=h_keys,
            y_by_h=y_by_h,
            base_mat=base_mat,
            hac_lag=hac_lag,
            sec_q_cache=sec_q_cache_p9,
            sec_yr_cache=sec_yr_cache_p9,
        )

    dedup = select_orthogonal_factors_max_corr(
        raw_records,
        corr_names,
        corr_mat,
        fdr_q_threshold=fdr_q_threshold,
        min_abs_t=min_abs_t,
        max_abs_corr=max_abs_corr,
        orth_check_corr_low=orth_check_corr_low,
        hazard_min_auc=hazard_min_auc,
        residual_evaluator=_p9_resid_eval,
        resid_min_abs_t=resid_min_abs_t,
        resid_fdr_q_threshold=resid_fdr_q_threshold,
        hazard_rescue_min_lift=hazard_rescue_min_lift,
        hazard_rescue_min_auc=hazard_rescue_min_auc,
        hazard_rescue_min_delta_auc=hazard_rescue_min_delta_auc,
        hazard_rescue_min_delta_lift=hazard_rescue_min_delta_lift,
    )
    admitted_set = set(dedup["admitted_factors"])
    adm_details = dedup.get("admission_details", {})
    for fname in eval_names:
        raw_records[fname]["admitted"] = fname in admitted_set
        if fname in adm_details:
            raw_records[fname]["admission_mode"] = adm_details[fname]["mode"]

    family_summary: dict[str, dict[str, Any]] = {}
    for fname, rec in raw_records.items():
        fam = rec["family"]
        fs = family_summary.setdefault(fam, {"n_screened": 0, "n_admitted": 0, "best_abs_orth_t": 0.0, "best_factor": ""})
        fs["n_screened"] += 1
        if rec["admitted"]:
            fs["n_admitted"] += 1
        cur_t = abs(float(rec["by_horizon"][rec["peak_horizon"]]["orth_rank_ic_t"] or 0.0))
        if cur_t >= fs["best_abs_orth_t"]:
            fs["best_abs_orth_t"] = round(cur_t, 4)
            fs["best_factor"] = fname

    screened_unlock_map = {
        fname: int(column_unlock_ns_map[fname])
        for fname in sorted(eval_names)
        if fname in column_unlock_ns_map
    }

    ledger = {
        "schema": WAVE3_WARMUP_LEDGER_SCHEMA,
        "market": market,
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "warmup_firewall": firewall,
        "max_label_eval_date": firewall["max_label_eval_date"],
        "warmup_days": firewall["warmup_days"],
        "oof_label_days_touched": 0,
        "warmup_dates_sha256": firewall["warmup_dates_sha256"],
        "horizons": h_keys,
        "screening_thresholds": {
            "fdr_q_threshold": float(fdr_q_threshold),
            "min_abs_t": float(min_abs_t),
            "clone_drop_abs_corr": float(max_abs_corr),
            "orth_check_min_abs_corr": float(orth_check_corr_low),
            "max_abs_pairwise_corr": float(max_abs_corr),
            "resid_min_abs_t": float(resid_min_abs_t),
            "resid_fdr_q_threshold": float(resid_fdr_q_threshold),
            "hazard_min_auc": float(hazard_min_auc),
            "hazard_rescue_min_lift": float(hazard_rescue_min_lift),
            "hazard_rescue_min_auc": float(hazard_rescue_min_auc),
            "hazard_rescue_min_delta_auc": float(hazard_rescue_min_delta_auc),
            "hazard_rescue_min_delta_lift": float(hazard_rescue_min_delta_lift),
            "min_coverage_rate": float(min_coverage_rate),
            "hac_lag": int(hac_lag),
        },
        "column_unlock_ns_map": screened_unlock_map,
        "n_candidates": len(eval_names),
        "n_skipped_low_coverage": len(skipped_low_cov),
        "skipped_low_coverage": skipped_low_cov,
        "admitted_factors": dedup["admitted_factors"],
        "admitted_count": len(dedup["admitted_factors"]),
        "admission_details": adm_details,
        "rejected_clones": dedup.get("rejected_clones", []),
        "rejected_band_no_increment": dedup.get("rejected_band_no_increment", []),
        "rejected_collinear": dedup["rejected_collinear"],
        "correlated_pair_metadata": dedup.get("correlated_pair_metadata", []),
        "selected_max_abs_pairwise_corr": dedup["selected_max_abs_pairwise_corr"],
        "selected_pairwise_corr_matrix": dedup["selected_pairwise_corr_matrix"],
        "family_summary": family_summary,
        "factors": raw_records,
    }
    assert_zero_security_codes(ledger)
    return ledger


def fold_admission_fn(
    *,
    first_day_k: str,
    purge_days: int = 1,
    dates: Sequence[str] | np.ndarray,
    maturity_dates: Sequence[str] | np.ndarray,
    base_ranks: np.ndarray,
    cand_ranks: np.ndarray,
    cand_names: Sequence[str],
    y_target: np.ndarray,
    active_masks_2d: np.ndarray | None = None,
    ridge_scale: float = 1e-3,
    fdr_q_threshold: float = DEFAULT_FDR_Q_THRESHOLD,
    min_abs_t: float = DEFAULT_MIN_ABS_T,
    max_abs_pairwise_corr: float = DEFAULT_CLONE_DROP_ABS_CORR,
    orth_check_corr_low: float = DEFAULT_ORTH_CHECK_MIN_ABS_CORR,
    resid_min_abs_t: float = DEFAULT_RESID_MIN_ABS_T,
    resid_fdr_q_threshold: float = DEFAULT_RESID_FDR_Q_THRESHOLD,
    hac_lag: int = HAC_DEFAULT_LAG,
    trading_calendar: Sequence[str] | None = None,
    phase1_warmup_only: bool = False,
) -> dict[str, Any]:
    """供 Step 4 联合运行时按折调用的纯函数（严锁 `train_dates < first_day_k - purge`）。

    阶段 1 仅允许在合成多折夹具与 `<= '2024-06-28'` 预热子折上测试调用路径（设 `phase1_warmup_only=True`）。
    """
    fd = dev(str(first_day_k))
    purge = int(purge_days)
    if purge < 0:
        raise ValueError(f"purge_days 必须 >= 0: {purge}")

    d_arr = np.asarray([dev(str(d)[:10]) for d in np.asarray(dates).ravel().tolist()], dtype=str)
    m_arr = np.asarray([str(m)[:10] if str(m) != "open" else "open" for m in np.asarray(maturity_dates).ravel().tolist()], dtype=str)
    n = len(d_arr)
    if n == 0:
        raise ValueError("fold_admission_fn 输入样本为空")
    if len(m_arr) != n:
        raise ValueError("dates 与 maturity_dates 长度不一致")

    # 确定 purge 后的最大合法训练日（严格早于 first_day_k - purge）
    if trading_calendar is not None and purge > 0:
        cal = sorted({dev(str(c)[:10]) for c in trading_calendar})
        if fd not in cal:
            raise ValueError(f"first_day_k={fd} 不在提供的 trading_calendar 中")
        pos = cal.index(fd)
        cutoff_pos = pos - purge - 1
        if cutoff_pos < 0:
            raise CausalLeakageError(
                f"trading_calendar 在 first_day_k={fd} 前不足以留出 purge_days={purge} 个交易日"
            )
        effective_max_train_date = cal[cutoff_pos]
        if np.any(d_arr > effective_max_train_date):
            raise CausalLeakageError(
                f"fold_admission_fn 拦截到越过 purge 上界的训练样本 "
                f"(max={max(d_arr.tolist())} > allowed={effective_max_train_date}, first_day_k={fd}, purge={purge})"
            )
    elif purge > 0:
        import pandas as _pd
        # 无显式交易日历时采用保守工作日上界（至少留出 purge 个工作日），杜绝跨周末/节假日零 purge 漏洞
        bd_prev = [x.strftime("%Y-%m-%d") for x in _pd.bdate_range(end=_pd.Timestamp(fd) - _pd.Timedelta(days=1), periods=purge + 1)]
        effective_max_train_date = bd_prev[0]
        if np.any(d_arr > effective_max_train_date):
            raise CausalLeakageError(
                f"fold_admission_fn 拦截到越过 purge 上界的训练样本 "
                f"(max={max(d_arr.tolist())} > allowed={effective_max_train_date}, first_day_k={fd}, purge={purge})"
            )
    else:
        import pandas as _pd
        effective_max_train_date = (_pd.Timestamp(fd) - _pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        if np.any(d_arr >= fd):
            raise CausalLeakageError(
                f"fold_admission_fn 拦截到 date >= first_day_k ({fd}) 的未来样本"
            )

    if np.any(d_arr >= fd):
        raise CausalLeakageError(f"fold_admission_fn 拦截到 date >= first_day_k ({fd}) 的未来样本")
    if np.any((m_arr == "open") | (m_arr >= fd)):
        raise CausalLeakageError(
            f"fold_admission_fn 拦截到未成熟跨折 F5 样本 (maturity >= {fd} 或 'open')"
        )
    if purge > 0 and np.any(m_arr > effective_max_train_date):
        raise CausalLeakageError(
            f"fold_admission_fn 拦截到落入 purge 隔离窗内的未成熟样本 "
            f"(maturity > {effective_max_train_date}, first_day_k={fd}, purge={purge})"
        )

    oof_touched = int(np.sum(np.array([d >= OOF_FIRST_DATE for d in sorted(set(d_arr.tolist()))], dtype=bool)))
    if phase1_warmup_only:
        assert_phase1_warmup_label_firewall(d_arr)
        oof_touched = 0

    b = np.asarray(base_ranks, dtype=np.float64)
    f = np.asarray(cand_ranks, dtype=np.float64)
    y = np.asarray(y_target, dtype=np.float64)
    if b.ndim == 1:
        b = b[:, None]
    if f.ndim == 1:
        f = f[:, None]
    n_cands = f.shape[1]
    names = [str(c) for c in cand_names]
    if b.shape[0] != n or f.shape[0] != n or y.shape != (n,) or len(names) != n_cands:
        raise ValueError("fold_admission_fn 输入矩阵维度不一致")

    act_2d = None if active_masks_2d is None else np.asarray(active_masks_2d, dtype=bool)
    f_clean = np.where(np.isfinite(f), f, 0.0)
    b_clean = np.where(np.isfinite(b), b, 0.0)
    gamma = fit_ridge_orthogonal_projector(b_clean, f_clean, ridge_scale=ridge_scale)
    f_orth = f_clean - b_clean @ gamma

    uniq_days, d_inv = np.unique(d_arr, return_inverse=True)
    n_days = len(uniq_days)
    order = np.argsort(d_inv, kind="stable")
    d_sorted = d_inv[order]
    ch = np.flatnonzero(d_sorted[1:] != d_sorted[:-1]) + 1 if n > 1 else np.empty(0, dtype=np.intp)
    starts = np.r_[0, ch]
    stops = np.r_[ch, n]
    day_slices = [order[st:sp] for st, sp in zip(starts.tolist(), stops.tolist())]

    daily_ic = np.full((n_days, n_cands), np.nan, dtype=np.float64)
    for di, idx in enumerate(day_slices):
        if len(idx) < 10:
            continue
        y_d = y[idx]
        y_fin = np.isfinite(y_d)
        if int(y_fin.sum()) < 10:
            continue
        f_d = f_orth[idx]
        raw_d = f[idx]
        a_d = None if act_2d is None else act_2d[idx]
        for ci in range(n_cands):
            ok = y_fin & np.isfinite(raw_d[:, ci])
            if a_d is not None:
                ok = ok & a_d[:, ci]
            if int(ok.sum()) < 10:
                continue
            fc = f_d[ok, ci]
            yc = y_d[ok]
            if float(np.std(fc)) <= 1e-12 or float(np.std(yc)) <= 1e-12:
                daily_ic[di, ci] = 0.0
                continue
            rf = rankdata(fc, method="average")
            ry = rankdata(yc, method="average")
            sf, sy = float(np.std(rf)), float(np.std(ry))
            daily_ic[di, ci] = float(np.corrcoef(rf, ry)[0, 1]) if (sf > 1e-12 and sy > 1e-12) else 0.0

    means = np.zeros(n_cands, dtype=np.float64)
    t_stats = np.zeros(n_cands, dtype=np.float64)
    p_vals = np.ones(n_cands, dtype=np.float64)
    obs_days = np.zeros(n_cands, dtype=np.int32)
    for ci in range(n_cands):
        col_ic = daily_ic[:, ci]
        fin = np.isfinite(col_ic)
        obs_days[ci] = int(fin.sum())
        if obs_days[ci] >= 5:
            m_v, t_v, p_v = _daily_hac_stats_ex_ante(col_ic[fin], lag=hac_lag)
            means[ci], t_stats[ci], p_vals[ci] = m_v, t_v, p_v

    q_vals = benjamini_hochberg_fdr(p_vals)
    stats_map: dict[str, dict[str, Any]] = {}
    for ci, nm in enumerate(names):
        stats_map[nm] = {
            "factor_name": nm,
            "role": "alpha",
            "coverage_rate": float(np.mean(act_2d[:, ci])) if act_2d is not None else float(np.mean(np.isfinite(f[:, ci]))),
            "peak_horizon": "fold",
            "fdr_q_value_peak": float(q_vals[ci]),
            "orth_rank_ic_t": float(t_stats[ci]),
            "orth_rank_ic_mean": float(means[ci]),
            "p_value": float(p_vals[ci]),
            "n_days": int(obs_days[ci]),
        }

    corr_mat = _compute_pairwise_corr_from_matrix(f, active_masks_2d=act_2d)
    fold_name_to_ci = {nm: ci for ci, nm in enumerate(names)}
    fold_sections = [(di, idx, np.ones(len(idx), dtype=bool)) for di, idx in enumerate(day_slices)]
    fold_resid_eval = None
    if float(max_abs_pairwise_corr) > float(orth_check_corr_low):
        def _fold_resid_fn(c_name: str, n_name: str) -> dict[str, Any]:
            ci_c = fold_name_to_ci[c_name]
            ci_n = fold_name_to_ci[n_name]
            y_fin = np.isfinite(y)
            c_mask = (act_2d[:, ci_c] if act_2d is not None else np.isfinite(f[:, ci_c])) & y_fin
            n_mask = (act_2d[:, ci_n] if act_2d is not None else np.isfinite(f[:, ci_n])) & y_fin
            return _evaluate_orthogonal_residual_pair(
                cand_arr=f_orth[:, ci_c],
                nearest_arr=f_orth[:, ci_n],
                cand_act_mask=c_mask,
                nearest_act_mask=n_mask,
                sections=fold_sections,
                n_days=n_days,
                h_keys=("fold",),
                y_by_h={"fold": y},
                base_mat=None,
                hac_lag=hac_lag,
            )
        fold_resid_eval = _fold_resid_fn

    dedup = select_orthogonal_factors_max_corr(
        stats_map,
        names,
        corr_mat,
        fdr_q_threshold=fdr_q_threshold,
        min_abs_t=min_abs_t,
        max_abs_corr=max_abs_pairwise_corr,
        orth_check_corr_low=orth_check_corr_low,
        residual_evaluator=fold_resid_eval,
        resid_min_abs_t=resid_min_abs_t,
        resid_fdr_q_threshold=resid_fdr_q_threshold,
    )
    admitted_set = set(dedup["admitted_factors"])
    name_to_pos = {nm: i for i, nm in enumerate(names)}
    admitted_indices = [name_to_pos[nm] for nm in dedup["admitted_factors"]]
    for nm in names:
        stats_map[nm]["admitted"] = nm in admitted_set

    return {
        "first_day_k": fd,
        "purge_days": purge,
        "effective_max_train_date": effective_max_train_date,
        "observed_max_train_date": max(d_arr.tolist()),
        "n_matured_rows": int(n),
        "n_history_days": int(n_days),
        "oof_label_days_touched": oof_touched,
        "gamma": gamma,
        "admitted_indices": admitted_indices,
        "admitted_names": dedup["admitted_factors"],
        "rejected_clones": dedup.get("rejected_clones", []),
        "rejected_band_no_increment": dedup.get("rejected_band_no_increment", []),
        "rejected_collinear": dedup["rejected_collinear"],
        "correlated_pair_metadata": dedup.get("correlated_pair_metadata", []),
        "max_abs_pairwise_corr": dedup["selected_max_abs_pairwise_corr"],
        "pairwise_corr_matrix": dedup["selected_pairwise_corr_matrix"],
        "factors": stats_map,
    }
