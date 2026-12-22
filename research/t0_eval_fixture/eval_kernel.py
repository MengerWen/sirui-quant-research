"""单一冻结评价与妥协成交内核 (Shift-Left Frozen Evaluation & Compromise Fill Kernel)。

输出自动嵌入本文件自身 SHA-256 (kernel_sha256)，物理剥离实验脚本私写撮合、容量与成本公式的权限。
核心契约：
1. 三时间戳因果硬断言：
   max_feature_available_at_ns <= decision_at_ns < exec_window_start_ns <= exec_window_end_ns < exit_decision_at_ns
2. 未来截断不变性与 1-tick 投毒负控自检 (assert_causal_invariance)：
   截断 decision_at_ns 之后全市场数据重跑预测逐位差 == 0，注入 1 tick 未来信息必抛 CausalLeakageError；
3. 无摩擦纯净训练标签算子 (compute_clean_label)：
   横截面去均值 / 行业市值残差化 + 事前过去 20 日同时段横截面波动率标准化 + 退出锁死 F5 确定性顺延清算，
   零 NaN 幸存者偏差，严禁把盘口价差或税费混入训练标签；
4. 单股在途持仓互斥锁：
   同一 (code, side) 在 [t_entry, t_actual_exit]（含同日多时点与 F5 跨日顺延）未平仓前拦截重复开仓并记 blocked_overlap_count；
5. 两种冻结仓位模式：
   - stage2_unit：等权 1 单位（纯边际 Alpha 对照，报净 bp、BESM=毛中价收益/到达半价差、买卖分侧、60/688/00/300 分板块、腰部 80% 股、最差 3 个月）
   - stage3_100k_compromise：固定目标票面 100,000 元，仅受单股 T+1 底仓日内可用余额与
     『事前过去 20 个交易日同一 3 分钟时段成交额中位数的 10%』双封顶（零当期成交量前视），
     严格执行科创 688『200 股起 + 1 股递增』、主板/创业板 100 股整手取整、卖侧零股一次性清仓解锁及裁剪后 < 20,000 元跳过；
6. 双锚点同步成交报告 (DualAnchorReport)：
   - neutral_vwap：决策后下一 1 分钟 (decision_at, decision_at+60s] 真实 VWAP 扣 6.8bp 税费与 0.5*事前盘口全价差；
     无成交或入场一字涨跌停锁死 ask1==0/bid1==0 严格记 0 仓位 0 盈亏（禁中价白嫖）；退出锁死走 F5 顺延；
   - pessimistic_touch：<= decision_at 真实 Ask1/Bid1 扣 6.8bp 再扣 Stage0 book.json 分板块×时段静态 10 万元十档附加深度垫 c_book_100k；
     入场锁死记 0、退出锁死走 F5 顺延；
7. 按日聚类统计与多重检验台账 (TrialLedger -> trial_ledger.json)：
   先聚合至 N <= 308 个成熟 OOF 交易日日度收益序列再算配对差 Δr_d 的 Newey-West HAC(lag=5) 均值、t 值与 95% 置信下限（严禁笔数直池化）；
   深市诚实继承前序 3 次未采纳试跑 (initial_inherited_trials=3)，同假说族连续 2 波 95% 区间下限 <= 0 自动置位 stagnation_circuit_breaker。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata

from algobench.ml.baseline_fill_rules import (
    CLOSE_AM,
    CLOSE_PM,
    DAY,
    MINUTE,
    OPEN_AM,
    OPEN_PM,
    SECOND,
)
from algobench.ml.szse344_comparison_metrics import paired_hac

from .dev_catalog import DEV_MAX_DATE, assert_zero_security_codes, file_sha256
from .execution import END, FEE_BP, START, Quote, _offset, dev, f5
from .gates import OOF

KERNEL_FILE = Path(__file__).resolve()

BOARDS = ("60", "688", "00", "300")
SIDES = ("buy", "sell")
POSITION_MODES = ("stage2_unit", "stage3_100k_compromise")

TARGET_NOTIONAL_RMB = 100_000.0
MIN_ORDER_NOTIONAL_RMB = 20_000.0
PRIOR_TURNOVER_CAP_RATIO = 0.10
DEFAULT_PRINCIPAL_RMB = 100_000_000.0
MAX_OOF_TRADING_DAYS = 308
HAC_DEFAULT_LAG = 5
CI95_Z = 1.96

STAR_MIN_SHARES = 200
STAR_LIMIT_MAX_SHARES = 100_000
MAIN_LOT_SHARES = 100
CHINEXT_LIMIT_MAX_SHARES = 300_000
MAIN_LIMIT_MAX_SHARES = 1_000_000

DEFAULT_XSHE_INHERITED_TRIALS = 3
DEFAULT_XSHE_INHERITED_NOTES = (
    "prior_trial_1: stage1b_344_lossless_rotation_grid_0154e2157_not_adopted",
    "prior_trial_2: stages234_merged_trial_7098d89e4_halted_unadopted",
    "prior_trial_3: stages234_pava_trial_807dae541_unadopted",
)


class CausalLeakageError(ValueError):
    """时间戳因果违约、未来截断不一致或未来信息投毒泄漏异常。"""


class AsymmetricBaselineError(ValueError):
    """稻草人基线违约：非门控专题实验在基线与实验臂之间使用了不对等的选股或正边际过滤参数。"""


class DilutionParadoxError(ValueError):
    """边际稀释悖论违约：扩时点或扩覆盖实验误用单笔算术均值作为淘汰或熔断指标。"""


class CrossSectionalVolMisuseError(ValueError):
    """波动率错配违约：用全市场同一横截面常数标准差替代个股自身事前波动率还原单票 bp 过成本门槛。"""


class StagnationCircuitBreakerError(RuntimeError):
    """同一假说族连续两波 95% 置信下限 <= 0 触发停滞熔断。"""


def eval_kernel_sha256() -> str:
    """实时计算并返回 eval_kernel.py 自身字节的 SHA-256 摘要。"""
    return file_sha256(KERNEL_FILE)


def infer_board(code: str, explicit_board: str | None = None) -> str:
    """将证券代码或板块标识映射为四板块枚举 ('60', '688', '00', '300')。"""
    if explicit_board is not None:
        b = str(explicit_board).strip()
        alias = {"sse_main": "60", "star": "688", "szse_main": "00", "chinext": "300"}
        b = alias.get(b, b)
        if b not in BOARDS:
            raise ValueError(f"未知板块标识: {explicit_board!r}")
        return b
    c = str(code).strip().split(".", 1)[0]
    if c.startswith("688"):
        return "688"
    if c.startswith("60"):
        return "60"
    if c.startswith("00"):
        return "00"
    if c.startswith("30"):
        return "300"
    raise ValueError("无法识别所属板块，须提供合法沪深A股代码前缀或显式 board")


def _as_int64_timestamps(values: Any, name: str) -> np.ndarray:
    arr = np.asarray(values)
    if arr.dtype == bool or np.issubdtype(arr.dtype, np.floating) or not np.issubdtype(arr.dtype, np.integer):
        if arr.dtype == object:
            items = arr.ravel().tolist()
            if any(type(x) is not int for x in items):
                raise CausalLeakageError(f"{name} 必须为精确整数纳秒时间戳，禁止浮点或空值")
            arr = np.asarray(items, dtype=np.int64).reshape(arr.shape)
        else:
            raise CausalLeakageError(f"{name} 必须为整数纳秒时间戳 (int64)，当前 dtype={arr.dtype}")
    else:
        arr = arr.astype(np.int64, copy=False)
    if arr.size == 0:
        raise CausalLeakageError(f"{name} 时间戳数组不能为空")
    return np.atleast_1d(arr)


def assert_three_timestamp_causality(
    max_feature_available_at_ns: int | Sequence[int] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    exec_window_start_ns: int | Sequence[int] | np.ndarray,
    exec_window_end_ns: int | Sequence[int] | np.ndarray,
    exit_decision_at_ns: int | Sequence[int] | np.ndarray,
) -> None:
    """① 三时间戳（五时点链）因果硬断言：
    max_feature_available_at_ns <= decision_at_ns < exec_window_start_ns <= exec_window_end_ns < exit_decision_at_ns
    """
    t_feat = _as_int64_timestamps(max_feature_available_at_ns, "max_feature_available_at_ns")
    t_dec = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    t_ex_s = _as_int64_timestamps(exec_window_start_ns, "exec_window_start_ns")
    t_ex_e = _as_int64_timestamps(exec_window_end_ns, "exec_window_end_ns")
    t_exit = _as_int64_timestamps(exit_decision_at_ns, "exit_decision_at_ns")

    try:
        t_feat, t_dec, t_ex_s, t_ex_e, t_exit = np.broadcast_arrays(t_feat, t_dec, t_ex_s, t_ex_e, t_exit)
    except ValueError as exc:
        raise CausalLeakageError("三时间戳数组形状不可对齐") from exc

    bad_feat = np.flatnonzero(t_feat > t_dec)
    if len(bad_feat):
        i = int(bad_feat[0])
        raise CausalLeakageError(
            f"特征可用时戳晚于决策时点 (row={i}: {int(t_feat.flat[i])} > {int(t_dec.flat[i])})"
        )

    bad_start = np.flatnonzero(t_dec >= t_ex_s)
    if len(bad_start):
        i = int(bad_start[0])
        raise CausalLeakageError(
            f"执行窗口起点未严格晚于决策时点，存在同窗均价前视风险 (row={i}: {int(t_dec.flat[i])} >= {int(t_ex_s.flat[i])})"
        )

    bad_win = np.flatnonzero(t_ex_s > t_ex_e)
    if len(bad_win):
        i = int(bad_win[0])
        raise CausalLeakageError(
            f"执行窗口起止时间倒置 (row={i}: {int(t_ex_s.flat[i])} > {int(t_ex_e.flat[i])})"
        )

    bad_exit = np.flatnonzero(t_ex_e >= t_exit)
    if len(bad_exit):
        i = int(bad_exit[0])
        raise CausalLeakageError(
            f"退出决策时点未严格晚于建仓执行窗口终点 (row={i}: {int(t_ex_e.flat[i])} >= {int(t_exit.flat[i])})"
        )


def _slice_market_data(
    market_data: pd.DataFrame | Mapping[str, np.ndarray],
    keep_mask: np.ndarray,
) -> pd.DataFrame | dict[str, np.ndarray]:
    if isinstance(market_data, pd.DataFrame):
        return market_data.loc[keep_mask].reset_index(drop=True)
    if isinstance(market_data, Mapping):
        return {k: np.asarray(v)[keep_mask].copy() for k, v in market_data.items()}
    raise TypeError(f"不支持的全市场数据容器类型: {type(market_data).__name__}")


def _perturb_future_market_data(
    market_data: pd.DataFrame | Mapping[str, np.ndarray],
    post_mask: np.ndarray,
    time_col: str,
    value_cols: Sequence[str] | None,
) -> tuple[pd.DataFrame | dict[str, np.ndarray], list[str]]:
    if isinstance(market_data, pd.DataFrame):
        out = market_data.copy(deep=True)
        cols = (
            list(value_cols)
            if value_cols is not None
            else [
                c
                for c in out.columns
                if c != time_col and pd.api.types.is_numeric_dtype(out[c]) and not pd.api.types.is_bool_dtype(out[c])
            ]
        )
        if not cols:
            raise CausalLeakageError("全市场数据缺少可扰动的数值行情列")
        for c in cols:
            out[c] = out[c].astype(np.float64)
            vals = out.loc[post_mask, c].to_numpy(dtype=np.float64)
            out.loc[post_mask, c] = vals * -17.0 + 12345.6789
        return out, cols

    if isinstance(market_data, Mapping):
        out_dict = {k: np.asarray(v).copy() for k, v in market_data.items()}
        cols = (
            list(value_cols)
            if value_cols is not None
            else [
                k
                for k, arr in out_dict.items()
                if k != time_col
                and np.issubdtype(arr.dtype, np.number)
                and arr.dtype != bool
            ]
        )
        if not cols:
            raise CausalLeakageError("全市场数据字典缺少可扰动的数值列")
        for c in cols:
            arr_f = out_dict[c].astype(np.float64, copy=True)
            arr_f[post_mask] = arr_f[post_mask] * -17.0 + 12345.6789
            out_dict[c] = arr_f
        return out_dict, cols

    raise TypeError(f"不支持的全市场数据容器类型: {type(market_data).__name__}")


def assert_causal_invariance(
    predictor_fn: Callable[[Any, int], np.ndarray],
    market_data: pd.DataFrame | Mapping[str, np.ndarray],
    decision_at_ns: int,
    *,
    time_col: str = "available_at_ns",
    value_cols: Sequence[str] | None = None,
    run_builtin_poison_negative_control: bool = True,
) -> dict[str, Any]:
    """② 未来截断不变性与 1-tick 投毒负控自检：
    1) 截断 decision_at_ns 之后的全市场数据重跑预测，要求逐位差 == 0；
    2) 保留行数但篡改 decision_at_ns 之后的未来行情数值重跑预测，要求逐位差 == 0；
    3) 内置故意注入 1 tick 未来信息的负控预测器，验证门禁必抛 CausalLeakageError。
    """
    if type(decision_at_ns) is not int:
        raise CausalLeakageError("decision_at_ns 必须为精确整数纳秒")

    ts = _as_int64_timestamps(market_data[time_col], time_col)
    pre_mask = ts <= decision_at_ns
    post_mask = ts > decision_at_ns
    if not pre_mask.any():
        raise CausalLeakageError("decision_at_ns 及以前无任何可用历史行情")
    if not post_mask.any():
        raise CausalLeakageError("因果自检输入必须包含 decision_at_ns 之后的未来样本，禁止空截断假通过")

    pred_full = np.asarray(predictor_fn(market_data, decision_at_ns), dtype=np.float64)
    if pred_full.size == 0 or not np.isfinite(pred_full).all():
        raise CausalLeakageError("预测输出为空或含非有限值 (NaN/Inf)")

    truncated = _slice_market_data(market_data, pre_mask)
    pred_trunc = np.asarray(predictor_fn(truncated, decision_at_ns), dtype=np.float64)
    if pred_trunc.shape != pred_full.shape:
        raise CausalLeakageError(
            f"截断未来数据后预测形状改变: full={pred_full.shape} vs trunc={pred_trunc.shape}"
        )
    trunc_diff = float(np.max(np.abs(pred_full - pred_trunc)))
    if trunc_diff != 0.0 or pred_full.tobytes() != pred_trunc.tobytes():
        raise CausalLeakageError(
            f"检测到未来信息泄漏：截断 > decision_at_ns 全市场数据后预测逐位不一致 (max_abs_diff={trunc_diff:.3e})"
        )

    perturbed, num_cols = _perturb_future_market_data(market_data, post_mask, time_col, value_cols)
    pred_pert = np.asarray(predictor_fn(perturbed, decision_at_ns), dtype=np.float64)
    if pred_pert.shape != pred_full.shape:
        raise CausalLeakageError("扰动未来数据后预测形状改变")
    pert_diff = float(np.max(np.abs(pred_full - pred_pert)))
    if pert_diff != 0.0 or pred_full.tobytes() != pred_pert.tobytes():
        raise CausalLeakageError(
            f"检测到未来信息泄漏：扰动 > decision_at_ns 未来行情后预测发生漂移 (max_abs_diff={pert_diff:.3e})"
        )

    neg_ctrl_caught = False
    if run_builtin_poison_negative_control:
        probe_col = num_cols[0]

        def _poisoned_1tick_predictor(data: Any, cut_ns: int) -> np.ndarray:
            base_out = np.asarray(predictor_fn(data, cut_ns), dtype=np.float64).copy()
            d_ts = _as_int64_timestamps(data[time_col], time_col)
            fut_idx = np.flatnonzero(d_ts > cut_ns)
            if len(fut_idx):
                # 仅偷看严格晚于 cut_ns 的最早 1 个未来 tick
                earliest_pos = fut_idx[int(np.argmin(d_ts[fut_idx]))]
                col_vals = np.asarray(data[probe_col], dtype=np.float64)
                leak_val = float(col_vals[earliest_pos])
                base_out = base_out + (1e-3 * leak_val + 1e-4)
            return base_out

        try:
            assert_causal_invariance(
                _poisoned_1tick_predictor,
                market_data,
                decision_at_ns,
                time_col=time_col,
                value_cols=num_cols,
                run_builtin_poison_negative_control=False,
            )
        except CausalLeakageError:
            neg_ctrl_caught = True
        if not neg_ctrl_caught:
            raise RuntimeError("1-tick 未来信息投毒负控自检未触发 CausalLeakageError，门禁失效")

    return {
        "passed": True,
        "decision_at_ns": int(decision_at_ns),
        "pre_rows": int(pre_mask.sum()),
        "truncated_future_rows": int(post_mask.sum()),
        "max_abs_diff_truncation": 0.0,
        "max_abs_diff_perturbation": 0.0,
        "poison_1tick_negative_control_caught": neg_ctrl_caught,
        "kernel_sha256": eval_kernel_sha256(),
    }


def _barra_residualize_section(
    y_bp: np.ndarray,
    log_mcap: np.ndarray | None,
    industry_codes: np.ndarray | None,
) -> np.ndarray:
    """单截面去市场均值或行业+市值因果残差化（零前视，残差均值精确为 0）。"""
    n = len(y_bp)
    if n == 0:
        return y_bp.copy()
    if industry_codes is None and log_mcap is None:
        return y_bp - float(np.mean(y_bp))

    cols = [np.ones(n, dtype=np.float64)]
    if log_mcap is not None:
        s = np.asarray(log_mcap, dtype=np.float64)
        med = float(np.nanmedian(s)) if np.isfinite(s).any() else 0.0
        s = np.where(np.isfinite(s), s, med)
        s_std = float(np.std(s))
        if s_std > 1e-9:
            cols.append((s - float(np.mean(s))) / s_std)

    if industry_codes is not None:
        ind = np.asarray(industry_codes, dtype=object)
        _, inv, counts = np.unique(ind, return_inverse=True, return_counts=True)
        valid_ks = [k for k, cnt in enumerate(counts) if cnt >= 3]
        if len(valid_ks) > 1 and n > len(cols) + len(valid_ks) + 2:
            ref_k = max(valid_ks, key=lambda k: counts[k])
            for k in valid_ks:
                if k != ref_k:
                    cols.append((inv == k).astype(np.float64))

    design = np.column_stack(cols)
    coef, *_ = np.linalg.lstsq(design, y_bp, rcond=1e-8)
    resid = y_bp - design @ coef
    return resid - float(np.mean(resid))


@dataclass(frozen=True)
class CleanLabelResult:
    dates: np.ndarray
    slot_keys: np.ndarray
    side: str
    gross_clean_bp: np.ndarray
    residual_bp: np.ndarray
    hist20d_slot_vol_bp: np.ndarray
    standardized_label: np.ndarray
    maturity_dates: np.ndarray
    f5_deferred: np.ndarray
    kernel_sha256: str


def compute_clean_label(
    *,
    dates: Sequence[str] | np.ndarray,
    entry_bid1: Sequence[float] | np.ndarray,
    entry_ask1: Sequence[float] | np.ndarray,
    exit_bid1: Sequence[float] | np.ndarray,
    exit_ask1: Sequence[float] | np.ndarray,
    exit_bid_ok: Sequence[bool] | np.ndarray | None = None,
    exit_ask_ok: Sequence[bool] | np.ndarray | None = None,
    side: str = "buy",
    slot_keys: Sequence[str] | np.ndarray | None = None,
    industry_codes: Sequence[str] | np.ndarray | None = None,
    log_mcap: Sequence[float] | np.ndarray | None = None,
    adj_ratio: Sequence[float] | np.ndarray | None = None,
    f5_settlement_prices: Sequence[float] | np.ndarray | None = None,
    f5_maturity_dates: Sequence[str] | np.ndarray | None = None,
    f5_quotes_by_row: Sequence[Sequence[Quote] | None] | None = None,
    exit_decision_at_ns: int = CLOSE_AM,
    through_date: str = END,
    delisted: Sequence[bool] | np.ndarray | None = None,
    terminal_mark_prices: Sequence[float] | np.ndarray | None = None,
    lookback_days: int = 20,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 1.0,
    spread_bp: Any = None,
    fee_bp: Any = None,
) -> CleanLabelResult:
    """③ 无摩擦纯净训练标签算子：
    - 严禁把盘口价差或税费混入训练标签（传入 spread_bp 或 fee_bp 直接报错，且正常双边盘口仅取中间价）；
    - 退出涨跌停或停牌锁死样本绝不丢弃（零 NaN 幸存者偏差），严格执行 F5 确定性顺延清算并登记 maturity_dates；
    - 按 (date, slot_key) 横截面去均值或控制事前行业+市值残差化；
    - 仅使用事前过去 20 个已成熟交易日同一时段 (slot_key) 的横截面残差标准差做波动率标准化。
    """
    if spread_bp is not None or fee_bp is not None:
        raise ValueError("compute_clean_label 严禁把盘口价差或交易税费混入训练标签")
    if side not in SIDES:
        raise ValueError(f"side 必须为 'buy' 或 'sell': {side!r}")
    if lookback_days < 1 or initial_vol_bp <= 0 or vol_floor_bp <= 0:
        raise ValueError("波动率回看窗口与下界必须为正")
    dev(through_date)

    d_arr = np.asarray([dev(str(d)) for d in dates], dtype=object)
    n = len(d_arr)
    if n == 0:
        raise ValueError("训练标签输入不能为空")

    slots = (
        np.full(n, "default_slot", dtype=object)
        if slot_keys is None
        else np.asarray([str(s) for s in slot_keys], dtype=object)
    )
    b_in = np.asarray(entry_bid1, dtype=np.float64)
    a_in = np.asarray(entry_ask1, dtype=np.float64)
    b_out = np.asarray(exit_bid1, dtype=np.float64)
    a_out = np.asarray(exit_ask1, dtype=np.float64)
    if any(arr.shape != (n,) for arr in (slots, b_in, a_in, b_out, a_out)):
        raise ValueError("标签输入数组长度不一致")

    if not (np.isfinite(b_in).all() and np.isfinite(a_in).all() and (b_in > 0).all() and (a_in >= b_in).all()):
        raise ValueError("训练样本池入场必须具备合法事前双边报价 (0 < bid1 <= ask1)")

    entry_mid = 0.5 * (b_in + a_in)
    adj = np.ones(n, dtype=np.float64) if adj_ratio is None else np.asarray(adj_ratio, dtype=np.float64)
    if adj.shape != (n,) or not (np.isfinite(adj).all() and (adj > 0).all()):
        raise ValueError("复权比率 adj_ratio 必须全部有限且为正")

    b_ok = (
        (np.isfinite(b_out) & (b_out > 0))
        if exit_bid_ok is None
        else (np.asarray(exit_bid_ok, dtype=bool) & np.isfinite(b_out) & (b_out > 0))
    )
    a_ok = (
        (np.isfinite(a_out) & (a_out > 0))
        if exit_ask_ok is None
        else (np.asarray(exit_ask_ok, dtype=bool) & np.isfinite(a_out) & (a_out > 0))
    )
    both_ok = b_ok & a_ok & (a_out >= b_out)
    need_bid = side == "buy"
    own_side_ok = b_ok if need_bid else a_ok

    delist_arr = np.zeros(n, dtype=bool) if delisted is None else np.asarray(delisted, dtype=bool)
    f5_px_arr = None if f5_settlement_prices is None else np.asarray(f5_settlement_prices, dtype=np.float64)
    f5_mat_arr = None if f5_maturity_dates is None else np.asarray(f5_maturity_dates, dtype=object)
    mark_arr = None if terminal_mark_prices is None else np.asarray(terminal_mark_prices, dtype=np.float64)

    gross_clean_bp = np.empty(n, dtype=np.float64)
    maturity_dates = np.empty(n, dtype=object)
    f5_deferred = np.zeros(n, dtype=bool)

    for i in range(n):
        d_cur = str(d_arr[i])
        e_mid = float(entry_mid[i])
        if both_ok[i]:
            # 双边正常盘口：严格取纯中间价，零价差污染
            exit_px = 0.5 * (float(b_out[i]) + float(a_out[i])) * float(adj[i])
            ret = (exit_px / e_mid - 1.0) if need_bid else (e_mid / exit_px - 1.0)
            gross_clean_bp[i] = ret * 1e4
            maturity_dates[i] = d_cur
        elif own_side_ok[i]:
            # 对侧封板但平仓所需对手盘正常可成交（例如多头遇涨停仍可在买一涨停价无阻碍卖出）
            exit_px = (float(b_out[i]) if need_bid else float(a_out[i])) * float(adj[i])
            ret = (exit_px / e_mid - 1.0) if need_bid else (e_mid / exit_px - 1.0)
            gross_clean_bp[i] = ret * 1e4
            maturity_dates[i] = d_cur
        else:
            # 平仓侧涨跌停锁死或停牌：严禁删样本或置 NaN，进入 F5 确定性顺延清算
            f5_deferred[i] = True
            if f5_quotes_by_row is not None and f5_quotes_by_row[i] is not None:
                pos = f5(
                    f5_quotes_by_row[i],
                    "long" if need_bid else "short",
                    e_mid,
                    d_cur,
                    exit_decision_at_ns,
                    through=through_date,
                    delisted=bool(delist_arr[i]),
                    last_mark=float(mark_arr[i]) if mark_arr is not None and np.isfinite(mark_arr[i]) else e_mid,
                )
                gross_clean_bp[i] = 1e4 * float(pos.planned_return())
                if pos.terminal == "marked":
                    maturity_dates[i] = "open"
                elif pos.terminal == "delisted":
                    maturity_dates[i] = through_date
                else:
                    rel_days = int(pos.released // DAY)
                    mat_d = (pd.Timestamp("1970-01-01") + pd.Timedelta(days=rel_days)).strftime("%Y-%m-%d")
                    maturity_dates[i] = dev(mat_d)
            elif delist_arr[i]:
                gross_clean_bp[i] = -10000.0 if need_bid else 0.0
                maturity_dates[i] = str(f5_mat_arr[i]) if f5_mat_arr is not None else through_date
            elif f5_px_arr is not None and np.isfinite(f5_px_arr[i]) and f5_px_arr[i] > 0:
                exit_px = float(f5_px_arr[i]) * float(adj[i])
                ret = (exit_px / e_mid - 1.0) if need_bid else (e_mid / exit_px - 1.0)
                gross_clean_bp[i] = ret * 1e4
                mat_val = str(f5_mat_arr[i]) if f5_mat_arr is not None else "open"
                if mat_val != "open":
                    if dev(mat_val) < d_cur:
                        raise ValueError(f"F5 顺延成熟日早于建仓日: {mat_val} < {d_cur}")
                maturity_dates[i] = mat_val
            elif mark_arr is not None and np.isfinite(mark_arr[i]) and mark_arr[i] > 0:
                exit_px = float(mark_arr[i]) * float(adj[i])
                ret = (exit_px / e_mid - 1.0) if need_bid else (e_mid / exit_px - 1.0)
                gross_clean_bp[i] = ret * 1e4
                maturity_dates[i] = "open"
            else:
                raise ValueError(f"第 {i} 行退出锁死但未提供 F5 顺延行情或终端估值价")

    if not np.isfinite(gross_clean_bp).all():
        raise ValueError("纯净标签存在非有限值 (NaN/Inf)，违反零幸存者偏差契约")

    ind_arr = None if industry_codes is None else np.asarray(industry_codes, dtype=object)
    mcap_arr = None if log_mcap is None else np.asarray(log_mcap, dtype=np.float64)

    residual_bp = np.empty(n, dtype=np.float64)
    unique_days = sorted(set(d_arr.tolist()))
    unique_slots = sorted(set(slots.tolist()))

    # 先对每个 (date, slot) 截面做去均值 / 行业市值残差化
    section_indices: dict[tuple[str, str], np.ndarray] = {}
    for d in unique_days:
        for s in unique_slots:
            idx = np.flatnonzero((d_arr == d) & (slots == s))
            if len(idx):
                section_indices[(d, s)] = idx
                residual_bp[idx] = _barra_residualize_section(
                    gross_clean_bp[idx],
                    None if mcap_arr is None else mcap_arr[idx],
                    None if ind_arr is None else ind_arr[idx],
                )

    # 事前过去 20 个已成熟交易日同一时段 (slot_key) 横截面波动率标准化（严禁用当日 t 自身离散度）
    hist20d_vol = np.empty(n, dtype=np.float64)
    for s in unique_slots:
        slot_days = [d for d in unique_days if (d, s) in section_indices]
        for pos_d, d_cur in enumerate(slot_days):
            cur_idx = section_indices[(d_cur, s)]
            prior_vols: list[float] = []
            for d_prev in reversed(slot_days[:pos_d]):
                prev_idx = section_indices[(d_prev, s)]
                # 仅在当前日 d_cur 之前已清算成熟的过往子集上独立残差化并测离散度，杜绝跨日 F5 任何浮点/斜率泄漏
                matured = prev_idx[
                    (maturity_dates[prev_idx] != "open") & (maturity_dates[prev_idx] < d_cur)
                ]
                if len(matured) >= 2:
                    mat_resid = _barra_residualize_section(
                        gross_clean_bp[matured],
                        None if mcap_arr is None else mcap_arr[matured],
                        None if ind_arr is None else ind_arr[matured],
                    )
                    prior_vols.append(float(np.std(mat_resid, ddof=1)))
                    if len(prior_vols) >= lookback_days:
                        break
            vol_est = (
                max(vol_floor_bp, float(np.mean(prior_vols)))
                if prior_vols
                else float(initial_vol_bp)
            )
            hist20d_vol[cur_idx] = vol_est

    standardized = residual_bp / hist20d_vol
    if not (np.isfinite(residual_bp).all() and np.isfinite(standardized).all()):
        raise ValueError("标准化纯净标签出现 NaN/Inf")

    return CleanLabelResult(
        dates=d_arr.astype(str),
        slot_keys=slots.astype(str),
        side=side,
        gross_clean_bp=gross_clean_bp,
        residual_bp=residual_bp,
        hist20d_slot_vol_bp=hist20d_vol,
        standardized_label=standardized,
        maturity_dates=maturity_dates.astype(str),
        f5_deferred=f5_deferred,
        kernel_sha256=eval_kernel_sha256(),
    )


def compute_stock_ex_ante_vol_bp(
    *,
    dates: Sequence[str] | np.ndarray,
    codes: Sequence[str] | np.ndarray,
    gross_clean_bp: Sequence[float] | np.ndarray,
    maturity_dates: Sequence[str] | np.ndarray,
    slot_keys: Sequence[str] | np.ndarray | None = None,
    lookback_days: int = 20,
    prior_shrinkage_obs: float = 2.0,
    initial_vol_bp: float = 100.0,
    vol_floor_bp: float = 3.0,
) -> np.ndarray:
    """严格事前个股×时段波动率估计器（经验贝叶斯向同槽位历史截面先验收缩，零跨日未成熟 F5 泄漏）：
    解决用全截面常数标准差同时乘在低波银行股与高弹性题材股上造成的成本门槛错配。
    """
    if lookback_days < 1 or prior_shrinkage_obs < 0.0 or initial_vol_bp <= 0.0 or vol_floor_bp <= 0.0:
        raise ValueError("个股事前波动率超参必须合法为正")
    d_arr = np.asarray([dev(str(d)) for d in dates], dtype=object)
    n = len(d_arr)
    if n == 0:
        raise ValueError("输入不能为空")
    c_arr = np.asarray([str(c).strip() for c in codes], dtype=object)
    s_arr = (
        np.full(n, "default_slot", dtype=object)
        if slot_keys is None
        else np.asarray([str(s) for s in slot_keys], dtype=object)
    )
    y_arr = np.asarray(gross_clean_bp, dtype=np.float64)
    m_arr = np.asarray([str(m) for m in maturity_dates], dtype=object)
    if any(arr.shape != (n,) for arr in (c_arr, s_arr, y_arr, m_arr)) or not np.isfinite(y_arr).all():
        raise ValueError("个股事前波动率输入形状不符或含非有限值")

    out_vol = np.empty(n, dtype=np.float64)
    unique_days = sorted(set(d_arr.tolist()))
    unique_slots = sorted(set(s_arr.tolist()))

    for s in unique_slots:
        s_mask = s_arr == s
        slot_days = [d for d in unique_days if np.any(s_mask & (d_arr == d))]
        day_rows = {d: np.flatnonzero(s_mask & (d_arr == d)) for d in slot_days}

        for pos_d, d_cur in enumerate(slot_days):
            cur_idx = day_rows[d_cur]
            # 仅收集严格在 d_cur 之前已清算成熟的过往最多 lookback_days 个交易日观测
            prior_stock_sq: dict[str, list[float]] = {}
            prior_slot_stds: list[float] = []
            days_collected = 0
            for d_prev in reversed(slot_days[:pos_d]):
                p_idx = day_rows[d_prev]
                matured = p_idx[(m_arr[p_idx] != "open") & (m_arr[p_idx] < d_cur)]
                if len(matured) < 2:
                    continue
                y_mat = y_arr[matured]
                y_centered = y_mat - float(np.median(y_mat))
                prior_slot_stds.append(float(np.std(y_centered, ddof=1)))
                for r_i, dev_val in zip(matured, y_centered):
                    prior_stock_sq.setdefault(str(c_arr[r_i]), []).append(float(dev_val * dev_val))
                days_collected += 1
                if days_collected >= lookback_days:
                    break

            slot_prior = max(vol_floor_bp, float(np.mean(prior_slot_stds))) if prior_slot_stds else float(initial_vol_bp)
            for r_i in cur_idx:
                sq_list = prior_stock_sq.get(str(c_arr[r_i]))
                if sq_list:
                    n_obs = float(len(sq_list))
                    stock_rms = math.sqrt(float(np.mean(sq_list)))
                    shrunk = (n_obs * stock_rms + prior_shrinkage_obs * slot_prior) / (n_obs + prior_shrinkage_obs)
                    out_vol[r_i] = max(vol_floor_bp, shrunk)
                else:
                    out_vol[r_i] = max(vol_floor_bp, slot_prior)

    return out_vol


def assert_individual_vol_scaling(
    vol_bp: Sequence[float] | np.ndarray,
    section_keys: Sequence[str] | np.ndarray,
) -> None:
    """硬拦截将全截面常数标准差（如 hist20d_slot_vol_bp）当作个股波动率乘数还原单票 bp。"""
    v = np.asarray(vol_bp, dtype=np.float64)
    sec = np.asarray(section_keys, dtype=object)
    if v.shape != sec.shape or v.ndim != 1 or len(v) == 0:
        raise ValueError("vol_bp 与 section_keys 必须为等长非空一维数组")
    if not (np.isfinite(v).all() and (v > 0.0).all()):
        raise ValueError("个股事前波动率必须全部有限且严格为正")

    checked_sections = 0
    has_cross_stock_variation = False
    for s_key in set(sec.tolist()):
        sub = v[sec == s_key]
        if len(sub) >= 5:
            checked_sections += 1
            if float(np.max(sub) - np.min(sub)) > 1e-7:
                has_cross_stock_variation = True
                break
    if checked_sections > 0 and not has_cross_stock_variation:
        raise CrossSectionalVolMisuseError(
            "检测到同一截面内所有股票共享完全相同的波动率常数：严禁用全市场横截面标准差替代个股事前波动率还原单票 bp 过成本槛，"
            "请改用 compute_stock_ex_ante_vol_bp"
        )


def restore_stock_net_edge_bp(
    calibrated_std_alpha: Sequence[float] | np.ndarray,
    stock_ex_ante_vol_bp: Sequence[float] | np.ndarray,
    section_keys: Sequence[str] | np.ndarray,
    *,
    fee_bp: float = FEE_BP,
    half_spread_bp: float | Sequence[float] | np.ndarray = 0.0,
    extra_depth_bp: float | Sequence[float] | np.ndarray = 0.0,
    lock_prob: Sequence[float] | np.ndarray | None = None,
    lock_cond_loss_bp: float | Sequence[float] | np.ndarray = 0.0,
) -> np.ndarray:
    """结合个股事前波动率与涨跌停锁死尾部风险排雷项 (Hazard Model) 还原真实单票预期净边际 bp：
    E_net(i, t) = alpha_std(i, t) * sigma_stock(i, t) - fee - half_spread - extra_depth - P(lock) * Loss(lock)
    """
    assert_individual_vol_scaling(stock_ex_ante_vol_bp, section_keys)
    z = np.asarray(calibrated_std_alpha, dtype=np.float64)
    vol = np.asarray(stock_ex_ante_vol_bp, dtype=np.float64)
    if z.shape != vol.shape or not np.isfinite(z).all():
        raise ValueError("calibrated_std_alpha 形状不符或含非有限值")
    gross_bp = z * vol
    friction_bp = float(fee_bp) + np.asarray(half_spread_bp, dtype=np.float64) + np.asarray(extra_depth_bp, dtype=np.float64)
    hazard_penalty_bp = np.zeros_like(gross_bp)
    if lock_prob is not None:
        p = np.asarray(lock_prob, dtype=np.float64)
        if p.shape != z.shape or not np.isfinite(p).all() or np.any((p < 0.0) | (p > 1.0)):
            raise ValueError("lock_prob 必须位于 [0, 1] 且与预测数组等长")
        loss = np.abs(np.asarray(lock_cond_loss_bp, dtype=np.float64))
        hazard_penalty_bp = p * loss
    return gross_bp - friction_bp - hazard_penalty_bp


def assert_symmetric_arm_gating(
    baseline_gating: Mapping[str, Any],
    candidate_gating: Mapping[str, Any],
    *,
    varied_dimension: str = "features",
) -> None:
    """硬断言基线臂与实验臂在选股分位、正边际门槛、单槽限额与校准器上严格对称（拦截稻草人基线）。"""
    if not isinstance(baseline_gating, Mapping) or not isinstance(candidate_gating, Mapping):
        raise ValueError("baseline_gating 与 candidate_gating 必须为字典映射")
    if varied_dimension == "gating_hurdle":
        return
    b_dict = dict(baseline_gating)
    c_dict = dict(candidate_gating)
    if b_dict != c_dict:
        diff_keys = sorted(k for k in (set(b_dict) | set(c_dict)) if b_dict.get(k) != c_dict.get(k))
        raise AsymmetricBaselineError(
            f"检测到稻草人基线双标 (varied_dimension={varied_dimension!r})："
            f"基线与实验臂门控配置存在不对等参数 {diff_keys} (baseline={ {k: b_dict.get(k) for k in diff_keys} } "
            f"vs candidate={ {k: c_dict.get(k) for k in diff_keys} })"
        )


class BookDepthTable:
    """Stage0 book.json 分板块×时段静态 10 万元十档附加深度垫 (c_book_100k) 只读查询表。

    支持两种输入：
    1) Stage0 原生 book.json（按板块聚合各指数池充分统计量：
       c_book_100k = max(0, pooled_impact_100k_bp - pooled_half_spread_bp)，即相对一档对手价的十档附加深度损耗）；
    2) 预提取字典 mapping[board][cutoff_hhmm] -> float | {'buy': float, 'sell': float}。
    """

    def __init__(
        self,
        cutoffs_ns: Sequence[int],
        table: Mapping[str, Mapping[str, np.ndarray]],
        *,
        legs: str = "both",
    ) -> None:
        if legs not in ("both", "entry_only"):
            raise ValueError("legs 仅支持 'both' (进出双腿) 或 'entry_only' (单次往返已合并)")
        self.cutoffs_ns = np.asarray(cutoffs_ns, dtype=np.int64)
        if self.cutoffs_ns.ndim != 1 or len(self.cutoffs_ns) == 0 or np.any(np.diff(self.cutoffs_ns) <= 0):
            raise ValueError("BookDepthTable cutoffs_ns 必须严格递增且非空")
        self.table: dict[str, dict[str, np.ndarray]] = {}
        for b in BOARDS:
            if b in table:
                self.table[b] = {
                    s: np.asarray(table[b][s], dtype=np.float64)
                    for s in SIDES
                }
        if not self.table:
            raise ValueError("BookDepthTable 至少需覆盖一个合法板块")
        self.legs = legs

    @staticmethod
    def _hhmm_to_ns(hhmm: str) -> int:
        parts = hhmm.strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        s = int(parts[2]) if len(parts) > 2 else 0
        return ((h * 60 + m) * 60 + s) * SECOND

    @classmethod
    def from_stage0_book_json(cls, book_doc: Mapping[str, Any]) -> BookDepthTable:
        cutoffs_str = book_doc["cutoffs"]
        cutoffs_ns = [cls._hhmm_to_ns(c) for c in cutoffs_str]
        q_yuan = list(book_doc.get("q_yuan", [50_000, 100_000, 200_000, 500_000, 1_000_000]))
        if 100_000 not in q_yuan:
            raise ValueError("Stage0 book.json 缺少 100,000 元票面档位")
        q_idx = q_yuan.index(100_000)
        scale = float(book_doc.get("scale", 1_000_000))
        n_bins = len(cutoffs_ns)

        prefix_to_board = {
            "XSHG.main.": "60",
            "XSHG.star.": "688",
            "XSHE.main.": "00",
            "XSHE.chinext.": "300",
        }

        acc_half = {b: np.zeros(n_bins, dtype=np.float64) for b in BOARDS}
        acc_valid = {b: np.zeros(n_bins, dtype=np.float64) for b in BOARDS}
        acc_cost = {b: {s: np.zeros(n_bins, dtype=np.float64) for s in SIDES} for b in BOARDS}
        acc_cnt = {b: {s: np.zeros(n_bins, dtype=np.float64) for s in SIDES} for b in BOARDS}
        direct_impact = {b: {s: [] for s in SIDES} for b in BOARDS}
        direct_half = {b: [] for b in BOARDS}
        seen_boards: set[str] = set()

        for g_key, g_entry in book_doc.get("groups", {}).items():
            board = next((b for pref, b in prefix_to_board.items() if g_key.startswith(pref)), None)
            if board is None:
                continue
            seen_boards.add(board)
            cols = list(g_entry["columns"])
            vals = np.asarray(g_entry["values"], dtype=np.float64)
            if vals.shape != (n_bins, len(cols)):
                raise ValueError(f"book.json 分组 {g_key} 矩阵维度不符")
            col_map = {c: idx for idx, c in enumerate(cols)}

            if "book.half_spread" in col_map and "book.valid" in col_map:
                acc_half[board] += np.nan_to_num(vals[:, col_map["book.half_spread"]], nan=0.0)
                acc_valid[board] += np.nan_to_num(vals[:, col_map["book.valid"]], nan=0.0)
                for s in SIDES:
                    c_k = f"{s}.cost.{q_idx}"
                    n_k = f"{s}.count.{q_idx}"
                    acc_cost[board][s] += np.nan_to_num(vals[:, col_map[c_k]], nan=0.0)
                    acc_cnt[board][s] += np.nan_to_num(vals[:, col_map[n_k]], nan=0.0)
            else:
                hs_idx = col_map["book.half_spread_bp"]
                direct_half[board].append(vals[:, hs_idx])
                for s in SIDES:
                    direct_impact[board][s].append(vals[:, col_map[f"{s}.impact_bp.100000"]])

        table: dict[str, dict[str, np.ndarray]] = {}
        for b in sorted(seen_boards):
            if np.any(acc_valid[b] > 0):
                half_bp = np.divide(
                    acc_half[b],
                    acc_valid[b] * scale,
                    out=np.full(n_bins, np.nan),
                    where=acc_valid[b] > 0,
                )
                b_dict = {}
                for s in SIDES:
                    imp_bp = np.divide(
                        acc_cost[b][s],
                        acc_cnt[b][s] * scale,
                        out=np.full(n_bins, np.nan),
                        where=acc_cnt[b][s] > 0,
                    )
                    extra = np.maximum(0.0, imp_bp - half_bp)
                    b_dict[s] = cls._fill_empty_cutoffs(extra)
                table[b] = b_dict
            elif direct_half[b]:
                half_bp = np.nanmean(np.vstack(direct_half[b]), axis=0)
                b_dict = {}
                for s in SIDES:
                    imp_bp = np.nanmean(np.vstack(direct_impact[b][s]), axis=0)
                    b_dict[s] = cls._fill_empty_cutoffs(np.maximum(0.0, imp_bp - half_bp))
                table[b] = b_dict

        return cls(cutoffs_ns, table, legs="both")

    @staticmethod
    def _fill_empty_cutoffs(arr: np.ndarray) -> np.ndarray:
        finite = np.flatnonzero(np.isfinite(arr))
        if not len(finite):
            raise ValueError("Stage0 book.json 该板块所有时段均无有效十档冲击观测")
        out = arr.copy()
        idx = np.arange(len(arr))
        out = np.interp(idx, finite, arr[finite])
        return np.maximum(0.0, out)

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Mapping[str, float | Mapping[str, float]]],
        *,
        legs: str = "both",
    ) -> BookDepthTable:
        all_hhmm = sorted({hhmm for b_map in mapping.values() for hhmm in b_map})
        if not all_hhmm:
            raise ValueError("c_book_100k 映射表不能为空")
        cutoffs_ns = [cls._hhmm_to_ns(t) for t in all_hhmm]
        table: dict[str, dict[str, np.ndarray]] = {}
        for b_raw, b_map in mapping.items():
            b = infer_board("", explicit_board=b_raw)
            buy_arr = np.full(len(cutoffs_ns), np.nan, dtype=np.float64)
            sell_arr = np.full(len(cutoffs_ns), np.nan, dtype=np.float64)
            for idx, hhmm in enumerate(all_hhmm):
                if hhmm not in b_map:
                    continue
                val = b_map[hhmm]
                if isinstance(val, Mapping):
                    buy_arr[idx] = float(val["buy"])
                    sell_arr[idx] = float(val["sell"])
                else:
                    buy_arr[idx] = float(val)
                    sell_arr[idx] = float(val)
            table[b] = {
                "buy": cls._fill_empty_cutoffs(buy_arr),
                "sell": cls._fill_empty_cutoffs(sell_arr),
            }
        return cls(cutoffs_ns, table, legs=legs)

    def lookup_bp(self, board: str, clock_ns: int, side: str) -> float:
        if board not in self.table:
            raise ValueError(f"BookDepthTable 未提供板块 {board!r} 的 10 万元十档深度垫值")
        if side not in SIDES:
            raise ValueError(f"未知方向: {side!r}")
        t_mod = int(clock_ns % DAY)
        pos = int(np.searchsorted(self.cutoffs_ns, t_mod, side="left"))
        pos = min(max(pos, 0), len(self.cutoffs_ns) - 1)
        val = float(self.table[board][side][pos])
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"非法 c_book_100k 深度垫值: {val}")
        return val


@dataclass
class T1StockInventory:
    """单股单日 T+1 底仓可用状态：
    - sellable_shares: 昨日结转今日可卖老股股数（日内买单绝不补充当日可卖股数，严格遵守 A 股 T+1）；
    - buy_quota_rmb: 单股日内可用买入票面余额（防止单票超配突破底仓配额）。
    """

    sellable_shares: int
    buy_quota_rmb: float


def size_compromise_100k_order(
    *,
    board: str,
    side: str,
    ref_price: float,
    prior_20d_3m_turnover_median_rmb: float,
    inventory: T1StockInventory,
) -> tuple[int, float, str]:
    """⑤ stage3_100k_compromise 单笔定量与交易所合规取整：
    - 固定目标票面 100,000 元；
    - 仅受单股 T+1 底仓日内可用余额与『事前过去 20 个交易日同一 3 分钟时段成交额中位数的 10%』双封顶；
    - 科创 688：200 股起 + 1 股递增，卖侧余额不足 200 股允许一次性零股全清解锁；
    - 主板 60/00 与创业板 300：100 股整手取整，卖侧当剩余可卖老股含零股且可一次性全清时允许零股解锁；
    - 取整裁剪后计划成交金额 < 20,000 元则跳过 (返回 shares=0)。
    """
    if board not in BOARDS:
        raise ValueError(f"未知板块: {board!r}")
    if side not in SIDES:
        raise ValueError(f"未知买卖方向: {side!r}")
    if not (math.isfinite(ref_price) and ref_price > 0.0):
        return 0, 0.0, "invalid_ref_price"
    if not math.isfinite(prior_20d_3m_turnover_median_rmb) or prior_20d_3m_turnover_median_rmb <= 0.0:
        return 0, 0.0, "zero_prior_liquidity"

    liq_cap_rmb = PRIOR_TURNOVER_CAP_RATIO * float(prior_20d_3m_turnover_median_rmb)
    if side == "buy":
        inv_cap_rmb = max(0.0, float(inventory.buy_quota_rmb))
    else:
        if inventory.sellable_shares <= 0:
            return 0, 0.0, "no_t1_sellable_inventory"
        inv_cap_rmb = float(inventory.sellable_shares) * ref_price

    raw_budget_rmb = min(TARGET_NOTIONAL_RMB, liq_cap_rmb, inv_cap_rmb)
    if raw_budget_rmb + 1e-9 < MIN_ORDER_NOTIONAL_RMB:
        return 0, 0.0, "below_20k_min_notional"

    max_shares_by_cash = int(math.floor(raw_budget_rmb / ref_price + 1e-9))
    if side == "sell":
        max_shares = min(max_shares_by_cash, int(inventory.sellable_shares))
    else:
        max_shares = max_shares_by_cash

    if max_shares <= 0:
        return 0, 0.0, "zero_shares"

    board_order_cap = (
        STAR_LIMIT_MAX_SHARES
        if board == "688"
        else (CHINEXT_LIMIT_MAX_SHARES if board == "300" else MAIN_LIMIT_MAX_SHARES)
    )
    capped_shares = min(max_shares, board_order_cap)

    if board == "688":
        if capped_shares >= STAR_MIN_SHARES:
            shares = capped_shares
        elif side == "sell" and int(inventory.sellable_shares) < STAR_MIN_SHARES and capped_shares == int(inventory.sellable_shares):
            # 沪 6.7：科创板卖出余额不足 200 股的部分一次性申报卖出
            shares = capped_shares
        else:
            return 0, 0.0, "below_star_200_min_lot"
    else:
        if side == "sell" and capped_shares == int(inventory.sellable_shares) and (capped_shares % MAIN_LOT_SHARES != 0):
            # 沪 3.3.8 / 深 3.3.8：卖出股票余额不足 100 股的部分应当一次性申报卖出（整笔清仓解锁零股）
            shares = capped_shares
        else:
            shares = (capped_shares // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
            if shares < MAIN_LOT_SHARES:
                return 0, 0.0, "below_100_lot"

    planned_notional_rmb = float(shares) * ref_price
    if planned_notional_rmb + 1e-9 < MIN_ORDER_NOTIONAL_RMB:
        return 0, 0.0, "below_20k_after_lot_rounding"

    return int(shares), planned_notional_rmb, "ok"


def paired_daily_hac(
    oof_dates: Sequence[str] | np.ndarray,
    baseline_daily_bp: Sequence[float] | np.ndarray,
    candidate_daily_bp: Sequence[float] | np.ndarray,
    *,
    lag: int = HAC_DEFAULT_LAG,
) -> dict[str, Any]:
    """⑦ 按日聚类配对差 Newey-West HAC(lag=5) 检验：
    硬拦截重复日期（严禁笔数直池化虚增 t 值）、非 OOF 日期 (<2024-07-01)、超开发期日期 (>2025-09-30) 或 >308 日。
    """
    dates_list = [dev(str(d)) for d in oof_dates]
    n = len(dates_list)
    if n < 2:
        raise ValueError("按日聚类 HAC 至少需要 2 个成熟 OOF 交易日")
    if len(set(dates_list)) != n:
        raise ValueError("检测到重复交易日：严禁将多笔日内交易直接池化算 t 值，必须先聚合至唯一交易日序列")
    if n > MAX_OOF_TRADING_DAYS:
        raise ValueError(f"OOF 交易日数 {n} 超出开发期折外上限 {MAX_OOF_TRADING_DAYS}")
    if any(d < OOF for d in dates_list):
        raise ValueError("HAC 评估序列包含 < 2024-07-01 的非折外预热交易日")
    if dates_list != sorted(dates_list):
        raise ValueError("OOF 日度序列必须按日期严格递增对齐")

    base = np.asarray(baseline_daily_bp, dtype=np.float64)
    cand = np.asarray(candidate_daily_bp, dtype=np.float64)
    if base.shape != (n,) or cand.shape != (n,):
        raise ValueError("配对日度序列长度与 OOF 日期数不一致")
    if not (np.isfinite(base).all() and np.isfinite(cand).all()):
        raise ValueError("日度收益序列包含 NaN/Inf")

    eff_lag = min(int(lag), n - 1)
    delta = cand - base
    raw_hac = paired_hac(base, cand, lags=(eff_lag,))
    lag_row = raw_hac["lags"][str(eff_lag)]
    mean_d = float(raw_hac["mean"])
    se_d = float(lag_row["se"])
    if not np.any(delta):
        t_stat: float | None = 0.0
        p_val: float | None = 1.0
    else:
        t_stat = None if lag_row["t"] is None else float(lag_row["t"])
        p_val = None if lag_row["p_normal"] is None else float(lag_row["p_normal"])

    ci95_low = float(mean_d - CI95_Z * se_d)
    ci95_high = float(mean_d + CI95_Z * se_d)

    return {
        "n_days": n,
        "lag": eff_lag,
        "mean_delta_bp": mean_d,
        "se_bp": se_d,
        "t_stat": t_stat,
        "p_value_two_sided": p_val,
        "ci95_low_bp": ci95_low,
        "ci95_high_bp": ci95_high,
        "ci95_crosses_zero": bool(ci95_low <= 0.0),
        "kernel_sha256": eval_kernel_sha256(),
    }


def summarize_daily_series(
    oof_dates: Sequence[str] | np.ndarray,
    daily_bp: Sequence[float] | np.ndarray,
    *,
    lag: int = HAC_DEFAULT_LAG,
) -> dict[str, Any]:
    zeros = np.zeros(len(oof_dates), dtype=np.float64)
    h = paired_daily_hac(oof_dates, zeros, daily_bp, lag=lag)
    arr = np.asarray(daily_bp, dtype=np.float64)
    std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
    sharpe = float(arr.mean() / std * math.sqrt(252.0)) if std > 0.0 else 0.0
    return {
        "n_days": h["n_days"],
        "lag": h["lag"],
        "mean_bp": h["mean_delta_bp"],
        "se_bp": h["se_bp"],
        "t_stat": h["t_stat"],
        "ci95_low_bp": h["ci95_low_bp"],
        "ci95_high_bp": h["ci95_high_bp"],
        "ci95_crosses_zero": h["ci95_crosses_zero"],
        "annualized_sharpe": sharpe,
        "win_days_rate": float(np.mean(arr > 0.0)),
    }


@dataclass(frozen=True)
class SignalEvent:
    """实验脚本输入给冻结评价内核的标准触发请求（实验脚本不得自算盈亏与容量）。"""

    date: str
    code: str
    side: str
    score: float
    max_feature_available_at_ns: int
    decision_at_ns: int
    exec_window_start_ns: int
    exec_window_end_ns: int
    exit_decision_at_ns: int
    pre_bid1: float
    pre_ask1: float
    prior_20d_3m_turnover_median_rmb: float
    pre_halted: bool | None = False
    board: str | None = None
    # 中性锚点：决策后下一 1 分钟 (decision_at, decision_at+60s] 真实成交数据
    entry_1m_vwap: float = 0.0
    entry_1m_volume: float = 0.0
    entry_1m_locked: bool = False
    exit_1m_vwap: float = 0.0
    exit_1m_volume: float = 0.0
    exit_1m_locked: bool = False
    # 悲观锚点：退出决策时刻真实对手一档报价
    exit_bid1: float = 0.0
    exit_ask1: float = 0.0
    exit_halted: bool | None = False
    # 快单实收直打锚点 (causal_next_snap_taker)：严格晚于 decision_at_ns 的下一张 R-clock 快照盘口与动态十档扫单附加损耗
    next_snap_avail_ns: int | None = None
    next_snap_bid1: float = 0.0
    next_snap_ask1: float = 0.0
    next_snap_locked: bool = False
    entry_book_sweep_extra_bp: float | None = None
    exit_book_sweep_extra_bp: float | None = None
    # 跨日复权比率与 F5 顺延清算输入
    adj_ratio: float = 1.0
    f5_exit_price: float | None = None
    f5_exit_date: str | None = None
    f5_exit_clock_ns: int | None = None
    delisted: bool = False
    terminal_mark_price: float | None = None


@dataclass
class AnchorEvalResult:
    anchor_name: str
    position_mode: str
    oof_dates: tuple[str, ...]
    daily_net_bp: tuple[float, ...]
    daily_hac: dict[str, Any]
    total_triggers: int
    filled_trades: int
    active_days: int
    blocked_overlap_count: int
    blocked_entry_lock_count: int
    blocked_no_volume_count: int
    skipped_below_20k_count: int
    f5_deferred_count: int
    by_side: dict[str, Any]
    by_board: dict[str, Any]
    worst_3_months: dict[str, float]
    daily_total_net_bp: tuple[float, ...] = ()
    daily_total_hac: dict[str, Any] | None = None
    vwap_vs_pre_mid_slippage_bp: float | None = None
    gross_mid_bp: float | None = None
    arrival_half_spread_bp: float | None = None
    besm: float | None = None
    besm_after_fee: float | None = None
    waist_80pct: dict[str, Any] | None = None
    principal_rmb: float | None = None
    total_notional_rmb: float | None = None
    total_pnl_rmb: float | None = None
    avg_daily_turnover_pct: float | None = None
    account_daily_pnl_bp: tuple[float, ...] | None = None
    account_daily_hac: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "anchor_name": self.anchor_name,
            "position_mode": self.position_mode,
            "oof_days": len(self.oof_dates),
            "net_bp": float(self.daily_hac["mean_bp"]),
            "daily_hac": self.daily_hac,
            "daily_total_hac": self.daily_total_hac,
            "total_triggers": self.total_triggers,
            "filled_trades": self.filled_trades,
            "active_days": self.active_days,
            "blocked_overlap_count": self.blocked_overlap_count,
            "blocked_entry_lock_count": self.blocked_entry_lock_count,
            "blocked_no_volume_count": self.blocked_no_volume_count,
            "skipped_below_20k_count": self.skipped_below_20k_count,
            "f5_deferred_count": self.f5_deferred_count,
            "by_side": self.by_side,
            "by_board": self.by_board,
            "worst_3_months": self.worst_3_months,
        }
        if self.vwap_vs_pre_mid_slippage_bp is not None:
            out["vwap_vs_pre_mid_slippage_bp"] = self.vwap_vs_pre_mid_slippage_bp
        if self.position_mode == "stage2_unit":
            out.update({
                "gross_mid_bp": self.gross_mid_bp,
                "arrival_half_spread_bp": self.arrival_half_spread_bp,
                "besm": self.besm,
                "besm_after_fee": self.besm_after_fee,
                "waist_80pct": self.waist_80pct,
            })
        else:
            out.update({
                "principal_rmb": self.principal_rmb,
                "total_notional_rmb": self.total_notional_rmb,
                "total_pnl_rmb": self.total_pnl_rmb,
                "avg_daily_turnover_pct": self.avg_daily_turnover_pct,
                "account_daily_hac": self.account_daily_hac,
            })
        assert_zero_security_codes(out)
        return out


@dataclass(frozen=True)
class DualAnchorReport:
    position_mode: str
    oof_dates: tuple[str, ...]
    neutral_vwap: AnchorEvalResult
    pessimistic_touch: AnchorEvalResult
    causal_next_snap_taker: AnchorEvalResult | None = None
    passive_vwap_unpenalized: AnchorEvalResult | None = None
    kernel_sha256: str = field(default_factory=eval_kernel_sha256)
    database_queries: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": "t0fp.dual_anchor_eval_report.v2",
            "kernel_sha256": self.kernel_sha256,
            "database_queries": self.database_queries,
            "position_mode": self.position_mode,
            "max_date": max(self.oof_dates) if self.oof_dates else DEV_MAX_DATE,
            "oof_days": len(self.oof_dates),
            "neutral_vwap": self.neutral_vwap.to_dict(),
            "pessimistic_touch": self.pessimistic_touch.to_dict(),
        }
        if self.causal_next_snap_taker is not None:
            payload["causal_next_snap_taker"] = self.causal_next_snap_taker.to_dict()
        if self.passive_vwap_unpenalized is not None:
            payload["passive_vwap_unpenalized"] = self.passive_vwap_unpenalized.to_dict()
        assert_zero_security_codes(payload)
        return payload


def _resolve_f5_return_and_release(
    ev: SignalEvent,
    entry_price: float,
    *,
    f5_quotes_by_code: Mapping[str, Sequence[Quote]] | None,
    through_date: str,
) -> tuple[float, str, int]:
    """退出锁死时走 F5 确定性顺延清算，返回 (gross_return_bp, actual_exit_date_or_open, release_abs_ns)。"""
    need_bid = ev.side == "buy"
    if f5_quotes_by_code is not None and ev.code in f5_quotes_by_code:
        pos = f5(
            f5_quotes_by_code[ev.code],
            "long" if need_bid else "short",
            entry_price,
            ev.date,
            ev.exit_decision_at_ns,
            through=through_date,
            delisted=ev.delisted,
            last_mark=ev.terminal_mark_price if ev.terminal_mark_price is not None else entry_price,
        )
        gross_bp = 1e4 * float(pos.planned_return())
        if pos.terminal == "marked":
            return gross_bp, "open", _offset(through_date) + DAY - 1
        if pos.terminal == "delisted":
            return gross_bp, through_date, _offset(through_date) + DAY - 1
        rel_ns = int(pos.released)
        rel_day = (pd.Timestamp("1970-01-01") + pd.Timedelta(days=int(rel_ns // DAY))).strftime("%Y-%m-%d")
        return gross_bp, dev(rel_day), rel_ns

    if ev.delisted:
        mat_d = dev(ev.f5_exit_date) if ev.f5_exit_date and ev.f5_exit_date != "open" else through_date
        return (-10000.0 if need_bid else 0.0), mat_d, _offset(mat_d) + DAY - 1

    if ev.f5_exit_price is not None and math.isfinite(ev.f5_exit_price) and ev.f5_exit_price > 0.0:
        px_out = float(ev.f5_exit_price) * float(ev.adj_ratio)
        ret = (px_out / entry_price - 1.0) if need_bid else (entry_price / px_out - 1.0)
        if ev.f5_exit_date is None or ev.f5_exit_date == "open":
            return ret * 1e4, "open", _offset(through_date) + DAY - 1
        mat_d = dev(ev.f5_exit_date)
        if mat_d < ev.date:
            raise ValueError(f"F5 顺延清算日期早于进场日: {mat_d} < {ev.date}")
        clk = int(ev.f5_exit_clock_ns) if ev.f5_exit_clock_ns is not None else CLOSE_PM
        rel_ns = _offset(mat_d) + clk
        if rel_ns <= _offset(ev.date) + ev.exit_decision_at_ns:
            rel_ns = _offset(mat_d) + max(clk, ev.exit_decision_at_ns + MINUTE)
        return ret * 1e4, mat_d, rel_ns

    if ev.terminal_mark_price is not None and math.isfinite(ev.terminal_mark_price) and ev.terminal_mark_price > 0.0:
        px_out = float(ev.terminal_mark_price) * float(ev.adj_ratio)
        ret = (px_out / entry_price - 1.0) if need_bid else (entry_price / px_out - 1.0)
        return ret * 1e4, "open", _offset(through_date) + DAY - 1

    raise ValueError("退出锁死但未提供 F5 顺延成交轨迹或终端估值价格")


def _compute_waist_mask_by_day(events: Sequence[SignalEvent]) -> np.ndarray:
    """按交易日内事前流动性 (prior_20d_3m_turnover_median_rmb) 标记腰部 [10%, 90%) 候选。"""
    n = len(events)
    if n == 0:
        return np.zeros(0, dtype=bool)
    dates = np.array([e.date for e in events], dtype=object)
    liq = np.array(
        [
            float(e.prior_20d_3m_turnover_median_rmb)
            if math.isfinite(e.prior_20d_3m_turnover_median_rmb)
            else 0.0
            for e in events
        ],
        dtype=np.float64,
    )
    mask = np.zeros(n, dtype=bool)
    for d in set(dates.tolist()):
        idx = np.flatnonzero(dates == d)
        if len(idx) >= 5:
            pct = (rankdata(liq[idx], method="average") - 0.5) / len(idx)
            mask[idx] = (pct >= 0.10) & (pct < 0.90)
        else:
            mask[idx] = True
    return mask


def _worst_three_months(oof_dates: Sequence[str], daily_vals: np.ndarray) -> dict[str, float]:
    months = sorted({d[:7] for d in oof_dates})
    m_arr = np.array([d[:7] for d in oof_dates], dtype=object)
    by_m = {m: float(daily_vals[m_arr == m].mean()) for m in months}
    return dict(sorted(by_m.items(), key=lambda kv: (kv[1], kv[0]))[:3])


def _evaluate_single_anchor(
    *,
    anchor_name: str,
    ordered_events: Sequence[SignalEvent],
    waist_flags: np.ndarray,
    oof_dates: tuple[str, ...],
    position_mode: str,
    book_depth: BookDepthTable,
    initial_inventories: Mapping[tuple[str, str], T1StockInventory] | None,
    default_t1_sellable_shares: int,
    default_t1_buy_quota_rmb: float,
    principal_rmb: float,
    f5_quotes_by_code: Mapping[str, Sequence[Quote]] | None,
    through_date: str,
) -> AnchorEvalResult:
    day_to_idx = {d: i for i, d in enumerate(oof_dates)}
    n_days = len(oof_dates)

    active_locks: dict[tuple[str, str], int] = {}
    inventories: dict[tuple[str, str], T1StockInventory] = {}
    if initial_inventories is not None:
        for k, inv in initial_inventories.items():
            inventories[k] = T1StockInventory(int(inv.sellable_shares), float(inv.buy_quota_rmb))

    blocked_overlap = 0
    blocked_entry_lock = 0
    blocked_no_vol = 0
    skipped_20k = 0
    f5_count = 0
    filled_trades = 0

    day_net_sum = np.zeros(n_days, dtype=np.float64)
    day_weight_sum = np.zeros(n_days, dtype=np.float64)
    day_pnl_rmb = np.zeros(n_days, dtype=np.float64)
    day_notional_rmb = np.zeros(n_days, dtype=np.float64)
    day_gross_mid_sum = np.zeros(n_days, dtype=np.float64)
    day_half_sp_sum = np.zeros(n_days, dtype=np.float64)
    day_count = np.zeros(n_days, dtype=np.int64)
    vwap_slippage_samples: list[float] = []

    side_acc = {
        s: {
            "net_sum": np.zeros(n_days, dtype=np.float64),
            "w_sum": np.zeros(n_days, dtype=np.float64),
            "pnl_rmb": np.zeros(n_days, dtype=np.float64),
            "gross_mid": np.zeros(n_days, dtype=np.float64),
            "half_sp": np.zeros(n_days, dtype=np.float64),
            "cnt": 0,
        }
        for s in SIDES
    }
    board_acc = {
        b: {
            "net_sum": np.zeros(n_days, dtype=np.float64),
            "w_sum": np.zeros(n_days, dtype=np.float64),
            "pnl_rmb": np.zeros(n_days, dtype=np.float64),
            "gross_mid": np.zeros(n_days, dtype=np.float64),
            "half_sp": np.zeros(n_days, dtype=np.float64),
            "cnt": 0,
        }
        for b in BOARDS
    }
    waist_net_sum = np.zeros(n_days, dtype=np.float64)
    waist_w_sum = np.zeros(n_days, dtype=np.float64)
    waist_gross_sum = np.zeros(n_days, dtype=np.float64)
    waist_half_sum = np.zeros(n_days, dtype=np.float64)
    waist_cnt = 0

    for ev_i, ev in enumerate(ordered_events):
        d_idx = day_to_idx[ev.date]
        board = infer_board(ev.code, ev.board)
        t_now_abs = _offset(ev.date) + int(ev.decision_at_ns)

        # ④ 单股在途持仓互斥锁：同一 (code, side) 在 [t_entry, t_actual_exit] 未平仓前硬拦截重复开仓
        lock_key = (ev.code, ev.side)
        locked_until = active_locks.get(lock_key)
        if locked_until is not None and t_now_abs <= locked_until:
            blocked_overlap += 1
            continue

        # 入场可成交性门禁：停牌（含 None fail-closed）或一字涨跌停锁死 (ask1<=0 或 bid1<=0 或倒挂) 严格记 0 仓位 0 盈亏
        if (
            ev.pre_halted is not False
            or not (math.isfinite(ev.pre_bid1) and math.isfinite(ev.pre_ask1))
            or ev.pre_bid1 <= 0.0
            or ev.pre_ask1 <= 0.0
            or ev.pre_ask1 < ev.pre_bid1
        ):
            blocked_entry_lock += 1
            continue

        if anchor_name in ("neutral_vwap", "passive_vwap_unpenalized"):
            if (
                ev.entry_1m_locked
                or not (math.isfinite(ev.entry_1m_volume) and ev.entry_1m_volume > 0.0)
                or not (math.isfinite(ev.entry_1m_vwap) and ev.entry_1m_vwap > 0.0)
            ):
                blocked_no_vol += 1
                continue
        elif anchor_name == "causal_next_snap_taker" and ev.next_snap_avail_ns is not None:
            if (
                ev.next_snap_locked
                or not (math.isfinite(ev.next_snap_bid1) and math.isfinite(ev.next_snap_ask1))
                or ev.next_snap_bid1 <= 0.0
                or ev.next_snap_ask1 <= 0.0
                or ev.next_snap_ask1 < ev.next_snap_bid1
            ):
                blocked_entry_lock += 1
                continue

        # ⑤ 冻结仓位计算（仅用 <= decision_at 已知价格与事前 20 日中位成交额）
        if position_mode == "stage2_unit":
            shares = 1
            ref_px = 0.5 * (ev.pre_bid1 + ev.pre_ask1)
        else:
            inv_key = (ev.date, ev.code)
            if inv_key not in inventories:
                inventories[inv_key] = T1StockInventory(
                    int(default_t1_sellable_shares),
                    float(default_t1_buy_quota_rmb),
                )
            inv_obj = inventories[inv_key]
            ref_px = float(ev.pre_ask1 if ev.side == "buy" else ev.pre_bid1)
            shares, planned_rmb, reason = size_compromise_100k_order(
                board=board,
                side=ev.side,
                ref_price=ref_px,
                prior_20d_3m_turnover_median_rmb=ev.prior_20d_3m_turnover_median_rmb,
                inventory=inv_obj,
            )
            if shares <= 0:
                if reason in ("below_20k_min_notional", "below_20k_after_lot_rounding"):
                    skipped_20k += 1
                continue
            if ev.side == "sell":
                inv_obj.sellable_shares -= shares
            else:
                inv_obj.buy_quota_rmb = max(0.0, inv_obj.buy_quota_rmb - planned_rmb)

        pre_mid = 0.5 * (ev.pre_bid1 + ev.pre_ask1)
        arrival_half_bp = 0.5 * (ev.pre_ask1 - ev.pre_bid1) / pre_mid * 1e4
        pre_full_spread_bp = 2.0 * arrival_half_bp
        need_bid_exit = ev.side == "buy"

        # 核算毛中价收益（用于 stage2_unit BESM = 毛中价收益 / 到达半价差）
        exit_both_ok = (
            ev.exit_halted is False
            and math.isfinite(ev.exit_bid1)
            and math.isfinite(ev.exit_ask1)
            and ev.exit_bid1 > 0.0
            and ev.exit_ask1 >= ev.exit_bid1
        )
        exit_own_touch_ok = (
            ev.exit_halted is False
            and (
                (math.isfinite(ev.exit_bid1) and ev.exit_bid1 > 0.0)
                if need_bid_exit
                else (math.isfinite(ev.exit_ask1) and ev.exit_ask1 > 0.0)
            )
        )
        if exit_both_ok:
            exit_mid_px = 0.5 * (ev.exit_bid1 + ev.exit_ask1) * float(ev.adj_ratio)
            gross_mid_ret_bp = (
                (exit_mid_px / pre_mid - 1.0) * 1e4
                if need_bid_exit
                else (pre_mid / exit_mid_px - 1.0) * 1e4
            )
        elif exit_own_touch_ok:
            touch_px = (ev.exit_bid1 if need_bid_exit else ev.exit_ask1) * float(ev.adj_ratio)
            gross_mid_ret_bp = (
                (touch_px / pre_mid - 1.0) * 1e4
                if need_bid_exit
                else (pre_mid / touch_px - 1.0) * 1e4
            )
        else:
            gross_mid_ret_bp, _, _ = _resolve_f5_return_and_release(
                ev,
                pre_mid,
                f5_quotes_by_code=f5_quotes_by_code,
                through_date=through_date,
            )

        # ⑥ 分别按快单实收下一快照尺、无双扣被动 VWAP 尺、传统中性 VWAP 尺与悲观对手价尺清算
        if anchor_name in ("neutral_vwap", "passive_vwap_unpenalized"):
            px_in = float(ev.entry_1m_vwap)
            in_slip_bp = ((px_in / pre_mid - 1.0) if need_bid_exit else (pre_mid / px_in - 1.0)) * 1e4
            vwap_slippage_samples.append(float(in_slip_bp))
            immediate_ok = (
                not ev.exit_1m_locked
                and ev.exit_halted is False
                and math.isfinite(ev.exit_1m_volume)
                and ev.exit_1m_volume > 0.0
                and math.isfinite(ev.exit_1m_vwap)
                and ev.exit_1m_vwap > 0.0
                and (exit_own_touch_ok or (ev.exit_bid1 == 0.0 and ev.exit_ask1 == 0.0))
            )
            if immediate_ok:
                px_out = float(ev.exit_1m_vwap) * float(ev.adj_ratio)
                gross_exec_bp = (
                    (px_out / px_in - 1.0) * 1e4
                    if need_bid_exit
                    else (px_in / px_out - 1.0) * 1e4
                )
                t_release_abs = _offset(ev.date) + min(DAY - 1, int(ev.exit_decision_at_ns) + MINUTE)
                is_f5 = False
            else:
                gross_exec_bp, _, t_release_abs = _resolve_f5_return_and_release(
                    ev,
                    px_in,
                    f5_quotes_by_code=f5_quotes_by_code,
                    through_date=through_date,
                )
                is_f5 = True
            if anchor_name == "passive_vwap_unpenalized":
                net_bp = gross_exec_bp - FEE_BP
            else:
                net_bp = gross_exec_bp - FEE_BP - 0.5 * pre_full_spread_bp
        else:
            if anchor_name == "causal_next_snap_taker" and ev.next_snap_avail_ns is not None:
                px_in = float(ev.next_snap_ask1 if ev.side == "buy" else ev.next_snap_bid1)
            else:
                px_in = float(ev.pre_ask1 if ev.side == "buy" else ev.pre_bid1)
            if exit_own_touch_ok:
                px_out = float(ev.exit_bid1 if need_bid_exit else ev.exit_ask1) * float(ev.adj_ratio)
                gross_exec_bp = (
                    (px_out / px_in - 1.0) * 1e4
                    if need_bid_exit
                    else (px_in / px_out - 1.0) * 1e4
                )
                t_release_abs = _offset(ev.date) + int(ev.exit_decision_at_ns)
                exit_clk = int(ev.exit_decision_at_ns)
                exit_settled_by_trade = True
                is_f5 = False
            else:
                gross_exec_bp, mat_tag, t_release_abs = _resolve_f5_return_and_release(
                    ev,
                    px_in,
                    f5_quotes_by_code=f5_quotes_by_code,
                    through_date=through_date,
                )
                exit_clk = int(t_release_abs % DAY)
                exit_settled_by_trade = mat_tag != "open" and not ev.delisted
                is_f5 = True

            if anchor_name == "causal_next_snap_taker" and ev.entry_book_sweep_extra_bp is not None:
                c_in = max(0.0, float(ev.entry_book_sweep_extra_bp))
            else:
                c_in = book_depth.lookup_bp(board, int(ev.decision_at_ns), ev.side)
            if book_depth.legs == "both" and exit_settled_by_trade:
                if anchor_name == "causal_next_snap_taker" and ev.exit_book_sweep_extra_bp is not None:
                    c_out = max(0.0, float(ev.exit_book_sweep_extra_bp))
                else:
                    exit_book_side = "sell" if ev.side == "buy" else "buy"
                    c_out = book_depth.lookup_bp(board, exit_clk, exit_book_side)
            else:
                c_out = 0.0
            net_bp = gross_exec_bp - FEE_BP - (c_in + c_out)

        active_locks[lock_key] = max(t_now_abs, int(t_release_abs))
        filled_trades += 1
        if is_f5:
            f5_count += 1

        if position_mode == "stage2_unit":
            w = 1.0
            notional_rmb = 0.0
            pnl_rmb = 0.0
        else:
            notional_rmb = float(shares) * px_in
            w = notional_rmb
            pnl_rmb = notional_rmb * net_bp * 1e-4

        day_net_sum[d_idx] += w * net_bp
        day_weight_sum[d_idx] += w
        day_pnl_rmb[d_idx] += pnl_rmb
        day_notional_rmb[d_idx] += notional_rmb
        day_gross_mid_sum[d_idx] += w * gross_mid_ret_bp
        day_half_sp_sum[d_idx] += w * arrival_half_bp
        day_count[d_idx] += 1

        s_bucket = side_acc[ev.side]
        s_bucket["net_sum"][d_idx] += w * net_bp
        s_bucket["w_sum"][d_idx] += w
        s_bucket["pnl_rmb"][d_idx] += pnl_rmb
        s_bucket["gross_mid"][d_idx] += w * gross_mid_ret_bp
        s_bucket["half_sp"][d_idx] += w * arrival_half_bp
        s_bucket["cnt"] += 1

        b_bucket = board_acc[board]
        b_bucket["net_sum"][d_idx] += w * net_bp
        b_bucket["w_sum"][d_idx] += w
        b_bucket["pnl_rmb"][d_idx] += pnl_rmb
        b_bucket["gross_mid"][d_idx] += w * gross_mid_ret_bp
        b_bucket["half_sp"][d_idx] += w * arrival_half_bp
        b_bucket["cnt"] += 1

        if waist_flags[ev_i]:
            waist_net_sum[d_idx] += w * net_bp
            waist_w_sum[d_idx] += w
            waist_gross_sum[d_idx] += w * gross_mid_ret_bp
            waist_half_sum[d_idx] += w * arrival_half_bp
            waist_cnt += 1

    daily_trade_net_bp = np.divide(
        day_net_sum,
        day_weight_sum,
        out=np.zeros(n_days, dtype=np.float64),
        where=day_weight_sum > 0.0,
    )
    daily_hac = summarize_daily_series(oof_dates, daily_trade_net_bp)
    active_days = int(np.sum(day_count > 0))
    vwap_slip_mean = float(np.mean(vwap_slippage_samples)) if vwap_slippage_samples else None
    if position_mode == "stage2_unit":
        daily_total_series = day_net_sum.copy()
    else:
        daily_total_series = day_pnl_rmb / principal_rmb * 1e4
    daily_total_hac = summarize_daily_series(oof_dates, daily_total_series)

    def _summarize_bucket(b_dict: dict[str, Any]) -> dict[str, Any]:
        w_arr = b_dict["w_sum"]
        d_net = np.divide(
            b_dict["net_sum"],
            w_arr,
            out=np.zeros(n_days, dtype=np.float64),
            where=w_arr > 0.0,
        )
        act = w_arr > 0.0
        g_mean = float(np.mean(b_dict["gross_mid"][act] / w_arr[act])) if act.any() else 0.0
        h_mean = float(np.mean(b_dict["half_sp"][act] / w_arr[act])) if act.any() else 0.0
        res: dict[str, Any] = {
            "filled_trades": int(b_dict["cnt"]),
            "active_days": int(act.sum()),
            "daily_net_bp_hac": summarize_daily_series(oof_dates, d_net),
        }
        if position_mode == "stage2_unit":
            res["gross_mid_bp"] = g_mean
            res["arrival_half_spread_bp"] = h_mean
            res["besm"] = (g_mean / h_mean) if h_mean > 0.0 else None
        else:
            acct_bp = b_dict["pnl_rmb"] / principal_rmb * 1e4
            res["account_daily_hac"] = summarize_daily_series(oof_dates, acct_bp)
        return res

    by_side_out = {s: _summarize_bucket(side_acc[s]) for s in SIDES}
    by_board_out = {b: _summarize_bucket(board_acc[b]) for b in BOARDS}

    if position_mode == "stage2_unit":
        act_mask = day_weight_sum > 0.0
        g_mid = float(np.mean(day_gross_mid_sum[act_mask] / day_weight_sum[act_mask])) if act_mask.any() else 0.0
        h_sp = float(np.mean(day_half_sp_sum[act_mask] / day_weight_sum[act_mask])) if act_mask.any() else 0.0
        besm_val = (g_mid / h_sp) if h_sp > 0.0 else None
        besm_net_fee = ((g_mid - FEE_BP) / h_sp) if h_sp > 0.0 else None

        w_act = waist_w_sum > 0.0
        w_daily = np.divide(
            waist_net_sum,
            waist_w_sum,
            out=np.zeros(n_days, dtype=np.float64),
            where=w_act,
        )
        wg = float(np.mean(waist_gross_sum[w_act] / waist_w_sum[w_act])) if w_act.any() else 0.0
        wh = float(np.mean(waist_half_sum[w_act] / waist_w_sum[w_act])) if w_act.any() else 0.0
        waist_out = {
            "filled_trades": waist_cnt,
            "active_days": int(w_act.sum()),
            "gross_mid_bp": wg,
            "arrival_half_spread_bp": wh,
            "besm": (wg / wh) if wh > 0.0 else None,
            "daily_net_bp_hac": summarize_daily_series(oof_dates, w_daily),
        }
        worst_3m = _worst_three_months(oof_dates, daily_trade_net_bp)
        return AnchorEvalResult(
            anchor_name=anchor_name,
            position_mode=position_mode,
            oof_dates=oof_dates,
            daily_net_bp=tuple(float(x) for x in daily_trade_net_bp),
            daily_hac=daily_hac,
            daily_total_net_bp=tuple(float(x) for x in daily_total_series),
            daily_total_hac=daily_total_hac,
            vwap_vs_pre_mid_slippage_bp=vwap_slip_mean,
            total_triggers=len(ordered_events),
            filled_trades=filled_trades,
            active_days=active_days,
            blocked_overlap_count=blocked_overlap,
            blocked_entry_lock_count=blocked_entry_lock,
            blocked_no_volume_count=blocked_no_vol,
            skipped_below_20k_count=skipped_20k,
            f5_deferred_count=f5_count,
            by_side=by_side_out,
            by_board=by_board_out,
            worst_3_months=worst_3m,
            gross_mid_bp=g_mid,
            arrival_half_spread_bp=h_sp,
            besm=besm_val,
            besm_after_fee=besm_net_fee,
            waist_80pct=waist_out,
        )

    acct_daily_bp = day_pnl_rmb / principal_rmb * 1e4
    acct_hac = summarize_daily_series(oof_dates, acct_daily_bp)
    worst_3m = _worst_three_months(oof_dates, acct_daily_bp)
    return AnchorEvalResult(
        anchor_name=anchor_name,
        position_mode=position_mode,
        oof_dates=oof_dates,
        daily_net_bp=tuple(float(x) for x in daily_trade_net_bp),
        daily_hac=daily_hac,
        daily_total_net_bp=tuple(float(x) for x in daily_total_series),
        daily_total_hac=daily_total_hac,
        vwap_vs_pre_mid_slippage_bp=vwap_slip_mean,
        total_triggers=len(ordered_events),
        filled_trades=filled_trades,
        active_days=active_days,
        blocked_overlap_count=blocked_overlap,
        blocked_entry_lock_count=blocked_entry_lock,
        blocked_no_volume_count=blocked_no_vol,
        skipped_below_20k_count=skipped_20k,
        f5_deferred_count=f5_count,
        by_side=by_side_out,
        by_board=by_board_out,
        worst_3_months=worst_3m,
        principal_rmb=principal_rmb,
        total_notional_rmb=float(day_notional_rmb.sum()),
        total_pnl_rmb=float(day_pnl_rmb.sum()),
        avg_daily_turnover_pct=float(np.mean(day_notional_rmb / principal_rmb * 100.0)),
        account_daily_pnl_bp=tuple(float(x) for x in acct_daily_bp),
        account_daily_hac=acct_hac,
    )


def evaluate_dual_anchor(
    events: Sequence[SignalEvent],
    *,
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    position_mode: str = "stage2_unit",
    initial_inventories: Mapping[tuple[str, str], T1StockInventory] | None = None,
    default_t1_sellable_shares: int = 20_000,
    default_t1_buy_quota_rmb: float = TARGET_NOTIONAL_RMB,
    principal_rmb: float = DEFAULT_PRINCIPAL_RMB,
    f5_quotes_by_code: Mapping[str, Sequence[Quote]] | None = None,
    through_date: str = END,
) -> DualAnchorReport:
    """单一冻结双锚评价入口：
    1) 强制校验全体触发事件的三时间戳因果链；
    2) 按 (date, decision_at_ns, -score) 时间因果序扫描，执行同股同侧在途持仓互斥锁与 F5 顺延清算；
    3) 同步输出 neutral_vwap 与 pessimistic_touch 双锚点日度聚类报告，自动嵌入 kernel_sha256。
    """
    if position_mode not in POSITION_MODES:
        raise ValueError(f"position_mode 必须为 {POSITION_MODES}: {position_mode!r}")
    if principal_rmb <= 0.0 or not math.isfinite(principal_rmb):
        raise ValueError("principal_rmb 必须为有限正数")
    dev(through_date)

    checked_oof = tuple(dev(str(d)) for d in oof_dates)
    if len(checked_oof) < 2 or len(set(checked_oof)) != len(checked_oof):
        raise ValueError("oof_dates 必须为至少 2 个无重复的合法开发期交易日")
    if len(checked_oof) > MAX_OOF_TRADING_DAYS or any(d < OOF for d in checked_oof):
        raise ValueError("oof_dates 必须严格位于 [2024-07-01, 2025-09-30] 折外窗口 (N <= 308)")
    if list(checked_oof) != sorted(checked_oof):
        raise ValueError("oof_dates 必须按日期递增排序")
    oof_set = set(checked_oof)

    if events:
        assert_three_timestamp_causality(
            [e.max_feature_available_at_ns for e in events],
            [e.decision_at_ns for e in events],
            [e.exec_window_start_ns for e in events],
            [e.exec_window_end_ns for e in events],
            [e.exit_decision_at_ns for e in events],
        )
        for e in events:
            dev(e.date)
            if e.date not in oof_set:
                raise ValueError(f"触发事件日期 {e.date} 不在已登记的 OOF 评估日历中")
            if e.side not in SIDES:
                raise ValueError(f"非法交易方向: {e.side!r}")
            if not math.isfinite(e.score):
                raise ValueError("信号分数必须为有限浮点数")
            if e.next_snap_avail_ns is not None:
                if type(e.next_snap_avail_ns) is not int or e.next_snap_avail_ns <= int(e.decision_at_ns):
                    raise CausalLeakageError(
                        f"next_snap_avail_ns ({e.next_snap_avail_ns}) 必须严格晚于 decision_at_ns ({e.decision_at_ns})"
                    )
                if e.next_snap_avail_ns >= int(e.exit_decision_at_ns):
                    raise CausalLeakageError(
                        f"next_snap_avail_ns ({e.next_snap_avail_ns}) 必须严格早于 exit_decision_at_ns ({e.exit_decision_at_ns})"
                    )

    ordered = sorted(
        events,
        key=lambda e: (e.date, int(e.decision_at_ns), -float(e.score), e.code, e.side),
    )
    waist_flags = _compute_waist_mask_by_day(ordered)

    neutral = _evaluate_single_anchor(
        anchor_name="neutral_vwap",
        ordered_events=ordered,
        waist_flags=waist_flags,
        oof_dates=checked_oof,
        position_mode=position_mode,
        book_depth=book_depth,
        initial_inventories=initial_inventories,
        default_t1_sellable_shares=default_t1_sellable_shares,
        default_t1_buy_quota_rmb=default_t1_buy_quota_rmb,
        principal_rmb=principal_rmb,
        f5_quotes_by_code=f5_quotes_by_code,
        through_date=through_date,
    )
    pessimistic = _evaluate_single_anchor(
        anchor_name="pessimistic_touch",
        ordered_events=ordered,
        waist_flags=waist_flags,
        oof_dates=checked_oof,
        position_mode=position_mode,
        book_depth=book_depth,
        initial_inventories=initial_inventories,
        default_t1_sellable_shares=default_t1_sellable_shares,
        default_t1_buy_quota_rmb=default_t1_buy_quota_rmb,
        principal_rmb=principal_rmb,
        f5_quotes_by_code=f5_quotes_by_code,
        through_date=through_date,
    )
    next_snap_taker = _evaluate_single_anchor(
        anchor_name="causal_next_snap_taker",
        ordered_events=ordered,
        waist_flags=waist_flags,
        oof_dates=checked_oof,
        position_mode=position_mode,
        book_depth=book_depth,
        initial_inventories=initial_inventories,
        default_t1_sellable_shares=default_t1_sellable_shares,
        default_t1_buy_quota_rmb=default_t1_buy_quota_rmb,
        principal_rmb=principal_rmb,
        f5_quotes_by_code=f5_quotes_by_code,
        through_date=through_date,
    )
    passive_unpenalized = _evaluate_single_anchor(
        anchor_name="passive_vwap_unpenalized",
        ordered_events=ordered,
        waist_flags=waist_flags,
        oof_dates=checked_oof,
        position_mode=position_mode,
        book_depth=book_depth,
        initial_inventories=initial_inventories,
        default_t1_sellable_shares=default_t1_sellable_shares,
        default_t1_buy_quota_rmb=default_t1_buy_quota_rmb,
        principal_rmb=principal_rmb,
        f5_quotes_by_code=f5_quotes_by_code,
        through_date=through_date,
    )

    return DualAnchorReport(
        position_mode=position_mode,
        oof_dates=checked_oof,
        neutral_vwap=neutral,
        pessimistic_touch=pessimistic,
        causal_next_snap_taker=next_snap_taker,
        passive_vwap_unpenalized=passive_unpenalized,
    )


def compare_dual_anchor_reports(
    baseline: DualAnchorReport,
    candidate: DualAnchorReport,
    *,
    lag: int = HAC_DEFAULT_LAG,
    baseline_gating: Mapping[str, Any] | None = None,
    candidate_gating: Mapping[str, Any] | None = None,
    varied_dimension: str = "features",
) -> dict[str, Any]:
    """在完全相同的 OOF 日度日历上计算新旧模型配对差 Δr_d 的 Newey-West HAC(lag=5) 统计量：
    同时输出防稀释的『日累计总净收益增量 (*_total_delta)』与单笔效率增量 (*_delta)，并硬拦截不对称基线。
    """
    if baseline.oof_dates != candidate.oof_dates or baseline.position_mode != candidate.position_mode:
        raise ValueError("新旧 DualAnchorReport 的 OOF 日历或仓位模式不一致，禁止跨口径混比")
    if baseline_gating is not None or candidate_gating is not None:
        if baseline_gating is None or candidate_gating is None:
            raise ValueError("提供门控校验时须同时传入 baseline_gating 与 candidate_gating")
        assert_symmetric_arm_gating(
            baseline_gating,
            candidate_gating,
            varied_dimension=varied_dimension,
        )

    if baseline.position_mode == "stage2_unit":
        n_base, n_cand = baseline.neutral_vwap.daily_net_bp, candidate.neutral_vwap.daily_net_bp
        p_base, p_cand = baseline.pessimistic_touch.daily_net_bp, candidate.pessimistic_touch.daily_net_bp
    else:
        assert baseline.neutral_vwap.account_daily_pnl_bp is not None
        assert candidate.neutral_vwap.account_daily_pnl_bp is not None
        assert baseline.pessimistic_touch.account_daily_pnl_bp is not None
        assert candidate.pessimistic_touch.account_daily_pnl_bp is not None
        n_base, n_cand = baseline.neutral_vwap.account_daily_pnl_bp, candidate.neutral_vwap.account_daily_pnl_bp
        p_base, p_cand = baseline.pessimistic_touch.account_daily_pnl_bp, candidate.pessimistic_touch.account_daily_pnl_bp

    out: dict[str, Any] = {
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "position_mode": baseline.position_mode,
        "oof_days": len(baseline.oof_dates),
        "neutral_vwap_delta": paired_daily_hac(baseline.oof_dates, n_base, n_cand, lag=lag),
        "pessimistic_touch_delta": paired_daily_hac(baseline.oof_dates, p_base, p_cand, lag=lag),
        "neutral_vwap_total_delta": paired_daily_hac(
            baseline.oof_dates,
            baseline.neutral_vwap.daily_total_net_bp,
            candidate.neutral_vwap.daily_total_net_bp,
            lag=lag,
        ),
        "pessimistic_touch_total_delta": paired_daily_hac(
            baseline.oof_dates,
            baseline.pessimistic_touch.daily_total_net_bp,
            candidate.pessimistic_touch.daily_total_net_bp,
            lag=lag,
        ),
    }
    if baseline.causal_next_snap_taker is not None and candidate.causal_next_snap_taker is not None:
        out["causal_next_snap_taker_delta"] = paired_daily_hac(
            baseline.oof_dates,
            baseline.causal_next_snap_taker.daily_net_bp,
            candidate.causal_next_snap_taker.daily_net_bp,
            lag=lag,
        )
        out["causal_next_snap_taker_total_delta"] = paired_daily_hac(
            baseline.oof_dates,
            baseline.causal_next_snap_taker.daily_total_net_bp,
            candidate.causal_next_snap_taker.daily_total_net_bp,
            lag=lag,
        )
    assert_zero_security_codes(out)
    return out


class TrialLedger:
    """⑦ 持久化多重检验与同族停滞熔断台账 (trial_ledger.json)。

    - 深市 XSHE 初始化诚实继承前序 3 次未采纳试跑 (initial_inherited_trials=3 -> 初始 trial_count == 3)；
    - 每次登记波次累加 trial_count，计算多重比较 Bonferroni 等效临界 z 值；
    - 同一 hypothesis_family 连续 max_nonpositive_streak (默认 2) 波 95% 置信下限 <= 0 时，
      自动置位 stagnation_circuit_breaker = True。
    """

    def __init__(
        self,
        ledger_path: str | Path,
        *,
        market: str = "XSHE",
        initial_inherited_trials: int | None = None,
        max_nonpositive_streak: int = 2,
    ) -> None:
        if market not in ("XSHE", "XSHG"):
            raise ValueError(f"未知市场: {market!r}")
        default_init = DEFAULT_XSHE_INHERITED_TRIALS if market == "XSHE" else 0
        init_count = default_init if initial_inherited_trials is None else int(initial_inherited_trials)
        if market == "XSHE" and init_count < DEFAULT_XSHE_INHERITED_TRIALS:
            raise ValueError(
                f"深市 XSHE 台账必须诚实继承至少 {DEFAULT_XSHE_INHERITED_TRIALS} 次前序未采纳试跑"
            )
        if init_count < 0 or max_nonpositive_streak < 1:
            raise ValueError("非法台账初始化参数")

        self.path = Path(ledger_path)
        self.market = market
        self.initial_inherited_trials = init_count
        self.max_nonpositive_streak = int(max_nonpositive_streak)
        self.inherited_notes = list(DEFAULT_XSHE_INHERITED_NOTES) if market == "XSHE" else []
        self.trials: list[dict[str, Any]] = []
        self.family_streaks: dict[str, int] = {}
        self.family_breakers: dict[str, bool] = {}

        if self.path.exists():
            self._load()
        else:
            self.save()

    @property
    def trial_count(self) -> int:
        return self.initial_inherited_trials + len(self.trials)

    @property
    def stagnation_circuit_breaker(self) -> bool:
        return any(self.family_breakers.values())

    @property
    def tripped_families(self) -> frozenset[str]:
        return frozenset(fam for fam, tripped in self.family_breakers.items() if tripped)

    def _load(self) -> None:
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        if doc.get("market") != self.market:
            raise ValueError("trial_ledger.json 市场身份不匹配")
        loaded_init = int(doc["initial_inherited_trials"])
        if self.market == "XSHE" and loaded_init < DEFAULT_XSHE_INHERITED_TRIALS:
            raise ValueError("已存 XSHE trial_ledger.json initial_inherited_trials < 3，拒绝加载瞒报台账")
        self.initial_inherited_trials = loaded_init
        self.max_nonpositive_streak = int(doc.get("max_nonpositive_streak", self.max_nonpositive_streak))
        self.inherited_notes = list(doc.get("inherited_notes", self.inherited_notes))
        self.trials = list(doc.get("trials", []))
        self.family_streaks = {str(k): int(v) for k, v in doc.get("family_streaks", {}).items()}
        self.family_breakers = {str(k): bool(v) for k, v in doc.get("family_breakers", {}).items()}

    def to_dict(self) -> dict[str, Any]:
        eff_m = max(1, self.trial_count)
        bonf_z = float(norm.ppf(1.0 - 0.025 / eff_m))
        doc = {
            "schema": "t0fp.trial_ledger.v1",
            "kernel_sha256": eval_kernel_sha256(),
            "database_queries": 0,
            "market": self.market,
            "initial_inherited_trials": self.initial_inherited_trials,
            "recorded_new_trials": len(self.trials),
            "trial_count": self.trial_count,
            "bonferroni_two_sided_95_z": bonf_z,
            "max_nonpositive_streak": self.max_nonpositive_streak,
            "stagnation_circuit_breaker": self.stagnation_circuit_breaker,
            "tripped_families": sorted(self.tripped_families),
            "family_streaks": dict(sorted(self.family_streaks.items())),
            "family_breakers": dict(sorted(self.family_breakers.items())),
            "inherited_notes": self.inherited_notes,
            "trials": self.trials,
        }
        assert_zero_security_codes(doc)
        return doc

    def save(self) -> dict[str, Any]:
        doc = self.to_dict()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        tmp.write_bytes(payload)
        tmp.replace(self.path)
        return doc

    def record_wave(
        self,
        *,
        wave_id: str,
        hypothesis_family: str,
        neutral_hac: Mapping[str, Any],
        pessimistic_hac: Mapping[str, Any] | None = None,
        allow_record_if_tripped: bool = False,
        scope_expanded: bool = False,
        metric_aggregation: str = "daily_total",
    ) -> dict[str, Any]:
        """登记一次完整 OOF 波次实验结果，更新多重检验计数与假说族连续跨零熔断状态。
        当 scope_expanded=True 时，硬拦截使用 per_trade_mean 污染熔断台账（防边际稀释误杀）。
        """
        if scope_expanded and metric_aggregation == "per_trade_mean":
            raise DilutionParadoxError(
                "扩时点/扩覆盖波次严禁用单笔算术均值 (per_trade_mean) 登记 TrialLedger 熔断判据，"
                "必须传入日累计总净收益 (*_total_delta / account_daily_pnl_bp) 统计量"
            )
        w_id = str(wave_id).strip()
        fam = str(hypothesis_family).strip()
        if not w_id or not fam:
            raise ValueError("wave_id 与 hypothesis_family 不能为空")
        if any(t["wave_id"] == w_id for t in self.trials):
            raise ValueError(f"wave_id {w_id!r} 已在台账登记，禁止重复覆盖")
        if self.family_breakers.get(fam, False) and not allow_record_if_tripped:
            raise StagnationCircuitBreakerError(
                f"假说族 {fam!r} 已触发连续 {self.max_nonpositive_streak} 波 95% 区间下限 <= 0 熔断，禁止继续追加同族试跑"
            )

        n_days = int(neutral_hac["n_days"])
        if not 2 <= n_days <= MAX_OOF_TRADING_DAYS:
            raise ValueError(f"非法 OOF 聚类天数 n_days={n_days}")
        ci95_low = float(neutral_hac["ci95_low_bp"])
        mean_bp = float(neutral_hac.get("mean_delta_bp", neutral_hac.get("mean_bp", 0.0)))
        se_bp = float(neutral_hac["se_bp"])
        t_stat = neutral_hac.get("t_stat")

        nonpositive = ci95_low <= 0.0
        prev_streak = self.family_streaks.get(fam, 0)
        new_streak = (prev_streak + 1) if nonpositive else 0
        tripped_now = bool(new_streak >= self.max_nonpositive_streak)

        self.family_streaks[fam] = new_streak
        self.family_breakers[fam] = self.family_breakers.get(fam, False) or tripped_now

        new_index = self.trial_count + 1
        bonf_z = float(norm.ppf(1.0 - 0.025 / max(1, new_index)))
        bonf_ci95_low = float(mean_bp - bonf_z * se_bp)

        entry: dict[str, Any] = {
            "trial_number": new_index,
            "wave_id": w_id,
            "hypothesis_family": fam,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n_oof_days": n_days,
            "neutral_mean_bp": mean_bp,
            "neutral_se_bp": se_bp,
            "neutral_t_stat": None if t_stat is None else float(t_stat),
            "neutral_ci95_low_bp": ci95_low,
            "bonferroni_ci95_low_bp": bonf_ci95_low,
            "ci95_low_nonpositive": nonpositive,
            "family_consecutive_nonpositive_waves": new_streak,
            "family_circuit_breaker_tripped": self.family_breakers[fam],
            "kernel_sha256": eval_kernel_sha256(),
        }
        if pessimistic_hac is not None:
            p_mean = float(pessimistic_hac.get("mean_delta_bp", pessimistic_hac.get("mean_bp", 0.0)))
            entry["pessimistic_mean_bp"] = p_mean
            entry["pessimistic_ci95_low_bp"] = float(pessimistic_hac["ci95_low_bp"])

        assert_zero_security_codes(entry)
        self.trials.append(entry)
        self.save()
        return entry
