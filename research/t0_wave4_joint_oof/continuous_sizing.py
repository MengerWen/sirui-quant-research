"""AC3 / W4-P6 / W4-P8 / W4-P9 / W4-P16 / AC5：连续十档边际冲击定仓、价格笼子、合法平仓与沪市保守时延尺。"""
from __future__ import annotations

from dataclasses import dataclass, replace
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
    SELL_FIRST_MODE_LOCKED_NO_RELAY,
    SELL_FIRST_MODE_STRICT,
    TICK_SIZE_RMB,
    W4ConcaveSizingSpec,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES_2023_PATH = REPO_ROOT / "docs" / "sse-original-order-v2" / "rules-2023.json"
DEFAULT_PHI_SYNTHETIC = 0.70
MAX_CALIBRATION_NOTIONAL_RMB = 100_000.0
DEFAULT_MAX_CALIBRATED_ENTRY_SWEEP_RMB = 100_000.0
DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB = 100_000.0
DEFAULT_CALIBRATED_MAKER_CAP_V2_RMB = 300_000.0
MAX_ENTRY_SWEEP_NOTIONAL_RMB = 1_000_000.0
OPP_L10_DEPTH_CAP_RATIO = 0.25
ADV_3M_TURNOVER_CAP_RATIO = 0.10
EXEC_COST_PHI_V2_FILENAME = "asymmetric_exec_cost_and_phi_table_v2_warmup117d.json"
EXEC_COST_V1_FILENAME = "asymmetric_exec_cost_table_warmup117d.json"
_BOARD_ALIAS_TO_P1B: dict[str, str] = {"00": "00", "300": "300", "60": "60", "688": "688"}


def classify_flow_regime(side: str, snap_flow_signed_15s: float) -> str:
    """对齐 P1-B 分层 phi 契约：顺向追击 momentum_chase vs 逆向吸收 contrarian_absorb。"""
    s = str(side).strip().lower()
    fl = float(snap_flow_signed_15s) if math.isfinite(float(snap_flow_signed_15s)) else 0.0
    if s == "buy":
        return "momentum_chase" if fl >= 0.0 else "contrarian_absorb"
    return "momentum_chase" if fl <= 0.0 else "contrarian_absorb"


