"""AC3 / W4-P6 / W4-P8 / W4-P9 / W4-P16 / AC5：连续十档边际冲击定仓、价格笼子、合法平仓与沪市保守时延尺。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.eval_kernel import (
    CausalLeakageError,
    MAIN_LOT_SHARES,
    STAR_MIN_SHARES,
)
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_relay_ledger.dynamic_t1_ledger import (
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_SELL_FEE_RATE,
    INITIAL_EQUITY_RMB,
    TICK_SIZE_RMB,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES_2023_PATH = REPO_ROOT / "docs" / "sse-original-order-v2" / "rules-2023.json"
DEFAULT_PHI_SYNTHETIC = 0.70
MAX_CALIBRATION_NOTIONAL_RMB = 100_000.0
OPP_L10_DEPTH_CAP_RATIO = 0.25
ADV_3M_TURNOVER_CAP_RATIO = 0.10


def load_exchange_rules_2023(rules_path: str | Path = DEFAULT_RULES_2023_PATH) -> dict[str, Any]:
    p = Path(rules_path)
    return json.loads(p.read_text(encoding="utf-8"))


def _round_tick_half_up(price: float, tick: float = TICK_SIZE_RMB) -> float:
    t = Decimal(str(tick))
    d = (Decimal(str(float(price))) / t).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * t
    return max(float(tick), float(d))


def _norm_board_code(board: str) -> str:
    b = str(board).strip().lower()
    if b in ("688", "star"):
        return "688"
    if b in ("300", "chinext"):
        return "300"
    if b in ("60", "sse_main"):
        return "60"
    if b in ("00", "szse_main"):
        return "00"
    raise ValueError(f"未知板块代码: {board!r}")


def select_cage_base_price(
    *,
    opposite_best: float | None = None,
    own_best: float | None = None,
    latest_trade: float | None = None,
    previous_close: float | None = None,
) -> float:
    """按 rules-2023.json base_priority 选取连续竞价价格笼子基准价。"""
    for cand in (opposite_best, own_best, latest_trade, previous_close):
        if cand is not None and math.isfinite(float(cand)) and float(cand) > 0.0:
            return float(cand)
    raise ValueError("缺乏合法的价格笼子基准价（opposite/own/latest/prev_close 全无效）")


def compute_continuous_price_cage(
    base_price: float,
    side: str,
    board: str,
    limit_down_px: float,
    limit_up_px: float,
) -> float:
    """严格落实 docs/sse-original-order-v2/rules-2023.json 连续竞价价格笼子。

    - 主板（60/00）与创业板（300）：买入 max(1.02*base, base+10 ticks)，卖出 min(0.98*base, base-10 ticks)；
    - 科创板（688）：买入 1.02*base，卖出 0.98*base（无 10 tick 地板）；
    - 统一 positive-half-up 取整至 0.01 元并裁剪至 [limit_down_px, limit_up_px]。
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    b = _norm_board_code(board)
    bp = float(base_price)
    if not (math.isfinite(bp) and bp > 0.0):
        raise ValueError(f"无效价格笼子基准价: {base_price!r}")
    ld = float(limit_down_px)
    lu = float(limit_up_px)
    if side == "buy":
        if b == "688":
            raw = bp * 1.02
        else:
            raw = max(bp * 1.02, bp + 10.0 * TICK_SIZE_RMB)
        return float(min(lu, max(ld, _round_tick_half_up(raw))))
    if b == "688":
        raw = bp * 0.98
    else:
        raw = min(bp * 0.98, bp - 10.0 * TICK_SIZE_RMB)
    return float(max(ld, min(lu, _round_tick_half_up(raw))))


@dataclass(frozen=True)
class LegalCloseResult:
    """W4-P9 LegalClose 计算结果。"""

    close_shares: int
    residual_shares: int
    is_odd_lot_residual: bool
    order_cap_shares: int
    legal_rule_note: str


