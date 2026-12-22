"""深市 XSHE 波次 1 全开发期双臂实证（Arm 1A 09:35 零前视基线 vs Arm 1B 全天 16 截点 + 异常唤醒）。

严格遵守已冻结的物理二极管 `dev_catalog.py`、评价内核 `eval_kernel.py` 与规格校验器 `wave_spec_schema.py`：
1. 启动前强校验冻结文件 SHA-256、AST 零裸读 Parquet 门禁与 `wave1_xshe_spec.json` (`inherited_trial_count == 3`)；
2. 在 3 个分层代表日 (`PILOT`) 上对 Arm 1A 与 Arm 1B 真实特征与预测算子执行 `assert_causal_invariance`
   （未来截断逐位差 == 0、未来扰动逐位差 == 0、1-tick 投毒负控必捕获）；
3. Arm 1A 彻底清除旧 `windows.parquet` `[09:35, 09:36)` 同窗均价前视，仅用 `<= 09:35:00` 因果已知特征，
   `09:36` 分钟线仅用于决策后 `(09:35, 09:36]` `neutral_vwap` 清算；
4. Arm 1B 扩展至全天 16 连续竞价截点 (`09:31..14:35`) + 单股事前异常唤醒
   (`<= decision_at` 1m 成交额相对事前 20 日同时段 `z > 2.5` 或 `|ret_1m| > 80bp`)，
   融合 `szse-full683` 88 截点单股增量 L2 比例与撤单加速度、`rq1m` 动量振幅量比、
   `IF/IC/IM` 1m 期指领滞、留一法行业同伴收益、随时间衰减的 `09:35` SZSE344 早盘先验
   （`< 09:35` 截点严格置 0 杜绝前视）及 `00` 主板 / `300` 创业板异构建模与因果在线 PAVA 校准；
5. 全时段事前盘口半价差按 Stage0 425 日 `book.json` 分板块×指数池×截点实测半价差对齐，
   调用冻结 `eval_kernel` 产出 `N=308` 成熟 OOF 日双锚点报告、配对 HAC(lag=5) 归因并更新 `trial_ledger.json` (`3 -> 4`)。
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from algobench.ml.baseline_fill_rules import DAY, MINUTE, SECOND

from . import dev_catalog, wave_spec_schema
from .dev_catalog import (
    DEFAULT_DEV_CATALOG,
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
)
from .eval_kernel import (
    BookDepthTable,
    CleanLabelResult,
    DualAnchorReport,
    SignalEvent,
    TrialLedger,
    assert_causal_invariance,
    compare_dual_anchor_reports,
    compute_clean_label,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    infer_board,
    paired_daily_hac,
    summarize_daily_series,
)
from .execution import END, FEE_BP, START, dev
from .experiment import _open_native_collection
from .gates import OOF, _fit, _predict, folds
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

FROZEN_EVAL_KERNEL_SHA256 = "ac457a4700eab1fbaf5daa6baf1d1fb83addd5a6591162ba82d938439751cb29"
FROZEN_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
FROZEN_WAVE_SPEC_SCHEMA_SHA256 = "2854ef3003805583a4e0591ed68fc2f24931d93b3a9368eedf09df9c45468673"
FROZEN_STAGE0_BOOK_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

XSHE_BOARDS = ("00", "300")
SIDES = ("buy", "sell")

CLOCK_LABELS = tuple(labels(CLOCK))
CLOCK_NS = np.asarray(CLOCK, dtype=np.int64) * MINUTE
LABEL_TO_MIN_IDX = {lbl: idx for idx, lbl in enumerate(CLOCK_LABELS)}

CUTOFF_LABELS = tuple(labels(CUTOFF))
CUTOFF_NS = np.asarray(CUTOFF, dtype=np.int64) * MINUTE
CUTOFF_DURATION_MIN = np.maximum(1.0, np.diff(CUTOFF, prepend=CUTOFF[0]).astype(np.float64))
CUTOFF_DURATION_MIN[CUTOFF == 780] = 1.0

# 分钟索引 m (0..239) 对应的严格 <= CLOCK[m] 的最新 L2 截点索引 (0..87)
MINUTE_TO_L2_IDX = np.searchsorted(CUTOFF, CLOCK, side="right") - 1

POOL_TO_IDX = {p: i for i, p in enumerate(POOLS)}

GRID_16_LABELS = (
    "09:31", "09:35", "09:40", "09:45", "09:55",
    "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
    "13:05", "13:25", "13:50", "14:15", "14:35",
)
GRID_16_INDICES = tuple(LABEL_TO_MIN_IDX[c] for c in GRID_16_LABELS)
GRID_16_SET = frozenset(GRID_16_INDICES)

IDX_0931 = LABEL_TO_MIN_IDX["09:31"]  # 0
IDX_0935 = LABEL_TO_MIN_IDX["09:35"]  # 4
IDX_1120 = LABEL_TO_MIN_IDX["11:20"]  # 109
IDX_1129 = LABEL_TO_MIN_IDX["11:29"]  # 118
IDX_1301 = LABEL_TO_MIN_IDX["13:01"]  # 120
IDX_1435 = LABEL_TO_MIN_IDX["14:35"]  # 214
IDX_1456 = LABEL_TO_MIN_IDX["14:56"]  # 235
IDX_1457 = LABEL_TO_MIN_IDX["14:57"]  # 236

# 对齐双臂的 5 个持有期：Arm 1A 的 "11:29" 与 Arm 1B 的 "session_end"（上午至11:29、下午至14:56）严格一一配对
HORIZON_KEYS = ("15m", "30m", "60m", "session_end", "14:56")
ARM1A_HORIZON_DISPLAY = {
    "15m": "15m",
    "30m": "30m",
    "60m": "60m",
    "session_end": "11:29",
    "14:56": "14:56",
}
ARM1B_HORIZON_DISPLAY = {
    "15m": "15m",
    "30m": "30m",
    "60m": "60m",
    "session_end": "half_day_11:29_or_14:56",
    "14:56": "close_14:56",
}
PRIMARY_LEDGER_HORIZON = "session_end"

ARM1A_AUX_FEATURES = (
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

# 前 21 项与 wave1_xshe_spec.json features_added 逐字对齐，后接 L2 增量/撤单加速度与异构交互项
ARM1B_FEATURES = (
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

WAKEUP_Z_THRESHOLD = 2.5
WAKEUP_ABS_RET_BP_THRESHOLD = 80.0
MORNING_PRIOR_DECAY_TAU_MIN = 60.0
LIMIT_EPS = 1e-4


def assert_frozen_identities(
    book_json_path: str | Path | None = None,
    *,
    enforce_book_sha: bool = True,
) -> dict[str, str]:
    """运行时强断言冻结内核、物理二极管、规格校验器及 Stage0 book.json 的 SHA-256 未被篡改。"""
    k_sha = eval_kernel_sha256()
    if k_sha != FROZEN_EVAL_KERNEL_SHA256:
        raise RuntimeError(
            f"eval_kernel.py SHA-256 违约: 实测 {k_sha} != 冻结值 {FROZEN_EVAL_KERNEL_SHA256}"
        )
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != FROZEN_DEV_CATALOG_SHA256:
        raise RuntimeError(
            f"dev_catalog.py SHA-256 违约: 实测 {c_sha} != 冻结值 {FROZEN_DEV_CATALOG_SHA256}"
        )
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != FROZEN_WAVE_SPEC_SCHEMA_SHA256:
        raise RuntimeError(
            f"wave_spec_schema.py SHA-256 违约: 实测 {w_sha} != 冻结值 {FROZEN_WAVE_SPEC_SCHEMA_SHA256}"
        )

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
            raise RuntimeError(
                f"Stage0 book.json SHA-256 违约: 实测 {b_sha} != 冻结值 {FROZEN_STAGE0_BOOK_SHA256}"
            )
        out["book_json_sha256"] = b_sha
    return out


class Stage0HalfSpreadTable:
    """Stage0 425 日 book.json 分板块 (`00`/`300`) × 指数池 (`300`/`500`/`1000`/`2000`/`other`) × 截点实测半价差只读查询表。"""

    def __init__(self, cutoffs_ns: Sequence[int], spread_bp: np.ndarray) -> None:
        self.cutoffs_ns = np.asarray(cutoffs_ns, dtype=np.int64)
        if self.cutoffs_ns.ndim != 1 or len(self.cutoffs_ns) == 0 or np.any(np.diff(self.cutoffs_ns) <= 0):
            raise ValueError("cutoffs_ns 必须严格递增且非空")
        arr = np.asarray(spread_bp, dtype=np.float64)
        if arr.shape != (2, len(POOLS), len(self.cutoffs_ns)):
            raise ValueError(f"半价差矩阵形状不符: {arr.shape}")
        if not np.isfinite(arr).all() or np.any(arr <= 0.0):
            raise ValueError("实测半价差必须全部有限且严格为正，严禁零价差低估成本")
        self.spread_bp = arr
        # 预对齐全天 240 个交易分钟的查表列索引
        pos_240 = np.searchsorted(self.cutoffs_ns, CLOCK_NS, side="left")
        self._pos_240 = np.clip(pos_240, 0, len(self.cutoffs_ns) - 1)
        self.minute_spread_bp = self.spread_bp[:, :, self._pos_240]  # shape: (2, 5, 240)

    @classmethod
    def from_stage0_book_json(cls, book_doc: Mapping[str, Any]) -> Stage0HalfSpreadTable:
        cutoffs_str = book_doc["cutoffs"]
        cutoffs_ns = [BookDepthTable._hhmm_to_ns(c) for c in cutoffs_str]
        n_bins = len(cutoffs_ns)
        scale = float(book_doc.get("scale", 1_000_000))
        pool_key_map = {
            "300": "csi300",
            "500": "csi500",
            "1000": "csi1000",
            "2000": "csi2000",
            "other": "other",
        }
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
                    raw_hs = np.divide(
                        hs_sum,
                        v_cnt * scale,
                        out=np.full(n_bins, np.nan),
                        where=v_cnt > 0,
                    )
                # 盘前 09:20/09:25 集合竞价无连续双边价差时仅向最近有效连续竞价正值插值
                pos_valid = np.flatnonzero(np.isfinite(raw_hs) & (raw_hs > 0.0))
                if not len(pos_valid):
                    raise ValueError(f"分组 {g_name} 无任何有效正半价差观测")
                filled = np.interp(np.arange(n_bins), pos_valid, raw_hs[pos_valid])
                spread_bp[b_idx, p_idx, :] = filled

        return cls(cutoffs_ns, spread_bp)

    def lookup_bp(self, board: str, pool: str, clock_ns: int) -> float:
        b_idx = 1 if infer_board("", explicit_board=board) == "300" else 0
        p_idx = POOL_TO_IDX.get(pool, POOL_TO_IDX["other"])
        t_mod = int(clock_ns % DAY)
        pos = int(np.searchsorted(self.cutoffs_ns, t_mod, side="left"))
        pos = min(max(pos, 0), len(self.cutoffs_ns) - 1)
        return float(self.spread_bp[b_idx, p_idx, pos])

    def lookup_minute_vec(
        self,
        is_chinext: np.ndarray,
        pool_idx: np.ndarray,
        minute_idx: np.ndarray | int,
    ) -> np.ndarray:
        b_idx = np.asarray(is_chinext, dtype=np.intp)
        p_idx = np.asarray(pool_idx, dtype=np.intp)
        m_idx = np.asarray(minute_idx, dtype=np.intp)
        return self.minute_spread_bp[b_idx, p_idx, m_idx]


def exit_minute_for_horizon(entry_min_idx: int, horizon_key: str) -> int:
    """将建仓决策分钟索引 `m_in` 映射至同一交易日合规连续竞价退出决策分钟索引 `m_out` (`<= 14:56`)。

    注意：`m_out == 119` (`11:30`) 会退至 `118` (`11:29`)，确保决策后下一 1 分钟 `(t_exit, t_exit+60s]`
    恰好为 `11:30` 连续竞价末根分钟线，严格满足 `exec_window_end_ns < exit_decision_at_ns`。
    """
    if not (0 <= entry_min_idx <= IDX_1435) or entry_min_idx == 119:
        raise ValueError(f"建仓分钟索引超出允许区间: {entry_min_idx}")
    if horizon_key == "15m":
        raw_out = min(entry_min_idx + 15, IDX_1456)
    elif horizon_key == "30m":
        raw_out = min(entry_min_idx + 30, IDX_1456)
    elif horizon_key == "60m":
        raw_out = min(entry_min_idx + 60, IDX_1456)
    elif horizon_key == "session_end":
        raw_out = IDX_1129 if entry_min_idx <= 116 else IDX_1456
    elif horizon_key == "14:56":
        raw_out = IDX_1456
    else:
        raise ValueError(f"未知持有期标识: {horizon_key!r}")

    if raw_out == 119:
        raw_out = IDX_1129 if entry_min_idx + 1 < IDX_1129 else IDX_1301
    if raw_out <= entry_min_idx + 1:
        raise ValueError(f"退出时点未严格晚于建仓执行窗终点: entry={entry_min_idx}, exit={raw_out}")
    return int(raw_out)


def nearest_grid_slot_key(minute_idx: int) -> str:
    """将任意日内触发分钟映射至 `<= decision_at` 的最近 16 截点时段键，保证事前 20 日时段波动率统计充足且严格因果。"""
    pos = int(np.searchsorted(GRID_16_INDICES, minute_idx, side="right")) - 1
    pos = max(0, min(pos, len(GRID_16_LABELS) - 1))
    return GRID_16_LABELS[pos]


def _clean_label_slot_worker(payload: dict[str, Any]) -> tuple[np.ndarray, CleanLabelResult]:
    idx = payload.pop("_row_indices")
    res = compute_clean_label(**payload)
    return idx, res


def compute_clean_label_by_slot(
    *,
    dates: np.ndarray,
    entry_bid1: np.ndarray,
    entry_ask1: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_bid_ok: np.ndarray,
    exit_ask_ok: np.ndarray,
    side: str,
    slot_keys: np.ndarray,
    industry_codes: np.ndarray,
    log_mcap: np.ndarray,
    adj_ratio: np.ndarray,
    f5_settlement_prices: np.ndarray,
    f5_maturity_dates: np.ndarray,
    terminal_mark_prices: np.ndarray,
    through_date: str = END,
    executor: ProcessPoolExecutor | None = None,
) -> CleanLabelResult:
    """按 `slot_key` 分桶并行调用冻结 `eval_kernel.compute_clean_label`。

    因 `compute_clean_label` 内部按 `(date, slot_key)` 独立做 Barra 残差化、按 `slot_key` 独立回看事前 20 日波动率，
    按 `slot_key` 精确分片与整表调用逐位 100% 等价，同时将多截点字符串扫描复杂度降低 S 倍。
    """
    n = len(dates)
    uniq_slots = sorted(set(slot_keys.tolist()))
    if len(uniq_slots) <= 1:
        return compute_clean_label(
            dates=dates,
            entry_bid1=entry_bid1,
            entry_ask1=entry_ask1,
            exit_bid1=exit_bid1,
            exit_ask1=exit_ask1,
            exit_bid_ok=exit_bid_ok,
            exit_ask_ok=exit_ask_ok,
            side=side,
            slot_keys=slot_keys,
            industry_codes=industry_codes,
            log_mcap=log_mcap,
            adj_ratio=adj_ratio,
            f5_settlement_prices=f5_settlement_prices,
            f5_maturity_dates=f5_maturity_dates,
            terminal_mark_prices=terminal_mark_prices,
            through_date=through_date,
        )

    tasks: list[dict[str, Any]] = []
    for s_key in uniq_slots:
        idx = np.flatnonzero(slot_keys == s_key)
        tasks.append({
            "_row_indices": idx,
            "dates": dates[idx],
            "entry_bid1": entry_bid1[idx],
            "entry_ask1": entry_ask1[idx],
            "exit_bid1": exit_bid1[idx],
            "exit_ask1": exit_ask1[idx],
            "exit_bid_ok": exit_bid_ok[idx],
            "exit_ask_ok": exit_ask_ok[idx],
            "side": side,
            "slot_keys": slot_keys[idx],
            "industry_codes": industry_codes[idx],
            "log_mcap": log_mcap[idx],
            "adj_ratio": adj_ratio[idx],
            "f5_settlement_prices": f5_settlement_prices[idx],
            "f5_maturity_dates": f5_maturity_dates[idx],
            "terminal_mark_prices": terminal_mark_prices[idx],
            "through_date": through_date,
        })

    gross = np.empty(n, dtype=np.float64)
    resid = np.empty(n, dtype=np.float64)
    vol20 = np.empty(n, dtype=np.float64)
    std_lbl = np.empty(n, dtype=np.float64)
    mat_d = np.empty(n, dtype=object)
    f5_def = np.zeros(n, dtype=bool)
    k_sha = eval_kernel_sha256()

    iterator = executor.map(_clean_label_slot_worker, tasks) if executor is not None else map(_clean_label_slot_worker, tasks)
    for idx, part in iterator:
        gross[idx] = part.gross_clean_bp
        resid[idx] = part.residual_bp
        vol20[idx] = part.hist20d_slot_vol_bp
        std_lbl[idx] = part.standardized_label
        mat_d[idx] = part.maturity_dates
        f5_def[idx] = part.f5_deferred
        k_sha = part.kernel_sha256

    return CleanLabelResult(
        dates=np.asarray(dates, dtype=str),
        slot_keys=np.asarray(slot_keys, dtype=str),
        side=side,
        gross_clean_bp=gross,
        residual_bp=resid,
        hist20d_slot_vol_bp=vol20,
        standardized_label=std_lbl,
        maturity_dates=mat_d.astype(str),
        f5_deferred=f5_def,
        kernel_sha256=k_sha,
    )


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
    """由 `<= decision_at` 分钟参考价与 Stage0 425 日 `book.json` 半价差还原事前双边一档报价及可成交标记。

    严格识别停牌、一字涨停 (`ask1=0, bid_ok=True, ask_ok=False`) 与一字跌停 (`bid1=0, bid_ok=False, ask_ok=True`)，
    正常双边盘口精确保持 `0.5*(ask1 - bid1)/mid * 1e4 == half_spread_bp`（零低估盘口成本）。
    """
    n = len(ref_px)
    bid1 = np.zeros(n, dtype=np.float64)
    ask1 = np.zeros(n, dtype=np.float64)
    bid_ok = np.zeros(n, dtype=bool)
    ask_ok = np.zeros(n, dtype=bool)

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
        h_frac = half_spread_bp[normal] * 1e-4
        p_norm = ref_px[normal]
        ld_n = lim_dn[normal]
        lu_n = lim_up[normal]
        # 保证在涨跌停边界内仍精确维持实测相对半价差 h_frac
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


def calibrate_online_pava_and_net_edge(
    dates: np.ndarray,
    maturity: np.ndarray,
    raw_pred_bp: np.ndarray,
    clean_residual_bp: np.ndarray,
    prior_half_spread_bp: np.ndarray,
    *,
    n_bins: int = 100,
    min_history_rows: int = 200,
) -> tuple[np.ndarray, np.ndarray]:
    """严格逐点因果在线 PAVA 保序校准：
    1) 仅使用 `< first_day` 且已成熟 (`maturity < first_day`) 的历史折外预测拟合分位边界 `edges` 与保序收益曲线 `curve`；
    2) 在预测折内对每条样本逐点独立查表（绝不读取当日未来截点或未触发样本的分位数，100% 满足未来截断不变性）；
    3) 扣除严格事前已知的 `FEE_BP (6.8bp) + prior_half_spread_bp`，输出预期净边际 `net_edge_bp`。
    """
    n = len(dates)
    pava_alpha_bp = np.full(n, np.nan, dtype=np.float64)
    all_blocks = folds(dates)

    for block in all_blocks:
        first_day = block[0][0]
        if first_day < OOF:
            continue
        va = np.arange(block[0][1].start, block[-1][1].stop)
        s_va = raw_pred_bp[va]
        hist = np.flatnonzero(
            (dates < first_day)
            & (maturity != "open")
            & (maturity < first_day)
            & np.isfinite(raw_pred_bp)
        )
        if len(hist) < min_history_rows:
            pava_alpha_bp[va] = s_va
            continue

        s_h = raw_pred_bp[hist]
        y_h = clean_residual_bp[hist]
        quantiles = np.linspace(0.0, 1.0, n_bins + 1)[1:-1]
        edges = np.quantile(s_h, quantiles)
        b_h = np.searchsorted(edges, s_h, side="right")

        cnts = np.bincount(b_h, minlength=n_bins).astype(np.float64)
        sums = np.bincount(b_h, weights=y_h, minlength=n_bins)
        global_mean = float(np.mean(y_h))
        means = np.where(cnts > 0, sums / np.maximum(cnts, 1.0), global_mean)
        non_empty = np.flatnonzero(cnts > 0)
        if 0 < len(non_empty) < n_bins:
            means = np.interp(
                np.arange(n_bins, dtype=np.float64),
                non_empty.astype(np.float64),
                means[non_empty],
            )
        curve = pava_nondecreasing(means, np.maximum(cnts, 1e-3))

        b_va = np.clip(np.searchsorted(edges, np.nan_to_num(s_va, nan=-1e9), side="right"), 0, n_bins - 1)
        # 1e-4 微小单调破平项仅依赖当前单样本自身预测值，保持严格逐点因果不变性
        pava_alpha_bp[va] = curve[b_va] + 1e-4 * np.clip(np.nan_to_num(s_va, nan=0.0), -500.0, 500.0)

    net_edge_bp = pava_alpha_bp - (FEE_BP + prior_half_spread_bp)
    return pava_alpha_bp, net_edge_bp


def fit_monthly_expanding_oof(
    dates: np.ndarray,
    x_mat: np.ndarray,
    targets: Mapping[str, CleanLabelResult],
    lgb_params: Mapping[str, Any],
    num_boost_round: int,
    *,
    min_warmup_blocks: int = 1,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """按月滚动扩展窗口训练多目标 LightGBM 模型（仅用 `dates < first_day` 且 `maturity < first_day` 已成熟样本）。

    返回 `(raw_pred_bp_by_key, feature_gain_sum_by_key)`，其中 `raw_pred_bp = pred_std * hist20d_slot_vol_bp`。
    同一折内若多个目标的已成熟训练行索引完全一致，复用已分箱 `lgb.Dataset`（`set_label`）以在不改变任何分裂点的前提下消除重复分箱。
    """
    import lightgbm as lgb

    n_rows, n_cols = x_mat.shape
    blocks = folds(dates)
    preds_bp = {k: np.full(n_rows, np.nan, dtype=np.float64) for k in targets}
    gains = {k: np.zeros(n_cols, dtype=np.float64) for k in targets}
    params = dict(lgb_params)

    for b_idx, block in enumerate(blocks):
        if b_idx < min_warmup_blocks:
            continue
        first_day = block[0][0]
        va = np.arange(block[0][1].start, block[-1][1].stop)
        pre_mask = dates < first_day

        cached_train_ids: np.ndarray | None = None
        cached_ds: lgb.Dataset | None = None

        for key, lbl in targets.items():
            tr_ids = np.flatnonzero(
                pre_mask & (lbl.maturity_dates != "open") & (lbl.maturity_dates < first_day)
            )
            if len(tr_ids) < max(20, int(params.get("min_data_in_leaf", 20))):
                if first_day >= OOF:
                    raise ValueError(f"目标 {key} 在 OOF 折 {first_day} 缺少足够已成熟训练样本 ({len(tr_ids)})")
                continue

            y_tr = np.clip(lbl.standardized_label[tr_ids], -LABEL_CLIP_BP, LABEL_CLIP_BP)
            if cached_ds is not None and cached_train_ids is not None and np.array_equal(tr_ids, cached_train_ids):
                cached_ds.set_label(y_tr)
                ds = cached_ds
            else:
                ds = lgb.Dataset(x_mat[tr_ids], label=y_tr, params=params, free_raw_data=False)
                ds.construct()
                cached_train_ids = tr_ids
                cached_ds = ds

            booster = lgb.train(params, ds, num_boost_round=num_boost_round)
            pred_std = _predict(booster, x_mat[va])
            preds_bp[key][va] = pred_std * lbl.hist20d_slot_vol_bp[va]
            if first_day >= OOF:
                gains[key] += booster.feature_importance("gain").astype(np.float64)

        del cached_ds, cached_train_ids

    oof_mask = dates >= OOF
    for key, arr in preds_bp.items():
        if oof_mask.any() and not np.isfinite(arr[oof_mask]).all():
            raise ValueError(f"目标 {key} 折外预测未完整覆盖全部 OOF 样本")

    return preds_bp, gains


def compute_oof_daily_rank_ic_hac(
    dates: np.ndarray,
    oof_dates: Sequence[str],
    scores: np.ndarray,
    realized_bp: np.ndarray,
) -> dict[str, Any]:
    """按 OOF 交易日聚合全截面 Spearman RankIC 并计算 Newey-West HAC(lag=5) 统计量。"""
    day_to_ic: dict[str, float] = {}
    for d in oof_dates:
        idx = np.flatnonzero(dates == d)
        if len(idx) < 5:
            day_to_ic[d] = 0.0
            continue
        s = scores[idx]
        y = realized_bp[idx]
        ok = np.isfinite(s) & np.isfinite(y)
        if ok.sum() < 5 or np.ptp(s[ok]) == 0.0 or np.ptp(y[ok]) == 0.0:
            day_to_ic[d] = 0.0
            continue
        rs = rankdata(s[ok], method="average")
        ry = rankdata(y[ok], method="average")
        c = float(np.corrcoef(rs, ry)[0, 1])
        day_to_ic[d] = c if math.isfinite(c) else 0.0

    ic_series = np.array([day_to_ic[d] for d in oof_dates], dtype=np.float64)
    # 复用 summarize_daily_series（单位为 RankIC 原值，重命名键以防与 bp 混淆）
    st = summarize_daily_series(oof_dates, ic_series)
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


def extract_arm1a_day_features_from_causal_bundle(
    market_bundle: Mapping[str, np.ndarray],
    decision_at_ns: int,
) -> np.ndarray:
    """严格从 `available_at_ns <= decision_at_ns` 的市场数据包构造单日 Arm 1A (`09:35`) 特征矩阵。

    此函数同时服务于：
    1) 3 代表日 `eval_kernel.assert_causal_invariance` 未来截断/扰动/1-tick 投毒负控自检；
    2) 425 日正式面板特征构建（确保因果自检测的即是正式生产特征算子本身）。
    """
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
    avail_k = row_kind[keep]
    s_k = stock_idx[keep]
    m_k = sub_idx[keep]
    v0_k, v1_k, v2_k, v3_k, v4_k = v0[keep], v1[keep], v2[keep], v3[keep], v4[keep]

    # row_kind 编码：0=T-1 L1/静态先验, 1=rq1m股票分钟线, 2=szse-full683 L2增量计数, 3=股指期货1m, 4=09:35 SZSE344特征块
    t1_mask = avail_k == 0
    n_stocks = int(np.max(s_k[t1_mask])) + 1 if np.any(t1_mask) else 0
    if n_stocks == 0:
        raise ValueError("缺少事前 T-1 基础证券池记录")

    # 解包 T-1 与开盘竞价先验 (sub_idx 0: open/prev_close/lim_up/lim_dn/prior_spread;
    # 1: lag_amt/lag_mcap/prior20_open5m/ind_id/pool_id; 2: prev_1d/prev_5d/prev_5d_vol/prev_intraday)
    l1_open = np.zeros(n_stocks, dtype=np.float64)
    l1_prev_c = np.zeros(n_stocks, dtype=np.float64)
    lim_up = np.zeros(n_stocks, dtype=np.float64)
    lim_dn = np.zeros(n_stocks, dtype=np.float64)
    prior_sp = np.zeros(n_stocks, dtype=np.float64)
    lag_amt = np.zeros(n_stocks, dtype=np.float64)
    lag_mcap = np.zeros(n_stocks, dtype=np.float64)
    p20_open5m = np.zeros(n_stocks, dtype=np.float64)
    ind_id = np.zeros(n_stocks, dtype=np.int32)
    pool_id = np.full(n_stocks, POOL_TO_IDX["other"], dtype=np.int32)
    prev_1d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d_vol = np.zeros(n_stocks, dtype=np.float64)
    prev_intra = np.zeros(n_stocks, dtype=np.float64)

    for sub_code in (0, 1, 2):
        sel = t1_mask & (m_k == sub_code)
        si = s_k[sel]
        if sub_code == 0:
            l1_open[si] = v0_k[sel]
            l1_prev_c[si] = v1_k[sel]
            lim_up[si] = v2_k[sel]
            lim_dn[si] = v3_k[sel]
            prior_sp[si] = v4_k[sel]
        elif sub_code == 1:
            lag_amt[si] = v0_k[sel]
            lag_mcap[si] = v1_k[sel]
            p20_open5m[si] = v2_k[sel]
            ind_id[si] = np.round(v3_k[sel]).astype(np.int32)
            pool_id[si] = np.round(v4_k[sel]).astype(np.int32)
        else:
            prev_1d[si] = v0_k[sel]
            prev_5d[si] = v1_k[sel]
            prev_5d_vol[si] = v2_k[sel]
            prev_intra[si] = v3_k[sel]

    # 解包 <= decision_at 的 rq1m 分钟线 (m in 0..4)
    c_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    l_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    h_mat = np.full((n_stocks, 5), np.nan, dtype=np.float64)
    vol_mat = np.zeros((n_stocks, 5), dtype=np.float64)
    amt_mat = np.zeros((n_stocks, 5), dtype=np.float64)
    bar_sel = (avail_k == 1) & (m_k >= 0) & (m_k < 5)
    if np.any(bar_sel):
        bs, bm = s_k[bar_sel], m_k[bar_sel]
        c_mat[bs, bm] = v0_k[bar_sel]
        l_mat[bs, bm] = v1_k[bar_sel]
        h_mat[bs, bm] = v2_k[bar_sel]
        vol_mat[bs, bm] = v3_k[bar_sel]
        amt_mat[bs, bm] = v4_k[bar_sel]

    # 解包 <= decision_at 的 szse-full683 L2 计数 (k in 0..5: 09:30..09:35)
    l2_mat = np.zeros((n_stocks, 6, 4), dtype=np.float64)
    l2_sel = (avail_k == 2) & (m_k >= 0) & (m_k < 6)
    if np.any(l2_sel):
        ls, lm = s_k[l2_sel], m_k[l2_sel]
        l2_mat[ls, lm, 0] = v0_k[l2_sel]
        l2_mat[ls, lm, 1] = v1_k[l2_sel]
        l2_mat[ls, lm, 2] = v2_k[l2_sel]
        l2_mat[ls, lm, 3] = v3_k[l2_sel]

    # 解包 <= decision_at 的股指期货 1m (sym 0=IF, 1=IC, 2=IM; v0=ret_from_open_bp, v1=ret_from_settle_bp)
    fut_open_ret = np.zeros(3, dtype=np.float64)
    fut_settle_ret = np.zeros(3, dtype=np.float64)
    fut_sel = avail_k == 3
    if np.any(fut_sel):
        # 按时间取 <= decision_at 的最新一根期指 bar
        order_f = np.argsort(m_k[fut_sel], kind="stable")
        fs = s_k[fut_sel][order_f]
        fv0 = v0_k[fut_sel][order_f]
        fv1 = v1_k[fut_sel][order_f]
        for sym_i, r_op, r_st in zip(fs, fv0, fv1):
            if 0 <= sym_i < 3:
                fut_open_ret[sym_i] = r_op
                fut_settle_ret[sym_i] = r_st

    # 解包 SZSE 344 原始列（仅当 available_at_ns <= decision_at_ns 时可见）
    sz344 = np.zeros((n_stocks, 344), dtype=np.float64)
    sz_sel = avail_k == 4
    if np.any(sz_sel):
        # 每行携带最多 4 列 (sub_idx 为起始列号)
        sz_s = s_k[sz_sel]
        sz_c0 = m_k[sz_sel]
        for offset, vec in enumerate((v0_k[sz_sel], v1_k[sz_sel], v2_k[sz_sel], v3_k[sz_sel])):
            col_id = sz_c0 + offset
            ok_c = col_id < 344
            sz344[sz_s[ok_c], col_id[ok_c]] = vec[ok_c]

    aux = _compute_arm1a_aux_matrix(
        c_open5=c_mat,
        l_open5=l_mat,
        h_open5=h_mat,
        vol_open5=vol_mat,
        amt_open5=amt_mat,
        l2_open6=l2_mat,
        l1_open=l1_open,
        l1_prev_c=l1_prev_c,
        lim_up=lim_up,
        lim_dn=lim_dn,
        lag_amt=lag_amt,
        lag_mcap=lag_mcap,
        p20_open5m=p20_open5m,
        prev_1d=prev_1d,
        prev_5d=prev_5d,
        prev_5d_vol=prev_5d_vol,
        prev_intra=prev_intra,
        ind_codes=ind_id,
        pool_idx=pool_id,
        fut_open_ret_0935=fut_open_ret,
        fut_settle_ret_0935=fut_settle_ret,
        prior_half_spread_0935=prior_sp,
    )
    return np.hstack((np.nan_to_num(sz344, nan=0.0, posinf=0.0, neginf=0.0), aux))


def _compute_arm1a_aux_matrix(
    *,
    c_open5: np.ndarray,
    l_open5: np.ndarray,
    h_open5: np.ndarray,
    vol_open5: np.ndarray,
    amt_open5: np.ndarray,
    l2_open6: np.ndarray,
    l1_open: np.ndarray,
    l1_prev_c: np.ndarray,
    lim_up: np.ndarray,
    lim_dn: np.ndarray,
    lag_amt: np.ndarray,
    lag_mcap: np.ndarray,
    p20_open5m: np.ndarray,
    prev_1d: np.ndarray,
    prev_5d: np.ndarray,
    prev_5d_vol: np.ndarray,
    prev_intra: np.ndarray,
    ind_codes: np.ndarray,
    pool_idx: np.ndarray,
    fut_open_ret_0935: np.ndarray,
    fut_settle_ret_0935: np.ndarray,
    prior_half_spread_0935: np.ndarray,
) -> np.ndarray:
    """向量化计算 Arm 1A 的 28 维 `<= 09:35:00` 干净多源特征（彻底杜绝 `windows.parquet` `[09:35, 09:36)` 泄漏）。"""
    n = len(l1_open)
    out = np.zeros((n, len(ARM1A_AUX_FEATURES)), dtype=np.float64)

    c_935 = np.where(np.isfinite(c_open5[:, 4]) & (c_open5[:, 4] > 0), c_open5[:, 4], l1_open)
    c_934 = np.where(np.isfinite(c_open5[:, 3]) & (c_open5[:, 3] > 0), c_open5[:, 3], c_935)
    c_932 = np.where(np.isfinite(c_open5[:, 1]) & (c_open5[:, 1] > 0), c_open5[:, 1], l1_open)
    safe_p = np.maximum(c_935, 1e-6)
    safe_op = np.maximum(np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_prev_c) & (l1_prev_c > 0), l1_prev_c, safe_op), 1e-6)

    out[:, 0] = np.clip(1e4 * (c_935 / np.maximum(c_934, 1e-6) - 1.0), -1500.0, 1500.0)
    out[:, 1] = np.clip(1e4 * (c_935 / np.maximum(c_932, 1e-6) - 1.0), -2000.0, 2000.0)
    out[:, 2] = np.clip(1e4 * (c_935 / safe_op - 1.0), -2500.0, 2500.0)
    out[:, 3] = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)

    hi5 = np.nanmax(np.where(np.isfinite(h_open5), h_open5, c_935[:, None]), axis=1)
    lo5 = np.nanmin(np.where(np.isfinite(l_open5) & (l_open5 > 0), l_open5, c_935[:, None]), axis=1)
    out[:, 4] = np.clip(1e4 * np.maximum(0.0, hi5 - lo5) / safe_p, 0.0, 3000.0)

    vol5 = np.sum(np.maximum(np.nan_to_num(vol_open5, nan=0.0), 0.0), axis=1)
    amt5 = np.sum(np.maximum(np.nan_to_num(amt_open5, nan=0.0), 0.0), axis=1)
    vwap5 = np.divide(amt5, vol5, out=c_935.copy(), where=vol5 > 0.0)
    out[:, 5] = np.clip(1e4 * (vwap5 / safe_p - 1.0), -1000.0, 1000.0)
    out[:, 6] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(p20_open5m, 0.0) + 1.0)))
    out[:, 7] = np.log1p(np.maximum(0.0, amt5 / (np.maximum(lag_amt, 0.0) / 48.0 + 1.0)))

    has_lu = np.isfinite(lim_up) & (lim_up > 0)
    has_ld = np.isfinite(lim_dn) & (lim_dn > 0)
    out[:, 8] = np.clip(np.where(has_lu, 1e4 * (lim_up / safe_p - 1.0), 2000.0), -50.0, 3000.0)
    out[:, 9] = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0), -50.0, 3000.0)

    # szse-full683 09:30..09:35 (6 个截点) L2 增量计数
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
        pool_idx == 0,
        float(fut_settle_ret_0935[0]),
        np.where(pool_idx == 1, float(fut_settle_ret_0935[1]), float(fut_settle_ret_0935[2])),
    )
    tot_from_pc_bp = 1e4 * (c_935 / safe_pc - 1.0)
    out[:, 19] = np.clip(matched_settle - tot_from_pc_bp, -2500.0, 2500.0)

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


def extract_arm1b_slot_features_from_causal_bundle(
    market_bundle: Mapping[str, np.ndarray],
    decision_at_ns: int,
) -> np.ndarray:
    """严格从 `available_at_ns <= decision_at_ns` 的市场数据包构造单截点 Arm 1B 42 维全天异构特征矩阵。

    特别因果保护：当 `decision_at_ns < 09:35:00`（如 `09:31..09:34`）时，
    `09:35` SZSE344 早盘先验因 `available_at_ns == 09:35:00 > decision_at_ns` 被物理截断，
    `morning_szse344_prior_score_decayed` 严格为 `0.0`，杜绝任何跨分钟前视泄漏。
    """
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
    avail_k = row_kind[keep]
    s_k = stock_idx[keep]
    m_k = sub_idx[keep]
    v0_k, v1_k, v2_k, v3_k, v4_k = v0[keep], v1[keep], v2[keep], v3[keep], v4[keep]

    t1_mask = avail_k == 0
    n_stocks = int(np.max(s_k[t1_mask])) + 1 if np.any(t1_mask) else 0
    if n_stocks == 0:
        raise ValueError("缺少事前 T-1 基础证券池记录")

    # 定位 <= decision_at_ns 的最新分钟索引 m_in
    pos_m = int(np.searchsorted(CLOCK_NS, int(decision_at_ns), side="right")) - 1
    if pos_m < 0:
        raise ValueError("decision_at_ns 早于 09:31 首个分钟截点")
    m_in = min(pos_m, 239)

    l1_open = np.zeros(n_stocks, dtype=np.float64)
    l1_prev_c = np.zeros(n_stocks, dtype=np.float64)
    lim_up = np.zeros(n_stocks, dtype=np.float64)
    lim_dn = np.zeros(n_stocks, dtype=np.float64)
    is_chinext = np.zeros(n_stocks, dtype=np.float64)
    lag_amt = np.zeros(n_stocks, dtype=np.float64)
    lag_mcap = np.zeros(n_stocks, dtype=np.float64)
    ind_id = np.zeros(n_stocks, dtype=np.int32)
    pool_id = np.full(n_stocks, POOL_TO_IDX["other"], dtype=np.int32)
    prev_1d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d = np.zeros(n_stocks, dtype=np.float64)
    prev_5d_vol = np.zeros(n_stocks, dtype=np.float64)
    prior_sp_slot = np.zeros(n_stocks, dtype=np.float64)
    mu20_slot = np.zeros(n_stocks, dtype=np.float64)
    sd20_slot = np.zeros(n_stocks, dtype=np.float64)

    for sub_code in (0, 1, 2, 10 + m_in):
        sel = t1_mask & (m_k == sub_code)
        if not np.any(sel):
            continue
        si = s_k[sel]
        if sub_code == 0:
            l1_open[si] = v0_k[sel]
            l1_prev_c[si] = v1_k[sel]
            lim_up[si] = v2_k[sel]
            lim_dn[si] = v3_k[sel]
            is_chinext[si] = v4_k[sel]
        elif sub_code == 1:
            lag_amt[si] = v0_k[sel]
            lag_mcap[si] = v1_k[sel]
            ind_id[si] = np.round(v3_k[sel]).astype(np.int32)
            pool_id[si] = np.round(v4_k[sel]).astype(np.int32)
        elif sub_code == 2:
            prev_1d[si] = v0_k[sel]
            prev_5d[si] = v1_k[sel]
            prev_5d_vol[si] = v2_k[sel]
        else:
            mu20_slot[si] = v0_k[sel]
            sd20_slot[si] = v1_k[sel]
            prior_sp_slot[si] = v2_k[sel]

    c_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    l_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    h_mat = np.full((n_stocks, m_in + 1), np.nan, dtype=np.float64)
    vol_mat = np.zeros((n_stocks, m_in + 1), dtype=np.float64)
    amt_mat = np.zeros((n_stocks, m_in + 1), dtype=np.float64)
    bar_sel = (avail_k == 1) & (m_k >= 0) & (m_k <= m_in)
    if np.any(bar_sel):
        bs, bm = s_k[bar_sel], m_k[bar_sel]
        c_mat[bs, bm] = v0_k[bar_sel]
        l_mat[bs, bm] = v1_k[bar_sel]
        h_mat[bs, bm] = v2_k[bar_sel]
        vol_mat[bs, bm] = v3_k[bar_sel]
        amt_mat[bs, bm] = v4_k[bar_sel]

    k_l2 = int(MINUTE_TO_L2_IDX[m_in])
    l2_mat = np.zeros((n_stocks, k_l2 + 1, 4), dtype=np.float64)
    l2_sel = (avail_k == 2) & (m_k >= 0) & (m_k <= k_l2)
    if np.any(l2_sel):
        ls, lm = s_k[l2_sel], m_k[l2_sel]
        l2_mat[ls, lm, 0] = v0_k[l2_sel]
        l2_mat[ls, lm, 1] = v1_k[l2_sel]
        l2_mat[ls, lm, 2] = v2_k[l2_sel]
        l2_mat[ls, lm, 3] = v3_k[l2_sel]

    fut_ret_1m = np.zeros(3, dtype=np.float64)
    fut_ret_5m = np.zeros(3, dtype=np.float64)
    fut_sel = (avail_k == 3) & (m_k == m_in)
    if np.any(fut_sel):
        for sym_i, r1, r5 in zip(s_k[fut_sel], v2_k[fut_sel], v3_k[fut_sel]):
            if 0 <= sym_i < 3:
                fut_ret_1m[sym_i] = r1
                fut_ret_5m[sym_i] = r5

    # row_kind == 5 为 available_at_ns == 09:35:00 的早盘 SZSE344 OOF 先验分；<09:35 被 keep 自动过滤为 0
    morning_prior = np.zeros(n_stocks, dtype=np.float64)
    pr_sel = avail_k == 5
    if np.any(pr_sel):
        morning_prior[s_k[pr_sel]] = v0_k[pr_sel]

    return _compute_arm1b_slot_matrix(
        m_in=m_in,
        c_prefix=c_mat,
        l_t=l_mat[:, m_in],
        h_t=h_mat[:, m_in],
        vol_t=vol_mat[:, m_in],
        amt_prefix=amt_mat,
        l2_prefix=l2_mat,
        l1_open=l1_open,
        l1_prev_c=l1_prev_c,
        lim_up=lim_up,
        lim_dn=lim_dn,
        lag_amt=lag_amt,
        lag_mcap=lag_mcap,
        prev_1d=prev_1d,
        prev_5d=prev_5d,
        prev_5d_vol=prev_5d_vol,
        ind_codes=ind_id,
        pool_idx=pool_id,
        is_chinext=is_chinext,
        mu20_slot=mu20_slot,
        sd20_slot=sd20_slot,
        fut_ret_1m=fut_ret_1m,
        fut_ret_5m=fut_ret_5m,
        morning_prior_0935=morning_prior,
        prior_half_spread_slot=prior_sp_slot,
    )


def _compute_arm1b_slot_matrix(
    *,
    m_in: int,
    c_prefix: np.ndarray,
    l_t: np.ndarray,
    h_t: np.ndarray,
    vol_t: np.ndarray,
    amt_prefix: np.ndarray,
    l2_prefix: np.ndarray,
    l1_open: np.ndarray,
    l1_prev_c: np.ndarray,
    lim_up: np.ndarray,
    lim_dn: np.ndarray,
    lag_amt: np.ndarray,
    lag_mcap: np.ndarray,
    prev_1d: np.ndarray,
    prev_5d: np.ndarray,
    prev_5d_vol: np.ndarray,
    ind_codes: np.ndarray,
    pool_idx: np.ndarray,
    is_chinext: np.ndarray,
    mu20_slot: np.ndarray,
    sd20_slot: np.ndarray,
    fut_ret_1m: np.ndarray,
    fut_ret_5m: np.ndarray,
    morning_prior_0935: np.ndarray,
    prior_half_spread_slot: np.ndarray,
) -> np.ndarray:
    """向量化计算单时点 `m_in` 上全股票截面的 42 维 Arm 1B 因果特征（然后可只切片入选股票）。"""
    n = len(l1_open)
    out = np.zeros((n, len(ARM1B_FEATURES)), dtype=np.float64)

    p_now = np.where(np.isfinite(c_prefix[:, m_in]) & (c_prefix[:, m_in] > 0), c_prefix[:, m_in], l1_open)
    safe_p = np.maximum(p_now, 1e-6)
    safe_op = np.maximum(np.where(np.isfinite(l1_open) & (l1_open > 0), l1_open, safe_p), 1e-6)
    safe_pc = np.maximum(np.where(np.isfinite(l1_prev_c) & (l1_prev_c > 0), l1_prev_c, safe_op), 1e-6)

    def _ref_lag(lag: int) -> np.ndarray:
        if m_in >= lag:
            cand = c_prefix[:, m_in - lag]
            return np.maximum(np.where(np.isfinite(cand) & (cand > 0), cand, safe_op), 1e-6)
        return safe_op

    r1 = np.clip(1e4 * (safe_p / _ref_lag(1) - 1.0), -2000.0, 2000.0)
    r3 = np.clip(1e4 * (safe_p / _ref_lag(3) - 1.0), -2500.0, 2500.0)
    r5 = np.clip(1e4 * (safe_p / _ref_lag(5) - 1.0), -3000.0, 3000.0)
    r15 = np.clip(1e4 * (safe_p / _ref_lag(15) - 1.0), -3500.0, 3500.0)
    r_open = np.clip(1e4 * (safe_p / safe_op - 1.0), -3500.0, 3500.0)
    r_gap = np.clip(1e4 * (safe_op / safe_pc - 1.0), -2500.0, 2500.0)

    out[:, 0] = r1
    out[:, 1] = r3
    out[:, 2] = r5
    out[:, 3] = r15
    out[:, 4] = r_open
    out[:, 5] = r_gap

    traded_now = np.isfinite(vol_t) & (vol_t > 0.0)
    hl_bp = np.where(
        traded_now & np.isfinite(h_t) & np.isfinite(l_t) & (h_t >= l_t),
        1e4 * (h_t - l_t) / safe_p,
        0.0,
    )
    amt_t = np.maximum(np.nan_to_num(amt_prefix[:, m_in], nan=0.0), 0.0)
    vwap_t = np.divide(amt_t, np.maximum(vol_t, 0.0), out=safe_p.copy(), where=traded_now)
    vwap_dev = np.where(traded_now, 1e4 * (vwap_t / safe_p - 1.0), 0.0)
    to_ratio = amt_t / (np.maximum(mu20_slot, 0.0) + 1.0)
    to_z = np.where(
        sd20_slot > 1.0,
        (amt_t - np.maximum(mu20_slot, 0.0)) / np.where(sd20_slot > 1.0, sd20_slot, 1.0),
        0.0,
    )

    out[:, 6] = np.clip(hl_bp, 0.0, 2500.0)
    out[:, 7] = np.clip(vwap_dev, -1000.0, 1000.0)
    out[:, 8] = np.clip(np.log1p(np.maximum(0.0, to_ratio)), 0.0, 10.0)

    has_lu = np.isfinite(lim_up) & (lim_up > 0)
    has_ld = np.isfinite(lim_dn) & (lim_dn > 0)
    dist_up = np.clip(np.where(has_lu, 1e4 * (lim_up / safe_p - 1.0), 2000.0), -50.0, 3500.0)
    dist_dn = np.clip(np.where(has_ld, 1e4 * (safe_p / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0), -50.0, 3500.0)
    out[:, 9] = dist_up
    out[:, 10] = dist_dn

    out[:, 11] = np.clip(float(fut_ret_1m[0]) - r1, -2000.0, 2000.0)
    out[:, 12] = np.clip(float(fut_ret_1m[1]) - r1, -2000.0, 2000.0)
    out[:, 13] = np.clip(float(fut_ret_1m[2]) - r1, -2000.0, 2000.0)
    matched_fut5 = np.where(
        pool_idx == 0,
        float(fut_ret_5m[0]),
        np.where(pool_idx == 1, float(fut_ret_5m[1]), float(fut_ret_5m[2])),
    )
    out[:, 14] = np.clip(matched_fut5 - r5, -3000.0, 3000.0)

    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(lag_mcap, nan=0.0), 0.0))
    peer_1m, idio_1m = barra_residualize_day(r1, log_mcap, ind_codes)
    peer_5m, idio_5m = barra_residualize_day(r5, log_mcap, ind_codes)
    out[:, 15] = np.clip(peer_1m, -2000.0, 2000.0)
    out[:, 16] = np.clip(peer_5m, -3000.0, 3000.0)

    out[:, 17] = is_chinext
    angle = 2.0 * math.pi * float(m_in) / 240.0
    out[:, 18] = math.sin(angle)
    out[:, 19] = math.cos(angle)

    if m_in < IDX_0935:
        out[:, 20] = 0.0
    else:
        decay = math.exp(-float(m_in - IDX_0935) / MORNING_PRIOR_DECAY_TAU_MIN)
        out[:, 20] = np.nan_to_num(morning_prior_0935, nan=0.0) * decay

    # szse-full683 L2 增量与撤单加速度 (截至 k_l2 <= decision_at)
    k_l2 = l2_prefix.shape[1] - 1
    dt_cur = float(CUTOFF_DURATION_MIN[k_l2])
    inc_ord = l2_prefix[:, k_l2, 0]
    inc_trd = l2_prefix[:, k_l2, 1]
    inc_can = l2_prefix[:, k_l2, 2]
    inc_c1s = l2_prefix[:, k_l2, 3]
    cum_ord = np.sum(l2_prefix[:, :, 0], axis=1)
    cum_can = np.sum(l2_prefix[:, :, 2], axis=1)
    cum_c1s = np.sum(l2_prefix[:, :, 3], axis=1)

    out[:, 21] = inc_can / (inc_ord + 1.0)
    out[:, 22] = inc_trd / (inc_ord + 1.0)
    out[:, 23] = inc_c1s / (inc_can + 1.0)
    out[:, 24] = inc_c1s / (inc_ord + 1.0)
    out[:, 25] = cum_can / (cum_ord + 1.0)

    if k_l2 >= 2:
        prev_mins = float(np.sum(CUTOFF_DURATION_MIN[1:k_l2]))
        prev_can_rate = np.sum(l2_prefix[:, 1:k_l2, 2], axis=1) / max(prev_mins, 1.0)
        prev_c1s_rate = np.sum(l2_prefix[:, 1:k_l2, 3], axis=1) / max(prev_mins, 1.0)
    else:
        prev_can_rate = l2_prefix[:, 0, 2] / 5.0
        prev_c1s_rate = l2_prefix[:, 0, 3] / 5.0
    can_accel = np.clip((inc_can / dt_cur) / (prev_can_rate + 1.0) - 1.0, -5.0, 25.0)
    c1s_accel = np.clip((inc_c1s / dt_cur) / (prev_c1s_rate + 0.1) - 1.0, -5.0, 25.0)
    out[:, 26] = can_accel
    out[:, 27] = c1s_accel
    out[:, 28] = np.log1p(np.maximum(0.0, (inc_ord / dt_cur) / (np.maximum(lag_amt, 0.0) / 1e7 + 0.1)))

    out[:, 29] = np.clip(to_z, -5.0, 25.0)
    is_wakeup = ((m_in not in GRID_16_SET) & traded_now & ((to_z > WAKEUP_Z_THRESHOLD) | (np.abs(r1) > WAKEUP_ABS_RET_BP_THRESHOLD))).astype(np.float64)
    out[:, 30] = is_wakeup
    cum_amt = np.sum(np.maximum(np.nan_to_num(amt_prefix, nan=0.0), 0.0), axis=1)
    out[:, 31] = np.clip(cum_amt / (np.maximum(lag_amt, 0.0) + 1.0), 0.0, 10.0)

    if m_in >= 2:
        w_start = max(0, m_in - 4)
        sub_c = np.where(np.isfinite(c_prefix[:, w_start:m_in + 1]) & (c_prefix[:, w_start:m_in + 1] > 0), c_prefix[:, w_start:m_in + 1], safe_op[:, None])
        prev_sub = safe_op[:, None] if w_start == 0 else np.where(np.isfinite(c_prefix[:, w_start - 1:m_in]) & (c_prefix[:, w_start - 1:m_in] > 0), c_prefix[:, w_start - 1:m_in], safe_op[:, None])
        if w_start == 0:
            prev_sub = np.column_stack((safe_op, sub_c[:, :-1]))
        r_win = 1e4 * (sub_c / np.maximum(prev_sub, 1e-6) - 1.0)
        rvol = np.std(r_win, axis=1)
    else:
        rvol = np.abs(r1)
    out[:, 32] = np.clip(rvol, 0.0, 2000.0)

    out[:, 33] = np.clip(idio_1m, -2000.0, 2000.0)
    out[:, 34] = np.clip(idio_5m, -3000.0, 3000.0)
    out[:, 35] = np.clip(np.nan_to_num(prev_1d, nan=0.0), -2500.0, 2500.0)
    out[:, 36] = np.clip(np.nan_to_num(prev_5d, nan=0.0), -5000.0, 5000.0)
    out[:, 37] = np.clip(np.nan_to_num(prev_5d_vol, nan=0.0), 0.0, 2500.0)
    out[:, 38] = log_mcap
    out[:, 39] = np.clip(np.exp(-np.maximum(0.0, dist_up) / 200.0) * can_accel, -25.0, 25.0)
    out[:, 40] = np.clip(np.minimum(0.0, r1) * out[:, 8], -5000.0, 0.0)
    out[:, 41] = np.clip(prior_half_spread_slot, 0.0, 100.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


@dataclass
class LoadedXsheMarketTensors:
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
    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]]  # day -> (code_idx_int32, raw_f32[:, 344])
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
    ind_code_idx: np.ndarray            # (n_days, n_codes) int32
    ind_vocab: tuple[str, ...]
    pool_idx: np.ndarray                # (n_days, n_codes) int32
    fut_ret_1m_bp: np.ndarray           # (n_days, 3, 240) float64
    fut_ret_5m_bp: np.ndarray           # (n_days, 3, 240) float64
    fut_open_ret_0935_bp: np.ndarray    # (n_days, 3) float64
    fut_settle_ret_0935_bp: np.ndarray  # (n_days, 3) float64
    mu20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    sd20_amt_1m: np.ndarray             # (n_days, n_codes, 240) float32
    next_f5_sell_day: np.ndarray        # (n_days, n_codes) int32 (long exit needs sell)
    next_f5_sell_clk_ns: np.ndarray     # (n_days, n_codes) int64
    next_f5_sell_vwap_adj: np.ndarray   # (n_days, n_codes) float64
    next_f5_buy_day: np.ndarray         # (n_days, n_codes) int32 (short exit needs buy)
    next_f5_buy_clk_ns: np.ndarray      # (n_days, n_codes) int64
    next_f5_buy_vwap_adj: np.ndarray    # (n_days, n_codes) float64
    terminal_mark_adj: np.ndarray       # (n_days, n_codes) float64


def compute_sliding_prior20d_1m_stats(amt_1m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """沿日期轴计算严格事前过去 20 个交易日同一 1 分钟槽位的成交额均值与样本标准差（零当日泄漏）。"""
    n_days, n_codes, n_mins = amt_1m.shape
    mu_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)
    sd_out = np.zeros((n_days, n_codes, n_mins), dtype=np.float32)

    ring = np.zeros((20, n_codes, n_mins), dtype=np.float64)
    ring_valid = np.zeros((20, n_codes, n_mins), dtype=np.int32)
    sum_x = np.zeros((n_codes, n_mins), dtype=np.float64)
    sum_x2 = np.zeros((n_codes, n_mins), dtype=np.float64)
    cnt = np.zeros((n_codes, n_mins), dtype=np.int32)

    for d_i in range(n_days):
        has_2 = cnt >= 2
        has_1 = cnt >= 1
        mean_cur = np.divide(sum_x, np.maximum(cnt, 1), out=np.zeros_like(sum_x), where=has_1)
        var_num = np.maximum(0.0, sum_x2 - (sum_x * sum_x) / np.maximum(cnt, 1))
        var_cur = np.divide(var_num, np.maximum(cnt - 1, 1), out=np.zeros_like(sum_x), where=has_2)
        mu_out[d_i] = mean_cur.astype(np.float32)
        sd_out[d_i] = np.where(cnt >= 5, np.sqrt(var_cur), 0.0).astype(np.float32)

        slot = d_i % 20
        if d_i >= 20:
            old_x = ring[slot]
            old_v = ring_valid[slot]
            sum_x -= old_x
            sum_x2 -= old_x * old_x
            cnt -= old_v

        cur_raw = amt_1m[d_i].astype(np.float64)
        cur_ok = np.isfinite(cur_raw) & (cur_raw >= 0.0)
        cur_clean = np.where(cur_ok, cur_raw, 0.0)
        ring[slot] = cur_clean
        ring_valid[slot] = cur_ok.astype(np.int32)
        sum_x += cur_clean
        sum_x2 += cur_clean * cur_clean
        cnt += ring_valid[slot]

    return mu_out, sd_out


def precompute_f5_cross_day_tables(
    low_1m: np.ndarray,
    high_1m: np.ndarray,
    vol_1m: np.ndarray,
    amt_1m: np.ndarray,
    lim_dn: np.ndarray,
    lim_up: np.ndarray,
    adj: np.ndarray,
    econ_close: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """预计算每个股票在后续交易日 `t' > t` 的最早可卖出平多（非跌停有量）与最早可买入平空（非涨停有量）F5 清算点。"""
    n_days, n_codes, _ = vol_1m.shape
    cont_slice = slice(0, IDX_1457 + 1)  # 09:31..14:57 连续竞价

    day_first_sell_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_sell_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    day_first_buy_clk = np.full((n_days, n_codes), -1, dtype=np.int64)
    day_first_buy_px_adj = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    for t in range(n_days):
        v_d = vol_1m[t, :, cont_slice].astype(np.float64)
        a_d = amt_1m[t, :, cont_slice].astype(np.float64)
        h_d = high_1m[t, :, cont_slice].astype(np.float64)
        l_d = low_1m[t, :, cont_slice].astype(np.float64)
        ld_t = lim_dn[t][:, None]
        lu_t = lim_up[t][:, None]
        adj_t = adj[t]

        traded = np.isfinite(v_d) & (v_d > 0.0) & np.isfinite(a_d) & (a_d > 0.0) & np.isfinite(adj_t)[:, None] & (adj_t[:, None] > 0.0)
        can_sell = traded & np.isfinite(ld_t) & (h_d > ld_t + LIMIT_EPS)
        can_buy = traded & np.isfinite(lu_t) & (l_d < lu_t - LIMIT_EPS)

        has_s = can_sell.any(axis=1)
        if has_s.any():
            m_s = np.argmax(can_sell[has_s], axis=1)
            rows_s = np.flatnonzero(has_s)
            vwap_s = a_d[rows_s, m_s] / v_d[rows_s, m_s]
            day_first_sell_clk[t, rows_s] = CLOCK_NS[m_s]
            day_first_sell_px_adj[t, rows_s] = vwap_s * adj_t[rows_s]

        has_b = can_buy.any(axis=1)
        if has_b.any():
            m_b = np.argmax(can_buy[has_b], axis=1)
            rows_b = np.flatnonzero(has_b)
            vwap_b = a_d[rows_b, m_b] / v_d[rows_b, m_b]
            day_first_buy_clk[t, rows_b] = CLOCK_NS[m_b]
            day_first_buy_px_adj[t, rows_b] = vwap_b * adj_t[rows_b]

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

        next_sell_day[t] = cur_sd
        next_sell_clk[t] = cur_sc
        next_sell_px[t] = cur_sp

        next_buy_day[t] = cur_bd
        next_buy_clk[t] = cur_bc
        next_buy_px[t] = cur_bp

        ok_s = day_first_sell_clk[t] >= 0
        cur_sd = np.where(ok_s, t, cur_sd)
        cur_sc = np.where(ok_s, day_first_sell_clk[t], cur_sc)
        cur_sp = np.where(ok_s, day_first_sell_px_adj[t], cur_sp)

        ok_b = day_first_buy_clk[t] >= 0
        cur_bd = np.where(ok_b, t, cur_bd)
        cur_bc = np.where(ok_b, day_first_buy_clk[t], cur_bc)
        cur_bp = np.where(ok_b, day_first_buy_px_adj[t], cur_bp)

    return (
        next_sell_day,
        next_sell_clk,
        next_sell_px,
        next_buy_day,
        next_buy_clk,
        next_buy_px,
        term_mark_adj,
    )


def resolve_exit_and_f5_vectors(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
) -> dict[str, np.ndarray]:
    """对一组候选样本 `(day_idx, code_idx, m_in, m_out)` 批量计算入场/退出的双锚盘口、下一 1m VWAP 及双侧 F5 顺延清算点。"""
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
    hs_in = spread_table.lookup_minute_vec(is_cx, p_pool, m_in_arr)
    pre_bid1, pre_ask1, pre_bid_ok, pre_ask_ok = build_causal_quote_pair(
        p_in, v_in_ref, l_in_ref, h_in_ref, lim_dn, lim_up, hs_in, halted
    )

    # 决策后下一 1 分钟 (m_in + 1) 真实建仓 VWAP 与锁死判定
    m_in_exec = m_in_arr + 1
    v_in_1m = np.maximum(np.nan_to_num(tensors.vol_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    a_in_1m = np.maximum(np.nan_to_num(tensors.amt_1m[day_idx, code_idx, m_in_exec].astype(np.float64), nan=0.0), 0.0)
    l_in_1m = tensors.low_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    h_in_1m = tensors.high_1m[day_idx, code_idx, m_in_exec].astype(np.float64)
    vwap_in_1m = np.divide(a_in_1m, v_in_1m, out=np.zeros(n, dtype=np.float64), where=v_in_1m > 0.0)
    lock_in_buy = (v_in_1m > 0.0) & np.isfinite(lim_up) & (l_in_1m >= lim_up - LIMIT_EPS)
    lock_in_sell = (v_in_1m > 0.0) & np.isfinite(lim_dn) & (h_in_1m <= lim_dn + LIMIT_EPS)

    # 退出决策时刻 m_out 一档盘口与下一 1 分钟 (m_out + 1) 平仓 VWAP
    p_out = tensors.close_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    v_out_ref = tensors.vol_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    l_out_ref = tensors.low_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    h_out_ref = tensors.high_1m[day_idx, code_idx, m_out_arr].astype(np.float64)
    hs_out = spread_table.lookup_minute_vec(is_cx, p_pool, m_out_arr)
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

    # F5 顺延清算：仅对退出锁死或无成交的样本向当日后续分钟 (m_out+2..14:57) 及跨日顺延表回查
    days_arr = np.asarray(tensors.days, dtype=object)
    n_days = len(tensors.days)
    term_px = np.where(
        np.isfinite(tensors.terminal_mark_adj[day_idx, code_idx]) & (tensors.terminal_mark_adj[day_idx, code_idx] > 0.0),
        tensors.terminal_mark_adj[day_idx, code_idx] / adj_cur,
        0.5 * (np.maximum(pre_bid1, 1e-6) + np.maximum(pre_ask1, 1e-6)),
    )

    f5_buy_px = term_px.copy()
    f5_buy_date = np.full(n, "open", dtype=object)
    f5_buy_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)

    f5_sell_px = term_px.copy()
    f5_sell_date = np.full(n, "open", dtype=object)
    f5_sell_clk = np.full(n, CLOCK_NS[IDX_1457], dtype=np.int64)

    need_f5_b = np.flatnonzero((~exit_bid_ok) | lock_out_buy_pos)
    for idx in need_f5_b:
        d_i = int(day_idx[idx])
        c_i = int(code_idx[idx])
        m_start = int(m_out_exec[idx]) + 1
        found_same_day = False
        if m_start <= IDX_1457:
            v_rem = tensors.vol_1m[d_i, c_i, m_start:IDX_1457 + 1]
            h_rem = tensors.high_1m[d_i, c_i, m_start:IDX_1457 + 1]
            ok_rem = (v_rem > 0.0) & (h_rem > lim_dn[idx] + LIMIT_EPS)
            if ok_rem.any():
                off = int(np.argmax(ok_rem))
                m_hit = m_start + off
                f5_buy_px[idx] = float(tensors.amt_1m[d_i, c_i, m_hit]) / float(tensors.vol_1m[d_i, c_i, m_hit])
                f5_buy_date[idx] = days_arr[d_i]
                f5_buy_clk[idx] = int(CLOCK_NS[m_hit])
                found_same_day = True
        if not found_same_day:
            nd = int(tensors.next_f5_sell_day[d_i, c_i])
            if nd < n_days and np.isfinite(tensors.next_f5_sell_vwap_adj[d_i, c_i]):
                f5_buy_px[idx] = float(tensors.next_f5_sell_vwap_adj[d_i, c_i]) / float(adj_cur[idx])
                f5_buy_date[idx] = days_arr[nd]
                f5_buy_clk[idx] = int(tensors.next_f5_sell_clk_ns[d_i, c_i])

    need_f5_s = np.flatnonzero((~exit_ask_ok) | lock_out_sell_pos)
    for idx in need_f5_s:
        d_i = int(day_idx[idx])
        c_i = int(code_idx[idx])
        m_start = int(m_out_exec[idx]) + 1
        found_same_day = False
        if m_start <= IDX_1457:
            v_rem = tensors.vol_1m[d_i, c_i, m_start:IDX_1457 + 1]
            l_rem = tensors.low_1m[d_i, c_i, m_start:IDX_1457 + 1]
            ok_rem = (v_rem > 0.0) & (l_rem < lim_up[idx] - LIMIT_EPS)
            if ok_rem.any():
                off = int(np.argmax(ok_rem))
                m_hit = m_start + off
                f5_sell_px[idx] = float(tensors.amt_1m[d_i, c_i, m_hit]) / float(tensors.vol_1m[d_i, c_i, m_hit])
                f5_sell_date[idx] = days_arr[d_i]
                f5_sell_clk[idx] = int(CLOCK_NS[m_hit])
                found_same_day = True
        if not found_same_day:
            nd = int(tensors.next_f5_buy_day[d_i, c_i])
            if nd < n_days and np.isfinite(tensors.next_f5_buy_vwap_adj[d_i, c_i]):
                f5_sell_px[idx] = float(tensors.next_f5_buy_vwap_adj[d_i, c_i]) / float(adj_cur[idx])
                f5_sell_date[idx] = days_arr[nd]
                f5_sell_clk[idx] = int(tensors.next_f5_buy_clk_ns[d_i, c_i])

    return {
        "halted": halted,
        "pre_bid1": pre_bid1,
        "pre_ask1": pre_ask1,
        "pre_two_sided_ok": pre_bid_ok & pre_ask_ok,
        "prior_half_spread_bp": hs_in,
        "entry_1m_vwap": vwap_in_1m,
        "entry_1m_volume": v_in_1m,
        "entry_1m_locked_buy": lock_in_buy,
        "entry_1m_locked_sell": lock_in_sell,
        "exit_bid1": exit_bid1,
        "exit_ask1": exit_ask1,
        "exit_bid_ok": exit_bid_ok,
        "exit_ask_ok": exit_ask_ok,
        "exit_1m_vwap": vwap_out_1m,
        "exit_1m_volume": v_out_1m,
        "exit_1m_locked_buy_pos": lock_out_buy_pos,
        "exit_1m_locked_sell_pos": lock_out_sell_pos,
        "f5_buy_px": f5_buy_px,
        "f5_buy_date": f5_buy_date,
        "f5_buy_clk": f5_buy_clk,
        "f5_sell_px": f5_sell_px,
        "f5_sell_date": f5_sell_date,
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
    """对触发事件精确计算严格事前过去 20 个交易日同一 3 分钟执行时段 (`m_in+1 .. m_in+3`) 成交额中位数（零当期成交量前视）。"""
    n = len(day_idx)
    out = np.zeros(n, dtype=np.float64)
    cache: dict[tuple[int, int, int], float] = {}

    for i in range(n):
        d_i = int(day_idx[i])
        c_i = int(code_idx[i])
        m_i = int(m_in_arr[i])
        key = (d_i, c_i, m_i)
        if key in cache:
            out[i] = cache[key]
            continue
        m_s = min(m_i + 1, 237)
        m_e = min(m_s + 3, 240)
        if d_i == 0:
            val = float(max(0.0, lag_amount[0, c_i]) * (3.0 / 240.0))
        else:
            lo_d = max(0, d_i - 20)
            hist_3m = np.sum(
                np.maximum(np.nan_to_num(amt_1m[lo_d:d_i, c_i, m_s:m_e].astype(np.float64), nan=0.0), 0.0),
                axis=1,
            )
            pos_h = hist_3m[hist_3m > 0.0]
            val = float(np.median(pos_h)) if len(pos_h) else 0.0
        cache[key] = val
        out[i] = val
    return out


def build_day_causal_market_bundle(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    day_i: int,
    *,
    morning_prior_by_code: np.ndarray | None = None,
) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """将单日全市场多源输入组装为带精确整数纳秒 `available_at_ns` 的长表字典，供 `eval_kernel.assert_causal_invariance` 实测检验。"""
    d_str = tensors.days[day_i]
    code_sub, sz_raw = tensors.szse344_by_day[d_str]
    n_sub = len(code_sub)
    is_cx = tensors.is_chinext[code_sub]
    p_pool = tensors.pool_idx[day_i, code_sub]

    avail_parts: list[np.ndarray] = []
    kind_parts: list[np.ndarray] = []
    s_parts: list[np.ndarray] = []
    m_parts: list[np.ndarray] = []
    v0_parts: list[np.ndarray] = []
    v1_parts: list[np.ndarray] = []
    v2_parts: list[np.ndarray] = []
    v3_parts: list[np.ndarray] = []
    v4_parts: list[np.ndarray] = []

    def _append(av: int, kd: int, si: np.ndarray, mi: np.ndarray, a0, a1, a2, a3, a4) -> None:
        k_len = len(si)
        avail_parts.append(np.full(k_len, av, dtype=np.int64))
        kind_parts.append(np.full(k_len, kd, dtype=np.int32))
        s_parts.append(si.astype(np.int32))
        m_parts.append(mi.astype(np.int32))
        v0_parts.append(np.asarray(a0, dtype=np.float64))
        v1_parts.append(np.asarray(a1, dtype=np.float64))
        v2_parts.append(np.asarray(a2, dtype=np.float64))
        v3_parts.append(np.asarray(a3, dtype=np.float64))
        v4_parts.append(np.asarray(a4, dtype=np.float64))

    local_s = np.arange(n_sub, dtype=np.int32)
    z_vec = np.zeros(n_sub, dtype=np.float64)
    t_pre_open = 9 * 3600 * SECOND  # 09:00:00 事前已知

    # T-1 & 集合竞价开盘先验
    hs_0935 = spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935)
    _append(
        int(CLOCK_NS[0] - MINUTE),  # 09:30:00 开盘价形成时刻
        0,
        local_s,
        np.zeros(n_sub, dtype=np.int32),
        tensors.l1_open[day_i, code_sub],
        tensors.l1_prev_close[day_i, code_sub],
        tensors.l1_limit_up[day_i, code_sub],
        tensors.l1_limit_down[day_i, code_sub],
        np.where(morning_prior_by_code is None, hs_0935, is_cx.astype(np.float64)),
    )

    if day_i == 0:
        p20_open5m = np.maximum(0.0, tensors.lag_amount[0, code_sub]) * (5.0 / 240.0)
    else:
        lo_d = max(0, day_i - 20)
        p20_open5m = np.mean(
            np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[lo_d:day_i][:, code_sub, :5], nan=0.0), 0.0), axis=2),
            axis=0,
        )
    _append(
        t_pre_open,
        0,
        local_s,
        np.ones(n_sub, dtype=np.int32),
        tensors.lag_amount[day_i, code_sub],
        tensors.lag_mcap[day_i, code_sub],
        p20_open5m,
        tensors.ind_code_idx[day_i, code_sub].astype(np.float64),
        p_pool.astype(np.float64),
    )
    _append(
        t_pre_open,
        0,
        local_s,
        np.full(n_sub, 2, dtype=np.int32),
        tensors.prev_1d_ret_bp[day_i, code_sub],
        tensors.prev_5d_ret_bp[day_i, code_sub],
        tensors.prev_5d_vol_bp[day_i, code_sub],
        tensors.prev_intraday_bp[day_i, code_sub],
        z_vec,
    )

    if morning_prior_by_code is not None:
        # Arm 1B 每个分钟槽位的事前 20 日量统计与 book.json 半价差（全部在 T-1 已确定）
        for m in range(240):
            _append(
                t_pre_open,
                0,
                local_s,
                np.full(n_sub, 10 + m, dtype=np.int32),
                tensors.mu20_amt_1m[day_i, code_sub, m],
                tensors.sd20_amt_1m[day_i, code_sub, m],
                spread_table.lookup_minute_vec(is_cx, p_pool, m),
                z_vec,
                z_vec,
            )

    # 全天 240 根 rq1m 分钟线 (available_at_ns == CLOCK_NS[m])
    for m in range(240):
        _append(
            int(CLOCK_NS[m]),
            1,
            local_s,
            np.full(n_sub, m, dtype=np.int32),
            tensors.close_1m[day_i, code_sub, m],
            tensors.low_1m[day_i, code_sub, m],
            tensors.high_1m[day_i, code_sub, m],
            tensors.vol_1m[day_i, code_sub, m],
            tensors.amt_1m[day_i, code_sub, m],
        )

    # 全天 88 个 szse-full683 L2 计数截点 (available_at_ns == CUTOFF_NS[k])
    for k in range(88):
        _append(
            int(CUTOFF_NS[k]),
            2,
            local_s,
            np.full(n_sub, k, dtype=np.int32),
            tensors.l2_inc[day_i, code_sub, k, 0],
            tensors.l2_inc[day_i, code_sub, k, 1],
            tensors.l2_inc[day_i, code_sub, k, 2],
            tensors.l2_inc[day_i, code_sub, k, 3],
            z_vec,
        )

    # 全天 240 根 IF/IC/IM 期指分钟线 (available_at_ns == CLOCK_NS[m])
    sym_ids = np.arange(3, dtype=np.int32)
    z3 = np.zeros(3, dtype=np.float64)
    for m in range(240):
        # 对 <=09:35 也同步记录相对开盘/前结涨幅
        _append(
            int(CLOCK_NS[m]),
            3,
            sym_ids,
            np.full(3, m, dtype=np.int32),
            tensors.fut_open_ret_0935_bp[day_i] if m == IDX_0935 else tensors.fut_ret_1m_bp[day_i, :, m],
            tensors.fut_settle_ret_0935_bp[day_i] if m == IDX_0935 else tensors.fut_ret_5m_bp[day_i, :, m],
            tensors.fut_ret_1m_bp[day_i, :, m],
            tensors.fut_ret_5m_bp[day_i, :, m],
            z3,
        )

    if morning_prior_by_code is None:
        # Arm 1A: 344 维 SZSE344 原始特征，严格绑定 available_at_ns == 09:35:00
        t_0935 = int(CLOCK_NS[IDX_0935])
        raw64 = np.nan_to_num(sz_raw.astype(np.float64), nan=0.0)
        for c0 in range(0, 344, 4):
            _append(
                t_0935,
                4,
                local_s,
                np.full(n_sub, c0, dtype=np.int32),
                raw64[:, c0],
                raw64[:, c0 + 1],
                raw64[:, c0 + 2],
                raw64[:, c0 + 3],
                z_vec,
            )
    else:
        # Arm 1B: 09:35 SZSE344 早盘先验分，严格绑定 available_at_ns == 09:35:00（在 09:31 截点必须处于未来区被截断！）
        _append(
            int(CLOCK_NS[IDX_0935]),
            5,
            local_s,
            np.zeros(n_sub, dtype=np.int32),
            morning_prior_by_code[code_sub],
            z_vec,
            z_vec,
            z_vec,
            z_vec,
        )

    bundle = {
        "available_at_ns": np.concatenate(avail_parts),
        "row_kind": np.concatenate(kind_parts),
        "stock_idx": np.concatenate(s_parts),
        "sub_idx": np.concatenate(m_parts),
        "v0": np.concatenate(v0_parts),
        "v1": np.concatenate(v1_parts),
        "v2": np.concatenate(v2_parts),
        "v3": np.concatenate(v3_parts),
        "v4": np.concatenate(v4_parts),
    }
    return bundle, code_sub


def run_three_day_causal_invariance_suite(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    pilot_days: Sequence[str] = PILOT,
) -> dict[str, Any]:
    """在 3 个代表日 (`2024-06-03`, `2024-08-15`, `2024-10-08`) 上对 Arm 1A 与 Arm 1B 执行完整因果不变性及 1-tick 投毒负控自检。"""
    day_to_i = {d: i for i, d in enumerate(tensors.days)}
    rng = np.random.default_rng(20261222)
    w_1a = rng.standard_normal(344 + len(ARM1A_AUX_FEATURES)) / math.sqrt(344 + len(ARM1A_AUX_FEATURES))
    w_1b = rng.standard_normal(len(ARM1B_FEATURES)) / math.sqrt(len(ARM1B_FEATURES))
    # 确保第 20 列 (morning_szse344_prior_score_decayed) 拥有显著非零权重，若 09:31 误读 09:35 先验必被捕获
    w_1b[20] = 0.75

    arm1a_receipts: dict[str, Any] = {}
    arm1b_receipts: dict[str, Any] = {}

    for d in pilot_days:
        if d not in day_to_i:
            raise ValueError(f"代表日 {d} 不在已加载日历中")
        d_i = day_to_i[d]

        bundle_1a, _ = build_day_causal_market_bundle(tensors, spread_table, d_i, morning_prior_by_code=None)

        def _pred_1a(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            feat = extract_arm1a_day_features_from_causal_bundle(data, cut_ns)
            return feat @ w_1a

        arm1a_receipts[d] = assert_causal_invariance(
            _pred_1a,
            bundle_1a,
            int(CLOCK_NS[IDX_0935]),
            time_col="available_at_ns",
            value_cols=("v0", "v1", "v2", "v3", "v4"),
        )

        # Arm 1B 同时检验 09:31（早于 09:35 SZSE344 可用时刻！）、09:35、10:35、13:50 四个跨时段截点
        synth_prior = np.linspace(-25.0, 25.0, len(tensors.codes), dtype=np.float64)
        bundle_1b, _ = build_day_causal_market_bundle(
            tensors,
            spread_table,
            d_i,
            morning_prior_by_code=synth_prior,
        )

        def _pred_1b(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            feat = extract_arm1b_slot_features_from_causal_bundle(data, cut_ns)
            return feat @ w_1b

        day_1b_checks: dict[str, Any] = {}
        for cut_lbl in ("09:31", "09:35", "10:35", "13:50"):
            cut_ns = int(CLOCK_NS[LABEL_TO_MIN_IDX[cut_lbl]])
            day_1b_checks[cut_lbl] = assert_causal_invariance(
                _pred_1b,
                bundle_1b,
                cut_ns,
                time_col="available_at_ns",
                value_cols=("v0", "v1", "v2", "v3", "v4"),
            )
        arm1b_receipts[d] = day_1b_checks

    proof = {
        "schema": "t0fp.wave1_xshe.causal_invariance_proof.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": max(pilot_days),
        "representative_days": list(pilot_days),
        "arm1a_0935_checks": arm1a_receipts,
        "arm1b_multiclock_checks": arm1b_receipts,
        "all_passed": True,
    }
    assert_zero_security_codes(proof)
    return proof


def _select_pilot_gate_days(full_days: Sequence[str]) -> tuple[str, ...]:
    """选取覆盖 3 个前置预热月 (2024-04..2024-06) + 3 个分层代表日 PILOT 的 16 个真实交易日做速度门与因果门禁。"""
    picked: set[str] = set(PILOT) | {"2024-07-01", "2024-07-15"}
    for ym in ("2024-04", "2024-05", "2024-06"):
        m_days = [d for d in full_days if d.startswith(ym)]
        step = max(1, len(m_days) // 4)
        picked.update(m_days[::step][:4])
    return tuple(d for d in full_days if d in picked)


def load_xshe_signed_market_tensors(
    request: Mapping[str, Any],
    scratch_dir: Path,
    *,
    catalog: DevSealedCatalog,
    pilot_only: bool = False,
) -> tuple[LoadedXsheMarketTensors, dict[str, float]]:
    """全程零 SQL (`database_queries == 0`) 经 `DevSealedCatalog` 读取深市开发期多源签名输入。"""
    from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT, source

    t_start = time.perf_counter()
    recipe = Recipe("XSHE")
    factors = _open_native_collection("XSHE", scratch_dir / "raw")
    full_days = calendar(factors.dates)
    days = _select_pilot_gate_days(full_days) if pilot_only else full_days
    for d in days:
        dev(d)
    oof_days = tuple(d for d in days if d >= OOF)

    with ThreadPoolExecutor(max_workers=8) as pool:
        raw_dfs = list(pool.map(factors.read_day, days))

    all_codes = tuple(sorted({str(c).zfill(6) for df in raw_dfs for c in df.code.tolist()}))
    if any(not c.startswith(("00", "30")) for c in all_codes):
        raise ValueError("深市 XSHE 股票池检测到非 00/300 代码")
    n_days, n_codes = len(days), len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    is_chinext = np.array([c.startswith("30") for c in all_codes], dtype=bool)

    szse344_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for d, df in zip(days, raw_dfs):
        c_idx = np.array([code_to_j[str(c).zfill(6)] for c in df.code.tolist()], dtype=np.int32)
        x_f32 = df[recipe.raw].to_numpy(dtype=np.float32)
        szse344_by_day[d] = (c_idx, x_f32)
    del raw_dfs

    # 1) DorisL1 日线参考（含 T-1 历史与当日开盘/涨跌停/成交量，严格 <= 2025-09-30）
    l1_man = json.loads(read_bytes({"path": str(L1_ROOT / "manifest.json"), "sha256": L1_MANIFEST_SHA}))
    l1_cols = [
        "date", "code", "market", "prev_close", "open", "close", "high", "low",
        "limit_up", "limit_down", "volume", "total_turnover", "circulation_a",
    ]
    l1_frames = []
    for rec in l1_man["files"]:
        if "2023-11" <= rec["month"] <= END[:7]:
            df = catalog.read_parquet(rec, columns=l1_cols).to_pandas()
            df["date_s"] = df["date"].astype(str).str[:10]
            df["code"] = df["code"].astype(str).str.zfill(6)
            df = df.loc[df["market"].eq("szse") & (df["date_s"] <= END) & df["code"].isin(code_to_j)]
            l1_frames.append(df)
    l1_all = pd.concat(l1_frames, ignore_index=True)
    del l1_frames
    hist_days = sorted(l1_all["date_s"].unique())
    h_len = len(hist_days)
    h_map = {d: i for i, d in enumerate(hist_days)}

    h_mat = {
        k: np.full((h_len, n_codes), np.nan, dtype=np.float64)
        for k in ("prev_close", "open", "close", "high", "low", "limit_up", "limit_down", "volume", "total_turnover", "circulation_a")
    }
    for dt, grp in l1_all.groupby("date_s"):
        hi = h_map[dt]
        idx = [code_to_j[c] for c in grp["code"]]
        for k in h_mat:
            h_mat[k][hi, idx] = pd.to_numeric(grp[k], errors="coerce").to_numpy(np.float64)
    del l1_all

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
    adj = adj_h[dev_hi] / base_sc[None, :]
    econ_close = econ_c_h[dev_hi] / base_sc[None, :]
    l1_open = h_mat["open"][dev_hi]
    l1_prev_close = h_mat["prev_close"][dev_hi]
    l1_limit_up = h_mat["limit_up"][dev_hi]
    l1_limit_down = h_mat["limit_down"][dev_hi]
    l1_volume = np.where(np.isfinite(h_mat["volume"][dev_hi]), h_mat["volume"][dev_hi], 0.0)
    lag_amount = np.vstack([to_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
    lag_mcap = np.vstack([mcap_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
    prev_1d = np.vstack([ret1_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
    prev_intra = np.vstack([intra_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_hi])
    prev_5d = np.empty((n_days, n_codes), dtype=np.float64)
    prev_5d_vol = np.empty((n_days, n_codes), dtype=np.float64)
    for t_i, hi in enumerate(dev_hi):
        w5 = ret1_h[max(0, hi - 5):hi]
        prev_5d[t_i] = w5.sum(axis=0) if len(w5) else 0.0
        prev_5d_vol[t_i] = w5.std(axis=0) if len(w5) > 1 else 0.0
    del h_mat, adj_h, econ_c_h, ret1_h, intra_h, to_h, mcap_h

    # 2) PIT 申万行业与指数成分池 (<= T-1)
    src_cfg = request["multi_sources"]
    ind_by_day = _load_pit_industries(
        days, Path(src_cfg["industry_root"]), src_cfg["industry_manifest_sha"], catalog=catalog
    )
    pool_by_day = _load_pit_pools(
        days, Path(src_cfg["components_root"]), src_cfg["components_sha"], src_cfg["prior_sets"], catalog=catalog
    )
    ind_vocab_list = sorted({ind_by_day[d].get(c, "UNKNOWN") for d in days for c in all_codes})
    ind_to_id = {name: idx for idx, name in enumerate(ind_vocab_list)}
    ind_code_idx = np.empty((n_days, n_codes), dtype=np.int32)
    pool_idx = np.empty((n_days, n_codes), dtype=np.int32)
    for t_i, d in enumerate(days):
        imap = ind_by_day[d]
        pmap = pool_by_day[d]
        ind_code_idx[t_i] = [ind_to_id[imap.get(c, "UNKNOWN")] for c in all_codes]
        pool_idx[t_i] = [POOL_TO_IDX.get(pmap.get(c, "other"), POOL_TO_IDX["other"]) for c in all_codes]

    # 3) IF/IC/IM 股指期货全天 1m 序列（严格走 DevSealedCatalog 已物理截断切片 + <=2025-09-30 日分片）
    fut_ret_1m, fut_ret_5m, fut_open_935, fut_settle_935 = _load_futures_intraday_1m(
        days,
        Path(src_cfg["futures_root"]),
        src_cfg["futures_manifest_sha"],
        catalog=catalog,
    )

    # 4) rq1m 股票 240 分钟线 + szse-full683 88 截点逐笔计数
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

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_load_intraday_day, enumerate(days)))
    t_intraday_done = time.perf_counter()

    mu20, sd20 = compute_sliding_prior20d_1m_stats(amt_1m)
    (
        next_s_day,
        next_s_clk,
        next_s_px,
        next_b_day,
        next_b_clk,
        next_b_px,
        term_mark,
    ) = precompute_f5_cross_day_tables(
        low_1m, high_1m, vol_1m, amt_1m, l1_limit_down, l1_limit_up, adj, econ_close
    )
    io_timings = {
        "fixed_meta_and_factors_seconds": t_meta_done - t_start,
        "intraday_bars_and_l2_seconds": t_intraday_done - t_meta_done,
        "post_tensor_prep_seconds": time.perf_counter() - t_intraday_done,
    }

    return (
        LoadedXsheMarketTensors(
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
            ind_code_idx=ind_code_idx,
            ind_vocab=tuple(ind_vocab_list),
            pool_idx=pool_idx,
            fut_ret_1m_bp=fut_ret_1m,
            fut_ret_5m_bp=fut_ret_5m,
            fut_open_ret_0935_bp=fut_open_935,
            fut_settle_ret_0935_bp=fut_settle_935,
            mu20_amt_1m=mu20,
            sd20_amt_1m=sd20,
            next_f5_sell_day=next_s_day,
            next_f5_sell_clk_ns=next_s_clk,
            next_f5_sell_vwap_adj=next_s_px,
            next_f5_buy_day=next_b_day,
            next_f5_buy_clk_ns=next_b_clk,
            next_f5_buy_vwap_adj=next_b_px,
            terminal_mark_adj=term_mark,
        ),
        io_timings,
    )


def _load_futures_intraday_1m(
    days: tuple[str, ...],
    fut_root: Path,
    fut_manifest_sha: str,
    *,
    catalog: DevSealedCatalog,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """经 `DevSealedCatalog` 只读截断切片读取 IF/IC/IM 全天 240 分钟收益率矩阵。"""
    d_df = catalog.read_sealed_slice(
        "futures_daily",
        columns=["rq_code", "date", "close", "settlement", "open_interest"],
    ).to_pandas()
    d_df["date_s"] = d_df["date"].astype(str).str[:10]
    d_df["symbol"] = d_df["rq_code"].astype(str).str.extract(r"^([A-Z]+)")[0]
    d_df = d_df.loc[d_df["symbol"].isin(["IF", "IC", "IM"])].sort_values(["rq_code", "date_s"])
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

    cov = catalog.read_sealed_slice(
        "futures_coverage",
        columns=["date", "symbol", "rank", "rq_code", "price_path"],
    ).to_pandas()
    cov["date_s"] = cov["date"].astype(str).str[:10]
    cov = cov.loc[cov["date_s"].isin(set(days)) & cov["symbol"].isin(["IF", "IC", "IM"])].copy()
    cov["prev_oi"] = [prev_oi_map.get((r.date_s, r.rq_code), -1.0) for r in cov.itertuples(index=False)]
    # 优先按严格事前 T-1 持仓量 (prev_oi) 选当日主力合约，无 T-1 记录时回退 rank==1
    cov = cov.sort_values(["date_s", "symbol", "prev_oi", "rank"], ascending=[True, True, False, True])
    chosen = cov.groupby(["date_s", "symbol"], as_index=False).first()

    man_raw = read_bytes({"path": str(fut_root / "TRANSFER_MANIFEST.json"), "sha256": fut_manifest_sha})
    files = {f["path"]: f for f in json.loads(man_raw)["files"]}

    by_day_spec: dict[str, list[tuple[int, str, str]]] = {}
    sym_to_i = {"IF": 0, "IC": 1, "IM": 2}
    for r in chosen.itertuples(index=False):
        by_day_spec.setdefault(r.date_s, []).append((sym_to_i[r.symbol], r.rq_code, r.price_path))

    n_days = len(days)
    ret_1m = np.zeros((n_days, 3, 240), dtype=np.float64)
    ret_5m = np.zeros((n_days, 3, 240), dtype=np.float64)
    open_ret_935 = np.zeros((n_days, 3), dtype=np.float64)
    settle_ret_935 = np.zeros((n_days, 3), dtype=np.float64)

    def _read_one_fut_day(t_and_d: tuple[int, str]) -> None:
        t_i, d = t_and_d
        dev(d)
        specs = by_day_spec.get(d, [])
        if not specs:
            return
        by_path: dict[str, list[tuple[int, str]]] = {}
        for s_i, rq_c, rel_p in specs:
            by_path.setdefault(rel_p, []).append((s_i, rq_c))
        for rel_p, items in by_path.items():
            rec = dict(files[rel_p], path=str(fut_root / rel_p))
            m_df = catalog.read_parquet(
                rec,
                columns=["rq_code", "timestamp", "open", "close"],
                partition_date=d,
            ).to_pandas()
            m_df["hm"] = pd.to_datetime(m_df["timestamp"]).dt.strftime("%H:%M")
            m_df = m_df.loc[m_df["hm"].isin(LABEL_TO_MIN_IDX)]
            for s_i, rq_c in items:
                sub = m_df.loc[m_df["rq_code"] == rq_c]
                if sub.empty:
                    continue
                m_pos = [LABEL_TO_MIN_IDX[hm] for hm in sub["hm"]]
                c_vec = np.full(240, np.nan, dtype=np.float64)
                o_vec = np.full(240, np.nan, dtype=np.float64)
                c_vec[m_pos] = pd.to_numeric(sub["close"], errors="coerce").to_numpy(np.float64)
                o_vec[m_pos] = pd.to_numeric(sub["open"], errors="coerce").to_numpy(np.float64)
                ref_settle = prev_settle_map.get((d, rq_c), float(o_vec[0]) if np.isfinite(o_vec[0]) else np.nan)
                if not (np.isfinite(ref_settle) and ref_settle > 0):
                    continue
                # 前向填充偶发空分钟，零未来插值
                last_p = ref_settle
                for m in range(240):
                    if np.isfinite(c_vec[m]) and c_vec[m] > 0:
                        last_p = c_vec[m]
                    else:
                        c_vec[m] = last_p
                op_day = float(o_vec[0]) if np.isfinite(o_vec[0]) and o_vec[0] > 0 else ref_settle
                prev_1 = np.r_[op_day, c_vec[:-1]]
                ret_1m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_1, 1e-6) - 1.0)
                prev_5 = np.r_[np.full(5, op_day), c_vec[:-5]]
                ret_5m[t_i, s_i] = 1e4 * (c_vec / np.maximum(prev_5, 1e-6) - 1.0)
                open_ret_935[t_i, s_i] = 1e4 * (c_vec[IDX_0935] / max(op_day, 1e-6) - 1.0)
                settle_ret_935[t_i, s_i] = 1e4 * (c_vec[IDX_0935] / max(ref_settle, 1e-6) - 1.0)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_read_one_fut_day, enumerate(days)))

    return ret_1m, ret_5m, open_ret_935, settle_ret_935


def _build_events_for_horizon(
    *,
    tensors: LoadedXsheMarketTensors,
    oof_set: set[str],
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    m_in_arr: np.ndarray,
    m_out_arr: np.ndarray,
    qf: Mapping[str, np.ndarray],
    net_edge_buy: np.ndarray,
    net_edge_sell: np.ndarray,
) -> list[SignalEvent]:
    """将满足因果 PAVA 预期净边际 > 0 的折外样本封装为冻结内核 `SignalEvent` 列表。"""
    days_arr = tensors.days
    codes_arr = tensors.codes
    oof_row_mask = np.array([days_arr[d_i] in oof_set for d_i in day_idx], dtype=bool)

    trig_buy = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_buy) & (net_edge_buy > 0.0))
    trig_sell = np.flatnonzero(oof_row_mask & np.isfinite(net_edge_sell) & (net_edge_sell > 0.0))

    union_rows = np.unique(np.r_[trig_buy, trig_sell])
    liq_map: dict[int, float] = {}
    if len(union_rows):
        liq_vals = compute_prior_20d_3m_turnover_median_for_events(
            tensors.amt_1m,
            tensors.lag_amount,
            day_idx[union_rows],
            code_idx[union_rows],
            m_in_arr[union_rows],
        )
        liq_map = {int(r_i): float(val) for r_i, val in zip(union_rows, liq_vals)}

    events: list[SignalEvent] = []
    for side, trig_rows, score_arr in (
        ("buy", trig_buy, net_edge_buy),
        ("sell", trig_sell, net_edge_sell),
    ):
        is_buy = side == "buy"
        for r_i in trig_rows:
            ri = int(r_i)
            d_i = int(day_idx[ri])
            c_i = int(code_idx[ri])
            m_in = int(m_in_arr[ri])
            m_out = int(m_out_arr[ri])
            dec_ns = int(CLOCK_NS[m_in])
            exec_end_ns = int(CLOCK_NS[m_in + 1])
            exit_ns = int(CLOCK_NS[m_out])
            b_str = "300" if tensors.is_chinext[c_i] else "00"

            f5_d_raw = qf["f5_buy_date"][ri] if is_buy else qf["f5_sell_date"][ri]
            f5_px = float(qf["f5_buy_px"][ri] if is_buy else qf["f5_sell_px"][ri])
            f5_clk = int(qf["f5_buy_clk"][ri] if is_buy else qf["f5_sell_clk"][ri])

            events.append(
                SignalEvent(
                    date=days_arr[d_i],
                    code=codes_arr[c_i],
                    side=side,
                    score=float(score_arr[ri]),
                    max_feature_available_at_ns=dec_ns,
                    decision_at_ns=dec_ns,
                    exec_window_start_ns=dec_ns + 1,
                    exec_window_end_ns=exec_end_ns,
                    exit_decision_at_ns=exit_ns,
                    pre_bid1=float(qf["pre_bid1"][ri]),
                    pre_ask1=float(qf["pre_ask1"][ri]),
                    prior_20d_3m_turnover_median_rmb=liq_map[ri],
                    pre_halted=bool(qf["halted"][ri]),
                    board=b_str,
                    entry_1m_vwap=float(qf["entry_1m_vwap"][ri]),
                    entry_1m_volume=float(qf["entry_1m_volume"][ri]),
                    entry_1m_locked=bool(qf["entry_1m_locked_buy"][ri] if is_buy else qf["entry_1m_locked_sell"][ri]),
                    exit_1m_vwap=float(qf["exit_1m_vwap"][ri]),
                    exit_1m_volume=float(qf["exit_1m_volume"][ri]),
                    exit_1m_locked=bool(qf["exit_1m_locked_buy_pos"][ri] if is_buy else qf["exit_1m_locked_sell_pos"][ri]),
                    exit_bid1=float(qf["exit_bid1"][ri]),
                    exit_ask1=float(qf["exit_ask1"][ri]),
                    exit_halted=bool(qf["halted"][ri]),
                    adj_ratio=1.0,
                    f5_exit_price=f5_px,
                    f5_exit_date=str(f5_d_raw),
                    f5_exit_clock_ns=f5_clk,
                    delisted=False,
                    terminal_mark_price=float(qf["terminal_mark_px"][ri]),
                )
            )
    return events


def _evaluate_arm_bundle(
    events: Sequence[SignalEvent],
    *,
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    through_date: str,
    include_session_slices: bool = False,
    wakeup_event_keys: set[tuple[str, str, int, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, DualAnchorReport]]:
    """对单持有期触发事件集执行双仓位模式 (`stage2_unit` + `stage3_100k_compromise`) 及分板×分侧×分时段完整评估。"""
    raw_reports: dict[str, DualAnchorReport] = {}
    out: dict[str, Any] = {}

    for mode in ("stage2_unit", "stage3_100k_compromise"):
        rep = evaluate_dual_anchor(
            events,
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=mode,
            through_date=through_date,
        )
        raw_reports[mode] = rep
        out[mode] = rep.to_dict()

    for b in XSHE_BOARDS:
        b_ev = [e for e in events if infer_board(e.code, e.board) == b]
        for mode in ("stage2_unit", "stage3_100k_compromise"):
            raw_reports[f"board_{b}_{mode}"] = evaluate_dual_anchor(
                b_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date
            )

    for s in SIDES:
        s_ev = [e for e in events if e.side == s]
        for mode in ("stage2_unit", "stage3_100k_compromise"):
            raw_reports[f"side_{s}_{mode}"] = evaluate_dual_anchor(
                s_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode=mode, through_date=through_date
            )

    cells_out: dict[str, Any] = {}
    for b in XSHE_BOARDS:
        for s in SIDES:
            cell_key = f"{b}_{s}"
            sub_ev = [e for e in events if infer_board(e.code, e.board) == b and e.side == s]
            r_u = evaluate_dual_anchor(
                sub_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage2_unit", through_date=through_date
            )
            r_c = evaluate_dual_anchor(
                sub_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage3_100k_compromise", through_date=through_date
            )
            raw_reports[f"cell_{cell_key}_stage2_unit"] = r_u
            raw_reports[f"cell_{cell_key}_stage3_100k_compromise"] = r_c
            cells_out[cell_key] = {
                "stage2_unit": r_u.to_dict(),
                "stage3_100k_compromise": r_c.to_dict(),
            }
    out["board_x_side_cells"] = cells_out

    if include_session_slices:
        t_0945 = int(CLOCK_NS[LABEL_TO_MIN_IDX["09:45"]])
        t_1130 = int(CLOCK_NS[LABEL_TO_MIN_IDX["11:30"]])
        w_keys = wakeup_event_keys or set()
        slice_defs = {
            "am_open_0931_0945": [e for e in events if e.decision_at_ns <= t_0945],
            "am_mid_0955_1120": [e for e in events if t_0945 < e.decision_at_ns < t_1130],
            "pm_1305_1435": [e for e in events if e.decision_at_ns >= int(CLOCK_NS[IDX_1301])],
            "grid_16_only": [e for e in events if (e.date, e.code, int(e.decision_at_ns), e.side) not in w_keys],
            "wakeup_only": [e for e in events if (e.date, e.code, int(e.decision_at_ns), e.side) in w_keys],
        }
        slices_out: dict[str, Any] = {}
        for sl_name, sl_ev in slice_defs.items():
            ru = evaluate_dual_anchor(
                sl_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage2_unit", through_date=through_date
            )
            rc = evaluate_dual_anchor(
                sl_ev, oof_dates=oof_dates, book_depth=book_depth, position_mode="stage3_100k_compromise", through_date=through_date
            )
            raw_reports[f"slice_{sl_name}_stage2_unit"] = ru
            raw_reports[f"slice_{sl_name}_stage3_100k_compromise"] = rc
            slices_out[sl_name] = {
                "stage2_unit": ru.to_dict(),
                "stage3_100k_compromise": rc.to_dict(),
            }
        out["session_and_trigger_slices"] = slices_out

    return out, raw_reports


def run_arm1a_clean_0935_baseline(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    book_depth: BookDepthTable,
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    *,
    min_warmup_blocks: int = 1,
) -> tuple[dict[str, Any], dict[str, dict[str, DualAnchorReport]], dict[tuple[str, str], np.ndarray]]:
    """运行对照臂 Arm 1A（深市 09:35 单截点零前视干净基线）：
    返回 `(arm1a_json_doc, raw_reports_by_horizon, oof_prior_matrix_by_horizon_side)`，
    其中 `oof_prior_matrix_by_horizon_side[(h, side)]` 形状为 `(n_days, n_codes)`，严格由 `< month` 历史训练产出，
    供 Arm 1B 在 `>= 09:35` 时段作零样本内泄漏的时间衰减早盘先验输入。
    """
    through_date = max(tensors.days)
    oof_dates = tensors.oof_days
    oof_set = set(oof_dates)
    n_days, n_codes = len(tensors.days), len(tensors.codes)

    day_i_list: list[np.ndarray] = []
    code_j_list: list[np.ndarray] = []
    x_parts: list[np.ndarray] = []

    for d_i, d_str in enumerate(tensors.days):
        c_sub, sz_raw = tensors.szse344_by_day[d_str]
        is_cx = tensors.is_chinext[c_sub]
        p_pool = tensors.pool_idx[d_i, c_sub]
        hs_935 = spread_table.lookup_minute_vec(is_cx, p_pool, IDX_0935)

        if d_i == 0:
            p20_5m = np.maximum(0.0, tensors.lag_amount[0, c_sub]) * (5.0 / 240.0)
        else:
            lo_d = max(0, d_i - 20)
            p20_5m = np.mean(
                np.sum(np.maximum(np.nan_to_num(tensors.amt_1m[lo_d:d_i][:, c_sub, :5], nan=0.0), 0.0), axis=2),
                axis=0,
            )

        # 入场可成交事前筛选（仅依赖 <=09:35:00 分钟价与涨跌停/停牌状态）
        p_in = tensors.close_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        v_in = tensors.vol_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        l_in = tensors.low_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        h_in = tensors.high_1m[d_i, c_sub, IDX_0935].astype(np.float64)
        halted = (tensors.l1_volume[d_i, c_sub] <= 0.0) | (~np.isfinite(p_in)) | (p_in <= 0.0)
        _, _, b_ok, a_ok = build_causal_quote_pair(
            p_in,
            v_in,
            l_in,
            h_in,
            tensors.l1_limit_down[d_i, c_sub],
            tensors.l1_limit_up[d_i, c_sub],
            hs_935,
            halted,
        )
        elig = b_ok & a_ok
        if not np.any(elig):
            continue

        aux = _compute_arm1a_aux_matrix(
            c_open5=tensors.close_1m[d_i, c_sub, :5].astype(np.float64),
            l_open5=tensors.low_1m[d_i, c_sub, :5].astype(np.float64),
            h_open5=tensors.high_1m[d_i, c_sub, :5].astype(np.float64),
            vol_open5=tensors.vol_1m[d_i, c_sub, :5].astype(np.float64),
            amt_open5=tensors.amt_1m[d_i, c_sub, :5].astype(np.float64),
            l2_open6=tensors.l2_inc[d_i, c_sub, :6, :].astype(np.float64),
            l1_open=tensors.l1_open[d_i, c_sub],
            l1_prev_c=tensors.l1_prev_close[d_i, c_sub],
            lim_up=tensors.l1_limit_up[d_i, c_sub],
            lim_dn=tensors.l1_limit_down[d_i, c_sub],
            lag_amt=tensors.lag_amount[d_i, c_sub],
            lag_mcap=tensors.lag_mcap[d_i, c_sub],
            p20_open5m=p20_5m,
            prev_1d=tensors.prev_1d_ret_bp[d_i, c_sub],
            prev_5d=tensors.prev_5d_ret_bp[d_i, c_sub],
            prev_5d_vol=tensors.prev_5d_vol_bp[d_i, c_sub],
            prev_intra=tensors.prev_intraday_bp[d_i, c_sub],
            ind_codes=tensors.ind_code_idx[d_i, c_sub],
            pool_idx=p_pool,
            fut_open_ret_0935=tensors.fut_open_ret_0935_bp[d_i],
            fut_settle_ret_0935=tensors.fut_settle_ret_0935_bp[d_i],
            prior_half_spread_0935=hs_935,
        )
        c_keep = c_sub[elig]
        x_day = np.hstack((
            np.nan_to_num(sz_raw[elig], nan=0.0, posinf=0.0, neginf=0.0),
            aux[elig].astype(np.float32),
        ))
        day_i_list.append(np.full(len(c_keep), d_i, dtype=np.int32))
        code_j_list.append(c_keep)
        x_parts.append(x_day)

    all_day_i = np.concatenate(day_i_list)
    all_code_j = np.concatenate(code_j_list)
    all_x = np.vstack(x_parts)
    del day_i_list, code_j_list, x_parts

    n_total = len(all_day_i)
    all_dates = np.array([tensors.days[i] for i in all_day_i], dtype=str)
    all_m_in = np.full(n_total, IDX_0935, dtype=np.int32)
    all_ind_str = np.array([tensors.ind_vocab[tensors.ind_code_idx[d_i, c_j]] for d_i, c_j in zip(all_day_i, all_code_j)], dtype=object)
    all_log_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[all_day_i, all_code_j], 0.0))
    all_slot_keys = np.full(n_total, "09:35", dtype=object)
    all_is_cx = tensors.is_chinext[all_code_j]

    # 对 5 个持有期分别计算结算参数与纯净标签
    qf_by_h: dict[str, dict[str, np.ndarray]] = {}
    for h_key in HORIZON_KEYS:
        m_out_val = exit_minute_for_horizon(IDX_0935, h_key)
        m_out_arr = np.full(n_total, m_out_val, dtype=np.int32)
        qf_by_h[h_key] = resolve_exit_and_f5_vectors(
            tensors, spread_table, all_day_i, all_code_j, all_m_in, m_out_arr
        )

    # 分板块 (00 vs 300) × 分侧 (buy vs sell) 独立训练与因果在线 PAVA 校准
    net_edge_by_h_side = {
        (h_key, s): np.full(n_total, np.nan, dtype=np.float64)
        for h_key in HORIZON_KEYS
        for s in SIDES
    }
    raw_pred_by_h_side = {
        (h_key, s): np.full(n_total, np.nan, dtype=np.float64)
        for h_key in HORIZON_KEYS
        for s in SIDES
    }
    clean_res_by_h_side = {
        (h_key, s): np.zeros(n_total, dtype=np.float64)
        for h_key in HORIZON_KEYS
        for s in SIDES
    }

    for b_str, b_mask in (("00", ~all_is_cx), ("300", all_is_cx)):
        b_rows = np.flatnonzero(b_mask)
        if not len(b_rows):
            continue
        targets_b: dict[str, CleanLabelResult] = {}
        for h_key in HORIZON_KEYS:
            qf = qf_by_h[h_key]
            for s in SIDES:
                is_buy = s == "buy"
                lbl = compute_clean_label(
                    dates=all_dates[b_rows],
                    entry_bid1=qf["pre_bid1"][b_rows],
                    entry_ask1=qf["pre_ask1"][b_rows],
                    exit_bid1=qf["exit_bid1"][b_rows],
                    exit_ask1=qf["exit_ask1"][b_rows],
                    exit_bid_ok=qf["exit_bid_ok"][b_rows],
                    exit_ask_ok=qf["exit_ask_ok"][b_rows],
                    side=s,
                    slot_keys=all_slot_keys[b_rows],
                    industry_codes=all_ind_str[b_rows],
                    log_mcap=all_log_mcap[b_rows],
                    adj_ratio=np.ones(len(b_rows), dtype=np.float64),
                    f5_settlement_prices=(qf["f5_buy_px"] if is_buy else qf["f5_sell_px"])[b_rows],
                    f5_maturity_dates=(qf["f5_buy_date"] if is_buy else qf["f5_sell_date"])[b_rows],
                    terminal_mark_prices=qf["terminal_mark_px"][b_rows],
                    through_date=through_date,
                )
                t_name = f"{h_key}__{s}"
                targets_b[t_name] = lbl
                clean_res_by_h_side[(h_key, s)][b_rows] = lbl.residual_bp

        preds_b, _ = fit_monthly_expanding_oof(
            all_dates[b_rows],
            all_x[b_rows],
            targets_b,
            lgb_params,
            lgb_rounds,
            min_warmup_blocks=min_warmup_blocks,
        )
        for h_key in HORIZON_KEYS:
            hs_prior = qf_by_h[h_key]["prior_half_spread_bp"][b_rows]
            for s in SIDES:
                t_name = f"{h_key}__{s}"
                lbl = targets_b[t_name]
                raw_s = preds_b[t_name]
                _, net_edge = calibrate_online_pava_and_net_edge(
                    all_dates[b_rows],
                    lbl.maturity_dates,
                    raw_s,
                    lbl.residual_bp,
                    hs_prior,
                )
                raw_pred_by_h_side[(h_key, s)][b_rows] = raw_s
                net_edge_by_h_side[(h_key, s)][b_rows] = net_edge

    # 导出严格因果折外早盘先验矩阵 (n_days, n_codes) 供 Arm 1B >=09:35 衰减使用
    prior_matrices: dict[tuple[str, str], np.ndarray] = {}
    for key, vec in raw_pred_by_h_side.items():
        mat = np.zeros((n_days, n_codes), dtype=np.float64)
        valid_v = np.isfinite(vec)
        mat[all_day_i[valid_v], all_code_j[valid_v]] = vec[valid_v]
        prior_matrices[key] = mat

    horizons_doc: dict[str, Any] = {}
    raw_reports_by_h: dict[str, dict[str, DualAnchorReport]] = {}

    for h_key in HORIZON_KEYS:
        m_out_val = exit_minute_for_horizon(IDX_0935, h_key)
        events_h = _build_events_for_horizon(
            tensors=tensors,
            oof_set=oof_set,
            day_idx=all_day_i,
            code_idx=all_code_j,
            m_in_arr=all_m_in,
            m_out_arr=np.full(n_total, m_out_val, dtype=np.int32),
            qf=qf_by_h[h_key],
            net_edge_buy=net_edge_by_h_side[(h_key, "buy")],
            net_edge_sell=net_edge_by_h_side[(h_key, "sell")],
        )
        h_eval, h_raw = _evaluate_arm_bundle(
            events_h,
            oof_dates=oof_dates,
            book_depth=book_depth,
            through_date=through_date,
            include_session_slices=False,
        )
        ic_cells: dict[str, Any] = {}
        for b_str, b_mask in (("00", ~all_is_cx), ("300", all_is_cx)):
            b_rows = np.flatnonzero(b_mask)
            for s in SIDES:
                ic_cells[f"{b_str}_{s}"] = compute_oof_daily_rank_ic_hac(
                    all_dates[b_rows],
                    oof_dates,
                    raw_pred_by_h_side[(h_key, s)][b_rows],
                    clean_res_by_h_side[(h_key, s)][b_rows],
                )
        h_eval["horizon_label"] = ARM1A_HORIZON_DISPLAY[h_key]
        h_eval["oof_cross_sectional_rank_ic"] = ic_cells
        horizons_doc[h_key] = h_eval
        raw_reports_by_h[h_key] = h_raw

    doc = {
        "schema": "t0fp.wave1_xshe.arm1a_baseline.v1",
        "arm_id": "arm1a_xshe_0935_clean_baseline",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "decision_cutoff": "09:35",
        "candidate_rows_dev": int(n_total),
        "candidate_rows_oof": int(np.sum(all_dates >= OOF)),
        "lookahead_elimination_contract": {
            "windows_parquet_0935_0936_features_used": False,
            "windows_parquet_0935_0936_quotes_used": False,
            "bar_0936_post_decision_neutral_vwap_only": True,
            "max_feature_available_at_le_09_35_00": True,
            "pre_decision_spread_source": "stage0_425d_book_json_board_x_pool_x_cutoff",
        },
        "feature_summary": {
            "unrotated_szse344_count": 344,
            "causal_aux_feature_count": len(ARM1A_AUX_FEATURES),
            "total_feature_count": 344 + len(ARM1A_AUX_FEATURES),
            "causal_aux_feature_names": list(ARM1A_AUX_FEATURES),
        },
        "horizons": horizons_doc,
    }
    assert_zero_security_codes(doc)
    return doc, raw_reports_by_h, prior_matrices


def run_arm1b_fullday_multiclock_wakeup(
    tensors: LoadedXsheMarketTensors,
    spread_table: Stage0HalfSpreadTable,
    book_depth: BookDepthTable,
    arm1a_priors: Mapping[tuple[str, str], np.ndarray],
    lgb_params: Mapping[str, Any],
    lgb_rounds: int,
    *,
    min_warmup_blocks: int = 2,
    clean_label_executor: ProcessPoolExecutor | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, DualAnchorReport]]]:
    """运行实验臂 Arm 1B（深市全天 16 截点 + 单股事前异常唤醒多源异构模型）。

    分板块 (`00` 主板 vs `300` 创业板) 逐板构建并训练后释放特征矩阵，将内存峰值严格控制在 25 GiB 以内。
    """
    through_date = max(tensors.days)
    oof_dates = tensors.oof_days
    oof_set = set(oof_dates)
    n_days = len(tensors.days)

    # 使用 Arm 1A 主持有期双侧先验净差 (buy - sell) 作为统一的 >=09:35 早盘截面方向先验（<09:35 物理置 0）
    morning_prior_net = 0.5 * (
        arm1a_priors[(PRIMARY_LEDGER_HORIZON, "buy")] - arm1a_priors[(PRIMARY_LEDGER_HORIZON, "sell")]
    )

    # 允许决策分钟：上午 09:31..11:20 (0..109) ∪ 下午 13:01..14:35 (120..214)
    allowed_minutes = (*range(IDX_0931, IDX_1120 + 1), *range(IDX_1301, IDX_1435 + 1))

    events_by_h: dict[str, list[SignalEvent]] = {h: [] for h in HORIZON_KEYS}
    wakeup_keys_by_h: dict[str, set[tuple[str, str, int, str]]] = {h: set() for h in HORIZON_KEYS}
    ic_by_h: dict[str, dict[str, Any]] = {h: {} for h in HORIZON_KEYS}
    gain_share_primary: dict[str, dict[str, float]] = {}

    row_stats = {
        "00": {"dev_grid_16": 0, "dev_wakeup": 0, "oof_grid_16": 0, "oof_wakeup": 0},
        "300": {"dev_grid_16": 0, "dev_wakeup": 0, "oof_grid_16": 0, "oof_wakeup": 0},
    }

    for b_str, want_cx in (("00", False), ("300", True)):
        day_parts: list[np.ndarray] = []
        code_parts: list[np.ndarray] = []
        min_parts: list[np.ndarray] = []
        wake_parts: list[np.ndarray] = []
        x_parts: list[np.ndarray] = []

        for d_i, d_str in enumerate(tensors.days):
            c_sub, _ = tensors.szse344_by_day[d_str]
            if not len(c_sub):
                continue
            is_cx = tensors.is_chinext[c_sub]
            p_pool = tensors.pool_idx[d_i, c_sub]
            board_mask_sub = is_cx if want_cx else (~is_cx)
            if not np.any(board_mask_sub):
                continue

            l1_op = tensors.l1_open[d_i, c_sub]
            l1_pc = tensors.l1_prev_close[d_i, c_sub]
            lu = tensors.l1_limit_up[d_i, c_sub]
            ld = tensors.l1_limit_down[d_i, c_sub]
            l1_vol = tensors.l1_volume[d_i, c_sub]
            lag_a = tensors.lag_amount[d_i, c_sub]
            lag_m = tensors.lag_mcap[d_i, c_sub]
            p1 = tensors.prev_1d_ret_bp[d_i, c_sub]
            p5 = tensors.prev_5d_ret_bp[d_i, c_sub]
            p5v = tensors.prev_5d_vol_bp[d_i, c_sub]
            ind_c = tensors.ind_code_idx[d_i, c_sub]
            pr_0935 = morning_prior_net[d_i, c_sub]

            c_day = tensors.close_1m[d_i, c_sub].astype(np.float64)
            l_day = tensors.low_1m[d_i, c_sub].astype(np.float64)
            h_day = tensors.high_1m[d_i, c_sub].astype(np.float64)
            v_day = tensors.vol_1m[d_i, c_sub].astype(np.float64)
            a_day = tensors.amt_1m[d_i, c_sub].astype(np.float64)
            l2_day = tensors.l2_inc[d_i, c_sub].astype(np.float64)
            mu20_day = tensors.mu20_amt_1m[d_i, c_sub].astype(np.float64)
            sd20_day = tensors.sd20_amt_1m[d_i, c_sub].astype(np.float64)

            for m_in in allowed_minutes:
                is_grid = m_in in GRID_16_SET
                if not is_grid:
                    # 快速预筛：非 16 网格分钟仅当目标板块至少有 1 只股票满足事前唤醒阈值时才计算全截面行业残差
                    v_b = v_day[board_mask_sub, m_in]
                    a_b = a_day[board_mask_sub, m_in]
                    mu_b = mu20_day[board_mask_sub, m_in]
                    sd_b = sd20_day[board_mask_sub, m_in]
                    p_b = c_day[board_mask_sub, m_in]
                    prev_b = l1_op[board_mask_sub] if m_in == 0 else c_day[board_mask_sub, m_in - 1]
                    prev_b = np.where(np.isfinite(prev_b) & (prev_b > 0), prev_b, np.maximum(p_b, 1e-6))
                    r1_b = np.where(np.isfinite(p_b) & (p_b > 0), 1e4 * (p_b / np.maximum(prev_b, 1e-6) - 1.0), 0.0)
                    z_b = np.where(sd_b > 1.0, (a_b - np.maximum(mu_b, 0.0)) / np.where(sd_b > 1.0, sd_b, 1.0), 0.0)
                    has_any = np.any((v_b > 0.0) & ((z_b > WAKEUP_Z_THRESHOLD) | (np.abs(r1_b) > WAKEUP_ABS_RET_BP_THRESHOLD)))
                    if not has_any:
                        continue

                hs_slot = spread_table.lookup_minute_vec(is_cx, p_pool, m_in)
                halted = (l1_vol <= 0.0) | (~np.isfinite(c_day[:, m_in])) | (c_day[:, m_in] <= 0.0)
                _, _, b_ok, a_ok = build_causal_quote_pair(
                    c_day[:, m_in], v_day[:, m_in], l_day[:, m_in], h_day[:, m_in], ld, lu, hs_slot, halted
                )
                elig = board_mask_sub & b_ok & a_ok
                if not np.any(elig):
                    continue

                k_l2 = int(MINUTE_TO_L2_IDX[m_in])
                feat_full = _compute_arm1b_slot_matrix(
                    m_in=m_in,
                    c_prefix=c_day[:, :m_in + 1],
                    l_t=l_day[:, m_in],
                    h_t=h_day[:, m_in],
                    vol_t=v_day[:, m_in],
                    amt_prefix=a_day[:, :m_in + 1],
                    l2_prefix=l2_day[:, :k_l2 + 1, :],
                    l1_open=l1_op,
                    l1_prev_c=l1_pc,
                    lim_up=lu,
                    lim_dn=ld,
                    lag_amt=lag_a,
                    lag_mcap=lag_m,
                    prev_1d=p1,
                    prev_5d=p5,
                    prev_5d_vol=p5v,
                    ind_codes=ind_c,
                    pool_idx=p_pool,
                    is_chinext=is_cx.astype(np.float64),
                    mu20_slot=mu20_day[:, m_in],
                    sd20_slot=sd20_day[:, m_in],
                    fut_ret_1m=tensors.fut_ret_1m_bp[d_i, :, m_in],
                    fut_ret_5m=tensors.fut_ret_5m_bp[d_i, :, m_in],
                    morning_prior_0935=pr_0935,
                    prior_half_spread_slot=hs_slot,
                )
                if is_grid:
                    sel = elig
                else:
                    sel = elig & (feat_full[:, 30] > 0.5)
                if not np.any(sel):
                    continue

                c_keep = c_sub[sel]
                n_k = len(c_keep)
                day_parts.append(np.full(n_k, d_i, dtype=np.int32))
                code_parts.append(c_keep)
                min_parts.append(np.full(n_k, m_in, dtype=np.int32))
                wake_parts.append(np.full(n_k, not is_grid, dtype=bool))
                x_parts.append(feat_full[sel].astype(np.float32))

        b_day_i = np.concatenate(day_parts)
        b_code_j = np.concatenate(code_parts)
        b_m_in = np.concatenate(min_parts)
        b_is_wake = np.concatenate(wake_parts)
        b_x = np.vstack(x_parts)
        del day_parts, code_parts, min_parts, wake_parts, x_parts

        b_dates = np.array([tensors.days[i] for i in b_day_i], dtype=str)
        b_oof_mask = b_dates >= OOF
        row_stats[b_str]["dev_grid_16"] = int(np.sum(~b_is_wake))
        row_stats[b_str]["dev_wakeup"] = int(np.sum(b_is_wake))
        row_stats[b_str]["oof_grid_16"] = int(np.sum((~b_is_wake) & b_oof_mask))
        row_stats[b_str]["oof_wakeup"] = int(np.sum(b_is_wake & b_oof_mask))

        b_slot_keys = np.array([nearest_grid_slot_key(int(m)) for m in b_m_in], dtype=object)
        b_ind_str = np.array(
            [tensors.ind_vocab[tensors.ind_code_idx[d_i, c_j]] for d_i, c_j in zip(b_day_i, b_code_j)],
            dtype=object,
        )
        b_log_mcap = np.log10(1.0 + np.maximum(tensors.lag_mcap[b_day_i, b_code_j], 0.0))

        qf_by_h: dict[str, dict[str, np.ndarray]] = {}
        m_out_by_h: dict[str, np.ndarray] = {}
        targets_b: dict[str, CleanLabelResult] = {}

        for h_key in HORIZON_KEYS:
            m_out_vec = np.array([exit_minute_for_horizon(int(m), h_key) for m in b_m_in], dtype=np.int32)
            m_out_by_h[h_key] = m_out_vec
            qf = resolve_exit_and_f5_vectors(tensors, spread_table, b_day_i, b_code_j, b_m_in, m_out_vec)
            qf_by_h[h_key] = qf
            for s in SIDES:
                is_buy = s == "buy"
                targets_b[f"{h_key}__{s}"] = compute_clean_label_by_slot(
                    dates=b_dates,
                    entry_bid1=qf["pre_bid1"],
                    entry_ask1=qf["pre_ask1"],
                    exit_bid1=qf["exit_bid1"],
                    exit_ask1=qf["exit_ask1"],
                    exit_bid_ok=qf["exit_bid_ok"],
                    exit_ask_ok=qf["exit_ask_ok"],
                    side=s,
                    slot_keys=b_slot_keys,
                    industry_codes=b_ind_str,
                    log_mcap=b_log_mcap,
                    adj_ratio=np.ones(len(b_dates), dtype=np.float64),
                    f5_settlement_prices=(qf["f5_buy_px"] if is_buy else qf["f5_sell_px"]),
                    f5_maturity_dates=(qf["f5_buy_date"] if is_buy else qf["f5_sell_date"]),
                    terminal_mark_prices=qf["terminal_mark_px"],
                    through_date=through_date,
                    executor=clean_label_executor,
                )

        preds_b, gains_b = fit_monthly_expanding_oof(
            b_dates,
            b_x,
            targets_b,
            lgb_params,
            lgb_rounds,
            min_warmup_blocks=min_warmup_blocks,
        )

        for s in SIDES:
            g_vec = gains_b[f"{PRIMARY_LEDGER_HORIZON}__{s}"]
            g_tot = float(np.sum(g_vec))
            gain_share_primary[f"{b_str}_{s}"] = {
                fname: float(val / g_tot) if g_tot > 0 else 0.0
                for fname, val in zip(ARM1B_FEATURES, g_vec)
            }

        for h_key in HORIZON_KEYS:
            qf = qf_by_h[h_key]
            hs_prior = qf["prior_half_spread_bp"]
            net_edges_s: dict[str, np.ndarray] = {}
            for s in SIDES:
                t_name = f"{h_key}__{s}"
                lbl = targets_b[t_name]
                raw_s = preds_b[t_name]
                _, net_e = calibrate_online_pava_and_net_edge(
                    b_dates,
                    lbl.maturity_dates,
                    raw_s,
                    lbl.residual_bp,
                    hs_prior,
                )
                net_edges_s[s] = net_e
                ic_by_h[h_key][f"{b_str}_{s}"] = compute_oof_daily_rank_ic_hac(
                    b_dates, oof_dates, raw_s, lbl.residual_bp
                )

            ev_b_h = _build_events_for_horizon(
                tensors=tensors,
                oof_set=oof_set,
                day_idx=b_day_i,
                code_idx=b_code_j,
                m_in_arr=b_m_in,
                m_out_arr=m_out_by_h[h_key],
                qf=qf,
                net_edge_buy=net_edges_s["buy"],
                net_edge_sell=net_edges_s["sell"],
            )
            # 记录由异常唤醒产生的触发事件键，用于 16 网格 vs 唤醒增量归因
            wake_rows = np.flatnonzero(b_is_wake & b_oof_mask)
            wake_lookup = {
                (tensors.days[int(b_day_i[r])], tensors.codes[int(b_code_j[r])], int(CLOCK_NS[int(b_m_in[r])]))
                for r in wake_rows
            }
            for e in ev_b_h:
                if (e.date, e.code, int(e.decision_at_ns)) in wake_lookup:
                    wakeup_keys_by_h[h_key].add((e.date, e.code, int(e.decision_at_ns), e.side))
            events_by_h[h_key].extend(ev_b_h)

        del b_x, targets_b, preds_b, qf_by_h

    horizons_doc: dict[str, Any] = {}
    raw_reports_by_h: dict[str, dict[str, DualAnchorReport]] = {}
    for h_key in HORIZON_KEYS:
        h_eval, h_raw = _evaluate_arm_bundle(
            events_by_h[h_key],
            oof_dates=oof_dates,
            book_depth=book_depth,
            through_date=through_date,
            include_session_slices=True,
            wakeup_event_keys=wakeup_keys_by_h[h_key],
        )
        h_eval["horizon_label"] = ARM1B_HORIZON_DISPLAY[h_key]
        h_eval["oof_cross_sectional_rank_ic"] = ic_by_h[h_key]
        horizons_doc[h_key] = h_eval
        raw_reports_by_h[h_key] = h_raw

    doc = {
        "schema": "t0fp.wave1_xshe.arm1b_fullday.v1",
        "arm_id": "arm1b_xshe_fullday_16cutoffs_plus_wakeup",
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "boards": list(XSHE_BOARDS),
        "max_date": through_date,
        "dev_days": n_days,
        "oof_days": len(oof_dates),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "decision_grid_and_wakeup_summary": {
            "grid_cutoffs": list(GRID_16_LABELS),
            "wakeup_z_threshold": WAKEUP_Z_THRESHOLD,
            "wakeup_abs_ret_bp_threshold": WAKEUP_ABS_RET_BP_THRESHOLD,
            "morning_prior_decay_tau_minutes": MORNING_PRIOR_DECAY_TAU_MIN,
            "candidate_rows_by_board": row_stats,
        },
        "feature_summary": {
            "feature_count": len(ARM1B_FEATURES),
            "feature_names": list(ARM1B_FEATURES),
            "primary_horizon_gain_importance": gain_share_primary,
        },
        "horizons": horizons_doc,
    }
    assert_zero_security_codes(doc)
    return doc, raw_reports_by_h


def build_paired_delta_and_attribution(
    arm1a_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm1b_raw: Mapping[str, Mapping[str, DualAnchorReport]],
    arm1b_doc: Mapping[str, Any],
) -> dict[str, Any]:
    """调用冻结 `eval_kernel.compare_dual_anchor_reports` 计算 Arm 1B 相对 Arm 1A 的按日聚类配对 HAC(lag=5) 净增益与多维归因。"""
    by_horizon: dict[str, Any] = {}

    for h_key in HORIZON_KEYS:
        r1a = arm1a_raw[h_key]
        r1b = arm1b_raw[h_key]

        comp_unit = compare_dual_anchor_reports(r1a["stage2_unit"], r1b["stage2_unit"])
        comp_100k = compare_dual_anchor_reports(r1a["stage3_100k_compromise"], r1b["stage3_100k_compromise"])
        # 对 stage3_100k_compromise 额外补充按日成交加权单笔净 bp 的配对 HAC（主指标为整户 1 亿本金日度 PnL bp）
        comp_100k["trade_weighted_daily_net_bp_delta"] = {
            "neutral_vwap": paired_daily_hac(
                r1a["stage3_100k_compromise"].oof_dates,
                r1a["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
                r1b["stage3_100k_compromise"].neutral_vwap.daily_net_bp,
            ),
            "pessimistic_touch": paired_daily_hac(
                r1a["stage3_100k_compromise"].oof_dates,
                r1a["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
                r1b["stage3_100k_compromise"].pessimistic_touch.daily_net_bp,
            ),
        }

        by_board = {
            b: {
                mode: compare_dual_anchor_reports(r1a[f"board_{b}_{mode}"], r1b[f"board_{b}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
        }
        by_side = {
            s: {
                mode: compare_dual_anchor_reports(r1a[f"side_{s}_{mode}"], r1b[f"side_{s}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for s in SIDES
        }
        by_cell = {
            f"{b}_{s}": {
                mode: compare_dual_anchor_reports(r1a[f"cell_{b}_{s}_{mode}"], r1b[f"cell_{b}_{s}_{mode}"])
                for mode in ("stage2_unit", "stage3_100k_compromise")
            }
            for b in XSHE_BOARDS
            for s in SIDES
        }
        wakeup_vs_grid_only = {
            mode: compare_dual_anchor_reports(r1b[f"slice_grid_16_only_{mode}"], r1b[mode])
            for mode in ("stage2_unit", "stage3_100k_compromise")
        }

        by_horizon[h_key] = {
            "arm1a_horizon_label": ARM1A_HORIZON_DISPLAY[h_key],
            "arm1b_horizon_label": ARM1B_HORIZON_DISPLAY[h_key],
            "stage2_unit": comp_unit,
            "stage3_100k_compromise": comp_100k,
            "by_board": by_board,
            "by_side": by_side,
            "by_board_x_side": by_cell,
            "wakeup_incremental_over_grid16": wakeup_vs_grid_only,
            "arm1b_intraday_session_slices": arm1b_doc["horizons"][h_key]["session_and_trigger_slices"],
        }

    primary_oof_days = arm1a_raw[PRIMARY_LEDGER_HORIZON]["stage2_unit"].oof_dates
    doc = {
        "schema": "t0fp.wave1_xshe.paired_delta_attribution.v1",
        "wave_id": "wave1_xshe_fullday_v1",
        "hypothesis_family": "fullday_multiclock_wakeup_cross_asset",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "market": "XSHE",
        "max_date": max(primary_oof_days),
        "oof_days": len(primary_oof_days),
        "primary_horizon_for_ledger": PRIMARY_LEDGER_HORIZON,
        "primary_position_mode_for_ledger": "stage2_unit",
        "primary_stage2_unit_delta": by_horizon[PRIMARY_LEDGER_HORIZON]["stage2_unit"],
        "primary_stage3_100k_compromise_delta": by_horizon[PRIMARY_LEDGER_HORIZON]["stage3_100k_compromise"],
        "by_horizon": by_horizon,
    }
    assert_zero_security_codes(doc)
    return doc


def execute_wave1_xshe_pipeline(
    *,
    request: Mapping[str, Any],
    out_dir: Path,
    mode: str = "full",
) -> dict[str, Any]:
    """执行深市 XSHE 波次 1 速度门预检 (`mode='pilot_gate'`) 或全开发期实证 (`mode='full'`)。"""
    t0 = time.perf_counter()
    book_path = Path(request["book_json_path"])
    spec_path = Path(request["wave_spec_path"])
    catalog_manifest_path = Path(request["catalog_manifest_path"])
    base_ledger_path = Path(request["base_trial_ledger_path"])

    identities = assert_frozen_identities(
        book_path,
        enforce_book_sha=bool(request.get("enforce_frozen_book_sha", True)),
    )

    # 1) 启动前校验台账熔断状态与 wave1_xshe_spec.json (inherited_trial_count == 3)
    out_dir.mkdir(parents=True, exist_ok=True)
    working_ledger_path = out_dir / "trial_ledger.json"
    shutil.copyfile(base_ledger_path, working_ledger_path)
    ledger = TrialLedger(working_ledger_path, market="XSHE")
    if ledger.trial_count != 3:
        raise ValueError(f"启动前深市 trial_ledger.json trial_count 必须为 3，当前为 {ledger.trial_count}")

    spec: WaveSpec = load_and_validate_wave_spec(
        spec_path,
        min_expected_trials=ledger.trial_count,
        tripped_families=ledger.tripped_families,
    )
    if list(spec.features_added) != list(ARM1B_FEATURES[: len(spec.features_added)]):
        raise ValueError("Arm 1B 特征表与 wave1_xshe_spec.json features_added 未逐项对齐")

    book_doc = json.loads(book_path.read_text(encoding="utf-8"))
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    spread_table = Stage0HalfSpreadTable.from_stage0_book_json(book_doc)
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE, manifest_path=catalog_manifest_path)

    # 在分配数 GiB 行情张量前先行创建轻量多进程池，避免 Linux fork CoW 或大内存复制
    n_label_workers = min(8, os.cpu_count() or 4)
    mp_ctx = mp.get_context("fork" if os.name == "posix" else "spawn")
    clean_pool = ProcessPoolExecutor(max_workers=n_label_workers, mp_context=mp_ctx) if mode == "full" else None

    try:
        t_io_start = time.perf_counter()
        tensors, io_breakdown = load_xshe_signed_market_tensors(
            request,
            out_dir / "_scratch",
            catalog=catalog,
            pilot_only=(mode == "pilot_gate"),
        )
        io_seconds = time.perf_counter() - t_io_start

        # 2) 在 3 个分层代表日运行 assert_causal_invariance 未来截断差 == 0 与 1-tick 投毒负控自检
        t_causal_start = time.perf_counter()
        causal_proof = run_three_day_causal_invariance_suite(tensors, spread_table, pilot_days=PILOT)
        causal_proof["frozen_identities"] = identities
        causal_proof["wave_spec_validation"] = {
            "wave_id": spec.wave_id,
            "hypothesis_family": spec.hypothesis_family,
            "market": spec.market,
            "boards": list(spec.boards),
            "inherited_trial_count": spec.inherited_trial_count,
            "passed": True,
        }
        assert_zero_security_codes(causal_proof)
        causal_seconds = time.perf_counter() - t_causal_start

        base_params = dict(request["parameters"])
        arm1a_rounds = int(request.get("arm1a_rounds", request.get("rounds", 110)))
        arm1b_params = dict(
            base_params,
            learning_rate=float(request.get("arm1b_learning_rate", 0.08)),
            feature_fraction=float(request.get("arm1b_feature_fraction", 0.85)),
            min_data_in_leaf=int(request.get("arm1b_min_data_in_leaf", 500)),
        )
        arm1b_rounds = int(request.get("arm1b_rounds", 90))

        t_1a_start = time.perf_counter()
        arm1a_doc, arm1a_raw, arm1a_priors = run_arm1a_clean_0935_baseline(
            tensors,
            spread_table,
            book_depth,
            base_params,
            arm1a_rounds,
            min_warmup_blocks=1,
        )
        arm1a_doc["frozen_identities"] = identities
        arm1a_seconds = time.perf_counter() - t_1a_start

        t_1b_start = time.perf_counter()
        arm1b_doc, arm1b_raw = run_arm1b_fullday_multiclock_wakeup(
            tensors,
            spread_table,
            book_depth,
            arm1a_priors,
            arm1b_params,
            arm1b_rounds,
            min_warmup_blocks=2,
            clean_label_executor=clean_pool,
        )
        arm1b_doc["frozen_identities"] = identities
        arm1b_seconds = time.perf_counter() - t_1b_start
    finally:
        if clean_pool is not None:
            clean_pool.shutdown(wait=True)
        shutil.rmtree(out_dir / "_scratch", ignore_errors=True)

    if mode == "pilot_gate":
        working_ledger_path.unlink(missing_ok=True)
        scale_days = 425.0 / max(1, len(tensors.days))
        proj_io_s = (
            io_breakdown["fixed_meta_and_factors_seconds"] * 1.5
            + (io_breakdown["intraday_bars_and_l2_seconds"] + io_breakdown["post_tensor_prep_seconds"]) * scale_days
        )
        proj_compute_s = (arm1a_seconds + arm1b_seconds) * scale_days
        proj_seconds = proj_io_s + causal_seconds + proj_compute_s
        ceiling = float(request.get("speed_gate_ceiling_seconds", 2400.0))
        gate_doc = {
            "schema": "t0fp.wave1_xshe.speed_gate.v1",
            "mode": "pilot_gate",
            "kernel_sha256": eval_kernel_sha256(),
            "database_queries": 0,
            "sampled_dev_days": len(tensors.days),
            "sampled_oof_days": len(tensors.oof_days),
            "io_seconds": round(io_seconds, 3),
            "io_breakdown": {k: round(v, 3) for k, v in io_breakdown.items()},
            "causal_invariance_3day_seconds": round(causal_seconds, 3),
            "arm1a_sample_seconds": round(arm1a_seconds, 3),
            "arm1b_sample_seconds": round(arm1b_seconds, 3),
            "elapsed_wall_seconds": round(time.perf_counter() - t0, 3),
            "projected_full_425d_seconds": round(proj_seconds, 3),
            "speed_gate_ceiling_seconds": ceiling,
            "causal_invariance_passed": True,
            "passed": bool(proj_seconds <= ceiling),
        }
        assert_zero_security_codes(gate_doc)
        _write_pretty_json(out_dir / "speed_gate_pilot.json", gate_doc)
        _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
        if not gate_doc["passed"]:
            raise RuntimeError(
                f"波次 1 工程速度门未通过: 外推全期 {proj_seconds:.1f}s > 上限 {ceiling:.1f}s"
            )
        return gate_doc

    if len(tensors.days) != 425 or len(tensors.oof_days) != 308 or max(tensors.days) != DEV_MAX_DATE:
        raise RuntimeError(
            f"正式运行日历分母不符: dev_days={len(tensors.days)}, oof_days={len(tensors.oof_days)}, max={max(tensors.days)}"
        )

    paired_doc = build_paired_delta_and_attribution(arm1a_raw, arm1b_raw, arm1b_doc)
    paired_doc["frozen_identities"] = identities
    paired_doc["runtime_profile"] = {
        "io_seconds": round(io_seconds, 3),
        "causal_invariance_seconds": round(causal_seconds, 3),
        "arm1a_seconds": round(arm1a_seconds, 3),
        "arm1b_seconds": round(arm1b_seconds, 3),
        "total_wall_seconds": round(time.perf_counter() - t0, 3),
    }
    assert_zero_security_codes(paired_doc)

    # 3) 更新 trial_ledger.json (3 -> 4)
    prim_delta = paired_doc["primary_stage2_unit_delta"]
    ledger.record_wave(
        wave_id=spec.wave_id or "wave1_xshe_fullday_v1",
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=prim_delta["neutral_vwap_delta"],
        pessimistic_hac=prim_delta["pessimistic_touch_delta"],
    )
    if ledger.trial_count != 4:
        raise RuntimeError(f"trial_ledger 更新后 trial_count 应为 4，实际为 {ledger.trial_count}")

    _write_pretty_json(out_dir / "causal_invariance_proof.json", causal_proof)
    _write_pretty_json(out_dir / "arm1a_baseline.json", arm1a_doc)
    _write_pretty_json(out_dir / "arm1b_fullday.json", arm1b_doc)
    _write_pretty_json(out_dir / "paired_delta_attribution.json", paired_doc)

    # 对输出目录全部 JSON 执行二次零证券代码校验
    for fname in (
        "causal_invariance_proof.json",
        "arm1a_baseline.json",
        "arm1b_fullday.json",
        "paired_delta_attribution.json",
        "trial_ledger.json",
    ):
        loaded = json.loads((out_dir / fname).read_text(encoding="utf-8"))
        assert_zero_security_codes(loaded)

    return {
        "passed": True,
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "oof_days": 308,
        "trial_count": ledger.trial_count,
        "wall_seconds": round(time.perf_counter() - t0, 3),
    }


def _write_pretty_json(path: Path, payload: Mapping[str, Any]) -> None:
    assert_zero_security_codes(payload)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    if sha256(path.read_bytes()).hexdigest() != sha256(raw).hexdigest():
        raise RuntimeError(f"{path} 落盘回读 SHA-256 校验不一致")
