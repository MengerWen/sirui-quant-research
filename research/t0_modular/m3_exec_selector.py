"""M3：最小报价单位感知的盘口微观执行选择器（100% 意图单全分母）。

根治要点：
1. 强制加载 v2 stratified_phi_table（缺表直接 fail-closed，彻底杜绝静默回退 0.70）；
2. 显式计算单跳基点负担 tau_i = 0.01 / P_mid * 1e4 与盘口跳数 k_spread；
3. 三态执行动作选择：
   - 主动扫单（active_sweep）：快段衰减陡峭、1 跳窄点差、低跳数负担；
   - 己方一档被动挂单 + 超时追撤（passive_post_1l）：宽点差 >=2 跳或中高跳负，按历史标定队列排空率 p_fill
     成交，对未成交比例 (1 - p_fill) 显式计入逆向漂移惩罚 D04（锁死 100% 意图单全分母）；
   - 放弃执行（skip）：高跳数负担且预期毛利无法覆盖执行摩擦 + 6.80 bp 税费 + 锁板风险溢价；
4. 开平双端各计一次真实物理成本，杜绝开盘宽点差重复重扣。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from .contracts import (
    ExecutionAction,
    FEE_ROUNDTRIP_BP,
    RuntimeInvocationLedger,
    Side,
    compute_tick_burden_bp,
)


class MissingPhiTableError(RuntimeError):
    """缺失 v2 分层盘口留存率表时 fail-closed 报错。"""


@dataclass(frozen=True)
class StratifiedPhiTable:
    """强制从 v2 JSON 加载的盘口留存率表（零常数兜底）。"""

    schema: str
    source_path: str
    n_obs: int
    global_phi_p20: float
    board_fallback: dict[str, float]
    cells: dict[str, float]
    tercile_edges_by_board: dict[str, tuple[float, float]]
    clip_range: tuple[float, float] = (0.1, 1.0)

    def lookup(
        self,
        *,
        board_code: str,
        side: Side,
        flow_regime: str,
        signal_strength_abs_bp: float,
        runtime_ledger: RuntimeInvocationLedger | None = None,
    ) -> float:
        edges = self.tercile_edges_by_board.get(board_code)
        if edges is not None:
            q33, q67 = edges
            terc = "low" if signal_strength_abs_bp <= q33 else ("mid" if signal_strength_abs_bp <= q67 else "high")
        else:
            terc = "mid"
        candidates = (
            f"{board_code}__{flow_regime}__{terc}",
            f"{board_code}__{side.value}__{terc}",
            f"{board_code}__{flow_regime}",
        )
        val: float | None = None
        for key in candidates:
            if key in self.cells:
                val = float(self.cells[key])
                break
        if val is None and board_code in self.board_fallback:
            val = float(self.board_fallback[board_code])
        if val is None:
            val = float(self.global_phi_p20)
        lo, hi = self.clip_range
        eff = float(min(hi, max(lo, val)))
        if runtime_ledger is not None:
            runtime_ledger.record("stratified_phi_table", eff)
        return eff


def load_strict_v2_phi_table(path_or_dir: str | Path) -> StratifiedPhiTable:
    """严格加载 v2 stratified_phi_table；缺失或仍为 v1 格式时直接抛错拒绝静默回退 0.70。"""
    p = Path(path_or_dir)
    if p.is_dir():
        p = p / "asymmetric_exec_cost_and_phi_table_v2_warmup117d.json"
    if not p.is_file():
        raise MissingPhiTableError(f"找不到 v2 分层盘口留存率表: {p}")
    doc = json.loads(p.read_text(encoding="utf-8"))
    sp = doc.get("stratified_phi_table")
    if not isinstance(sp, Mapping):
        raise MissingPhiTableError(f"执行成本表缺少 v2 stratified_phi_table 字段（拒绝回退 0.70）: {p}")

    def _extract_num(raw: Any) -> float | None:
        if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
            return float(raw)
        if isinstance(raw, Mapping):
            for k in ("phi_p20", "phi", "p20", "value"):
                v = raw.get(k)
                if isinstance(v, (int, float)) and math.isfinite(float(v)):
                    return float(v)
        return None

    gp = _extract_num(sp.get("global_phi_p20"))
    if gp is None:
        gp = _extract_num(sp.get("global_phi"))
    if gp is None:
        raise MissingPhiTableError(f"v2 stratified_phi_table 缺少有效 global_phi_p20: {p}")

    board_fb: dict[str, float] = {}
    for bk, bv in (sp.get("board_fallback") or {}).items():
        nv = _extract_num(bv)
        if nv is not None:
            board_fb[str(bk)] = nv

    cells: dict[str, float] = {}
    for ck, cv in (sp.get("cells") or {}).items():
        nv = _extract_num(cv)
        if nv is not None:
            cells[str(ck)] = nv

    edges_map: dict[str, tuple[float, float]] = {}
    for bk, ev in (sp.get("tercile_edges_by_board") or {}).items():
        if isinstance(ev, (list, tuple)) and len(ev) >= 2:
            edges_map[str(bk)] = (float(ev[0]), float(ev[1]))
        elif isinstance(ev, Mapping) and "q33" in ev and "q67" in ev:
            edges_map[str(bk)] = (float(ev["q33"]), float(ev["q67"]))

    n_obs = int(sp.get("n_obs") or sp.get("n_obs_total") or doc.get("n_obs") or 0)
    clip_r = sp.get("clip_range")
    clip_pair = (float(clip_r[0]), float(clip_r[1])) if isinstance(clip_r, (list, tuple)) and len(clip_r) == 2 else (0.1, 1.0)
    return StratifiedPhiTable(
        schema=str(doc.get("schema", "v2")),
        source_path=str(p),
        n_obs=n_obs,
        global_phi_p20=float(gp),
        board_fallback=board_fb,
        cells=cells,
        tercile_edges_by_board=edges_map,
        clip_range=clip_pair,
    )


@dataclass(frozen=True)
class PassiveExecutionCalibration:
    """己方一档被动挂单队列排空率与未成交逆向漂移惩罚（D04）。"""

    fill_rate_1tick: float = 0.72
    fill_rate_2tick: float = 0.58
    fill_rate_wide: float = 0.44
    adverse_miss_bp_per_sigma: float = 0.18  # 未成交逆向急拉惩罚系数（D04）
    exit_passive_cost_bp_floor: float = 1.50
    median_exit_sweep_bp: float = 0.0
    max_tick_burden_skip_bp: float = 18.0  # 单跳 > 18bp（约 <5.5 元）强校验门槛

    def fill_probability(self, spread_ticks: float) -> float:
        if not math.isfinite(spread_ticks) or spread_ticks <= 1.25:
            return self.fill_rate_1tick
        if spread_ticks <= 2.5:
            return self.fill_rate_2tick
        return self.fill_rate_wide


@dataclass(frozen=True)
class ExecutionDecision:
    """M3 输出给 M4 的执行动作与全意图分母预期成本账。"""

    action: ExecutionAction
    entry_cost_bp: float
    exit_cost_bp: float
    total_roundtrip_slip_bp: float
    fee_bp: float
    expected_fill_prob: float
    adverse_d04_penalty_bp: float
    tick_burden_bp: float
    spread_ticks: float
    eff_phi: float
    expected_net_edge_bp: float
    reason: str


def select_microstructure_execution(
    *,
    side: Side,
    board_code: str,
    mid_px: float,
    bid1_px: float,
    ask1_px: float,
    seg_lcb_bp: tuple[float, float, float, float],
    hazard_prob: float,
    expected_tail_loss_bp: float,
    prior_sigma_bp: float,
    phi_table: StratifiedPhiTable | None,
    explicit_phi_override: float | None = None,
    passive_cal: PassiveExecutionCalibration = PassiveExecutionCalibration(),
    extra_latency_slip_bp: float = 0.0,
    extra_tick_stress: float = 0.0,
    force_active_sweep: bool = False,
    fee_bp: float = FEE_ROUNDTRIP_BP,
    min_net_edge_bp: float = 0.0,
    optimal_gross_lcb_bp: float | None = None,
    flow_regime: str = "calm",
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> ExecutionDecision:
    """根据四段纯中价收益、最小跳数负担与盘口宽度，在 100% 意图单分母下选择执行动作。"""
    tau_bp = float(compute_tick_burden_bp(mid_px))
    raw_spread_bp = ((ask1_px - bid1_px) / mid_px) * 1e4 if (math.isfinite(mid_px) and mid_px > 0 and ask1_px >= bid1_px) else tau_bp
    spread_ticks = (ask1_px - bid1_px) / 0.01 if (math.isfinite(bid1_px) and math.isfinite(ask1_px) and ask1_px >= bid1_px) else 1.0
    eff_spread_bp = max(tau_bp, raw_spread_bp) + float(extra_tick_stress) * tau_bp

    s0, s1, s2, s3 = (float(x) for x in seg_lcb_bp)
    total_gross_lcb = float(optimal_gross_lcb_bp) if optimal_gross_lcb_bp is not None else (s0 + s1 + s2 + s3)
    risk_cost_bp = max(0.0, float(hazard_prob)) * max(0.0, float(expected_tail_loss_bp))

    if phi_table is not None:
        eff_phi = phi_table.lookup(
            board_code=board_code,
            side=side,
            flow_regime=flow_regime,
            signal_strength_abs_bp=abs(total_gross_lcb),
            runtime_ledger=runtime_ledger,
        )
    elif explicit_phi_override is not None:
        eff_phi = float(min(1.0, max(0.1, explicit_phi_override)))
        if runtime_ledger is not None:
            runtime_ledger.record("stratified_phi_table", eff_phi)
    else:
        raise MissingPhiTableError("select_microstructure_execution 必须提供 v2 phi_table（拒绝默认 0.70）")

    # 主动扫单：入场付半个点差 + 冲击余量；离场按训练折估计的半个点差 + 退出扫单冲击（与 M4 同尺）
    sweep_entry_cost = 0.5 * eff_spread_bp + float(extra_latency_slip_bp) + (1.0 - eff_phi) * 0.5 * tau_bp
    expected_exit_cost = (
        max(passive_cal.exit_passive_cost_bp_floor, 0.5 * eff_spread_bp + float(passive_cal.median_exit_sweep_bp))
        + 0.5 * float(extra_tick_stress) * tau_bp
    )
    active_net = total_gross_lcb - sweep_entry_cost - expected_exit_cost - float(fee_bp) - risk_cost_bp

    # 被动挂单（己方一档）：成交时省下半个点差（entry_cost_fill ~ 0），未成交按 D04 逆向急拉惩罚 + 超时追单计量
    p_fill = passive_cal.fill_probability(spread_ticks)
    sig_scale = max(8.0, min(120.0, float(prior_sigma_bp) * 0.25))
    d04_miss_penalty = passive_cal.adverse_miss_bp_per_sigma * sig_scale + 0.5 * eff_spread_bp
    # 全意图单期望净收益 = p_fill * (毛利 - 被动入/出成本 - 税费 - 尾险) - (1 - p_fill) * (D04_追撤/逆向损耗 + 额外延迟滑点)
    passive_fill_entry_cost = max(0.0, 0.5 * float(extra_tick_stress) * tau_bp)
    miss_total_penalty = d04_miss_penalty + float(extra_latency_slip_bp)
    passive_net_full_denom = (
        p_fill * (total_gross_lcb - passive_fill_entry_cost - expected_exit_cost - float(fee_bp) - risk_cost_bp)
        - (1.0 - p_fill) * miss_total_penalty
    )
    eff_passive_entry_slip = p_fill * passive_fill_entry_cost + (1.0 - p_fill) * miss_total_penalty

    # 极端高跳负（如 <5.5 元，1 跳 > 18 bp）且净毛利不足覆盖时直接拒单
    if tau_bp > passive_cal.max_tick_burden_skip_bp and max(active_net, passive_net_full_denom) <= float(min_net_edge_bp):
        return ExecutionDecision(
            action=ExecutionAction.SKIP,
            entry_cost_bp=0.0,
            exit_cost_bp=0.0,
            total_roundtrip_slip_bp=0.0,
            fee_bp=0.0,
            expected_fill_prob=0.0,
            adverse_d04_penalty_bp=0.0,
            tick_burden_bp=tau_bp,
            spread_ticks=spread_ticks,
            eff_phi=eff_phi,
            expected_net_edge_bp=max(active_net, passive_net_full_denom),
            reason="high_tick_burden_below_cost",
        )

    if max(active_net, passive_net_full_denom) <= float(min_net_edge_bp):
        return ExecutionDecision(
            action=ExecutionAction.SKIP,
            entry_cost_bp=0.0,
            exit_cost_bp=0.0,
            total_roundtrip_slip_bp=0.0,
            fee_bp=0.0,
            expected_fill_prob=0.0,
            adverse_d04_penalty_bp=0.0,
            tick_burden_bp=tau_bp,
            spread_ticks=spread_ticks,
            eff_phi=eff_phi,
            expected_net_edge_bp=max(active_net, passive_net_full_denom),
            reason="negative_expected_net_edge",
        )

    # 决策法则：若强制主动扫单，或（1 跳窄点差且快段衰减占比高），走主动；否则走己方一档被动挂单
    fast_decay_share = max(0.0, s0) / max(1e-6, abs(total_gross_lcb))
    prefer_passive = (not force_active_sweep) and (
        (spread_ticks >= 1.75) or (passive_net_full_denom > active_net + 0.25 and fast_decay_share < 0.70)
    )
    if prefer_passive:
        return ExecutionDecision(
            action=ExecutionAction.PASSIVE_POST_1L,
            entry_cost_bp=eff_passive_entry_slip,
            exit_cost_bp=expected_exit_cost,
            total_roundtrip_slip_bp=eff_passive_entry_slip + expected_exit_cost,
            fee_bp=float(fee_bp) * p_fill,
            expected_fill_prob=p_fill,
            adverse_d04_penalty_bp=(1.0 - p_fill) * miss_total_penalty,
            tick_burden_bp=tau_bp,
            spread_ticks=spread_ticks,
            eff_phi=eff_phi,
            expected_net_edge_bp=passive_net_full_denom,
            reason="wide_spread_or_slow_decay_passive_1l",
        )

    return ExecutionDecision(
        action=ExecutionAction.ACTIVE_SWEEP,
        entry_cost_bp=sweep_entry_cost,
        exit_cost_bp=expected_exit_cost,
        total_roundtrip_slip_bp=sweep_entry_cost + expected_exit_cost,
        fee_bp=float(fee_bp),
        expected_fill_prob=1.0,
        adverse_d04_penalty_bp=0.0,
        tick_burden_bp=tau_bp,
        spread_ticks=spread_ticks,
        eff_phi=eff_phi,
        expected_net_edge_bp=active_net,
        reason="narrow_spread_fast_decay_sweep",
    )