def _single_order_share_cap(board_code: str, order_type: str = "limit") -> int:
    if order_type not in ("limit", "market"):
        raise ValueError(f"未知委托类型 order_type={order_type!r}")
    if board_code == "688":
        return 100_000 if order_type == "limit" else 50_000
    if board_code == "300":
        return 300_000 if order_type == "limit" else 150_000
    return 1_000_000


def legal_close_quantity(
    *,
    market: str,
    board: str,
    side: str,
    filled_shares: int,
    sellable_shares: int,
    order_type: str = "limit",
) -> LegalCloseResult:
    """W4-P9：严格遵循 rules-2023.json 计算合法平仓股数与不可平零股残余。

    - `side`: 平仓委托方向（buy-first 平仓传 `"sell"`，sell-first 平仓传 `"buy"`）；
    - 主板/创业板买入须为 100 股整数倍；科创板买入须 >= 200 股且按 1 股递增；
    - 零股卖出仅允许在一次性全清该股全部剩余可卖余额时申报（`filled_shares == sellable_shares`）；
    - 若部分成交后形成无法直接平仓的零股残余，返回 `residual_shares > 0` 供路由至 `rebalance_pending_shares[code]`。
    """
    _ = str(market).strip().upper()
    b = _norm_board_code(board)
    if side not in ("buy", "sell"):
        raise ValueError(f"非法平仓委托方向 side={side!r}")
    q_fill = int(filled_shares)
    q_sellable = int(sellable_shares)
    if q_fill < 0 or q_sellable < 0:
        raise ValueError("filled_shares 与 sellable_shares 不能为负")
    cap = _single_order_share_cap(b, order_type=order_type)
    if q_fill == 0:
        return LegalCloseResult(0, 0, False, cap, "zero_filled")

    target = min(q_fill, cap)
    if side == "buy":
        if b == "688":
            if target >= STAR_MIN_SHARES:
                close_q = target
                note = "star_buy_200_plus_1"
            else:
                close_q = 0
                note = "star_buy_below_200_residual"
        else:
            close_q = (target // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
            note = "main_chinext_buy_100_lot" if close_q > 0 else "main_chinext_buy_below_100_residual"
    else:
        # 卖出平仓（buy-first 腿平仓）
        avail = min(target, q_sellable)
        if b == "688":
            if avail >= STAR_MIN_SHARES:
                close_q = avail
                note = "star_sell_200_plus_1"
            elif avail > 0 and avail == q_sellable:
                close_q = avail
                note = "star_odd_lot_sell_full_balance"
            else:
                close_q = 0
                note = "star_odd_lot_sell_blocked_partial_balance"
        else:
            if avail > 0 and avail == q_sellable and (avail % MAIN_LOT_SHARES != 0):
                close_q = avail
                note = "main_chinext_odd_lot_sell_full_balance"
            else:
                close_q = (avail // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
                note = (
                    "main_chinext_sell_100_lot"
                    if close_q > 0
                    else "main_chinext_odd_lot_sell_blocked_partial_balance"
                )

    res_q = q_fill - close_q
    return LegalCloseResult(
        close_shares=int(close_q),
        residual_shares=int(res_q),
        is_odd_lot_residual=bool(res_q > 0),
        order_cap_shares=int(cap),
        legal_rule_note=note,
    )


def calibrate_phi_by_signal_tercile(
    *,
    dates: Sequence[str] | np.ndarray,
    signal_strength: Sequence[float] | np.ndarray,
    depth_retention_ratio: Sequence[float] | np.ndarray | None = None,
    warmup_cutoff_date: str = "2024-06-28",
    quantile: float = 0.20,
    fallback_phi: float = DEFAULT_PHI_SYNTHETIC,
) -> dict[str, Any]:
    """W4-P8：按信号强弱三分位在预热期（<= 2024-06-28）标定盘口留存系数 phi 的 20% 分位。"""
    d_list = [str(d)[:10] for d in dates]
    if d_list and max(d_list) > warmup_cutoff_date:
        raise CausalLeakageError(
            f"W4-P8 phi 标定严禁越过预热期 {warmup_cutoff_date}: max={max(d_list)}"
        )
    if depth_retention_ratio is None or len(d_list) < 3:
        return {
            "source": "conservative_default_fallback",
            "quantile": float(quantile),
            "phi_by_tercile": {
                "low": float(fallback_phi),
                "mid": float(fallback_phi),
                "high": float(fallback_phi),
            },
            "global_phi": float(fallback_phi),
            "n_obs": 0,
            "warmup_cutoff_date": warmup_cutoff_date,
        }
    sig = np.asarray(signal_strength, dtype=np.float64)
    rat = np.asarray(depth_retention_ratio, dtype=np.float64)
    fin = np.isfinite(sig) & np.isfinite(rat) & (rat >= 0.0)
    sig = np.abs(sig[fin])
    rat = np.clip(rat[fin], 0.0, 1.0)
    if len(rat) < 9:
        g_phi = float(np.quantile(rat, quantile)) if len(rat) > 0 else float(fallback_phi)
        g_phi = min(1.0, max(0.05, g_phi))
        return {
            "source": "small_sample_global_quantile",
            "quantile": float(quantile),
            "phi_by_tercile": {"low": g_phi, "mid": g_phi, "high": g_phi},
            "global_phi": g_phi,
            "n_obs": int(len(rat)),
            "warmup_cutoff_date": warmup_cutoff_date,
        }
    q1, q2 = np.quantile(sig, [1.0 / 3.0, 2.0 / 3.0])
    low_m = sig <= q1
    mid_m = (sig > q1) & (sig <= q2)
    high_m = sig > q2
    g_phi = float(np.clip(np.quantile(rat, quantile), 0.05, 1.0))
    phi_t = {
        "low": float(np.clip(np.quantile(rat[low_m], quantile), 0.05, 1.0)) if np.any(low_m) else g_phi,
        "mid": float(np.clip(np.quantile(rat[mid_m], quantile), 0.05, 1.0)) if np.any(mid_m) else g_phi,
        "high": float(np.clip(np.quantile(rat[high_m], quantile), 0.05, 1.0)) if np.any(high_m) else g_phi,
    }
    return {
        "source": "warmup_rclock_l10_signal_tercile",
        "quantile": float(quantile),
        "tercile_edges": [float(q1), float(q2)],
        "phi_by_tercile": phi_t,
        "global_phi": g_phi,
        "n_obs": int(len(rat)),
        "warmup_cutoff_date": warmup_cutoff_date,
    }


_MAP_CONSTITUENT_FN: Any = None


def extract_book_impact_curve(
    book_model: Any,
    *,
    market: str,
    board: str,
    native_pool: str,
    clock_ns: int,
    side: str,
    ref_price: float,
    slice_name: str | None = None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """从冻结 BookSliceImpactModel 提取单调冲击曲线 (q_rmb_xs, impact_bp_ys) 供 q* 向量化枚举。"""
    global _MAP_CONSTITUENT_FN
    if book_model is None or side not in ("buy", "sell"):
        return None
    if _MAP_CONSTITUENT_FN is None:
        from research.t0_relay_ledger.portfolio_templates import map_constituent_to_book_group

        _MAP_CONSTITUENT_FN = map_constituent_to_book_group

    g_key = _MAP_CONSTITUENT_FN(market, board, native_pool, slice_name=slice_name)
    g_entry = book_model._data.get(g_key)
    if g_entry is None:
        return None
    pos = int(np.searchsorted(book_model.cutoffs_ns, int(clock_ns), side="left"))
    pos = min(max(pos, 0), len(book_model.cutoffs_ns) - 1)
    cache = getattr(book_model, "_w4_curve_cache", None)
    if cache is None:
        cache = {}
        setattr(book_model, "_w4_curve_cache", cache)
    ck = (g_key, side, pos)
    cached = cache.get(ck)
    if cached is None:
        hs_bp = float(g_entry["half_spread_bp"][pos])
        xs = np.concatenate(([0.0], book_model.q_yuan))
        raw_ys = np.concatenate(([hs_bp], g_entry[side][pos]))
        cached = (xs, raw_ys, hs_bp)
        cache[ck] = cached
    xs, raw_ys, hs_bp = cached
    tick_floor_bp = 0.5 * TICK_SIZE_RMB / max(float(ref_price), TICK_SIZE_RMB) * 1e4
    base_floor = max(hs_bp, tick_floor_bp)
    ys = np.maximum(base_floor, raw_ys)
    return xs, ys


def _estimate_l10_sweep_impact_rmb(
    qty: int,
    ref_price: float,
    d10_opp_rmb: float,
    phi: float,
    l10_levels: Sequence[tuple[float, int]] | None,
    base_half_spread_bp: float,
) -> float:
    """估计 qty 股主动扫单的进场冲击成本（人民币元），支持真实十档阶梯或凹型盘口代理。"""
    if qty <= 0:
        return 0.0
    notional = float(qty) * float(ref_price)
    if l10_levels:
        rem = int(qty)
        total_imp = 0.0
        eff_phi = max(0.05, min(1.0, float(phi)))
        for lvl_px, lvl_qty in l10_levels:
            if rem <= 0:
                break
            avail = int(math.floor(float(lvl_qty) * eff_phi))
            if avail <= 0:
                continue
            take = min(rem, avail)
            total_imp += float(take) * abs(float(lvl_px) - float(ref_price))
            rem -= take
        if rem > 0:
            # 超过十档保留深度时施加显著未满足尾惩罚
            total_imp += float(rem) * float(ref_price) * max(base_half_spread_bp * 4.0, 50.0) * 1e-4
        return max(0.0, total_imp)
    eff_d10 = max(1.0, float(d10_opp_rmb) * max(0.05, min(1.0, float(phi))))
    util = notional / eff_d10
    imp_bp = float(base_half_spread_bp) * (1.0 + 3.0 * util + 4.0 * util * util)
    return notional * imp_bp * 1e-4


@dataclass(frozen=True)
class QStarSizingResult:
    """AC3 / W4-P8 / AC5 总人民币净利润最大化 q* 枚举求解结果。"""

    q_star: int
    planned_notional_rmb: float
    pi_rmb_star: float
    entry_impact_rmb: float
    exit_impact_ucb_rmb: float
    price_cage_limit_px: float
    binding_cap: str
    max_feasible_notional_rmb: float
    phi_used: float
    order_cap_shares: int
    marginal_t0_capacity_bp_per_rmb: float
    grid_points_evaluated: int
    reason: str


def solve_optimal_order_shares_q_star(
    *,
    board: str,
    side: str,
    ref_price: float,
    limit_down_px: float,
    limit_up_px: float,
    gross_edge_lcb_bp: float,
    horizon_minutes: float,
    lambda_t_bp_per_min: float,
    d10_opp_rmb: float,
    prior_20d_3m_turnover_med_rmb: float,
    phi: float = DEFAULT_PHI_SYNTHETIC,
    fee_bp: float = FEE_BP,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    free_cash_rmb: float = 0.0,
    sellable_shares: int | None = None,
    base_half_spread_bp: float = 5.0,
    exit_impact_base_ucb_bp: float = 6.0,
    exit_impact_slope_bp_per_util: float = 12.0,
    l10_levels: Sequence[tuple[float, int]] | None = None,
    book_entry_curve: tuple[np.ndarray, np.ndarray] | None = None,
    book_exit_curve: tuple[np.ndarray, np.ndarray] | None = None,
    order_type: str = "limit",
    decision_at_ns: int | None = None,
    max_input_avail_ns: int | None = None,
    max_calibration_cap_rmb: float = MAX_CALIBRATION_NOTIONAL_RMB,
    edge_is_base_spread_net: bool = False,
) -> QStarSizingResult:
    """W4-P8：废除固定 {20k,30k,50k,100k} 档位，在 LegalShareGrid(board) 上最大化总人民币净利 Π(q)。

    Π(q) = q*P*(GrossEdgeLCB_bp(h*) - lambda_t*h_min - FEE_BP)*1e-4
           - EntryImpact_rmb(q, L10_t0, phi) - ExitImpactUCB_rmb(q, h*, cond_state_t0)
    严格约束：
      q*P <= min(0.25*D10_opp*phi, 0.10*adv_3m_med, 1e5, side_cap_rmb)
    """
    if decision_at_ns is not None and max_input_avail_ns is not None:
        if int(max_input_avail_ns) > int(decision_at_ns):
            raise CausalLeakageError(
                f"W4-P8 q* 输入越过决策时刻: max_input_avail_ns={max_input_avail_ns} > decision_at_ns={decision_at_ns}"
            )
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    b = _norm_board_code(board)
    px = float(ref_price)
    if not (math.isfinite(px) and px > 0.0):
        raise ValueError(f"无效 ref_price: {ref_price!r}")
    eff_phi = max(0.05, min(1.0, float(phi)))
    cage_px = compute_continuous_price_cage(px, side, b, limit_down_px, limit_up_px)
    order_cap = _single_order_share_cap(b, order_type=order_type)

    # 买卖两侧使用各自独立的物理资金/库存上限（W4-P6 / W4-P8）
    if side == "buy":
        unit_buy_enc = cage_px * (1.0 + float(buy_fee_rate))
        buy_power_shares = int(math.floor(max(0.0, float(free_cash_rmb)) / max(unit_buy_enc, 1e-6)))
        if sellable_shares is not None:
            buy_power_shares = min(buy_power_shares, max(0, int(sellable_shares)))
        side_cap_rmb = float(buy_power_shares) * px
        side_cap_name = "buy_power_or_t1_cover"
    else:
        sell_inv_shares = max(0, int(sellable_shares)) if sellable_shares is not None else order_cap
        per_sh_topup = max(0.0, float(limit_up_px) * (1.0 + float(buy_fee_rate)) - cage_px * (1.0 - float(sell_fee_rate)))
        if per_sh_topup > 0.0:
            res_cap_shares = int(math.floor(max(0.0, float(free_cash_rmb)) / per_sh_topup))
            sell_cap_shares = min(sell_inv_shares, res_cap_shares)
        else:
            sell_cap_shares = sell_inv_shares
        side_cap_rmb = float(sell_cap_shares) * px
        side_cap_name = "sell_inventory_or_reserve_topup"

    caps = [
        ("opp_l10_depth_25pct_phi", OPP_L10_DEPTH_CAP_RATIO * max(0.0, float(d10_opp_rmb)) * eff_phi),
        ("adv_3m_med_10pct", ADV_3M_TURNOVER_CAP_RATIO * max(0.0, float(prior_20d_3m_turnover_med_rmb))),
        ("calibration_cap_100k", max(0.0, float(max_calibration_cap_rmb))),
        (side_cap_name, max(0.0, side_cap_rmb)),
        ("board_order_share_cap", float(order_cap) * px),
    ]
    binding_cap, max_notional = min(caps, key=lambda kv: kv[1])
    max_q = min(order_cap, int(math.floor(max_notional / px)))

    # 合法股数网格（科创板 {200+n}；主板/创业板 {100*m}）
    if b == "688":
        if max_q < STAR_MIN_SHARES:
            return QStarSizingResult(
                0, 0.0, 0.0, 0.0, 0.0, cage_px, binding_cap, max_notional, eff_phi, order_cap, 0.0, 0,
                "below_star_200_min_lot",
            )
        # 科创板允许 1 股步长：全覆盖 200..max_q（若跨度过大则采样 <= 256 点并在最优点附近 ±20 股精确逐股复搜）
        span = max_q - STAR_MIN_SHARES
        if span <= 256:
            grid = list(range(STAR_MIN_SHARES, max_q + 1))
        else:
            coarse = np.unique(np.linspace(STAR_MIN_SHARES, max_q, 256, dtype=np.int64)).tolist()
            grid = [int(q) for q in coarse]
    else:
        max_lot = max_q // MAIN_LOT_SHARES
        if max_lot < 1:
            return QStarSizingResult(
                0, 0.0, 0.0, 0.0, 0.0, cage_px, binding_cap, max_notional, eff_phi, order_cap, 0.0, 0,
                "below_100_lot",
            )
        grid = [int(m * MAIN_LOT_SHARES) for m in range(1, max_lot + 1)]

    edge_net_before_imp_bp = float(gross_edge_lcb_bp) - float(lambda_t_bp_per_min) * max(0.0, float(horizon_minutes)) - float(fee_bp)
    eff_d10 = max(1.0, float(d10_opp_rmb) * eff_phi)

    def _eval_vec(q_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        not_arr = q_arr.astype(np.float64) * px
        util_arr = not_arr / eff_d10
        if book_entry_curve is not None:
            ex_x, ex_y = book_entry_curve
            adj_q = np.clip(not_arr / eff_phi, 0.0, float(ex_x[-1]))
            raw_ent_bp = np.interp(adj_q, ex_x, ex_y)
            if edge_is_base_spread_net:
                # 预测边际已扣除基础半点差，仅计超出基础半点差地板的边际扫单冲击
                ent_imp_bp = np.maximum(0.0, raw_ent_bp - float(ex_y[0]))
            else:
                ent_imp_bp = np.maximum(0.0, raw_ent_bp)
            ent_imp = not_arr * ent_imp_bp * 1e-4
        else:
            if edge_is_base_spread_net:
                ent_imp_bp = float(base_half_spread_bp) * (3.0 * util_arr + 4.0 * util_arr * util_arr)
            else:
                ent_imp_bp = float(base_half_spread_bp) * (1.0 + 3.0 * util_arr + 4.0 * util_arr * util_arr)
            ent_imp = not_arr * ent_imp_bp * 1e-4
        if book_exit_curve is not None:
            ox_x, ox_y = book_exit_curve
            adj_qx = np.clip(not_arr / eff_phi, 0.0, float(ox_x[-1]))
            raw_out_bp = np.interp(adj_qx, ox_x, ox_y)
            if edge_is_base_spread_net:
                out_imp_bp = np.maximum(
                    0.0,
                    np.maximum(0.0, raw_out_bp - float(ox_y[0])) + 0.5 * float(exit_impact_slope_bp_per_util) * util_arr,
                )
            else:
                out_imp_bp = np.maximum(0.0, raw_out_bp + 0.5 * float(exit_impact_slope_bp_per_util) * util_arr)
            out_imp = not_arr * out_imp_bp * 1e-4
        else:
            if edge_is_base_spread_net:
                out_imp_bp = np.maximum(
                    0.0,
                    max(0.0, float(exit_impact_base_ucb_bp) - float(base_half_spread_bp))
                    + float(exit_impact_slope_bp_per_util) * util_arr,
                )
            else:
                out_imp_bp = np.maximum(0.0, float(exit_impact_base_ucb_bp) + float(exit_impact_slope_bp_per_util) * util_arr)
            out_imp = not_arr * out_imp_bp * 1e-4
        pi_arr = not_arr * edge_net_before_imp_bp * 1e-4 - ent_imp - out_imp
        return pi_arr, ent_imp, out_imp

    best_q = 0
    best_pi = 0.0
    best_ein = 0.0
    best_eout = 0.0
    eval_cnt = 0

    if l10_levels is not None:
        def _eval_q(q: int) -> tuple[float, float, float]:
            notional = float(q) * px
            raw_entry_imp = _estimate_l10_sweep_impact_rmb(
                q, px, d10_opp_rmb, eff_phi, l10_levels, base_half_spread_bp
            )
            entry_imp = (
                max(0.0, raw_entry_imp - notional * float(base_half_spread_bp) * 1e-4)
                if edge_is_base_spread_net
                else raw_entry_imp
            )
            util = notional / eff_d10
            if book_exit_curve is not None:
                ox_x, ox_y = book_exit_curve
                raw_out_bp = float(np.interp(min(notional / eff_phi, float(ox_x[-1])), ox_x, ox_y))
                if edge_is_base_spread_net:
                    exit_imp_bp = max(
                        0.0,
                        max(0.0, raw_out_bp - float(ox_y[0])) + 0.5 * float(exit_impact_slope_bp_per_util) * util,
                    )
                else:
                    exit_imp_bp = max(0.0, raw_out_bp + 0.5 * float(exit_impact_slope_bp_per_util) * util)
            else:
                if edge_is_base_spread_net:
                    exit_imp_bp = max(
                        0.0,
                        max(0.0, float(exit_impact_base_ucb_bp) - float(base_half_spread_bp))
                        + float(exit_impact_slope_bp_per_util) * util,
                    )
                else:
                    exit_imp_bp = max(0.0, float(exit_impact_base_ucb_bp) + float(exit_impact_slope_bp_per_util) * util)
            exit_imp = notional * exit_imp_bp * 1e-4
            pi_rmb = notional * edge_net_before_imp_bp * 1e-4 - entry_imp - exit_imp
            return pi_rmb, entry_imp, exit_imp

        for q in grid:
            pi_v, e_in, e_out = _eval_q(q)
            eval_cnt += 1
            if pi_v > best_pi:
                best_pi = pi_v
                best_q = q
                best_ein = e_in
                best_eout = e_out

        if b == "688" and best_q > 0 and (max_q - STAR_MIN_SHARES) > 256:
            lo_f = max(STAR_MIN_SHARES, best_q - 25)
            hi_f = min(max_q, best_q + 25)
            for q in range(lo_f, hi_f + 1):
                pi_v, e_in, e_out = _eval_q(q)
                eval_cnt += 1
                if pi_v > best_pi:
                    best_pi = pi_v
                    best_q = q
                    best_ein = e_in
                    best_eout = e_out

        if best_q > 0:
            step = 1 if b == "688" else MAIN_LOT_SHARES
            q_lo = max(0, best_q - step)
            pi_lo, _, _ = _eval_q(q_lo) if q_lo > 0 else (0.0, 0.0, 0.0)
            d_not = max(float(step) * px, 1.0)
            marg_bp_per_rmb = ((best_pi - pi_lo) / float(INITIAL_EQUITY_RMB) * 1e4) / d_not
        else:
            marg_bp_per_rmb = 0.0
    else:
        q_arr = np.asarray(grid, dtype=np.int64)
        pi_arr, ein_arr, eout_arr = _eval_vec(q_arr)
        eval_cnt = int(len(q_arr))
        if eval_cnt > 0:
            k_best = int(np.argmax(pi_arr))
            if float(pi_arr[k_best]) > 0.0:
                best_q = int(q_arr[k_best])
                best_pi = float(pi_arr[k_best])
                best_ein = float(ein_arr[k_best])
                best_eout = float(eout_arr[k_best])

        if b == "688" and best_q > 0 and (max_q - STAR_MIN_SHARES) > 256:
            lo_f = max(STAR_MIN_SHARES, best_q - 25)
            hi_f = min(max_q, best_q + 25)
            qf_arr = np.arange(lo_f, hi_f + 1, dtype=np.int64)
            pf_arr, ef_in, ef_out = _eval_vec(qf_arr)
            eval_cnt += int(len(qf_arr))
            kf = int(np.argmax(pf_arr))
            if float(pf_arr[kf]) > best_pi:
                best_q = int(qf_arr[kf])
                best_pi = float(pf_arr[kf])
                best_ein = float(ef_in[kf])
                best_eout = float(ef_out[kf])

        if best_q > 0:
            step = 1 if b == "688" else MAIN_LOT_SHARES
            q_lo = max(0, best_q - step)
            pi_lo = float(_eval_vec(np.array([q_lo], dtype=np.int64))[0][0]) if q_lo > 0 else 0.0
            d_not = max(float(step) * px, 1.0)
            marg_bp_per_rmb = ((best_pi - pi_lo) / float(INITIAL_EQUITY_RMB) * 1e4) / d_not
        else:
            marg_bp_per_rmb = 0.0

    if best_q <= 0 or best_pi <= 0.0:
        return QStarSizingResult(
            0, 0.0, 0.0, 0.0, 0.0, cage_px, binding_cap, max_notional, eff_phi, order_cap, 0.0, eval_cnt,
            "nonpositive_total_rmb_profit",
        )

    return QStarSizingResult(
        q_star=int(best_q),
        planned_notional_rmb=float(best_q) * px,
        pi_rmb_star=float(best_pi),
        entry_impact_rmb=float(best_ein),
        exit_impact_ucb_rmb=float(best_eout),
        price_cage_limit_px=float(cage_px),
        binding_cap=binding_cap,
        max_feasible_notional_rmb=float(max_notional),
        phi_used=float(eff_phi),
        order_cap_shares=int(order_cap),
        marginal_t0_capacity_bp_per_rmb=float(marg_bp_per_rmb),
        grid_points_evaluated=int(eval_cnt),
        reason="ok",
    )


def compute_xshg_conservative_entry_px(
    *,
    board: str,
    side: str,
    pre_bid1: float,
    pre_ask1: float,
    entry_1m_vwap: float,
    limit_down_px: float,
    limit_up_px: float,
    r7_by_market_board: Mapping[str, Mapping[str, Any]] | None = None,
    min_half_tick_floor: bool = True,
) -> tuple[float, dict[str, float]]:
    """W4-P16：沪市 Snap v1 缺乏 t0+3s 十档扫单价，强制叠加轨 B 标定保守事后时延摩擦。

    摩擦 = max(half_tick_bp, r7_adverse_taker_cost_bp - r7_mean_maker_half_spread_bp)
           + 0.25 * max(0, adverse_1m_vwap_drift_bp)
    绝不宣称未标定的亚半 tick 乐观收益。
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    b = _norm_board_code(board)
    pb = float(pre_bid1)
    pa_q = float(pre_ask1)
    mid = 0.5 * (pb + pa_q)
    half_tick_bp = (0.5 * TICK_SIZE_RMB / max(mid, TICK_SIZE_RMB) * 1e4) if min_half_tick_floor else 0.0

    r7_key = f"XSHG.{b}"
    latency_excess_bp = 2.5 if b == "60" else 3.5
    if r7_by_market_board and r7_key in r7_by_market_board:
        cell = r7_by_market_board[r7_key]
        adv_taker = float(cell.get("adverse_bin_taker_cost_bp", cell.get("always_taker_cost_bp", 8.0)))
        hs_ref = float(cell.get("mean_maker_half_spread_bp", 6.0))
        latency_excess_bp = max(latency_excess_bp * 0.5, adv_taker - hs_ref)

    latency_friction_bp = max(half_tick_bp, latency_excess_bp)
    vwap_adv_bp = 0.0
    if math.isfinite(float(entry_1m_vwap)) and float(entry_1m_vwap) > 0.0:
        if side == "buy":
            vwap_adv_bp = max(0.0, (float(entry_1m_vwap) / max(pa_q, 1e-6) - 1.0) * 1e4)
        else:
            vwap_adv_bp = max(0.0, (1.0 - float(entry_1m_vwap) / max(pb, 1e-6)) * 1e4)

    total_extra_bp = latency_friction_bp + 0.25 * vwap_adv_bp
    if side == "buy":
        px = pa_q * (1.0 + total_extra_bp * 1e-4)
    else:
        px = pb * (1.0 - total_extra_bp * 1e-4)
    px = float(min(float(limit_up_px), max(float(limit_down_px), px)))
    return max(TICK_SIZE_RMB, px), {
        "half_tick_floor_bp": float(half_tick_bp),
        "r7_latency_excess_bp": float(latency_friction_bp),
        "vwap_adverse_contrib_bp": float(0.25 * vwap_adv_bp),
        "total_extra_friction_bp": float(total_extra_bp),
    }
