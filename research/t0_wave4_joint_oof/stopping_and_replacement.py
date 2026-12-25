"""AC2 / W4-P1 / W4-P3 / W4-P4 / W4-P5 / W4-P6 / W4-P7：连续最优停时与互斥资金体制人民币换仓引擎。"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_relay_ledger.dynamic_t1_ledger import (
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
)

from .continuous_sizing import _norm_board_code, compute_continuous_price_cage, select_cage_base_price

CLOSE_CUTOFF_NS_145657 = ((14 * 60 + 56) * 60 + 57) * 1_000_000_000
AM_CLOSE_NS = (11 * 60 + 30) * 60 * 1_000_000_000
PM_OPEN_NS = (13 * 60 + 0) * 60 * 1_000_000_000
MINUTE_NS = 60_000_000_000

TRIGGER_KIND_GRID = 0
TRIGGER_KIND_OFFENSIVE_MASK = 0x07
TRIGGER_KIND_DEFENSIVE_MASK = 0x38

HORIZON_MINUTES_GRID: tuple[tuple[str, float], ...] = (
    ("3m", 3.0),
    ("5m", 5.0),
    ("15m", 15.0),
    ("30m", 30.0),
    ("60m", 60.0),
)
_HORIZON_MINUTES_MAP: dict[str, float] = dict(HORIZON_MINUTES_GRID)


def is_defensive_only_wakeup(trigger_kind: int | np.ndarray) -> Any:
    """Snap v3 防守型唤醒位判定：(tk != 0) & ((tk & 0x07) == 0) & ((tk & 0x38) != 0)。

    仅防守位亮起时严禁开新仓（亦不混入进攻入场训练样本），但全量进入轨迹由无 L2 依赖的
    ConfirmedWakeupModel + hazard head 评分驱动盘中 Bellman 逃生。
    """
    if isinstance(trigger_kind, np.ndarray):
        tk = trigger_kind.astype(np.int64, copy=False)
        return (tk != 0) & ((tk & TRIGGER_KIND_OFFENSIVE_MASK) == 0) & ((tk & TRIGGER_KIND_DEFENSIVE_MASK) != 0)
    tk_i = int(trigger_kind)
    return bool(
        tk_i != 0
        and (tk_i & TRIGGER_KIND_OFFENSIVE_MASK) == 0
        and (tk_i & TRIGGER_KIND_DEFENSIVE_MASK) != 0
    )


@dataclass(frozen=True)
class StoppingAndReplacementConfig:
    """W4-P3 / P0-3 预热期预登记并锁定的停时迟滞、统一 Bellman 逃生缓冲与换仓参数。"""

    kappa: float = 0.75
    hysteresis_checks_m: int = 2
    theta_hazard_escape: float = 0.15
    switch_hysteresis_rmb: float = 50.0
    close_cutoff_ns: int = CLOSE_CUTOFF_NS_145657
    waiting_option_buffer_rmb: float = 0.0
    bellman_hysteresis_checks_m: int = 2
    min_spread_buffer_mult: float = 0.5
    min_buffer_bp: float = 3.0
    default_f5_tail_loss_bp_10pct: float = 350.0
    default_f5_tail_loss_bp_20pct: float = 600.0

    def __post_init__(self) -> None:
        if not (math.isfinite(self.kappa) and self.kappa >= 0.0):
            raise ValueError(f"kappa 必须为非负有限数: {self.kappa}")
        if int(self.hysteresis_checks_m) < 1:
            raise ValueError(f"hysteresis_checks_m 必须 >= 1: {self.hysteresis_checks_m}")
        if not (0.0 < float(self.theta_hazard_escape) <= 1.0):
            raise ValueError(f"theta_hazard_escape 须位于 (0, 1]: {self.theta_hazard_escape}")
        if not (math.isfinite(self.switch_hysteresis_rmb) and self.switch_hysteresis_rmb >= 0.0):
            raise ValueError(f"switch_hysteresis_rmb 必须为非负有限数: {self.switch_hysteresis_rmb}")
        if not (math.isfinite(self.waiting_option_buffer_rmb) and self.waiting_option_buffer_rmb >= 0.0):
            raise ValueError(f"waiting_option_buffer_rmb 必须为非负有限数: {self.waiting_option_buffer_rmb}")
        if int(self.bellman_hysteresis_checks_m) < 1:
            raise ValueError(f"bellman_hysteresis_checks_m 必须 >= 1: {self.bellman_hysteresis_checks_m}")
        if not (math.isfinite(self.min_spread_buffer_mult) and self.min_spread_buffer_mult >= 0.0):
            raise ValueError(f"min_spread_buffer_mult 必须为非负有限数: {self.min_spread_buffer_mult}")
        if not (math.isfinite(self.min_buffer_bp) and self.min_buffer_bp >= 0.0):
            raise ValueError(f"min_buffer_bp 必须为非负有限数: {self.min_buffer_bp}")
        if not (math.isfinite(self.default_f5_tail_loss_bp_10pct) and self.default_f5_tail_loss_bp_10pct >= 0.0):
            raise ValueError("default_f5_tail_loss_bp_10pct 必须为非负有限数")
        if not (math.isfinite(self.default_f5_tail_loss_bp_20pct) and self.default_f5_tail_loss_bp_20pct >= 0.0):
            raise ValueError("default_f5_tail_loss_bp_20pct 必须为非负有限数")


def default_expected_f5_tail_loss_bp(
    board: str,
    cfg: StoppingAndReplacementConfig | None = None,
) -> float:
    """按涨跌幅板块返回保守默认 F5 锁死尾损预期幅度 E[L_F5 | board] (bp, 正数)。"""
    eff_cfg = cfg if cfg is not None else StoppingAndReplacementConfig()
    b = _norm_board_code(board)
    return float(eff_cfg.default_f5_tail_loss_bp_20pct if b in ("300", "688") else eff_cfg.default_f5_tail_loss_bp_10pct)


def _remaining_trading_minutes_to_cutoff(now_ns: int, close_cutoff_ns: int = CLOSE_CUTOFF_NS_145657) -> float:
    t = int(now_ns)
    cut = int(close_cutoff_ns)
    if t >= cut:
        return 0.0
    lunch_overlap = max(0, min(cut, PM_OPEN_NS) - max(t, AM_CLOSE_NS))
    return float(max(0, (cut - t) - lunch_overlap)) / float(MINUTE_NS)


def remaining_valid_horizons(
    now_ns: int,
    *,
    close_cutoff_ns: int = CLOSE_CUTOFF_NS_145657,
) -> list[str]:
    """W4-P3：按距 14:56:57 的连续交易剩余时间截断候选期限集合。"""
    rem_min = _remaining_trading_minutes_to_cutoff(now_ns, close_cutoff_ns)
    if rem_min <= 0.0:
        return []
    out = [h for h, m in HORIZON_MINUTES_GRID if m <= rem_min + 1e-9]
    out.append("session_end")
    return out


def evaluate_continuation_decision(
    *,
    now_ns: int,
    clock_source: str,
    mu_mid_lcb_by_horizon_bp: Mapping[str, float],
    sigma_delta_v_bp: float,
    p_hazard_adverse: float,
    consecutive_neg_checks: int,
    cfg: StoppingAndReplacementConfig,
    sunk_entry_cost_bp_must_be_zero: float = 0.0,
) -> dict[str, Any]:
    """W4-P1 / W4-P3：连续最优停时评估。

    - 模型延续价值 `mu_mid_lcb` 仅允许在 `grid18` / `confirmed_wakeup` 时刻重算（W4-P3）；
    - `3s_snapshot` 流仅允许用于涨跌停风险逃生 (`p_hazard >= theta_hazard_escape`) 与成交回放；
    - 严禁把沉没进场点差/手续费计入延续价值 `Delta_V_hold`（W4-P1）；
    - 达到 `14:56:57` 无条件强制平仓。
    """
    if clock_source not in ("grid18", "confirmed_wakeup", "unified_intraday", "3s_snapshot"):
        raise ValueError(f"未知时钟源 clock_source={clock_source!r}")
    if float(sunk_entry_cost_bp_must_be_zero) != 0.0:
        raise ValueError(
            f"W4-P1 违约：严禁将沉没进场成本 ({sunk_entry_cost_bp_must_be_zero} bp) 计入延续价值 Delta_V_hold"
        )
    if int(now_ns) >= cfg.close_cutoff_ns:
        return {
            "action": "exit",
            "reason": "close_cutoff_145657",
            "delta_v_hold_bp": 0.0,
            "best_remaining_horizon": None,
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "model_reevaluated": False,
        }
    if float(p_hazard_adverse) >= cfg.theta_hazard_escape:
        return {
            "action": "exit",
            "reason": "hazard_escape",
            "delta_v_hold_bp": 0.0,
            "best_remaining_horizon": None,
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "model_reevaluated": False,
        }
    if clock_source == "3s_snapshot":
        # W4-P3：3s 快照流绝不驱动 L2 模型重算，仅监控风险逃生
        return {
            "action": "hold",
            "reason": "3s_stream_hazard_ok_no_model_reeval",
            "delta_v_hold_bp": None,
            "best_remaining_horizon": None,
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "model_reevaluated": False,
        }

    valid_hs = remaining_valid_horizons(now_ns, close_cutoff_ns=cfg.close_cutoff_ns)
    cands = [
        (h, float(mu_mid_lcb_by_horizon_bp[h]))
        for h in valid_hs
        if h in mu_mid_lcb_by_horizon_bp and math.isfinite(float(mu_mid_lcb_by_horizon_bp[h]))
    ]
    if not cands:
        return {
            "action": "hold",
            "reason": "no_finite_remaining_horizon_curve",
            "delta_v_hold_bp": 0.0,
            "best_remaining_horizon": None,
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "model_reevaluated": True,
        }
    best_h, best_dv = max(cands, key=lambda kv: kv[1])
    thresh = -float(cfg.kappa) * max(0.0, float(sigma_delta_v_bp))
    if best_dv < thresh:
        new_cnt = int(consecutive_neg_checks) + 1
        if new_cnt >= int(cfg.hysteresis_checks_m):
            return {
                "action": "exit",
                "reason": "hysteresis_stopping_exit",
                "delta_v_hold_bp": best_dv,
                "threshold_bp": thresh,
                "best_remaining_horizon": best_h,
                "new_consecutive_neg_checks": new_cnt,
                "model_reevaluated": True,
            }
        return {
            "action": "hold",
            "reason": "hysteresis_wait",
            "delta_v_hold_bp": best_dv,
            "threshold_bp": thresh,
            "best_remaining_horizon": best_h,
            "new_consecutive_neg_checks": new_cnt,
            "model_reevaluated": True,
        }
    return {
        "action": "hold",
        "reason": "positive_continuation_value",
        "delta_v_hold_bp": best_dv,
        "threshold_bp": thresh,
        "best_remaining_horizon": best_h,
        "new_consecutive_neg_checks": 0,
        "model_reevaluated": True,
    }


def evaluate_bellman_continuation_rmb(
    *,
    now_ns: int,
    clock_source: str,
    qty: int,
    mark_price: float,
    board: str,
    mu_mid_lcb_by_horizon_bp: Mapping[str, float],
    p_lock_by_horizon: Mapping[str, float] | float,
    c_sweep_now_bp: float,
    c_maker_by_horizon_bp: Mapping[str, float] | float,
    expected_f5_tail_loss_bp: float | Mapping[str, float] | None = None,
    lambda_t_bp_per_min: float = 0.0,
    consecutive_neg_checks: int = 0,
    cfg: StoppingAndReplacementConfig | None = None,
    sunk_entry_cost_bp_must_be_zero: float = 0.0,
    spread_bp: float | None = None,
    is_urgent_defensive: bool = False,
) -> dict[str, Any]:
    """P0-3 / R1-P0-4：统一人民币 Bellman 净延续价值方程（支持分期限统一 fold_km E[L_F5]）：

    ΔV_RMB(t, h) = q*P*1e-4 * [mu_mid_LCB(t->t+h) - p_lock(t->t+h)*E[L_F5(board, fold_km_h)]
                               + (c_sweep(t) - c_maker(t+h)) - λ_t*h]
    """
    if clock_source not in ("grid18", "confirmed_wakeup", "defensive_wakeup", "unified_intraday", "3s_snapshot"):
        raise ValueError(f"未知时钟源 clock_source={clock_source!r}")
    if float(sunk_entry_cost_bp_must_be_zero) != 0.0:
        raise ValueError(
            f"W4-P1 违约：严禁将沉没进场成本 ({sunk_entry_cost_bp_must_be_zero} bp) 计入延续价值 ΔV_RMB"
        )
    eff_cfg = cfg if cfg is not None else StoppingAndReplacementConfig()
    if int(now_ns) >= eff_cfg.close_cutoff_ns:
        return {
            "action": "exit",
            "reason": "close_cutoff_145657",
            "delta_v_rmb": 0.0,
            "delta_v_by_horizon_rmb": {},
            "best_remaining_horizon": None,
            "threshold_rmb": -float(eff_cfg.waiting_option_buffer_rmb),
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "is_hazard_dominated": False,
            "model_reevaluated": False,
        }
    notional = max(0.0, float(qty) * float(mark_price))
    default_f5_bp = default_expected_f5_tail_loss_bp(board, eff_cfg)
    e_f5_map: Mapping[str, float] | None = (
        expected_f5_tail_loss_bp if isinstance(expected_f5_tail_loss_bp, Mapping) else None
    )
    e_f5_scalar = (
        max(0.0, float(expected_f5_tail_loss_bp))
        if (
            e_f5_map is None
            and expected_f5_tail_loss_bp is not None
            and math.isfinite(float(expected_f5_tail_loss_bp))
        )
        else default_f5_bp
    )
    rem_min = _remaining_trading_minutes_to_cutoff(now_ns, eff_cfg.close_cutoff_ns)
    valid_hs = remaining_valid_horizons(now_ns, close_cutoff_ns=eff_cfg.close_cutoff_ns)
    lam_bp_min = max(0.0, float(lambda_t_bp_per_min))
    c_sw = float(c_sweep_now_bp)

    dv_by_h: dict[str, float] = {}
    meta_by_h: dict[str, tuple[float, float, float, float]] = {}
    for h in valid_hs:
        if h not in mu_mid_lcb_by_horizon_bp:
            continue
        mu_h = float(mu_mid_lcb_by_horizon_bp[h])
        if not math.isfinite(mu_h):
            continue
        if isinstance(p_lock_by_horizon, Mapping):
            raw_p = float(p_lock_by_horizon.get(h, 0.0))
        else:
            raw_p = float(p_lock_by_horizon)
        p_h = min(1.0, max(0.0, raw_p if math.isfinite(raw_p) else 0.0))
        if isinstance(c_maker_by_horizon_bp, Mapping):
            raw_cm = float(c_maker_by_horizon_bp.get(h, 0.0))
        else:
            raw_cm = float(c_maker_by_horizon_bp)
        cm_h = raw_cm if math.isfinite(raw_cm) else 0.0
        if e_f5_map is not None:
            raw_e5 = e_f5_map.get(h)
            e_f5_h = (
                max(0.0, float(raw_e5))
                if raw_e5 is not None and math.isfinite(float(raw_e5))
                else default_f5_bp
            )
        else:
            e_f5_h = e_f5_scalar
        h_min = rem_min if h == "session_end" else float(_HORIZON_MINUTES_MAP.get(h, rem_min))
        net_bp = mu_h - p_h * e_f5_h + (c_sw - cm_h) - lam_bp_min * h_min
        dv_by_h[h] = notional * 1e-4 * net_bp
        meta_by_h[h] = (mu_h, p_h, cm_h, e_f5_h)

    if not dv_by_h:
        return {
            "action": "hold",
            "reason": "no_finite_remaining_horizon_curve",
            "delta_v_rmb": 0.0,
            "delta_v_by_horizon_rmb": {},
            "best_remaining_horizon": None,
            "threshold_rmb": -float(eff_cfg.waiting_option_buffer_rmb),
            "new_consecutive_neg_checks": int(consecutive_neg_checks),
            "is_hazard_dominated": False,
            "model_reevaluated": True,
        }

    best_h, best_dv_rmb = max(dv_by_h.items(), key=lambda kv: kv[1])
    best_mu_bp, best_p_lock, best_cm_bp, best_e_f5_bp = meta_by_h[best_h]
    haz_term_bp = best_p_lock * best_e_f5_bp
    is_haz_dom = bool(haz_term_bp >= max(1.0, abs(best_mu_bp)))
    eff_sp_bp = float(spread_bp) if (spread_bp is not None and math.isfinite(float(spread_bp)) and float(spread_bp) >= 0.0) else 0.0
    spread_buf_bp = max(float(eff_cfg.min_buffer_bp), float(eff_cfg.min_spread_buffer_mult) * eff_sp_bp)
    # 仅在等待缓冲默认未显式调大时生效点差比例下限；近涨跌停紧急防守唤醒或锁死风险主导允许 1 次立即逃生
    thresh_rmb = -max(float(eff_cfg.waiting_option_buffer_rmb), notional * 1e-4 * spread_buf_bp)
    req_checks = (
        1
        if (is_urgent_defensive or clock_source == "defensive_wakeup" or is_haz_dom)
        else int(eff_cfg.bellman_hysteresis_checks_m)
    )
    if best_dv_rmb < thresh_rmb:
        new_cnt = int(consecutive_neg_checks) + 1
        if new_cnt >= req_checks:
            return {
                "action": "exit",
                "reason": "bellman_escape",
                "delta_v_rmb": float(best_dv_rmb),
                "delta_v_by_horizon_rmb": dv_by_h,
                "best_remaining_horizon": best_h,
                "best_mu_mid_lcb_bp": float(best_mu_bp),
                "best_p_lock": float(best_p_lock),
                "expected_f5_tail_loss_bp": float(best_e_f5_bp),
                "exit_cost_diff_bp": float(c_sw - best_cm_bp),
                "threshold_rmb": thresh_rmb,
                "new_consecutive_neg_checks": new_cnt,
                "is_hazard_dominated": is_haz_dom,
                "model_reevaluated": True,
            }
        return {
            "action": "hold",
            "reason": "bellman_hysteresis_wait",
            "delta_v_rmb": float(best_dv_rmb),
            "delta_v_by_horizon_rmb": dv_by_h,
            "best_remaining_horizon": best_h,
            "best_mu_mid_lcb_bp": float(best_mu_bp),
            "best_p_lock": float(best_p_lock),
            "expected_f5_tail_loss_bp": float(best_e_f5_bp),
            "exit_cost_diff_bp": float(c_sw - best_cm_bp),
            "threshold_rmb": thresh_rmb,
            "new_consecutive_neg_checks": new_cnt,
            "is_hazard_dominated": is_haz_dom,
            "model_reevaluated": True,
        }
    return {
        "action": "hold",
        "reason": "positive_bellman_continuation",
        "delta_v_rmb": float(best_dv_rmb),
        "delta_v_by_horizon_rmb": dv_by_h,
        "best_remaining_horizon": best_h,
        "best_mu_mid_lcb_bp": float(best_mu_bp),
        "best_p_lock": float(best_p_lock),
        "expected_f5_tail_loss_bp": float(best_e_f5_bp),
        "exit_cost_diff_bp": float(c_sw - best_cm_bp),
        "threshold_rmb": thresh_rmb,
        "new_consecutive_neg_checks": 0,
        "is_hazard_dominated": False,
        "model_reevaluated": True,
    }


def compute_encumbered_capital_rmb(
    *,
    side: str,
    qty: int,
    base_price: float,
    board: str,
    limit_down_px: float,
    limit_up_px: float,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    bid1: float | None = None,
    ask1: float | None = None,
    last_px: float | None = None,
) -> tuple[float, float]:
    """W4-P4 / W4-P6：按 rules-2023.json 价格笼子计算新单所需冻结资金 C_B（返回 (C_B_rmb, cage_px)）。"""
    q = max(0, int(qty))
    eff_base = select_cage_base_price(
        side=side,
        bid1=bid1,
        ask1=ask1,
        last_px=last_px,
        ref_price=base_price,
    )
    cage_px = compute_continuous_price_cage(eff_base, side, board, limit_down_px, limit_up_px)
    if side == "buy":
        c_b = float(q) * cage_px * (1.0 + float(buy_fee_rate))
    else:
        c_b = float(q) * max(0.0, float(limit_up_px) * (1.0 + float(buy_fee_rate)) - cage_px * (1.0 - float(sell_fee_rate)))
    return float(c_b), float(cage_px)


def compute_capital_regime_and_lambda(
    *,
    free_rmb: float,
    best_challenger_required_rmb: float,
    challenger_edge_bp_per_min: float = 0.0,
) -> dict[str, Any]:
    """W4-P4：严格互斥资金体制。

    `lambda_t == 0` 当且仅当 `free_rmb >= C_B*`（闲置现金体制）；
    `free_rmb < C_B*` 进入资金受限换仓体制（`lambda_t > 0`）。
    """
    f_rmb = max(0.0, float(free_rmb))
    c_star = max(0.0, float(best_challenger_required_rmb))
    if f_rmb + 1e-7 >= c_star:
        return {
            "regime": "idle_cash",
            "lambda_t_bp_per_min": 0.0,
            "replacement_allowed": False,
            "free_rmb": f_rmb,
            "best_challenger_required_rmb": c_star,
        }
    eff_lam = max(1e-6, float(challenger_edge_bp_per_min))
    return {
        "regime": "cash_constrained",
        "lambda_t_bp_per_min": eff_lam,
        "replacement_allowed": True,
        "free_rmb": f_rmb,
        "best_challenger_required_rmb": c_star,
    }


def compute_incumbent_release_rmb(
    *,
    incumbent_side: str,
    filled_shares: int,
    fill_px: float,
    limit_up_px: float,
    is_limit_locked: bool,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
) -> float:
    """W4-P6：计算平仓现有腿 A 确认回执后实际释放的可用资金 R_A。

    - A 涨跌停封死不可成交：`R_A == 0.0`；
    - 买先 A 卖出平仓：`R_A = q_fill * p_fill * (1 - f_s)`；
    - 卖先 A 买回平仓：仅释放准备金余量 `R_A = q_fill * max(0, LU * (1 + f_b) - p_fill * (1 + f_b))`!
    """
    if is_limit_locked or int(filled_shares) <= 0:
        return 0.0
    q = float(int(filled_shares))
    p = float(fill_px)
    if incumbent_side == "buy":
        return max(0.0, q * p * (1.0 - float(sell_fee_rate)))
    if incumbent_side == "sell":
        lu = float(limit_up_px)
        return max(0.0, q * max(0.0, lu * (1.0 + float(buy_fee_rate)) - p * (1.0 + float(buy_fee_rate))))
    raise ValueError(f"未知 incumbent_side={incumbent_side!r}")


def evaluate_rmb_replacement(
    *,
    free_rmb: float,
    challenger_side: str,
    challenger_qty_desired: int,
    challenger_base_px: float,
    challenger_board: str,
    challenger_ld_px: float,
    challenger_lu_px: float,
    challenger_net_edge_lcb_after_ack_bp: float,
    incumbent_side: str,
    incumbent_notional_rmb: float,
    incumbent_filled_shares: int,
    incumbent_expected_exit_px: float,
    incumbent_limit_up_px: float,
    incumbent_is_limit_locked: bool,
    incumbent_rem_hold_bp: float,
    incumbent_exit_cost_ucb_bp: float,
    switch_hysteresis_rmb: float = 50.0,
    maker_fill_prob_a: float = 0.0,
    maker_saving_rmb_a: float = 0.0,
    ack_and_wait_decay_rmb_b: float = 0.0,
    already_acked_release_rmb: float = 0.0,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    challenger_bid1: float | None = None,
    challenger_ask1: float | None = None,
    challenger_last_px: float | None = None,
) -> dict[str, Any]:
    """W4-P4 / W4-P5 / W4-P6 / W4-P7：人民币计价换仓裁决与平仓方式选择。"""
    c_b_desired, cage_px_b = compute_encumbered_capital_rmb(
        side=challenger_side,
        qty=challenger_qty_desired,
        base_price=challenger_base_px,
        board=challenger_board,
        limit_down_px=challenger_ld_px,
        limit_up_px=challenger_lu_px,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        bid1=challenger_bid1,
        ask1=challenger_ask1,
        last_px=challenger_last_px,
    )
    regime_info = compute_capital_regime_and_lambda(
        free_rmb=free_rmb,
        best_challenger_required_rmb=c_b_desired,
    )
    if regime_info["regime"] == "idle_cash":
        return {
            "replace": False,
            "reason": "idle_cash_no_replacement_needed",
            "regime": "idle_cash",
            "net_gain_rmb": 0.0,
            "r_a_expected_rmb": 0.0,
            "c_b_desired_rmb": c_b_desired,
            "cage_px_b": cage_px_b,
            "fundable_qty_b": int(challenger_qty_desired),
            "fundable_notional_b_rmb": float(challenger_qty_desired) * float(challenger_base_px),
            "wait_for_ack_ns_a": False,
            "exit_mode_a": "none",
        }

    # 按价格笼子与卖先准备金余量严格计算 A 可释放现金 R_A（W4-P6）
    r_a_expected = compute_incumbent_release_rmb(
        incumbent_side=incumbent_side,
        filled_shares=incumbent_filled_shares,
        fill_px=incumbent_expected_exit_px,
        limit_up_px=incumbent_limit_up_px,
        is_limit_locked=incumbent_is_limit_locked,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
    )
    if incumbent_is_limit_locked:
        return {
            "replace": False,
            "reason": "incumbent_limit_locked_zero_release",
            "regime": "cash_constrained",
            "net_gain_rmb": -1e9,
            "r_a_expected_rmb": 0.0,
            "c_b_desired_rmb": c_b_desired,
            "cage_px_b": cage_px_b,
            "fundable_qty_b": 0,
            "fundable_notional_b_rmb": 0.0,
            "wait_for_ack_ns_a": True,
            "exit_mode_a": "blocked_limit_lock",
        }

    # 计算筹资可买股数（区分已回执可立发资金 vs 预计释放资金）
    per_sh_b = (
        cage_px_b * (1.0 + float(buy_fee_rate))
        if challenger_side == "buy"
        else max(1e-6, float(challenger_lu_px) * (1.0 + float(buy_fee_rate)) - cage_px_b * (1.0 - float(sell_fee_rate)))
    )
    total_avail_after_ack = max(0.0, float(free_rmb)) + r_a_expected
    avail_now = max(0.0, float(free_rmb)) + max(0.0, float(already_acked_release_rmb))
    lot_step = 1 if str(challenger_board) in ("688", "star") else 100
    min_lot = 200 if str(challenger_board) in ("688", "star") else 100

    raw_q_fund = min(int(challenger_qty_desired), int(math.floor(total_avail_after_ack / per_sh_b)))
    if lot_step == 1:
        q_fund = raw_q_fund if raw_q_fund >= min_lot else 0
    else:
        q_fund = (raw_q_fund // lot_step) * lot_step

    raw_q_now = min(int(challenger_qty_desired), int(math.floor(avail_now / per_sh_b)))
    q_now = (raw_q_now if raw_q_now >= min_lot else 0) if lot_step == 1 else (raw_q_now // lot_step) * lot_step

    n_b_fund_rmb = float(q_fund) * float(challenger_base_px)
    # W4-P5：严格以人民币元而非原始 bp 比较换仓净增益
    b_gain_rmb = float(challenger_net_edge_lcb_after_ack_bp) * n_b_fund_rmb * 1e-4
    a_loss_rmb = (float(incumbent_rem_hold_bp) + float(incumbent_exit_cost_ucb_bp)) * float(incumbent_notional_rmb) * 1e-4
    net_gain_rmb = b_gain_rmb - a_loss_rmb

    # W4-P7：默认主动扫单平仓 A；仅在 P_fill * MakerSaving > AckAndWaitDecay 时才允许被动挂单
    expected_maker_save = float(maker_fill_prob_a) * float(maker_saving_rmb_a)
    exit_mode_a = (
        "passive_maker"
        if expected_maker_save > float(ack_and_wait_decay_rmb_b)
        else "immediate_sweep"
    )
    need_wait_ack = float(free_rmb) + max(0.0, float(already_acked_release_rmb)) + 1e-7 < (
        float(q_fund) * per_sh_b
    )

    should_replace = bool(q_fund > 0 and net_gain_rmb > float(switch_hysteresis_rmb))
    return {
        "replace": should_replace,
        "reason": ("ok_replace_rmb_positive" if should_replace else "rmb_net_gain_below_hysteresis"),
        "regime": "cash_constrained",
        "b_gain_rmb": float(b_gain_rmb),
        "a_loss_rmb": float(a_loss_rmb),
        "net_gain_rmb": float(net_gain_rmb),
        "switch_hysteresis_rmb": float(switch_hysteresis_rmb),
        "r_a_expected_rmb": float(r_a_expected),
        "c_b_desired_rmb": float(c_b_desired),
        "cage_px_b": float(cage_px_b),
        "fundable_qty_b": int(q_fund),
        "fundable_notional_b_rmb": float(n_b_fund_rmb),
        "sendable_qty_b_from_acked_cash": int(q_now),
        "wait_for_ack_ns_a": bool(need_wait_ack),
        "exit_mode_a": exit_mode_a,
    }
