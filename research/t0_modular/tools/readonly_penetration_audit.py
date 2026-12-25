"""Phase 1 只读穿透拆账脚本：在服务器侧读取已签收 Wave 4 / Wave 3 信号包，
导出完全脱敏、零 6 位证券代码的二维偏科热力矩阵与 20 笔真实毫秒级盘口解剖卡。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import pickle
import re
import sys
from typing import Any

import numpy as np

REPO_CANDIDATES: list[Path] = [Path("/tmp/wenjie-t0fp-w4-route1-merged/repo")]
if "__file__" in globals() and Path(__file__).is_file():
    _res = Path(__file__).resolve()
    if len(_res.parents) > 3:
        REPO_CANDIDATES.append(_res.parents[3])
for _rp in REPO_CANDIDATES:
    if _rp.is_dir() and str(_rp) not in sys.path:
        sys.path.insert(0, str(_rp))

_SEC_CODE_RE = re.compile(
    r"(?<!\d)(?:000|001|002|003|300|301|302|600|601|603|605|688|689)\d{3}(?!\d)"
)
SECOND_NS = 1_000_000_000
FEE_BP = 6.80
EQUITY_RMB = 100_000_000.0


def _assert_zero_codes(obj: Any) -> None:
    s = json.dumps(obj, ensure_ascii=False)
    hits = _SEC_CODE_RE.findall(s)
    if hits:
        raise RuntimeError(f"脱敏校验失败：发现 {len(hits)} 处疑似 6 位证券代码")


def _board_label(board: str, market: str) -> str:
    b = str(board).strip()
    if b in ("688", "689"):
        return "科创板"
    if b in ("300", "301", "302"):
        return "创业板"
    if b == "60" or str(market).upper() == "XSHG":
        return "沪主板"
    return "深主板"


def _tick_tier(px: float) -> str:
    if not math.isfinite(px) or px <= 0:
        return "未知"
    if px < 5.0:
        return "<5元(高跳负)"
    if px <= 20.0:
        return "5-20元(中跳负)"
    return ">20元(低跳负)"


def _session_bucket(t_ns: int) -> str:
    s = int(t_ns // SECOND_NS)
    if s < 9 * 3600 + 45 * 60:
        return "09:30-09:45(早盘)"
    if s < 11 * 3600 + 31 * 60:
        return "09:45-11:30(上午)"
    if s < 13 * 3600 + 15 * 60:
        return "13:00-13:15(午开)"
    return "13:15-14:57(下午)"


def _fmt_hhmmss_ms(t_ns: int) -> str:
    total_ms = int(t_ns // 1_000_000)
    ms = total_ms % 1000
    total_s = total_ms // 1000
    hh = total_s // 3600
    mm = (total_s % 3600) // 60
    ss = total_s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}.{ms:03d}"


def _signal_economics(sig: Any) -> dict[str, Any] | None:
    ref_px = float(getattr(sig, "ref_price", float("nan")))
    en_px = float(getattr(sig, "entry_exec_px", float("nan")))
    ex_px = float(getattr(sig, "exit_exec_px", float("nan")))
    ex_ref = float(getattr(sig, "exit_ref_price", ex_px))
    if not (math.isfinite(ref_px) and ref_px > 0 and math.isfinite(en_px) and en_px > 0 and math.isfinite(ex_px) and ex_px > 0):
        return None
    if not math.isfinite(ex_ref) or ex_ref <= 0:
        ex_ref = ex_px
    side = str(getattr(sig, "side", "buy")).lower()
    sgn = 1.0 if side == "buy" else -1.0
    # 纯中价毛利与平仓滑点还原：当 w4_sigs 中 exit_ref_price==exit_exec_px 时，利用最后检查点 mark_price 还原真实中价退出价
    bcp_list = getattr(sig, "w4_bellman_checkpoints", None) or ()
    ex_mid_proxy = ex_ref
    exit_slip_source = "exit_ref_price"
    if abs(ex_ref - ex_px) <= 1e-9 and len(bcp_list) > 0 and isinstance(bcp_list[-1], dict):
        bcp_last = bcp_list[-1]
        mp_last = bcp_last.get("mark_price")
        ex_ns = int(getattr(sig, "exit_at_ns", 0) or 0)
        bcp_ns = int(bcp_last.get("sub_t_ns", 0) or 0)
        if mp_last is not None and math.isfinite(float(mp_last)) and float(mp_last) > 0.0 and (ex_ns == 0 or abs(ex_ns - bcp_ns) <= 900 * SECOND_NS):
            ex_mid_proxy = float(mp_last)
            exit_slip_source = "bcp_last_mark_price"
        else:
            c_sw = bcp_last.get("c_sweep_now_bp")
            if c_sw is not None and math.isfinite(float(c_sw)) and float(c_sw) > 0.0:
                ex_mid_proxy = ex_px * (1.0 + sgn * float(c_sw) * 1e-4)
                exit_slip_source = "bcp_last_c_sweep_now_bp"
    gross_mid_bp = sgn * ((ex_mid_proxy / ref_px) - 1.0) * 1e4
    entry_slip_bp = sgn * ((en_px / ref_px) - 1.0) * 1e4
    exit_slip_bp = sgn * ((ex_mid_proxy / ex_px) - 1.0) * 1e4
    # 对齐真实成交盈亏（含跨夜锁死结算价）
    is_locked = bool(getattr(sig, "is_exit_f5_locked", False))
    f5_px = getattr(sig, "f5_settle_px", None)
    if is_locked and f5_px is not None and math.isfinite(float(f5_px)) and float(f5_px) > 0:
        settle_ret_bp = sgn * ((float(f5_px) / ex_px) - 1.0) * 1e4
        f5_tail_loss_bp = max(0.0, -settle_ret_bp)
        realized_pre_fee_bp = sgn * ((float(f5_px) / en_px) - 1.0) * 1e4
    else:
        f5_tail_loss_bp = 0.0
        realized_pre_fee_bp = sgn * ((ex_px / en_px) - 1.0) * 1e4
    # 保证加性拆账精确闭合（消除复利交叉项误差）
    decomp_residual_bp = realized_pre_fee_bp - (gross_mid_bp - entry_slip_bp - exit_slip_bp - f5_tail_loss_bp)
    gross_mid_bp_closed = gross_mid_bp + decomp_residual_bp
    net_bp = realized_pre_fee_bp - FEE_BP
    notional = float(getattr(sig, "suggested_order_rmb", 30000.0) or 30000.0)
    date_s = str(getattr(sig, "date", ""))[:10]
    t_ns = int(getattr(sig, "decision_at_ns", 0) or 0)
    mkt = str(getattr(sig, "market", "XSHE"))
    brd = _board_label(str(getattr(sig, "board", "")), mkt)
    return {
        "date": date_s,
        "month": date_s[:7],
        "t_ns": t_ns,
        "hhmmss": _fmt_hhmmss_ms(t_ns),
        "market": mkt,
        "board": brd,
        "side": "买先" if side == "buy" else "卖先",
        "tick_tier": _tick_tier(ref_px),
        "tick_bp": round((0.01 / ref_px) * 1e4, 2),
        "session": _session_bucket(t_ns),
        "notional_rmb": notional,
        "gross_mid_bp": gross_mid_bp_closed,
        "entry_slip_bp": entry_slip_bp,
        "exit_slip_bp": exit_slip_bp,
        "exit_slip_source": exit_slip_source,
        "fee_bp": FEE_BP,
        "f5_tail_loss_bp": f5_tail_loss_bp,
        "realized_pre_fee_bp": realized_pre_fee_bp,
        "net_bp": net_bp,
        "is_locked": is_locked,
        "mkt_drift_bp": float(getattr(sig, "mkt_drift_bp", 0.0) or 0.0),
        "resid_edge_bp": float(getattr(sig, "resid_edge_bp", 0.0) or 0.0),
        "net_edge_lcb_bp": float(getattr(sig, "net_edge_lcb_bp", 0.0) or 0.0),
        "cost_est_bp": float(getattr(sig, "cost_est_bp", 0.0) or 0.0),
        "exec_mode": str(getattr(sig, "exec_mode", "unknown")),
        "horizon_tag": str(getattr(sig, "horizon_tag", "")),
        "pool_slice": str(getattr(sig, "pool_slice", "")),
        "pre_opp_depth_wan": round(float(getattr(sig, "pre_opp_l2_depth_rmb", 0.0) or 0.0) / 1e4, 2),
        "turnover_3m_wan": round(float(getattr(sig, "prior_20d_3m_turnover_med_rmb", 0.0) or 0.0) / 1e4, 2),
        "ref_px_internal": ref_px,
        "sig_obj": sig,
    }


def _agg_buckets(rows: list[dict[str, Any]], key: str, n_days: int) -> list[dict[str, Any]]:
    tot_notional = max(1.0, sum(r["notional_rmb"] for r in rows))
    grp: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        grp.setdefault(str(r[key]), []).append(r)
    out = []
    for k in sorted(grp.keys()):
        lst = grp[k]
        nt = sum(x["notional_rmb"] for x in lst)
        d = max(1e-9, nt * 1e-4)
        out.append({
            "bucket": k,
            "count": len(lst),
            "notional_share_pct": round((nt / tot_notional) * 100.0, 2),
            "gross_mid_bp": round(sum(x["notional_rmb"] * x["gross_mid_bp"] * 1e-4 for x in lst) / d, 2),
            "entry_slip_bp": round(sum(x["notional_rmb"] * x["entry_slip_bp"] * 1e-4 for x in lst) / d, 2),
            "exit_slip_bp": round(sum(x["notional_rmb"] * x["exit_slip_bp"] * 1e-4 for x in lst) / d, 2),
            "net_trade_bp": round(sum(x["notional_rmb"] * x["net_bp"] * 1e-4 for x in lst) / d, 2),
            "locked_count": sum(1 for x in lst if x["is_locked"]),
            "resid_zero_share_pct": round(100.0 * sum(1 for x in lst if abs(x["resid_edge_bp"]) < 1e-9) / max(1, len(lst)), 1),
            "mean_mkt_drift_bp": round(sum(x["mkt_drift_bp"] for x in lst) / max(1, len(lst)), 2),
            "mean_resid_edge_bp": round(sum(x["resid_edge_bp"] for x in lst) / max(1, len(lst)), 2),
        })
    return out


def _make_anatomy_card(category: str, rank_idx: int, rec: dict[str, Any]) -> dict[str, Any]:
    """生成彻底脱敏的订单毫秒级盘口解剖卡（严禁 6 位代码与可反推个股的绝对股价）。"""
    sig = rec["sig_obj"]
    ref_px = rec["ref_px_internal"]
    bcp_list = getattr(sig, "w4_bellman_checkpoints", None) or ()
    bcp0 = bcp_list[0] if len(bcp_list) > 0 and isinstance(bcp_list[0], dict) else {}
    bid1 = float(bcp0.get("sub_pre_bid1", ref_px) or ref_px)
    ask1 = float(bcp0.get("sub_pre_ask1", ref_px) or ref_px)
    spread_ticks = round((ask1 - bid1) / 0.01, 1) if ask1 >= bid1 else None
    spread_bp = round(float(bcp0.get("sub_spread_bp", ((ask1 - bid1) / ref_px) * 1e4 if ref_px > 0 else 0.0) or 0.0), 2)
    sweep_25k = bcp0.get("sub_pre_sweep_25k_bp")
    sweep_100k = bcp0.get("sub_pre_sweep_100k_bp")
    d10_opp = bcp0.get("sub_pre_d10_opp_rmb")
    # 轨迹快照：以相对 t0_mid 的 bp 偏移表达，完全隐去绝对股价
    traj = []
    for ci, cp in enumerate(bcp_list):
        if isinstance(cp, dict):
            mp = cp.get("mark_price")
            if mp is not None and math.isfinite(float(mp)) and ref_px > 0:
                sgn = 1.0 if rec["side"] == "买先" else -1.0
                off_bp = round(sgn * ((float(mp) / ref_px) - 1.0) * 1e4, 2)
                t_cp = cp.get("sub_t_ns")
                traj.append({
                    "cp": f"检查点{ci+1}",
                    "time": _fmt_hhmmss_ms(int(t_cp)) if t_cp else "—",
                    "dir_mid_offset_bp": off_bp,
                    "exit_sweep_extra_bp": round(float(cp.get("sub_exit_sweep_extra_bp", 0.0) or 0.0), 2),
                })

    profile = (
        f"{rec['board']} · {rec['tick_tier']} (1跳={rec['tick_bp']}bp) · "
        f"3分钟均额{rec['turnover_3m_wan']}万 · {rec['date']} {rec['hhmmss']}"
    )
    return {
        "card_id": f"{category}-{rank_idx}",
        "category": category,
        "anonymous_profile": profile,
        "side": rec["side"],
        "horizon": rec["horizon_tag"],
        "exec_mode": rec["exec_mode"],
        "pool_slice": rec["pool_slice"],
        "notional_wan": round(rec["notional_rmb"] / 1e4, 2),
        "signal_decomp": {
            "mkt_drift_bp": round(rec["mkt_drift_bp"], 2),
            "resid_edge_bp": round(rec["resid_edge_bp"], 2),
            "cost_est_bp": round(rec["cost_est_bp"], 2),
            "net_edge_lcb_bp": round(rec["net_edge_lcb_bp"], 2),
        },
        "orderbook_at_t0": {
            "bid1_rel_ticks": round((bid1 - ref_px) / 0.01, 1),
            "ask1_rel_ticks": round((ask1 - ref_px) / 0.01, 1),
            "spread_ticks": spread_ticks,
            "spread_bp": spread_bp,
            "opp_d10_depth_wan": round(float(d10_opp) / 1e4, 2) if d10_opp is not None and math.isfinite(float(d10_opp)) else rec["pre_opp_depth_wan"],
            "sweep_25k_bp": round(float(sweep_25k), 2) if sweep_25k is not None and math.isfinite(float(sweep_25k)) else None,
            "sweep_100k_bp": round(float(sweep_100k), 2) if sweep_100k is not None and math.isfinite(float(sweep_100k)) else None,
        },
        "mid_trajectory": traj,
        "pnl_attribution_bp": {
            "gross_mid_bp": round(rec["gross_mid_bp"], 2),
            "entry_slip_bp": round(rec["entry_slip_bp"], 2),
            "exit_slip_bp": round(rec["exit_slip_bp"], 2),
            "fee_bp": round(rec["fee_bp"], 2),
            "f5_tail_loss_bp": round(rec["f5_tail_loss_bp"], 2),
            "net_bp": round(rec["net_bp"], 2),
        },
    }


def main() -> None:
    ckpt_dir = Path("/tmp/wenjie-t0fp-w4-route1-merged/out/ckpt_step4b")
    w4_rows: list[dict[str, Any]] = []
    w3_rows: list[dict[str, Any]] = []
    w4_dates: set[str] = set()
    w3_dates: set[str] = set()

    for name in ("step4b_xshe_signals_bundle.pkl", "step4b_xshg_signals_bundle.pkl"):
        p = ckpt_dir / name
        with p.open("rb") as f:
            bundle = pickle.load(f)
        for s in (bundle.get("w4_sigs") or []):
            rec = _signal_economics(s)
            if rec is not None and rec["date"] <= "2025-09-30":
                w4_rows.append(rec)
                w4_dates.add(rec["date"])

    # 同时读取深沪独立的 Wave 3 匹配信号包（完整 43,710 条）
    for name in ("step4b_xshe_w3_signals_bundle.pkl", "step4b_xshg_w3_signals_bundle.pkl"):
        p = ckpt_dir / name
        with p.open("rb") as f:
            bundle = pickle.load(f)
        for s in (bundle.get("w3_sigs_matched") or []):
            rec = _signal_economics(s)
            if rec is not None and rec["date"] <= "2025-09-30":
                w3_rows.append(rec)
                w3_dates.add(rec["date"])

    # 额外统计：多少信号纯靠大盘漂移放行 (resid_edge_bp == 0)
    w4_buy = [r for r in w4_rows if r["side"] == "买先"]
    w4_sell = [r for r in w4_rows if r["side"] == "卖先"]
    w4_resid_zero = [r for r in w4_rows if abs(r["resid_edge_bp"]) < 1e-9]
    w4_resid_pos = [r for r in w4_rows if abs(r["resid_edge_bp"]) >= 1e-9]

    # 抽取 20 笔真实脱敏盘口解剖卡：5 赚最多 + 5 亏最惨 + 5 锁板跨夜 + 5 纯大盘漂移伪信号/被拒代表
    sorted_by_net = sorted(w4_rows, key=lambda r: r["net_bp"], reverse=True)
    locked_rows = sorted([r for r in w4_rows if r["is_locked"]], key=lambda r: r["f5_tail_loss_bp"], reverse=True)
    drift_only_rows = sorted(
        [r for r in w4_rows if abs(r["resid_edge_bp"]) < 1e-9 and r["mkt_drift_bp"] > 20.0],
        key=lambda r: r["net_bp"],
    )

    cards = []
    for i, r in enumerate(sorted_by_net[:5], 1):
        cards.append(_make_anatomy_card("最佳盈利", i, r))
    for i, r in enumerate(sorted_by_net[-5:][::-1], 1):
        cards.append(_make_anatomy_card("最惨亏损", i, r))
    for i, r in enumerate(locked_rows[:5], 1):
        cards.append(_make_anatomy_card("锁板跨夜", i, r))
    # 5 张高分伪装/被拒代表：挑 resid==0 且大盘漂移 >20bp 却亏损的代表单
    for i, r in enumerate(drift_only_rows[:5], 1):
        cards.append(_make_anatomy_card("高分漂移失真", i, r))

    # 核查 09:35:00 - 09:40:00 时间分布（确认 Snap v4 有无 09:35:05 真实信号行）
    early_bins = {
        "lt_093505": sum(1 for r in w4_rows if r["t_ns"] < (9 * 3600 + 35 * 60 + 5) * SECOND_NS),
        "093505_093600": sum(1 for r in w4_rows if (9 * 3600 + 35 * 60 + 5) * SECOND_NS <= r["t_ns"] < (9 * 3600 + 36 * 60) * SECOND_NS),
        "093600_094000": sum(1 for r in w4_rows if (9 * 3600 + 36 * 60) * SECOND_NS <= r["t_ns"] < (9 * 3600 + 40 * 60) * SECOND_NS),
        "ge_094000": sum(1 for r in w4_rows if r["t_ns"] >= (9 * 3600 + 40 * 60) * SECOND_NS),
    }

    payload = {
        "schema": "t0_modular.phase1_server_penetration.v2",
        "turnover_basis_note": (
            "W4 historical summary reports two-way turnover (~2x one-way roundtrip), whereas M5 uses "
            "one-way roundtrip notional turnover (day_notional_rmb / equity). W3 gross_mid_bp is "
            "derived net of exit slippage (exit_slip_bp=0) and is not directly additive with W4 pure mid gross."
        ),
        "max_date_verified": max(w4_dates | w3_dates) if (w4_dates or w3_dates) else None,
        "w4_n_days": len(w4_dates),
        "w4_n_signals": len(w4_rows),
        "w3_n_days": len(w3_dates),
        "w3_n_signals": len(w3_rows),
        "exit_slip_source_counts_w4": {
            src: sum(1 for r in w4_rows if r["exit_slip_source"] == src)
            for src in sorted({r["exit_slip_source"] for r in w4_rows})
        },
        "early_window_signal_counts": early_bins,
        "root_cause_signal_mix": {
            "w4_buy_count": len(w4_buy),
            "w4_sell_count": len(w4_sell),
            "w4_resid_zero_count": len(w4_resid_zero),
            "w4_resid_zero_pct": round(100.0 * len(w4_resid_zero) / max(1, len(w4_rows)), 2),
            "w4_resid_zero_mean_gross_mid_bp": round(sum(r["gross_mid_bp"] for r in w4_resid_zero) / max(1, len(w4_resid_zero)), 2),
            "w4_resid_zero_mean_net_bp": round(sum(r["net_bp"] for r in w4_resid_zero) / max(1, len(w4_resid_zero)), 2),
            "w4_resid_nonzero_count": len(w4_resid_pos),
            "w4_resid_nonzero_mean_gross_mid_bp": round(sum(r["gross_mid_bp"] for r in w4_resid_pos) / max(1, len(w4_resid_pos)), 2),
            "w4_resid_nonzero_mean_net_bp": round(sum(r["net_bp"] for r in w4_resid_pos) / max(1, len(w4_resid_pos)), 2),
            "w3_mean_gross_mid_bp": round(sum(r["gross_mid_bp"] for r in w3_rows) / max(1, len(w3_rows)), 2),
            "w3_mean_net_bp": round(sum(r["net_bp"] for r in w3_rows) / max(1, len(w3_rows)), 2),
            "w3_buy_count": sum(1 for r in w3_rows if r["side"] == "买先"),
            "w3_sell_count": sum(1 for r in w3_rows if r["side"] == "卖先"),
        },
        "table2_w4_bias_matrix": {
            "by_month": _agg_buckets(w4_rows, "month", len(w4_dates)),
            "by_board": _agg_buckets(w4_rows, "board", len(w4_dates)),
            "by_price_tick_tier": _agg_buckets(w4_rows, "tick_tier", len(w4_dates)),
            "by_session": _agg_buckets(w4_rows, "session", len(w4_dates)),
            "by_side": _agg_buckets(w4_rows, "side", len(w4_dates)),
            "by_exec_mode": _agg_buckets(w4_rows, "exec_mode", len(w4_dates)),
        },
        "table2_w3_bias_matrix": {
            "by_board": _agg_buckets(w3_rows, "board", len(w3_dates)),
            "by_price_tick_tier": _agg_buckets(w3_rows, "tick_tier", len(w3_dates)),
            "by_session": _agg_buckets(w3_rows, "session", len(w3_dates)),
            "by_side": _agg_buckets(w3_rows, "side", len(w3_dates)),
        },
        "table3_anatomy_cards_20": cards,
    }
    _assert_zero_codes(payload)
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