@dataclass(frozen=True)
class StratifiedExecCostAndPhiTable:
    """加载 P1-B v2 分层 phi 与挂单成本表（向后兼容 v1 表与缺省值）。"""

    schema: str
    source_path: str
    is_v2: bool
    max_calibrated_maker_exit_notional_rmb: float
    maker_exit_notional_buckets_rmb: tuple[float, ...]
    phi_clip_range: tuple[float, float]
    global_phi_p20: float
    board_fallback_phi: dict[str, float]
    stratified_phi_cells: dict[str, float]
    tercile_edges_by_board: dict[str, tuple[float, float]]
    cells_by_board_ticket: dict[str, dict[str, Any]]
    r7_by_ticket_rmb: dict[str, dict[str, Any]]
    r7_by_market_board: dict[str, dict[str, Any]]

    def resolve_tercile(self, board: str, signal_strength_abs: float | None) -> str:
        if signal_strength_abs is None or not math.isfinite(float(signal_strength_abs)):
            return "mid"
        b = _norm_board_code(board)
        edges = self.tercile_edges_by_board.get(b)
        if not edges:
            return "mid"
        v = abs(float(signal_strength_abs))
        if v <= edges[0]:
            return "low"
        if v <= edges[1]:
            return "mid"
        return "high"

    def lookup_phi(
        self,
        board: str,
        flow_regime: str = "momentum_chase",
        *,
        signal_strength_abs: float | None = None,
        tercile: str | None = None,
    ) -> float:
        """按 <board>__<flow_regime>__<tercile> -> board_fallback -> global_phi_p20 -> default 查询并裁剪。"""
        b = _norm_board_code(board)
        fr = str(flow_regime).strip().lower()
        if fr not in ("momentum_chase", "contrarian_absorb"):
            fr = "momentum_chase"
        tc = str(tercile).strip().lower() if tercile is not None else self.resolve_tercile(b, signal_strength_abs)
        if tc not in ("low", "mid", "high"):
            tc = "mid"
        lo_c, hi_c = self.phi_clip_range
        cell_key = f"{b}__{fr}__{tc}"
        val: float | None = None
        if cell_key in self.stratified_phi_cells:
            val = self.stratified_phi_cells[cell_key]
        elif b in self.board_fallback_phi:
            val = self.board_fallback_phi[b]
        else:
            val = self.global_phi_p20
        return float(min(hi_c, max(lo_c, float(val))))

    def lookup_maker_exit_curve(
        self,
        market: str,
        board: str,
        exit_side: str,
        *,
        drift_bin: str = "neutral",
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """提取 <= max_calibrated_maker_exit_notional_rmb 标定域内的挂单队列成本曲线 (RMB, bp)。"""
        mkt = str(market).strip().upper()
        b = _norm_board_code(board)
        es = str(exit_side).strip().lower()
        cap = float(self.max_calibrated_maker_exit_notional_rmb)
        pts: list[tuple[float, float]] = []
        for q_rmb in self.maker_exit_notional_buckets_rmb:
            if q_rmb <= 0.0 or q_rmb > cap + 1e-6:
                continue
            q_k = f"{int(round(q_rmb / 1000.0))}k"
            ck = f"{mkt}.{b}.{q_k}.{es}.{drift_bin}"
            c_obj = self.cells_by_board_ticket.get(ck)
            cost_bp: float | None = None
            if isinstance(c_obj, Mapping):
                raw_c = c_obj.get("maker_cost_ucb_bp", c_obj.get("maker_expected_cost_bp"))
                if raw_c is not None and math.isfinite(float(raw_c)):
                    cost_bp = max(0.0, float(raw_c))
            if cost_bp is None and q_k in self.r7_by_ticket_rmb:
                r7_obj = self.r7_by_ticket_rmb[q_k]
                raw_r7 = r7_obj.get("always_maker_cost_bp", r7_obj.get("mean_maker_half_spread_bp"))
                if raw_r7 is not None and math.isfinite(float(raw_r7)):
                    cost_bp = max(0.0, float(raw_r7))
            if cost_bp is not None:
                pts.append((float(q_rmb), float(cost_bp)))
        if not pts:
            return None
        pts.sort(key=lambda kv: kv[0])
        xs = np.asarray([0.0, *[p[0] for p in pts]], dtype=np.float64)
        ys = np.asarray([pts[0][1], *[p[1] for p in pts]], dtype=np.float64)
        ys = np.maximum.accumulate(np.maximum(0.0, ys))
        return xs, ys


def _parse_phi_val(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        v = float(raw)
        return v if math.isfinite(v) else None
    if isinstance(raw, Mapping):
        for k in ("phi_p20", "phi", "value", "p20"):
            if k in raw and isinstance(raw[k], (int, float)) and not isinstance(raw[k], bool):
                v = float(raw[k])
                if math.isfinite(v):
                    return v
    return None


def load_exec_cost_and_phi_table(
    path_or_dir: str | Path | None = None,
    *,
    warmup_cutoff_date: str = "2024-06-28",
    fallback_phi: float = DEFAULT_PHI_SYNTHETIC,
) -> StratifiedExecCostAndPhiTable:
    """加载 P1-B v2 JSON（优先）或回退 v1 JSON / 保守缺省值，严格核验预热期防火墙。"""
    resolved: Path | None = None
    if path_or_dir is not None:
        p = Path(path_or_dir)
        if p.is_dir():
            cand_v2 = p / EXEC_COST_PHI_V2_FILENAME
            cand_v1 = p / EXEC_COST_V1_FILENAME
            if cand_v2.is_file():
                resolved = cand_v2
            elif cand_v1.is_file():
                resolved = cand_v1
        elif p.is_file():
            resolved = p
    if resolved is None:
        return StratifiedExecCostAndPhiTable(
            schema="conservative_default",
            source_path="default",
            is_v2=False,
            max_calibrated_maker_exit_notional_rmb=DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB,
            maker_exit_notional_buckets_rmb=(20_000.0, 30_000.0, 50_000.0, 100_000.0),
            phi_clip_range=(0.1, 1.0),
            global_phi_p20=float(fallback_phi),
            board_fallback_phi={},
            stratified_phi_cells={},
            tercile_edges_by_board={},
            cells_by_board_ticket={},
            r7_by_ticket_rmb={},
            r7_by_market_board={},
        )
    doc = json.loads(resolved.read_text(encoding="utf-8"))
    oof_touched = doc.get("oof_label_days_touched", doc.get("oof_days_touched", 0))
    if int(oof_touched) != 0:
        raise CausalLeakageError(f"P1-B 执行成本与 phi 表越界触碰 OOF 日: oof_days={oof_touched} ({resolved})")
    max_cal = str(doc.get("max_calibration_date", doc.get("max_date_used", "")) or "").strip()[:10]
    if max_cal and max_cal > str(warmup_cutoff_date):
        raise CausalLeakageError(
            f"P1-B 执行成本与 phi 表越过预热期边界 {warmup_cutoff_date}: max_date={max_cal} ({resolved})"
        )

    schema = str(doc.get("schema", "unknown"))
    sp = doc.get("stratified_phi_table")
    is_v2 = isinstance(sp, Mapping) or ("max_calibrated_maker_exit_notional_rmb" in doc)
    clip_lo, clip_hi = 0.1, 1.0
    cells_phi: dict[str, float] = {}
    board_fb: dict[str, float] = {}
    edges_by_b: dict[str, tuple[float, float]] = {}
    global_phi = float(fallback_phi)

    if isinstance(sp, Mapping):
        cr = sp.get("clip_range")
        if isinstance(cr, Sequence) and len(cr) == 2:
            clip_lo, clip_hi = float(cr[0]), float(cr[1])
        gp = _parse_phi_val(sp.get("global_phi_p20"))
        if gp is not None:
            global_phi = gp
        raw_fb = sp.get("board_fallback")
        if isinstance(raw_fb, Mapping):
            for bk, bv in raw_fb.items():
                pv = _parse_phi_val(bv)
                if pv is not None:
                    board_fb[str(bk)] = pv
        raw_cells = sp.get("cells")
        if isinstance(raw_cells, Mapping):
            for ck, cv in raw_cells.items():
                pv = _parse_phi_val(cv)
                if pv is not None:
                    cells_phi[str(ck)] = pv
        raw_edges = sp.get("tercile_edges_by_board")
        if isinstance(raw_edges, Mapping):
            for bk, ev in raw_edges.items():
                if isinstance(ev, Sequence) and len(ev) >= 2:
                    edges_by_b[str(bk)] = (float(ev[0]), float(ev[1]))
                elif isinstance(ev, Mapping) and "q33" in ev and "q67" in ev:
                    edges_by_b[str(bk)] = (float(ev["q33"]), float(ev["q67"]))

    r7_tkt = dict(doc.get("r7_by_ticket_rmb") or {})
    raw_buckets = doc.get("maker_exit_notional_buckets_rmb")
    if isinstance(raw_buckets, Sequence) and len(raw_buckets) > 0:
        buckets = tuple(sorted(float(x) for x in raw_buckets))
    else:
        parsed_b: list[float] = []
        for tk in r7_tkt.keys():
            s = str(tk).strip().lower()
            if s.endswith("k"):
                try:
                    parsed_b.append(float(s[:-1]) * 1000.0)
                except ValueError:
                    pass
        buckets = tuple(sorted(parsed_b)) if parsed_b else (20_000.0, 30_000.0, 50_000.0, 100_000.0)
    raw_cap = doc.get("max_calibrated_maker_exit_notional_rmb")
    if raw_cap is not None and math.isfinite(float(raw_cap)):
        maker_cap = float(raw_cap)
    else:
        maker_cap = max(buckets) if buckets else DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB
    if not is_v2:
        maker_cap = min(maker_cap, DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB)

    return StratifiedExecCostAndPhiTable(
        schema=schema,
        source_path=str(resolved),
        is_v2=bool(is_v2),
        max_calibrated_maker_exit_notional_rmb=float(maker_cap),
        maker_exit_notional_buckets_rmb=buckets,
        phi_clip_range=(float(clip_lo), float(clip_hi)),
        global_phi_p20=float(min(clip_hi, max(clip_lo, global_phi))),
        board_fallback_phi=board_fb,
        stratified_phi_cells=cells_phi,
        tercile_edges_by_board=edges_by_b,
        cells_by_board_ticket=dict(doc.get("cells_by_board_ticket") or {}),
        r7_by_ticket_rmb=r7_tkt,
        r7_by_market_board=dict(doc.get("r7_by_market_board") or {}),
    )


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
    side: str | None = None,
    bid1: float | None = None,
    ask1: float | None = None,
    last_px: float | None = None,
    *,
    opposite_best: float | None = None,
    own_best: float | None = None,
    latest_trade: float | None = None,
    previous_close: float | None = None,
    ref_price: float | None = None,
) -> float:
    """按 rules-2023.json base_priority 选取连续竞价价格笼子基准价。"""
    eff_opp = opposite_best
    eff_own = own_best
    eff_last = latest_trade if latest_trade is not None else last_px
    if side is not None:
        s = str(side).strip().lower()
        if s == "buy":
            if eff_opp is None:
                eff_opp = ask1
            if eff_own is None:
                eff_own = bid1
        elif s == "sell":
            if eff_opp is None:
                eff_opp = bid1
            if eff_own is None:
                eff_own = ask1
        else:
            raise ValueError(f"非法方向 side={side!r}")
    for cand in (eff_opp, eff_own, eff_last, previous_close, ref_price):
        if cand is not None and math.isfinite(float(cand)) and float(cand) > 0.0:
            return float(cand)
    raise ValueError("缺乏合法的价格笼子基准价（opposite/own/latest/prev_close/ref_price 全无效）")


def _spec_cage_base_price(spec: W4ConcaveSizingSpec) -> float:
    return select_cage_base_price(
        side=spec.side,
        bid1=spec.bid1,
        ask1=spec.ask1,
        last_px=spec.last_px,
        ref_price=spec.ref_price,
    )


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


def build_stock_ex_ante_sweep_curve(
    pre_sweep_25k_bp: float | None,
    pre_sweep_100k_bp: float | None,
    pre_d10_rmb: float | None,
    *,
    base_half_spread_bp: float = 0.0,
    fallback_book_curve: tuple[np.ndarray, np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """R1-P0-2: 由 Snap v4 个股级事前 (<= t0) 扫单阶梯构造单调冲击曲线，缺失时回退 book.json。"""
    s25_ok = (
        pre_sweep_25k_bp is not None
        and math.isfinite(float(pre_sweep_25k_bp))
        and float(pre_sweep_25k_bp) >= 0.0
    )
    s100_ok = (
        pre_sweep_100k_bp is not None
        and math.isfinite(float(pre_sweep_100k_bp))
        and float(pre_sweep_100k_bp) >= 0.0
    )
    if not (s25_ok and s100_ok):
        return fallback_book_curve
    hs = max(0.0, float(base_half_spread_bp))
    s25 = max(0.0, float(pre_sweep_25k_bp))  # type: ignore[arg-type]
    s100 = max(s25, float(pre_sweep_100k_bp))  # type: ignore[arg-type]
    if pre_d10_rmb is not None and math.isfinite(float(pre_d10_rmb)) and float(pre_d10_rmb) > 100_000.0:
        d10 = float(pre_d10_rmb)
        slope = max((s100 - s25) / 75_000.0, 0.0)
        # 超出 100k 标定锚点后施加严格凸二次递增惩罚，杜绝低档斜率线性外推低估大单冲击
        excess_rmb = d10 - 100_000.0
        util_ex = excess_rmb / 100_000.0
        s_d10 = max(s100, s100 + slope * excess_rmb * (1.0 + 0.5 * util_ex) + 1.5 * util_ex * util_ex)
        xs = np.array([0.0, 25_000.0, 100_000.0, d10], dtype=np.float64)
        ys = np.array([hs, hs + s25, hs + s100, hs + s_d10], dtype=np.float64)
    else:
        xs = np.array([0.0, 25_000.0, 100_000.0], dtype=np.float64)
        ys = np.array([hs, hs + s25, hs + s100], dtype=np.float64)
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
class QExecutionEvaluation:
    """单一共享函数 evaluate_q_execution_and_objective 的逐项人民币计价输出。"""

    qty: int
    notional_rmb: float
    entry_exec_px: float
    exit_exec_px: float
    price_cage_limit_px: float
    entry_impact_rmb: float
    exit_impact_rmb: float
    exit_maker_impact_rmb: float
    exit_taker_excess_impact_rmb: float
    entry_fee_rmb: float
    exit_fee_rmb: float
    total_fee_rmb: float
    gross_edge_rmb: float
    expected_net_pnl_rmb: float
    objective_rmb: float
    encumbered_capital_rmb: float
    unit_encumbered_rmb: float
    shadow_time_penalty_rmb: float
    shadow_cash_penalty_rmb: float
    entry_filled_ratio: float = 1.0


def _convexify_bp_curve_to_total_rmb(
    xs_raw: Sequence[float] | np.ndarray,
    ys_bp_raw: Sequence[float] | np.ndarray,
    *,
    subtract_base_bp: bool = False,
    min_marginal_rate: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """将平均冲击曲线 (q_rmb, impact_bp) 构造为分段线性、边际单调不减的凸总成本函数 C(N)。"""
    xs = np.asarray(xs_raw, dtype=np.float64)
    ys = np.asarray(ys_bp_raw, dtype=np.float64)
    if len(xs) == 0 or len(xs) != len(ys):
        return np.array([0.0], dtype=np.float64), np.array([0.0], dtype=np.float64), np.array([max(0.0, float(min_marginal_rate))], dtype=np.float64)
    ord_i = np.argsort(xs, kind="mergesort")
    xs = xs[ord_i]
    ys = ys[ord_i]
    if xs[0] > 0.0:
        xs = np.concatenate(([0.0], xs))
        ys = np.concatenate(([ys[0]], ys))
    elif xs[0] < 0.0:
        keep = xs >= 0.0
        xs = xs[keep]
        ys = ys[keep]
        if len(xs) == 0 or xs[0] > 0.0:
            xs = np.concatenate(([0.0], xs)) if len(xs) else np.array([0.0], dtype=np.float64)
            ys = np.concatenate(([ys[0]], ys)) if len(ys) else np.array([0.0], dtype=np.float64)
    # 去重相同节点取保守最大成本
    uniq_x: list[float] = [float(xs[0])]
    uniq_y: list[float] = [float(ys[0])]
    for xv, yv in zip(xs[1:].tolist(), ys[1:].tolist()):
        if xv > uniq_x[-1]:
            uniq_x.append(float(xv))
            uniq_y.append(float(yv))
        else:
            uniq_y[-1] = max(uniq_y[-1], float(yv))
    xs = np.asarray(uniq_x, dtype=np.float64)
    ys = np.asarray(uniq_y, dtype=np.float64)
    if len(xs) < 2:
        m_only = max(0.0, float(min_marginal_rate), (0.0 if subtract_base_bp else max(0.0, float(ys[0])) * 1e-4))
        return np.array([0.0], dtype=np.float64), np.array([0.0], dtype=np.float64), np.array([m_only], dtype=np.float64)
    eff_y = np.maximum(0.0, ys - float(ys[0])) if subtract_base_bp else np.maximum(0.0, ys)
    raw_c = xs * eff_y * 1e-4
    dx = np.diff(xs)
    raw_m = np.maximum(max(0.0, float(min_marginal_rate)), np.diff(raw_c) / dx)
    m_mono = np.maximum.accumulate(raw_m)
    cum_c = np.concatenate(([0.0], np.cumsum(m_mono * dx)))
    return xs, cum_c, m_mono


def _eval_convex_total_rmb(
    q_rmb: np.ndarray,
    xs: np.ndarray,
    cum_c: np.ndarray,
    m_mono: np.ndarray,
) -> np.ndarray:
    """向量化求凸分段线性总成本函数 C(q_rmb)（超出尾节点按最后一段边际斜率线性延展）。"""
    q = np.maximum(0.0, np.asarray(q_rmb, dtype=np.float64))
    if len(xs) < 2:
        return q * float(m_mono[-1])
    out = np.interp(np.minimum(q, float(xs[-1])), xs, cum_c)
    over = q > float(xs[-1])
    if np.any(over):
        out = out + np.maximum(0.0, q - float(xs[-1])) * float(m_mono[-1])
    return out


def _eval_entry_impact_rmb_vec(
    not_arr: np.ndarray,
    *,
    d10_opp_rmb: float,
    phi: float,
    base_half_spread_bp: float,
    book_entry_curve: tuple[np.ndarray, np.ndarray] | None,
    edge_is_base_spread_net: bool,
) -> np.ndarray:
    eff_phi = max(0.05, min(1.0, float(phi)))
    eff_d10 = max(1.0, float(d10_opp_rmb) * eff_phi)
    util_arr = not_arr / eff_d10
    if book_entry_curve is not None:
        ex_x, ex_y = book_entry_curve
        cx, cc, cm = _convexify_bp_curve_to_total_rmb(
            ex_x, ex_y, subtract_base_bp=bool(edge_is_base_spread_net)
        )
        # C_entry(N) = phi * C_book_convex(N / phi)，叠加极小严格正二次项保证严格凸性
        base_imp = eff_phi * _eval_convex_total_rmb(not_arr / eff_phi, cx, cc, cm)
        strict_quad = 0.05 * max(0.5, float(base_half_spread_bp)) * (not_arr * util_arr) * 1e-4
        return base_imp + strict_quad
    lin_bp = 0.0 if edge_is_base_spread_net else float(base_half_spread_bp)
    imp_bp = lin_bp + float(base_half_spread_bp) * (3.0 * util_arr + 4.0 * util_arr * util_arr)
    return np.maximum(0.0, not_arr * imp_bp * 1e-4)


def _eval_piecewise_hybrid_exit_impact_rmb(
    not_arr: np.ndarray,
    *,
    d10_opp_rmb: float,
    phi: float,
    base_half_spread_bp: float,
    exit_impact_base_ucb_bp: float,
    exit_impact_slope_bp_per_util: float,
    calibrated_maker_cap_rmb: float,
    maker_exit_curve: tuple[np.ndarray, np.ndarray] | None,
    book_exit_curve: tuple[np.ndarray, np.ndarray] | None,
    edge_is_base_spread_net: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """分段保守混合平仓计价（零样本外外推、跨 cap 连续且严格凸）：

    - qty*P <= calibrated_maker_cap_rmb (v1=100k / v2=300k): 走标定挂单队列成本表；
    - 超额部分 (qty*P - cap): 严格按 book.json 100% 主动扫单 Taker UCB 计费，斜率下界 >= cap 处挂单边际成本。
    """
    eff_phi = max(0.05, min(1.0, float(phi)))
    eff_d10 = max(1.0, float(d10_opp_rmb) * eff_phi)
    cap = max(0.0, float(calibrated_maker_cap_rmb))
    slope_bp = max(0.0, float(exit_impact_slope_bp_per_util))
    quad_coeff = 0.5 * slope_bp / eff_d10 * 1e-4

    n_maker = np.minimum(not_arr, cap)
    n_excess = np.maximum(0.0, not_arr - cap)

    if maker_exit_curve is not None:
        mx_raw, my_raw = maker_exit_curve
        mx_arr = np.asarray(mx_raw, dtype=np.float64)
        my_arr = np.asarray(my_raw, dtype=np.float64)
        keep_m = mx_arr <= cap + 1e-6
        if np.count_nonzero(keep_m) >= 1:
            mx_k = mx_arr[keep_m]
            my_k = my_arr[keep_m]
        else:
            mx_k = np.array([0.0, cap], dtype=np.float64)
            my_k = np.array([float(my_arr[0]), float(my_arr[0])], dtype=np.float64)
        mcx, mcc, mcm = _convexify_bp_curve_to_total_rmb(
            mx_k, my_k, subtract_base_bp=bool(edge_is_base_spread_net)
        )
        maker_base = _eval_convex_total_rmb(n_maker, mcx, mcc, mcm)
        m_maker_at_cap = float(mcm[-1])
    elif book_exit_curve is not None:
        bx_r, by_r = book_exit_curve
        bcx_m, bcc_m, bcm_m = _convexify_bp_curve_to_total_rmb(
            bx_r, by_r, subtract_base_bp=bool(edge_is_base_spread_net)
        )
        maker_base = eff_phi * _eval_convex_total_rmb(n_maker / eff_phi, bcx_m, bcc_m, bcm_m)
        idx_cap = int(np.searchsorted(bcx_m, cap / eff_phi, side="right")) - 1
        idx_cap = min(max(idx_cap, 0), len(bcm_m) - 1)
        m_maker_at_cap = float(bcm_m[idx_cap])
    else:
        base_maker_bp = (
            max(0.0, float(exit_impact_base_ucb_bp) - float(base_half_spread_bp))
            if edge_is_base_spread_net
            else max(0.0, float(exit_impact_base_ucb_bp))
        )
        maker_base = n_maker * base_maker_bp * 1e-4
        m_maker_at_cap = base_maker_bp * 1e-4

    maker_part = maker_base + quad_coeff * (n_maker * n_maker)

    if np.any(n_excess > 0.0):
        if book_exit_curve is not None:
            bx_r, by_r = book_exit_curve
            tcx, tcc, tcm = _convexify_bp_curve_to_total_rmb(
                bx_r,
                by_r,
                subtract_base_bp=bool(edge_is_base_spread_net),
                min_marginal_rate=m_maker_at_cap,
            )
            taker_base = eff_phi * _eval_convex_total_rmb(n_excess / eff_phi, tcx, tcc, tcm)
        else:
            taker_floor_bp = max(
                m_maker_at_cap * 1e4,
                float(base_half_spread_bp) * (3.0 if edge_is_base_spread_net else 1.0),
            )
            taker_base = n_excess * taker_floor_bp * 1e-4
        taker_part = taker_base + quad_coeff * (not_arr * not_arr - n_maker * n_maker)
    else:
        taker_part = np.zeros_like(not_arr, dtype=np.float64)

    total = maker_part + taker_part
    return total, maker_part, taker_part


def _unit_encumbered_capital_rmb(
    *,
    side: str,
    cage_px: float,
    limit_up_px: float,
    buy_fee_rate: float,
    sell_fee_rate: float,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
) -> float:
    if side == "buy":
        return float(cage_px) * (1.0 + float(buy_fee_rate))
    if sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
        return 0.0
    return max(0.0, float(limit_up_px) * (1.0 + float(buy_fee_rate)) - float(cage_px) * (1.0 - float(sell_fee_rate)))


def expected_100k_entry_sweep_extra_bp(spec: W4ConcaveSizingSpec) -> float:
    """计算事前冲击曲线在 100,000 RMB 名义额处的额外扫单滑点（bp，不含 base half-spread）。"""
    ent_curve = (
        (np.asarray(spec.book_entry_curve_xs, dtype=np.float64), np.asarray(spec.book_entry_curve_ys, dtype=np.float64))
        if (spec.book_entry_curve_xs is not None and spec.book_entry_curve_ys is not None)
        else None
    )
    imp_100k = _eval_entry_impact_rmb_vec(
        np.array([MAX_CALIBRATION_NOTIONAL_RMB], dtype=np.float64),
        d10_opp_rmb=spec.d10_opp_rmb,
        phi=spec.phi,
        base_half_spread_bp=spec.base_half_spread_bp,
        book_entry_curve=ent_curve,
        edge_is_base_spread_net=True,
    )[0]
    return float(imp_100k / MAX_CALIBRATION_NOTIONAL_RMB * 1e4)


def _evaluate_q_grid_vectorized(
    *,
    spec: W4ConcaveSizingSpec,
    q_arr: np.ndarray,
    exit_base_px: float | None = None,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
    lambda_cash_rmb_per_rmb: float = 0.0,
    use_realized_entry_sweep: bool | None = None,
    use_realized_exit_sweep: bool | None = None,
    realized_entry_d10_rmb: float | None = None,
) -> dict[str, np.ndarray | float]:
    """向量化共享成交/目标计价内核（供 single q*、water-filling 及 evaluate_q_execution_and_objective 共用）。"""
    b = _norm_board_code(spec.board)
    px = float(spec.ref_price)
    ld = float(spec.limit_down_px)
    lu = float(spec.limit_up_px)
    side = str(spec.side)
    cage_base_px = _spec_cage_base_price(spec)
    cage_px = compute_continuous_price_cage(cage_base_px, side, b, ld, lu)
    unit_enc = _unit_encumbered_capital_rmb(
        side=side,
        cage_px=cage_px,
        limit_up_px=lu,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        sell_first_mode=sell_first_mode,
    )
    qf = np.asarray(q_arr, dtype=np.float64)
    not_arr = qf * px
    ent_curve = (
        (np.asarray(spec.book_entry_curve_xs, dtype=np.float64), np.asarray(spec.book_entry_curve_ys, dtype=np.float64))
        if (spec.book_entry_curve_xs is not None and spec.book_entry_curve_ys is not None)
        else None
    )
    ex_curve = (
        (np.asarray(spec.book_exit_curve_xs, dtype=np.float64), np.asarray(spec.book_exit_curve_ys, dtype=np.float64))
        if (spec.book_exit_curve_xs is not None and spec.book_exit_curve_ys is not None)
        else None
    )
    mk_curve = (
        (np.asarray(spec.maker_exit_curve_xs, dtype=np.float64), np.asarray(spec.maker_exit_curve_ys, dtype=np.float64))
        if (spec.maker_exit_curve_xs is not None and spec.maker_exit_curve_ys is not None)
        else None
    )
    ent_imp = _eval_entry_impact_rmb_vec(
        not_arr,
        d10_opp_rmb=spec.d10_opp_rmb,
        phi=spec.phi,
        base_half_spread_bp=spec.base_half_spread_bp,
        book_entry_curve=ent_curve,
        edge_is_base_spread_net=spec.edge_is_base_spread_net,
    )
    ex_imp, ex_maker_imp, ex_taker_imp = _eval_piecewise_hybrid_exit_impact_rmb(
        not_arr,
        d10_opp_rmb=spec.d10_opp_rmb,
        phi=spec.phi,
        base_half_spread_bp=spec.base_half_spread_bp,
        exit_impact_base_ucb_bp=spec.exit_impact_base_ucb_bp,
        exit_impact_slope_bp_per_util=spec.exit_impact_slope_bp_per_util,
        calibrated_maker_cap_rmb=spec.calibrated_maker_cap_rmb,
        maker_exit_curve=mk_curve,
        book_exit_curve=ex_curve,
        edge_is_base_spread_net=spec.edge_is_base_spread_net,
    )

    eff_use_real_entry = bool(exit_base_px is not None) if use_realized_entry_sweep is None else bool(use_realized_entry_sweep)
    eff_use_real_exit = (
        bool(exit_base_px is not None and spec.realized_exit_sweep_extra_bp is not None)
        if use_realized_exit_sweep is None
        else bool(use_realized_exit_sweep)
    )

    if eff_use_real_entry and spec.realized_entry_sweep_extra_bp is not None and math.isfinite(float(spec.realized_entry_sweep_extra_bp)):
        real_bp = max(0.0, float(spec.realized_entry_sweep_extra_bp))
        extra_ex_ante = (
            ent_imp
            if spec.edge_is_base_spread_net
            else np.maximum(0.0, ent_imp - not_arr * float(spec.base_half_spread_bp) * 1e-4)
        )
        ref_100k_bp = expected_100k_entry_sweep_extra_bp(spec)
        if ref_100k_bp > 1e-9:
            scaled_extra = extra_ex_ante * (real_bp / ref_100k_bp)
        else:
            scaled_extra = not_arr * real_bp * 1e-4
        ent_imp = (
            scaled_extra
            if spec.edge_is_base_spread_net
            else (not_arr * float(spec.base_half_spread_bp) * 1e-4 + scaled_extra)
        )

    if eff_use_real_exit and spec.realized_exit_sweep_extra_bp is not None and math.isfinite(float(spec.realized_exit_sweep_extra_bp)):
        real_ex_bp = max(0.0, float(spec.realized_exit_sweep_extra_bp))
        ref_100k_ex_imp, _, _ = _eval_piecewise_hybrid_exit_impact_rmb(
            np.array([MAX_CALIBRATION_NOTIONAL_RMB], dtype=np.float64),
            d10_opp_rmb=spec.d10_opp_rmb,
            phi=spec.phi,
            base_half_spread_bp=spec.base_half_spread_bp,
            exit_impact_base_ucb_bp=spec.exit_impact_base_ucb_bp,
            exit_impact_slope_bp_per_util=spec.exit_impact_slope_bp_per_util,
            calibrated_maker_cap_rmb=0.0,
            maker_exit_curve=None,
            book_exit_curve=ex_curve,
            edge_is_base_spread_net=True,
        )
        ref_100k_ex_bp = float(ref_100k_ex_imp[0] / MAX_CALIBRATION_NOTIONAL_RMB * 1e4)
        if float(spec.calibrated_maker_cap_rmb) <= 0.0:
            ex_imp = ex_imp * (real_ex_bp / ref_100k_ex_bp) if ref_100k_ex_bp > 1e-9 else (not_arr * real_ex_bp * 1e-4)
            ex_taker_imp = ex_imp
        elif np.any(ex_taker_imp > 0.0):
            ex_taker_imp = (
                ex_taker_imp * (real_ex_bp / ref_100k_ex_bp)
                if ref_100k_ex_bp > 1e-9
                else (np.maximum(0.0, not_arr - float(spec.calibrated_maker_cap_rmb)) * real_ex_bp * 1e-4)
            )
            ex_imp = ex_maker_imp + ex_taker_imp

    if (
        eff_use_real_entry
        and spec.realized_entry_base_px is not None
        and math.isfinite(float(spec.realized_entry_base_px))
        and float(spec.realized_entry_base_px) > 0.0
    ):
        entry_base = float(spec.realized_entry_base_px)
    else:
        entry_base = float(spec.entry_base_px) if spec.entry_base_px is not None else px

    if exit_base_px is not None:
        eff_exit_base = float(exit_base_px)
    else:
        edge_ref_px = entry_base if (spec.edge_is_base_spread_net and spec.entry_base_px is not None) else px
        edge_delta_px = edge_ref_px * float(spec.gross_edge_lcb_bp) * 1e-4
        eff_exit_base = (entry_base + edge_delta_px) if side == "buy" else (entry_base - edge_delta_px)

    safe_q = np.where(qf > 0.0, qf, 1.0)
    ent_slip_px = np.where(qf > 0.0, ent_imp / safe_q, 0.0)
    ex_slip_px = np.where(qf > 0.0, ex_imp / safe_q, 0.0)
    if side == "buy":
        entry_px_arr = entry_base + ent_slip_px
        exit_px_arr = eff_exit_base - ex_slip_px
        entry_fr = float(buy_fee_rate)
        exit_fr = float(sell_fee_rate)
    else:
        entry_px_arr = entry_base - ent_slip_px
        exit_px_arr = eff_exit_base + ex_slip_px
        entry_fr = float(sell_fee_rate)
        exit_fr = float(buy_fee_rate)

    fill_ratio_arr = np.ones_like(qf, dtype=np.float64)
    if side == "buy":
        max_slip_px = max(0.0, float(cage_px) - entry_base)
        if entry_base > float(cage_px) + 1e-12:
            fill_ratio_arr = np.where(qf > 0.0, 0.0, 1.0)
            entry_px_arr = np.where(qf > 0.0, float(cage_px), entry_px_arr)
        else:
            over_c = (qf > 0.0) & (entry_px_arr > float(cage_px) + 1e-12)
            if np.any(over_c):
                safe_slip = np.where(ent_slip_px > 1e-12, ent_slip_px, 1.0)
                fill_ratio_arr = np.where(over_c, np.clip(max_slip_px / safe_slip, 0.0, 1.0), fill_ratio_arr)
                entry_px_arr = np.where(over_c, float(cage_px), entry_px_arr)
    else:
        max_slip_px = max(0.0, entry_base - float(cage_px))
        if entry_base < float(cage_px) - 1e-12:
            fill_ratio_arr = np.where(qf > 0.0, 0.0, 1.0)
            entry_px_arr = np.where(qf > 0.0, float(cage_px), entry_px_arr)
        else:
            over_c = (qf > 0.0) & (entry_px_arr < float(cage_px) - 1e-12)
            if np.any(over_c):
                safe_slip = np.where(ent_slip_px > 1e-12, ent_slip_px, 1.0)
                fill_ratio_arr = np.where(over_c, np.clip(max_slip_px / safe_slip, 0.0, 1.0), fill_ratio_arr)
                entry_px_arr = np.where(over_c, float(cage_px), entry_px_arr)

    if spec.clip_exec_prices_to_limits:
        entry_px_arr = np.minimum(lu, np.maximum(ld, entry_px_arr))
        exit_px_arr = np.minimum(lu, np.maximum(ld, exit_px_arr))

    # R1-P0-2: 事后 t0+3s 实际十档深度截断（仅成交阶段生效，<=t0 估值阶段不读事后深度）
    eff_d10_real = (
        realized_entry_d10_rmb
        if realized_entry_d10_rmb is not None
        else getattr(spec, "realized_entry_d10_rmb", None)
    )
    if (
        eff_use_real_entry
        and eff_d10_real is not None
        and math.isfinite(float(eff_d10_real))
        and float(eff_d10_real) > 0.0
    ):
        d10_lim = float(eff_d10_real)
        d10_ratio = np.where(qf > 0.0, np.clip(d10_lim / np.maximum(not_arr, 1e-12), 0.0, 1.0), 1.0)
        fill_ratio_arr = np.minimum(fill_ratio_arr, d10_ratio)

    entry_fee = qf * entry_px_arr * entry_fr
    exit_fee = qf * exit_px_arr * exit_fr
    total_fee = entry_fee + exit_fee
    if side == "buy":
        gross_edge = qf * (eff_exit_base - entry_base)
        net_pnl = qf * (exit_px_arr - entry_px_arr) - total_fee
    else:
        gross_edge = qf * (entry_base - eff_exit_base)
        net_pnl = qf * (entry_px_arr - exit_px_arr) - total_fee

    enc_cap = qf * unit_enc
    time_pen = not_arr * float(spec.lambda_t_bp_per_min) * max(0.0, float(spec.horizon_minutes)) * 1e-4
    cash_pen = float(lambda_cash_rmb_per_rmb) * enc_cap
    obj = net_pnl - time_pen - cash_pen
    return {
        "cage_px": float(cage_px),
        "unit_enc": float(unit_enc),
        "notional_rmb": not_arr,
        "entry_exec_px": entry_px_arr,
        "exit_exec_px": exit_px_arr,
        "entry_impact_rmb": ent_imp,
        "exit_impact_rmb": ex_imp,
        "exit_maker_impact_rmb": ex_maker_imp,
        "exit_taker_excess_impact_rmb": ex_taker_imp,
        "entry_fee_rmb": entry_fee,
        "exit_fee_rmb": exit_fee,
        "total_fee_rmb": total_fee,
        "gross_edge_rmb": gross_edge,
        "expected_net_pnl_rmb": net_pnl,
        "encumbered_capital_rmb": enc_cap,
        "shadow_time_penalty_rmb": time_pen,
        "shadow_cash_penalty_rmb": cash_pen,
        "objective_rmb": obj,
        "entry_filled_ratio": fill_ratio_arr,
    }


def evaluate_q_execution_and_objective(
    *,
    spec: W4ConcaveSizingSpec,
    qty: int,
    exit_base_px: float | None = None,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
    lambda_cash_rmb_per_rmb: float = 0.0,
    use_realized_entry_sweep: bool | None = None,
    use_realized_exit_sweep: bool | None = None,
) -> QExecutionEvaluation:
    """单一共享成交与目标计价函数：供 continuous_sizing 与 dynamic_t1_ledger 共用同一段代码。

    保证入场冲击、分段平仓冲击（<=cap 挂单表、>cap 主动扫单 UCB）、双端费率及净期望 PnL 口径严格一致。
    """
    q_int = max(0, int(qty))
    res = _evaluate_q_grid_vectorized(
        spec=spec,
        q_arr=np.array([q_int], dtype=np.int64),
        exit_base_px=exit_base_px,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        sell_first_mode=sell_first_mode,
        lambda_cash_rmb_per_rmb=lambda_cash_rmb_per_rmb,
        use_realized_entry_sweep=use_realized_entry_sweep,
        use_realized_exit_sweep=use_realized_exit_sweep,
    )
    return QExecutionEvaluation(
        qty=q_int,
        notional_rmb=float(res["notional_rmb"][0]),  # type: ignore[index]
        entry_exec_px=float(res["entry_exec_px"][0]),  # type: ignore[index]
        exit_exec_px=float(res["exit_exec_px"][0]),  # type: ignore[index]
        price_cage_limit_px=float(res["cage_px"]),
        entry_impact_rmb=float(res["entry_impact_rmb"][0]),  # type: ignore[index]
        exit_impact_rmb=float(res["exit_impact_rmb"][0]),  # type: ignore[index]
        exit_maker_impact_rmb=float(res["exit_maker_impact_rmb"][0]),  # type: ignore[index]
        exit_taker_excess_impact_rmb=float(res["exit_taker_excess_impact_rmb"][0]),  # type: ignore[index]
        entry_fee_rmb=float(res["entry_fee_rmb"][0]),  # type: ignore[index]
        exit_fee_rmb=float(res["exit_fee_rmb"][0]),  # type: ignore[index]
        total_fee_rmb=float(res["total_fee_rmb"][0]),  # type: ignore[index]
        gross_edge_rmb=float(res["gross_edge_rmb"][0]),  # type: ignore[index]
        expected_net_pnl_rmb=float(res["expected_net_pnl_rmb"][0]),  # type: ignore[index]
        objective_rmb=float(res["objective_rmb"][0]),  # type: ignore[index]
        encumbered_capital_rmb=float(res["encumbered_capital_rmb"][0]),  # type: ignore[index]
        unit_encumbered_rmb=float(res["unit_enc"]),
        shadow_time_penalty_rmb=float(res["shadow_time_penalty_rmb"][0]),  # type: ignore[index]
        shadow_cash_penalty_rmb=float(res["shadow_cash_penalty_rmb"][0]),  # type: ignore[index]
        entry_filled_ratio=float(res["entry_filled_ratio"][0]),  # type: ignore[index]
    )


def evaluate_bellman_live_exit_costs_bp(
    base_spec: W4ConcaveSizingSpec,
    *,
    qty: int,
    sub_pre_bid1: float | None = None,
    sub_pre_ask1: float | None = None,
    sub_spread_bp: float | None = None,
    sub_pre_d10_opp_rmb: float | None = None,
    sub_pre_sweep_25k_bp: float | None = None,
    sub_pre_sweep_100k_bp: float | None = None,
    ld_px: float | None = None,
    lu_px: float | None = None,
    mark_price: float | None = None,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
) -> tuple[float, float, W4ConcaveSizingSpec]:
    """B2: 仅使用严格 <= sub_t_ns 的因果盘口与实时成交股数 qty 动态重算 c_sweep_live_bp / c_maker_live_bp。

    不接受任何 sub_t_ns + 3s 执行字段；返回的 spec_sweep_live 亦已剥离全部 realized_* 字段。
    """
    q_int = max(0, int(qty))
    sub_pb = (
        float(sub_pre_bid1)
        if (sub_pre_bid1 is not None and math.isfinite(float(sub_pre_bid1)) and float(sub_pre_bid1) > 0.0)
        else (float(base_spec.bid1) if (base_spec.bid1 is not None and math.isfinite(float(base_spec.bid1)) and float(base_spec.bid1) > 0.0) else None)
    )
    sub_pa = (
        float(sub_pre_ask1)
        if (sub_pre_ask1 is not None and math.isfinite(float(sub_pre_ask1)) and float(sub_pre_ask1) > 0.0)
        else (float(base_spec.ask1) if (base_spec.ask1 is not None and math.isfinite(float(base_spec.ask1)) and float(base_spec.ask1) > 0.0) else None)
    )
    if mark_price is not None and math.isfinite(float(mark_price)) and float(mark_price) > 0.0:
        sub_mark_px = float(mark_price)
    elif sub_pb is not None and sub_pa is not None:
        sub_mark_px = 0.5 * (sub_pb + sub_pa)
    else:
        sub_mark_px = float(base_spec.ref_price)
    if sub_spread_bp is not None and math.isfinite(float(sub_spread_bp)) and float(sub_spread_bp) >= 0.0:
        sub_half_sp_bp = 0.5 * float(sub_spread_bp)
    elif sub_pb is not None and sub_pa is not None:
        sub_half_sp_bp = max(0.0, (sub_pa - sub_pb) / max(2.0 * sub_mark_px, 1e-6) * 1e4)
    else:
        sub_half_sp_bp = max(0.0, float(base_spec.base_half_spread_bp))
    sub_d10_opp = (
        float(sub_pre_d10_opp_rmb)
        if (sub_pre_d10_opp_rmb is not None and math.isfinite(float(sub_pre_d10_opp_rmb)) and float(sub_pre_d10_opp_rmb) > 0.0)
        else float(base_spec.d10_opp_rmb)
    )
    sub_ld = (
        float(ld_px)
        if (ld_px is not None and math.isfinite(float(ld_px)) and float(ld_px) > 0.0)
        else float(base_spec.limit_down_px)
    )
    sub_lu = (
        float(lu_px)
        if (lu_px is not None and math.isfinite(float(lu_px)) and float(lu_px) > 0.0)
        else float(base_spec.limit_up_px)
    )
    sw_curve = build_stock_ex_ante_sweep_curve(
        sub_pre_sweep_25k_bp,
        sub_pre_sweep_100k_bp,
        sub_d10_opp,
        base_half_spread_bp=sub_half_sp_bp,
        fallback_book_curve=None,
    )
    if sw_curve is not None:
        ex_xs: tuple[float, ...] | None = tuple(float(v) for v in sw_curve[0])
        ex_ys: tuple[float, ...] | None = tuple(float(v) for v in sw_curve[1])
    else:
        ex_xs = base_spec.book_exit_curve_xs
        ex_ys = base_spec.book_exit_curve_ys

    spec_live_ex_ante = replace(
        base_spec,
        ref_price=sub_mark_px,
        limit_down_px=sub_ld,
        limit_up_px=sub_lu,
        d10_opp_rmb=sub_d10_opp,
        base_half_spread_bp=sub_half_sp_bp,
        book_exit_curve_xs=ex_xs,
        book_exit_curve_ys=ex_ys,
        bid1=sub_pb,
        ask1=sub_pa,
        last_px=sub_mark_px,
        realized_entry_base_px=None,
        realized_entry_sweep_extra_bp=None,
        realized_exit_base_px=None,
        realized_exit_sweep_extra_bp=None,
        realized_entry_d10_rmb=None,
    )
    ev_maker = evaluate_q_execution_and_objective(
        spec=spec_live_ex_ante,
        qty=q_int,
        exit_base_px=None,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        sell_first_mode=sell_first_mode,
        use_realized_entry_sweep=False,
        use_realized_exit_sweep=False,
    )
    spec_sweep_live = replace(
        spec_live_ex_ante,
        calibrated_maker_cap_rmb=0.0,
        maker_exit_curve_xs=None,
        maker_exit_curve_ys=None,
    )
    ev_sweep = evaluate_q_execution_and_objective(
        spec=spec_sweep_live,
        qty=q_int,
        exit_base_px=None,
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        sell_first_mode=sell_first_mode,
        use_realized_entry_sweep=False,
        use_realized_exit_sweep=False,
    )
    base_hs_add = sub_half_sp_bp if spec_live_ex_ante.edge_is_base_spread_net else 0.0
    not_live = max(float(ev_maker.notional_rmb), 1e-6)
    c_maker_live_bp = base_hs_add + max(0.0, float(ev_maker.exit_impact_rmb) / not_live * 1e4)
    c_sweep_live_bp = max(c_maker_live_bp, base_hs_add + max(0.0, float(ev_sweep.exit_impact_rmb) / not_live * 1e4))
    return float(c_sweep_live_bp), float(c_maker_live_bp), spec_sweep_live


def evaluate_bellman_ioc_stop_execution(
    spec_sweep_live_ex_ante: W4ConcaveSizingSpec,
    *,
    qty: int,
    sub_exit_touch_px: float,
    sub_exit_sweep_extra_bp: float | None = None,
    sub_exit_d10_rmb: float | None = None,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
) -> tuple[float, QExecutionEvaluation]:
    """B2: 仅在 Bellman 决定退出且未涨跌停锁死之后，按 100% IOC 主动扫单同尺计算止损成交价。"""
    eff_d10 = (
        float(sub_exit_d10_rmb)
        if (sub_exit_d10_rmb is not None and math.isfinite(float(sub_exit_d10_rmb)) and float(sub_exit_d10_rmb) > 0.0)
        else float(spec_sweep_live_ex_ante.d10_opp_rmb)
    )
    eff_sw_bp = (
        max(0.0, float(sub_exit_sweep_extra_bp))
        if (sub_exit_sweep_extra_bp is not None and math.isfinite(float(sub_exit_sweep_extra_bp)))
        else None
    )
    spec_stop_exec = replace(
        spec_sweep_live_ex_ante,
        calibrated_maker_cap_rmb=0.0,
        maker_exit_curve_xs=None,
        maker_exit_curve_ys=None,
        d10_opp_rmb=eff_d10,
        realized_exit_base_px=float(sub_exit_touch_px),
        realized_exit_sweep_extra_bp=eff_sw_bp,
    )
    ev_stop = evaluate_q_execution_and_objective(
        spec=spec_stop_exec,
        qty=int(qty),
        exit_base_px=float(sub_exit_touch_px),
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        sell_first_mode=sell_first_mode,
        use_realized_entry_sweep=False,
        use_realized_exit_sweep=(eff_sw_bp is not None),
    )
    stop_px = float(min(spec_stop_exec.limit_up_px, max(spec_stop_exec.limit_down_px, float(ev_stop.exit_exec_px))))
    return stop_px, ev_stop


def _build_legal_share_grid(board_code: str, max_q: int) -> tuple[np.ndarray, int, int, str | None]:
    """生成合法股数网格（科创板 200+1，主板/创业板 100 整手）。"""
    if board_code == "688":
        if max_q < STAR_MIN_SHARES:
            return np.empty(0, dtype=np.int64), STAR_MIN_SHARES, 1, "below_star_200_min_lot"
        span = max_q - STAR_MIN_SHARES
        if span <= 256:
            grid = np.arange(STAR_MIN_SHARES, max_q + 1, dtype=np.int64)
        else:
            grid = np.unique(np.linspace(STAR_MIN_SHARES, max_q, 256, dtype=np.int64))
        return grid, STAR_MIN_SHARES, 1, None
    max_lot = max_q // MAIN_LOT_SHARES
    if max_lot < 1:
        return np.empty(0, dtype=np.int64), MAIN_LOT_SHARES, MAIN_LOT_SHARES, "below_100_lot"
    grid = np.arange(1, max_lot + 1, dtype=np.int64) * MAIN_LOT_SHARES
    return grid, MAIN_LOT_SHARES, MAIN_LOT_SHARES, None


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
    exit_maker_impact_rmb: float = 0.0
    exit_taker_excess_impact_rmb: float = 0.0
    entry_fee_rmb: float = 0.0
    exit_fee_rmb: float = 0.0
    entry_filled_ratio: float = 1.0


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
    maker_exit_curve: tuple[np.ndarray, np.ndarray] | None = None,
    order_type: str = "limit",
    decision_at_ns: int | None = None,
    max_input_avail_ns: int | None = None,
    max_entry_notional_rmb: float = MAX_ENTRY_SWEEP_NOTIONAL_RMB,
    max_calibration_cap_rmb: float | None = None,
    calibrated_maker_cap_rmb: float = DEFAULT_CALIBRATED_MAKER_CAP_V1_RMB,
    edge_is_base_spread_net: bool = False,
    lambda_cash_rmb_per_rmb: float = 0.0,
    entry_base_px: float | None = None,
    clip_exec_prices_to_limits: bool = True,
    bid1: float | None = None,
    ask1: float | None = None,
    last_px: float | None = None,
) -> QStarSizingResult:
    """W4-P8 / P0-1 / P0-2：解除 100k 上限至 1,000,000 RMB，分段保守混合平仓计价，共享计价内核最大化 Π(q)。"""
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
    cage_base_px = select_cage_base_price(
        side=side,
        bid1=bid1,
        ask1=ask1,
        last_px=last_px,
        ref_price=px,
    )
    cage_px = compute_continuous_price_cage(cage_base_px, side, b, limit_down_px, limit_up_px)
    order_cap = _single_order_share_cap(b, order_type=order_type)
    eff_entry_cap = float(max_calibration_cap_rmb) if max_calibration_cap_rmb is not None else float(max_entry_notional_rmb)
    eff_maker_cap = float(calibrated_maker_cap_rmb)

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

    cap_label = "entry_sweep_cap_1m" if max_calibration_cap_rmb is None else "entry_cap_override"
    caps = [
        ("opp_l10_depth_25pct_phi", OPP_L10_DEPTH_CAP_RATIO * max(0.0, float(d10_opp_rmb)) * eff_phi),
        ("adv_3m_med_10pct", ADV_3M_TURNOVER_CAP_RATIO * max(0.0, float(prior_20d_3m_turnover_med_rmb))),
        (cap_label, max(0.0, eff_entry_cap)),
        (side_cap_name, max(0.0, side_cap_rmb)),
        ("board_order_share_cap", float(order_cap) * px),
    ]
    binding_cap, max_notional = min(caps, key=lambda kv: kv[1])
    max_q = min(order_cap, int(math.floor(max_notional / px)))

    q_arr, _min_lot, step, lot_err = _build_legal_share_grid(b, max_q)
    if lot_err is not None:
        return QStarSizingResult(
            0, 0.0, 0.0, 0.0, 0.0, cage_px, binding_cap, max_notional, eff_phi, order_cap, 0.0, 0,
            lot_err,
        )

    best_q = 0
    best_obj = 0.0
    best_pi = 0.0
    best_ein = 0.0
    best_eout = 0.0
    best_emk = 0.0
    best_etk = 0.0
    best_efin = 0.0
    best_efout = 0.0
    eval_cnt = 0

    spec = W4ConcaveSizingSpec(
        board=b,
        side=side,
        ref_price=px,
        limit_down_px=float(limit_down_px),
        limit_up_px=float(limit_up_px),
        gross_edge_lcb_bp=float(gross_edge_lcb_bp),
        horizon_minutes=float(horizon_minutes),
        d10_opp_rmb=float(d10_opp_rmb),
        prior_20d_3m_turnover_med_rmb=float(prior_20d_3m_turnover_med_rmb),
        phi=eff_phi,
        base_half_spread_bp=float(base_half_spread_bp),
        exit_impact_base_ucb_bp=float(exit_impact_base_ucb_bp),
        exit_impact_slope_bp_per_util=float(exit_impact_slope_bp_per_util),
        calibrated_maker_cap_rmb=eff_maker_cap,
        max_entry_notional_rmb=eff_entry_cap,
        edge_is_base_spread_net=bool(edge_is_base_spread_net),
        entry_base_px=entry_base_px,
        book_entry_curve_xs=(tuple(float(v) for v in book_entry_curve[0]) if book_entry_curve is not None else None),
        book_entry_curve_ys=(tuple(float(v) for v in book_entry_curve[1]) if book_entry_curve is not None else None),
        book_exit_curve_xs=(tuple(float(v) for v in book_exit_curve[0]) if book_exit_curve is not None else None),
        book_exit_curve_ys=(tuple(float(v) for v in book_exit_curve[1]) if book_exit_curve is not None else None),
        maker_exit_curve_xs=(tuple(float(v) for v in maker_exit_curve[0]) if maker_exit_curve is not None else None),
        maker_exit_curve_ys=(tuple(float(v) for v in maker_exit_curve[1]) if maker_exit_curve is not None else None),
        lambda_t_bp_per_min=float(lambda_t_bp_per_min),
        order_type=order_type,
        clip_exec_prices_to_limits=bool(clip_exec_prices_to_limits),
        bid1=bid1,
        ask1=ask1,
        last_px=last_px,
    )

    if l10_levels is not None:
        in_cage_levels = [
            (float(lp_x), int(lq_x))
            for lp_x, lq_x in l10_levels
            if (float(lp_x) <= cage_px + 1e-12 if side == "buy" else float(lp_x) >= cage_px - 1e-12)
        ]
        max_cage_q = sum(max(0, int(math.floor(float(lq_x) * eff_phi))) for _, lq_x in in_cage_levels)
        mk_curve_t = (
            (np.asarray(spec.maker_exit_curve_xs, dtype=np.float64), np.asarray(spec.maker_exit_curve_ys, dtype=np.float64))
            if (spec.maker_exit_curve_xs is not None and spec.maker_exit_curve_ys is not None)
            else None
        )
        ex_curve_t = (
            (np.asarray(spec.book_exit_curve_xs, dtype=np.float64), np.asarray(spec.book_exit_curve_ys, dtype=np.float64))
            if (spec.book_exit_curve_xs is not None and spec.book_exit_curve_ys is not None)
            else None
        )
        edge_net_before_imp_bp = float(gross_edge_lcb_bp) - float(lambda_t_bp_per_min) * max(0.0, float(horizon_minutes)) - float(fee_bp)

        def _eval_q_l10(q: int) -> tuple[float, float, float, float, float, float, float]:
            if int(q) > max_cage_q:
                return -math.inf, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
            notional = float(q) * px
            raw_entry_imp = _estimate_l10_sweep_impact_rmb(
                q, px, d10_opp_rmb, eff_phi, in_cage_levels, base_half_spread_bp
            )
            entry_imp = (
                max(0.0, raw_entry_imp - notional * float(base_half_spread_bp) * 1e-4)
                if edge_is_base_spread_net
                else raw_entry_imp
            )
            ex_tot, ex_mk, ex_tk = _eval_piecewise_hybrid_exit_impact_rmb(
                np.array([notional], dtype=np.float64),
                d10_opp_rmb=d10_opp_rmb,
                phi=eff_phi,
                base_half_spread_bp=base_half_spread_bp,
                exit_impact_base_ucb_bp=exit_impact_base_ucb_bp,
                exit_impact_slope_bp_per_util=exit_impact_slope_bp_per_util,
                calibrated_maker_cap_rmb=eff_maker_cap,
                maker_exit_curve=mk_curve_t,
                book_exit_curve=ex_curve_t,
                edge_is_base_spread_net=edge_is_base_spread_net,
            )
            e_in_f = notional * (float(buy_fee_rate) if side == "buy" else float(sell_fee_rate))
            e_out_f = notional * (float(sell_fee_rate) if side == "buy" else float(buy_fee_rate))
            pi_rmb = notional * edge_net_before_imp_bp * 1e-4 - entry_imp - float(ex_tot[0])
            return pi_rmb, entry_imp, float(ex_tot[0]), float(ex_mk[0]), float(ex_tk[0]), e_in_f, e_out_f

        for q in q_arr.tolist():
            pi_v, e_in, e_out, e_mk, e_tk, f_in, f_out = _eval_q_l10(int(q))
            eval_cnt += 1
            if pi_v > best_pi:
                best_pi, best_q, best_ein, best_eout = pi_v, int(q), e_in, e_out
                best_emk, best_etk, best_efin, best_efout = e_mk, e_tk, f_in, f_out

        if b == "688" and best_q > 0 and (max_q - STAR_MIN_SHARES) > 256:
            lo_f = max(STAR_MIN_SHARES, best_q - 25)
            hi_f = min(max_q, best_q + 25)
            for q in range(lo_f, hi_f + 1):
                pi_v, e_in, e_out, e_mk, e_tk, f_in, f_out = _eval_q_l10(q)
                eval_cnt += 1
                if pi_v > best_pi:
                    best_pi, best_q, best_ein, best_eout = pi_v, q, e_in, e_out
                    best_emk, best_etk, best_efin, best_efout = e_mk, e_tk, f_in, f_out

        if best_q > 0:
            q_lo = max(0, best_q - step)
            pi_lo = _eval_q_l10(q_lo)[0] if q_lo > 0 else 0.0
            d_not = max(float(step) * px, 1.0)
            marg_bp_per_rmb = ((best_pi - pi_lo) / float(INITIAL_EQUITY_RMB) * 1e4) / d_not
        else:
            marg_bp_per_rmb = 0.0
    else:
        ev = _evaluate_q_grid_vectorized(
            spec=spec,
            q_arr=q_arr,
            buy_fee_rate=buy_fee_rate,
            sell_fee_rate=sell_fee_rate,
            lambda_cash_rmb_per_rmb=lambda_cash_rmb_per_rmb,
            use_realized_entry_sweep=False,
            use_realized_exit_sweep=False,
        )
        obj_raw = np.asarray(ev["objective_rmb"], dtype=np.float64)
        fill_ok = np.asarray(ev["entry_filled_ratio"], dtype=np.float64) >= (1.0 - 1e-12)
        obj_arr = np.where(fill_ok, obj_raw, -np.inf)
        eval_cnt = int(len(q_arr))
        if eval_cnt > 0:
            k_best = int(np.argmax(obj_arr))
            if float(obj_arr[k_best]) > 0.0:
                best_q = int(q_arr[k_best])
                best_obj = float(obj_arr[k_best])
                best_pi = float(ev["expected_net_pnl_rmb"][k_best])  # type: ignore[index]
                best_ein = float(ev["entry_impact_rmb"][k_best])  # type: ignore[index]
                best_eout = float(ev["exit_impact_rmb"][k_best])  # type: ignore[index]
                best_emk = float(ev["exit_maker_impact_rmb"][k_best])  # type: ignore[index]
                best_etk = float(ev["exit_taker_excess_impact_rmb"][k_best])  # type: ignore[index]
                best_efin = float(ev["entry_fee_rmb"][k_best])  # type: ignore[index]
                best_efout = float(ev["exit_fee_rmb"][k_best])  # type: ignore[index]

        if b == "688" and best_q > 0 and (max_q - STAR_MIN_SHARES) > 256:
            lo_f = max(STAR_MIN_SHARES, best_q - 25)
            hi_f = min(max_q, best_q + 25)
            qf_arr = np.arange(lo_f, hi_f + 1, dtype=np.int64)
            evf = _evaluate_q_grid_vectorized(
                spec=spec,
                q_arr=qf_arr,
                buy_fee_rate=buy_fee_rate,
                sell_fee_rate=sell_fee_rate,
                lambda_cash_rmb_per_rmb=lambda_cash_rmb_per_rmb,
                use_realized_entry_sweep=False,
                use_realized_exit_sweep=False,
            )
            of_raw = np.asarray(evf["objective_rmb"], dtype=np.float64)
            of_ok = np.asarray(evf["entry_filled_ratio"], dtype=np.float64) >= (1.0 - 1e-12)
            of_arr = np.where(of_ok, of_raw, -np.inf)
            eval_cnt += int(len(qf_arr))
            kf = int(np.argmax(of_arr))
            if float(of_arr[kf]) > best_obj:
                best_q = int(qf_arr[kf])
                best_obj = float(of_arr[kf])
                best_pi = float(evf["expected_net_pnl_rmb"][kf])  # type: ignore[index]
                best_ein = float(evf["entry_impact_rmb"][kf])  # type: ignore[index]
                best_eout = float(evf["exit_impact_rmb"][kf])  # type: ignore[index]
                best_emk = float(evf["exit_maker_impact_rmb"][kf])  # type: ignore[index]
                best_etk = float(evf["exit_taker_excess_impact_rmb"][kf])  # type: ignore[index]
                best_efin = float(evf["entry_fee_rmb"][kf])  # type: ignore[index]
                best_efout = float(evf["exit_fee_rmb"][kf])  # type: ignore[index]

        if best_q > 0:
            q_lo = max(0, best_q - step)
            pi_lo = (
                evaluate_q_execution_and_objective(
                    spec=spec,
                    qty=q_lo,
                    buy_fee_rate=buy_fee_rate,
                    sell_fee_rate=sell_fee_rate,
                    lambda_cash_rmb_per_rmb=lambda_cash_rmb_per_rmb,
                    use_realized_entry_sweep=False,
                    use_realized_exit_sweep=False,
                ).expected_net_pnl_rmb
                if q_lo > 0
                else 0.0
            )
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
        exit_maker_impact_rmb=float(best_emk),
        exit_taker_excess_impact_rmb=float(best_etk),
        entry_fee_rmb=float(best_efin),
        exit_fee_rmb=float(best_efout),
    )


def _solve_batch_waterfilling_multi_horizon(
    candidates: Sequence[Mapping[str, Any]],
    *,
    avail_purchasing_power_rmb: float,
    buy_fee_rate: float,
    sell_fee_rate: float,
    sell_first_mode: str,
    uncommitted_by_code: Mapping[str, int] | None,
    bisect_iters: int,
    h_ref_minutes: float = 15.0,
) -> dict[str, Any]:
    """R1-P0-4: 多期限联合实时水线分配 (h*(lambda_t), q*(lambda_t))。

    目标：max_{h, q} [pi_{i,h}(q) - lam_rate * (h_min / h_ref) * C_{i,h}(q)]。
    - 资金充裕 (lam_rate = 0) 时选全局无约束最大人民币利润 (h*(0), q*(0))；
    - 资金紧张 (lam_rate > 0) 时按资金占用时长惩罚自动缩短至高周转 3m/5m/15m 并缩量，严守 sum C <= avail_bp。
    """
    avail_bp = max(0.0, float(avail_purchasing_power_rmb))
    n_c = len(candidates)
    h_ref = max(1.0, float(h_ref_minutes))

    # 每个候选展开全部可选 (h, q) 点并保存各 h 网格
    prepped_mh: list[dict[str, Any]] = []
    for item in candidates:
        base_spec: W4ConcaveSizingSpec = item["spec"]
        h_specs_raw = item.get("horizon_specs")
        if h_specs_raw:
            h_map: dict[str, W4ConcaveSizingSpec] = {str(k): v for k, v in h_specs_raw.items()}
        else:
            h_tag0 = str(item.get("horizon_tag") or getattr(base_spec, "horizon_tag", "") or "")
            h_map = {h_tag0: base_spec}
        code = str(item.get("code", ""))
        b = _norm_board_code(base_spec.board)
        order_cap = _single_order_share_cap(b, order_type=base_spec.order_type)
        uncomm = max(0, int(item.get("uncommitted_sellable_shares", order_cap)))

        # 扁平化选项列表：第 0 项恒为 (q=0, h=None, pi=0, c=0, w_time=0)
        opt_h: list[str | None] = [None]
        opt_q: list[int] = [0]
        opt_pi: list[float] = [0.0]
        opt_c: list[float] = [0.0]
        opt_wt: list[float] = [0.0]
        opt_hmin: list[float] = [0.0]
        opt_spec: dict[str, W4ConcaveSizingSpec] = {}
        err_any: str | None = None

        for h_k, sp_h in sorted(
            h_map.items(),
            key=lambda kv: (float(kv[1].horizon_minutes), str(kv[0])),
        ):
            opt_spec[h_k] = sp_h
            px = float(sp_h.ref_price)
            eff_phi = max(0.05, min(1.0, float(sp_h.phi)))
            caps_notional = [
                OPP_L10_DEPTH_CAP_RATIO * max(0.0, float(sp_h.d10_opp_rmb)) * eff_phi,
                ADV_3M_TURNOVER_CAP_RATIO * max(0.0, float(sp_h.prior_20d_3m_turnover_med_rmb)),
                max(0.0, float(sp_h.max_entry_notional_rmb)),
                float(order_cap) * px,
                float(uncomm) * px,
            ]
            max_q_no_cash = min(order_cap, uncomm, int(math.floor(min(caps_notional) / max(px, 1e-6))))
            q_pos_arr, _min_lot, _step, lot_err = _build_legal_share_grid(b, max_q_no_cash)
            if lot_err is not None or len(q_pos_arr) == 0:
                err_any = err_any or lot_err or "below_min_lot"
                continue
            ev = _evaluate_q_grid_vectorized(
                spec=sp_h,
                q_arr=q_pos_arr,
                exit_base_px=None,
                buy_fee_rate=buy_fee_rate,
                sell_fee_rate=sell_fee_rate,
                sell_first_mode=sell_first_mode,
                lambda_cash_rmb_per_rmb=0.0,
                use_realized_entry_sweep=False,
                use_realized_exit_sweep=False,
            )
            pi_pos = np.asarray(ev["expected_net_pnl_rmb"], dtype=np.float64) - np.asarray(
                ev["shadow_time_penalty_rmb"], dtype=np.float64
            )
            fill_ok = np.asarray(ev["entry_filled_ratio"], dtype=np.float64) >= (1.0 - 1e-12)
            pi_pos = np.where(fill_ok, pi_pos, -np.inf)
            c_pos = np.asarray(ev["encumbered_capital_rmb"], dtype=np.float64)
            h_min = max(1e-3, float(sp_h.horizon_minutes))
            wt = h_min / h_ref
            keep_pos = np.isfinite(pi_pos) & (pi_pos > 0.0)
            if np.any(keep_pos):
                for qv, piv, cv in zip(q_pos_arr[keep_pos].tolist(), pi_pos[keep_pos].tolist(), c_pos[keep_pos].tolist()):
                    opt_h.append(h_k)
                    opt_q.append(int(qv))
                    opt_pi.append(float(piv))
                    opt_c.append(float(cv))
                    opt_wt.append(float(wt))
                    opt_hmin.append(float(h_min))
            else:
                err_any = err_any or "nonpositive_total_rmb_profit"

        pi_a = np.asarray(opt_pi, dtype=np.float64)
        c_a = np.asarray(opt_c, dtype=np.float64)
        wt_a = np.asarray(opt_wt, dtype=np.float64)
        uncon_idx = int(np.argmax(pi_a)) if len(pi_a) > 1 else 0
        if pi_a[uncon_idx] <= 0.0:
            uncon_idx = 0
        prepped_mh.append({
            "code": code,
            "base_spec": base_spec,
            "opt_spec": opt_spec,
            "opt_h": opt_h,
            "opt_q": np.asarray(opt_q, dtype=np.int64),
            "opt_pi": pi_a,
            "opt_c": c_a,
            "opt_wt": wt_a,
            "opt_hmin": np.asarray(opt_hmin, dtype=np.float64),
            "uncon_idx": uncon_idx,
            "err": (err_any if uncon_idx == 0 else None),
        })

    def _solve_mh_at_lambda(lam_rate: float) -> tuple[list[int], float]:
        idxs: list[int] = []
        tot_c = 0.0
        lr = max(0.0, float(lam_rate))
        for p in prepped_mh:
            if p["uncon_idx"] == 0:
                idxs.append(0)
                continue
            vals = p["opt_pi"] - lr * p["opt_wt"] * p["opt_c"]
            # tie-break: 最高 score；若相等优先更小占用，再更短期限
            max_v = float(np.max(vals))
            if max_v <= 0.0:
                idxs.append(0)
                continue
            ties = np.flatnonzero(vals >= max_v - 1e-12)
            if len(ties) == 1:
                k = int(ties[0])
            else:
                k = int(min(ties, key=lambda idx: (float(p["opt_c"][idx]), float(p["opt_hmin"][idx]), -int(idx))))
            idxs.append(k)
            tot_c += float(p["opt_c"][k])
        return idxs, tot_c

    idxs_0, tot_c_0 = _solve_mh_at_lambda(0.0)
    lam_star = 0.0
    cash_constrained = False
    if tot_c_0 <= avail_bp:
        chosen = idxs_0
    else:
        cash_constrained = True
        lam_hi = 0.0
        for p in prepped_mh:
            if p["uncon_idx"] == 0:
                continue
            denom = p["opt_wt"][1:] * p["opt_c"][1:]
            pg = p["opt_pi"][1:]
            pos_d = denom > 0.0
            if np.any(pos_d):
                lam_hi = max(lam_hi, float(np.max(pg[pos_d] / denom[pos_d])))
        lam_hi = max(lam_hi * 1.10 + 1e-6, 1e-5)
        lo, hi = 0.0, lam_hi
        for _ in range(max(int(bisect_iters), 64)):
            mid = 0.5 * (lo + hi)
            _im, cm = _solve_mh_at_lambda(mid)
            if cm > avail_bp:
                lo = mid
            else:
                hi = mid
        lam_star = hi
        chosen, _ = _solve_mh_at_lambda(lam_star)

    # 同票共享库存保护
    if uncommitted_by_code:
        by_code: dict[str, list[int]] = {}
        for i_k, p in enumerate(prepped_mh):
            if int(p["opt_q"][chosen[i_k]]) > 0:
                by_code.setdefault(p["code"], []).append(i_k)
        for c_k, members in by_code.items():
            if len(members) <= 1 or c_k not in uncommitted_by_code:
                continue
            inv_lim = max(0, int(uncommitted_by_code[c_k]))
            while sum(int(prepped_mh[m]["opt_q"][chosen[m]]) for m in members) > inv_lim:
                worst_m = -1
                worst_score = math.inf
                for m in members:
                    km = chosen[m]
                    if km == 0:
                        continue
                    pm = prepped_mh[m]
                    eff_den = max(float(pm["opt_q"][km]), 1.0)
                    sc = float(pm["opt_pi"][km]) / eff_den
                    if sc < worst_score:
                        worst_score = sc
                        worst_m = m
                if worst_m < 0:
                    break
                chosen[worst_m] = 0

    used_cash = sum(float(prepped_mh[i]["opt_c"][chosen[i]]) for i in range(n_c))
    used_by_code: dict[str, int] = {}
    for i, p in enumerate(prepped_mh):
        qi = int(p["opt_q"][chosen[i]])
        if qi > 0:
            used_by_code[p["code"]] = used_by_code.get(p["code"], 0) + qi

    # 贪心余量抛光：在剩余现金内优先升级到更高净利/占用时长边际的 (h, q)
    for _ in range(n_c * 8):
        rem_cash = avail_bp - used_cash
        if rem_cash <= 0.0:
            break
        best_move: tuple[float, int, int, float, int] | None = None
        for i, p in enumerate(prepped_mh):
            ki = chosen[i]
            cur_pi = float(p["opt_pi"][ki])
            cur_c = float(p["opt_c"][ki])
            cur_q = int(p["opt_q"][ki])
            cur_wt = float(p["opt_wt"][ki])
            cur_ct = cur_wt * cur_c
            inv_lim = int(uncommitted_by_code[p["code"]]) if (uncommitted_by_code and p["code"] in uncommitted_by_code) else None
            base_code_used = used_by_code.get(p["code"], 0) - cur_q
            for cand_k in range(1, len(p["opt_q"])):
                if cand_k == ki:
                    continue
                dpi = float(p["opt_pi"][cand_k]) - cur_pi
                cand_c = float(p["opt_c"][cand_k])
                dc = cand_c - cur_c
                if dpi <= 0.0 or dc > rem_cash:
                    continue
                cand_q = int(p["opt_q"][cand_k])
                if inv_lim is not None and (base_code_used + cand_q) > inv_lim:
                    continue
                wt_c = float(p["opt_wt"][cand_k])
                d_ct = wt_c * cand_c - cur_ct
                # 资金受限时严格按增量资金占用时长 d_ct 评估（禁止 dc==0 但期限拉长时误取 inf 升级为慢期限）
                if cash_constrained and (dpi - lam_star * d_ct) <= 0.0:
                    continue
                ratio = (dpi / d_ct) if d_ct > 1e-12 else (dpi / max(dc, 1e-12) if dc > 1e-12 else math.inf)
                if best_move is None or ratio > best_move[0]:
                    best_move = (ratio, i, cand_k, dc, cand_q - cur_q)
        if best_move is None:
            break
        _, bi, bk, bdc, bdq = best_move
        chosen[bi] = bk
        used_cash += bdc
        pc = prepped_mh[bi]["code"]
        used_by_code[pc] = used_by_code.get(pc, 0) + bdq

    lam_bp_per_min = float(lam_star / h_ref * 1e4)
    allocations: list[dict[str, Any]] = []
    for i, p in enumerate(prepped_mh):
        ki = chosen[i]
        q_sel = int(p["opt_q"][ki])
        h_sel = p["opt_h"][ki]
        q_unc = int(p["opt_q"][p["uncon_idx"]])
        h_unc = p["opt_h"][p["uncon_idx"]]
        if q_sel > 0 and h_sel is not None:
            sp_sel = p["opt_spec"][h_sel]
            ev_sel = evaluate_q_execution_and_objective(
                spec=sp_sel,
                qty=q_sel,
                exit_base_px=sp_sel.realized_exit_base_px,
                buy_fee_rate=buy_fee_rate,
                sell_fee_rate=sell_fee_rate,
                sell_first_mode=sell_first_mode,
                lambda_cash_rmb_per_rmb=lam_star * float(p["opt_wt"][ki]),
            )
            c_sel = float(p["opt_c"][ki])
            marg_net = float(p["opt_pi"][ki]) / max(c_sel, 1e-6)
            allocations.append({
                "q_star": q_sel,
                "selected_horizon": str(h_sel),
                "unconstrained_q_star": q_unc,
                "unconstrained_horizon": (str(h_unc) if h_unc is not None else None),
                "encumbered_rmb": c_sel,
                "marginal_net_per_rmb": marg_net,
                "ex_ante_expected_net_pnl_rmb": float(p["opt_pi"][ki]),
                "reason": "ok",
                "eval_result": ev_sel,
            })
        else:
            rsn = p["err"] or ("cash_constrained_waterfill_zero" if (cash_constrained and q_unc > 0) else "nonpositive_total_rmb_profit")
            allocations.append({
                "q_star": 0,
                "selected_horizon": None,
                "unconstrained_q_star": q_unc,
                "unconstrained_horizon": (str(h_unc) if h_unc is not None else None),
                "encumbered_rmb": 0.0,
                "marginal_net_per_rmb": 0.0,
                "ex_ante_expected_net_pnl_rmb": 0.0,
                "reason": rsn,
                "eval_result": None,
            })

    return {
        "lambda_t_rmb_per_rmb": float(lam_star),
        "lambda_t_bp_per_min": float(lam_bp_per_min),
        "total_encumbered_rmb": float(used_cash),
        "avail_purchasing_power_rmb": avail_bp,
        "cash_constrained": bool(cash_constrained),
        "joint_multi_horizon": True,
        "h_ref_minutes": float(h_ref),
        "allocations": allocations,
    }


def solve_batch_waterfilling_q_star(
    candidates: Sequence[Mapping[str, Any]],
    *,
    avail_purchasing_power_rmb: float,
    buy_fee_rate: float = DEFAULT_BUY_FEE_RATE,
    sell_fee_rate: float = DEFAULT_SELL_FEE_RATE,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
    uncommitted_by_code: Mapping[str, int] | None = None,
    bisect_iters: int = 56,
) -> dict[str, Any]:
    """P0-2 / R1-P0-4：同刻纳秒批次实时注水分配，二分求解统一资金影子价格 Λ_t >= 0。

    - 若任意候选传入 `horizon_specs`，自动启用多期限联合 `(h*(λ_t), q*(λ_t))` 分配（缺钱自动缩短至高周转 3m/5m/15m）；
    - 未传 `horizon_specs` 时保持原单期限 KKT 分配路径零漂移。
    """
    avail_bp = max(0.0, float(avail_purchasing_power_rmb))
    n_c = len(candidates)
    if n_c == 0:
        return {
            "lambda_t_rmb_per_rmb": 0.0,
            "lambda_t_bp_per_min": 0.0,
            "total_encumbered_rmb": 0.0,
            "avail_purchasing_power_rmb": avail_bp,
            "cash_constrained": False,
            "allocations": [],
        }
    if any(bool(item.get("horizon_specs")) for item in candidates):
        return _solve_batch_waterfilling_multi_horizon(
            candidates,
            avail_purchasing_power_rmb=avail_bp,
            buy_fee_rate=buy_fee_rate,
            sell_fee_rate=sell_fee_rate,
            sell_first_mode=sell_first_mode,
            uncommitted_by_code=uncommitted_by_code,
            bisect_iters=bisect_iters,
        )

    prepped: list[dict[str, Any]] = []
    for item in candidates:
        spec: W4ConcaveSizingSpec = item["spec"]
        code = str(item.get("code", ""))
        b = _norm_board_code(spec.board)
        px = float(spec.ref_price)
        order_cap = _single_order_share_cap(b, order_type=spec.order_type)
        uncomm = max(0, int(item.get("uncommitted_sellable_shares", order_cap)))
        cage_px = compute_continuous_price_cage(_spec_cage_base_price(spec), spec.side, b, spec.limit_down_px, spec.limit_up_px)
        unit_enc = _unit_encumbered_capital_rmb(
            side=spec.side,
            cage_px=cage_px,
            limit_up_px=spec.limit_up_px,
            buy_fee_rate=buy_fee_rate,
            sell_fee_rate=sell_fee_rate,
            sell_first_mode=sell_first_mode,
        )
        eff_phi = max(0.05, min(1.0, float(spec.phi)))
        caps_notional = [
            OPP_L10_DEPTH_CAP_RATIO * max(0.0, float(spec.d10_opp_rmb)) * eff_phi,
            ADV_3M_TURNOVER_CAP_RATIO * max(0.0, float(spec.prior_20d_3m_turnover_med_rmb)),
            max(0.0, float(spec.max_entry_notional_rmb)),
            float(order_cap) * px,
            float(uncomm) * px,
        ]
        max_not_no_cash = min(caps_notional)
        max_q_no_cash = min(order_cap, uncomm, int(math.floor(max_not_no_cash / max(px, 1e-6))))
        q_pos_arr, min_lot, step, lot_err = _build_legal_share_grid(b, max_q_no_cash)
        if lot_err is not None or len(q_pos_arr) == 0:
            prepped.append({
                "spec": spec,
                "code": code,
                "board": b,
                "step": step,
                "min_lot": min_lot,
                "unit_enc": unit_enc,
                "q_grid": np.array([0], dtype=np.int64),
                "pi_grid": np.array([0.0], dtype=np.float64),
                "c_grid": np.array([0.0], dtype=np.float64),
                "uncon_idx": 0,
                "max_q": max_q_no_cash,
                "err": lot_err or "below_min_lot",
            })
            continue
        q_full = np.concatenate((np.array([0], dtype=np.int64), q_pos_arr))
        ev = _evaluate_q_grid_vectorized(
            spec=spec,
            q_arr=q_full,
            exit_base_px=None,
            buy_fee_rate=buy_fee_rate,
            sell_fee_rate=sell_fee_rate,
            sell_first_mode=sell_first_mode,
            lambda_cash_rmb_per_rmb=0.0,
            use_realized_entry_sweep=False,
            use_realized_exit_sweep=False,
        )
        # 目标用扣除时间影子惩罚后的净收益 Π_i(q) - λ_t*h*N，与资金影子价格 Λ_t * C_i(q) 正交分离
        pi_arr = np.asarray(ev["expected_net_pnl_rmb"], dtype=np.float64) - np.asarray(ev["shadow_time_penalty_rmb"], dtype=np.float64)
        fill_ok = np.asarray(ev["entry_filled_ratio"], dtype=np.float64) >= (1.0 - 1e-12)
        pi_arr = np.where(fill_ok, pi_arr, -np.inf)
        pi_arr[0] = 0.0
        c_arr = np.asarray(ev["encumbered_capital_rmb"], dtype=np.float64)
        c_arr[0] = 0.0
        uncon_idx = int(np.argmax(pi_arr))
        if pi_arr[uncon_idx] <= 0.0:
            uncon_idx = 0
        prepped.append({
            "spec": spec,
            "code": code,
            "board": b,
            "step": step,
            "min_lot": min_lot,
            "unit_enc": unit_enc,
            "q_grid": q_full,
            "pi_grid": pi_arr,
            "c_grid": c_arr,
            "uncon_idx": uncon_idx,
            "max_q": max_q_no_cash,
            "err": ("nonpositive_total_rmb_profit" if uncon_idx == 0 else None),
        })

    def _solve_at_lambda(lam: float) -> tuple[list[int], float]:
        idxs: list[int] = []
        tot_c = 0.0
        for p in prepped:
            if p["uncon_idx"] == 0:
                idxs.append(0)
                continue
            vals = p["pi_grid"] - float(lam) * p["c_grid"]
            k = int(np.argmax(vals))
            if float(vals[k]) <= 0.0:
                k = 0
            idxs.append(k)
            tot_c += float(p["c_grid"][k])
        return idxs, tot_c

    def _enforce_shared_code_inventory(idxs: list[int]) -> list[int]:
        if not uncommitted_by_code:
            return idxs
        out_i = list(idxs)
        by_code: dict[str, list[int]] = {}
        for i_k, p in enumerate(prepped):
            if int(p["q_grid"][out_i[i_k]]) > 0:
                by_code.setdefault(p["code"], []).append(i_k)
        for c_k, members in by_code.items():
            if len(members) <= 1 or c_k not in uncommitted_by_code:
                continue
            inv_lim = max(0, int(uncommitted_by_code[c_k]))
            while sum(int(prepped[m]["q_grid"][out_i[m]]) for m in members) > inv_lim:
                # 削减当前边际收益最小的一手
                worst_m = -1
                worst_marg = math.inf
                for m in members:
                    km = out_i[m]
                    if km <= 0:
                        continue
                    pm = prepped[m]
                    dq_sh = float(pm["q_grid"][km] - pm["q_grid"][km - 1])
                    dpi = float(pm["pi_grid"][km] - pm["pi_grid"][km - 1])
                    marg = dpi / max(dq_sh, 1.0)
                    if marg < worst_marg:
                        worst_marg = marg
                        worst_m = m
                if worst_m < 0:
                    break
                out_i[worst_m] -= 1
        return out_i

    idxs_0, tot_c_0 = _solve_at_lambda(0.0)
    lam_star = 0.0
    cash_constrained = False
    if tot_c_0 <= avail_bp:
        chosen = idxs_0
    else:
        cash_constrained = True
        lam_hi = 0.0
        for p in prepped:
            if p["uncon_idx"] == 0:
                continue
            cg = p["c_grid"][1:]
            pg = p["pi_grid"][1:]
            pos_c = cg > 0.0
            if np.any(pos_c):
                lam_hi = max(lam_hi, float(np.max(pg[pos_c] / cg[pos_c])))
        lam_hi = max(lam_hi * 1.05 + 1e-6, 1e-5)
        lo, hi = 0.0, lam_hi
        for _ in range(int(bisect_iters)):
            mid = 0.5 * (lo + hi)
            _i_m, c_m = _solve_at_lambda(mid)
            if c_m > avail_bp:
                lo = mid
            else:
                hi = mid
        lam_star = hi
        chosen, _ = _solve_at_lambda(lam_star)

    chosen = _enforce_shared_code_inventory(chosen)

    # 离散整手余量 KKT 抛光：在不超 avail_bp 且不超同票库存前提下，优先补边际净利/元最高的一手
    used_cash = sum(float(prepped[i]["c_grid"][chosen[i]]) for i in range(n_c))
    used_by_code: dict[str, int] = {}
    for i, p in enumerate(prepped):
        q_i = int(p["q_grid"][chosen[i]])
        if q_i > 0:
            used_by_code[p["code"]] = used_by_code.get(p["code"], 0) + q_i

    for _polish_step in range(n_c * 32):
        rem_cash = avail_bp - used_cash
        if rem_cash <= 0.0:
            break
        best_i = -1
        best_marg_per_rmb = 0.0
        best_dc = 0.0
        best_dq = 0
        for i, p in enumerate(prepped):
            ki = chosen[i]
            if ki >= len(p["q_grid"]) - 1:
                continue
            dq = int(p["q_grid"][ki + 1] - p["q_grid"][ki])
            dc = float(p["c_grid"][ki + 1] - p["c_grid"][ki])
            dpi = float(p["pi_grid"][ki + 1] - p["pi_grid"][ki])
            if dpi <= 0.0:
                continue
            if dc > rem_cash:
                continue
            if uncommitted_by_code and p["code"] in uncommitted_by_code:
                if used_by_code.get(p["code"], 0) + dq > int(uncommitted_by_code[p["code"]]):
                    continue
            marg_r = (dpi / dc) if dc > 0.0 else math.inf
            if marg_r > best_marg_per_rmb:
                best_marg_per_rmb = marg_r
                best_i = i
                best_dc = dc
                best_dq = dq
        if best_i < 0:
            break
        chosen[best_i] += 1
        used_cash += best_dc
        pc = prepped[best_i]["code"]
        used_by_code[pc] = used_by_code.get(pc, 0) + best_dq

    # 二次校验绝对不超支（浮点安全回退）
    while used_cash > avail_bp + 1e-7:
        drop_i = -1
        worst_mr = math.inf
        for i in range(n_c):
            ki = chosen[i]
            if ki <= 0:
                continue
            p = prepped[i]
            dc = float(p["c_grid"][ki] - p["c_grid"][ki - 1])
            dpi = float(p["pi_grid"][ki] - p["pi_grid"][ki - 1])
            mr = (dpi / dc) if dc > 0.0 else math.inf
            if mr < worst_mr:
                worst_mr = mr
                drop_i = i
        if drop_i < 0:
            break
        kd = chosen[drop_i]
        used_cash -= float(prepped[drop_i]["c_grid"][kd] - prepped[drop_i]["c_grid"][kd - 1])
        chosen[drop_i] -= 1

    allocations: list[dict[str, Any]] = []
    for i, p in enumerate(prepped):
        ki = chosen[i]
        q_sel = int(p["q_grid"][ki])
        q_unc = int(p["q_grid"][p["uncon_idx"]])
        spec = p["spec"]
        if q_sel > 0:
            dc_prev = float(p["c_grid"][ki] - p["c_grid"][ki - 1])
            dpi_prev = float(p["pi_grid"][ki] - p["pi_grid"][ki - 1])
            marg_net_per_rmb = (dpi_prev / dc_prev) if dc_prev > 0.0 else 0.0
            ev_sel = evaluate_q_execution_and_objective(
                spec=spec,
                qty=q_sel,
                exit_base_px=spec.realized_exit_base_px,
                buy_fee_rate=buy_fee_rate,
                sell_fee_rate=sell_fee_rate,
                sell_first_mode=sell_first_mode,
                lambda_cash_rmb_per_rmb=lam_star,
            )
            allocations.append({
                "q_star": q_sel,
                "unconstrained_q_star": q_unc,
                "encumbered_rmb": float(p["c_grid"][ki]),
                "marginal_net_per_rmb": float(marg_net_per_rmb),
                "ex_ante_expected_net_pnl_rmb": float(p["pi_grid"][ki]),
                "reason": "ok",
                "eval_result": ev_sel,
            })
        else:
            rsn = p["err"] or ("cash_constrained_waterfill_zero" if (cash_constrained and q_unc > 0) else "nonpositive_total_rmb_profit")
            allocations.append({
                "q_star": 0,
                "unconstrained_q_star": q_unc,
                "encumbered_rmb": 0.0,
                "marginal_net_per_rmb": 0.0,
                "ex_ante_expected_net_pnl_rmb": 0.0,
                "reason": rsn,
                "eval_result": None,
            })

    return {
        "lambda_t_rmb_per_rmb": float(lam_star),
        "lambda_t_bp_per_min": float(lam_star / 15.0 * 1e4),
        "total_encumbered_rmb": float(used_cash),
        "avail_purchasing_power_rmb": avail_bp,
        "cash_constrained": bool(cash_constrained),
        "allocations": allocations,
    }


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
