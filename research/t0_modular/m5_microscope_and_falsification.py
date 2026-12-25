"""M5：三张总师显微镜底表生成器与 AI 红队四问证伪套件。"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
from scipy import stats

from .contracts import INITIAL_EQUITY_RMB, assert_zero_security_codes, student_t_finite_sample_z
from .m2_pure_prediction import compute_newey_west_se
from .m4_unified_ledger import LedgerRunResult, SettledTradeRecord


def _quarter_key(date_str: str) -> str:
    y = date_str[:4]
    m = int(date_str[5:7])
    q = (m - 1) // 3 + 1
    return f"{y}Q{q}"


def _ex_top_k_mean(vals: Sequence[float], k: int = 3) -> float:
    if len(vals) <= k:
        return 0.0
    s = sorted(vals, reverse=True)
    return float(sum(s[k:]) / len(s[k:]))


def build_table1_paired_row(
    label: str,
    result: LedgerRunResult,
    *,
    scope_label: str,
    equity_rmb: float = INITIAL_EQUITY_RMB,
) -> dict[str, Any]:
    """生成底表 1（同分母 7 列配对拆账表）的单行记录。"""
    n_days = max(1, len(result.dates))
    tot_notional = sum(t.notional_rmb for t in result.settled_trades)
    tot_gross = sum(t.notional_rmb * t.gross_mid_bp * 1e-4 for t in result.settled_trades)
    tot_en_slip = sum(t.notional_rmb * t.entry_slip_bp * 1e-4 for t in result.settled_trades)
    tot_ex_slip = sum(t.notional_rmb * t.exit_slip_bp * 1e-4 for t in result.settled_trades)
    tot_fee = sum(t.notional_rmb * t.fee_bp * 1e-4 for t in result.settled_trades)
    tot_tail = sum(t.notional_rmb * t.f5_tail_loss_bp * 1e-4 for t in result.settled_trades)
    tot_net = sum(t.net_pnl_rmb for t in result.settled_trades)

    denom_bp = (tot_notional * 1e-4) if tot_notional > 0 else 1.0
    q_sums: dict[str, float] = {}
    for d, v in zip(result.dates, result.daily_pure_t0_net_bp):
        qk = _quarter_key(d)
        q_sums[qk] = q_sums.get(qk, 0.0) + float(v)
    q_signs = " / ".join(f"{qk}:{'+' if val > 0 else ('-' if val < 0 else '0')}" for qk, val in sorted(q_sums.items()))

    return {
        "scheme": label,
        "scope": scope_label,
        "n_days": len(result.dates),
        "n_trades": len(result.settled_trades),
        "daily_turnover_pct": float((tot_notional / (equity_rmb * n_days)) * 100.0),
        "gross_mid_bp_per_trade": float(tot_gross / denom_bp) if tot_notional > 0 else 0.0,
        "entry_slip_bp_per_trade": float(tot_en_slip / denom_bp) if tot_notional > 0 else 0.0,
        "exit_slip_bp_per_trade": float(tot_ex_slip / denom_bp) if tot_notional > 0 else 0.0,
        "fee_bp_per_trade": float(tot_fee / denom_bp) if tot_notional > 0 else 0.0,
        "f5_tail_bp_per_acct_day": float((tot_tail / (equity_rmb * n_days)) * 1e4),
        "daily_net_bp": float((tot_net / (equity_rmb * n_days)) * 1e4),
        "daily_net_ex_top3_bp": _ex_top_k_mean(result.daily_pure_t0_net_bp, 3),
        "quarter_signs": q_signs,
    }


def build_table2_bias_matrix(
    trades: Sequence[SettledTradeRecord],
    *,
    n_days: int,
    equity_rmb: float = INITIAL_EQUITY_RMB,
) -> dict[str, list[dict[str, Any]]]:
    """生成底表 2：按月份 / 板块 / 股价跳数档 / 时段 / 买先vs卖先 五维度偏科矩阵。"""
    dims = {
        "by_month": lambda t: t.date[:7],
        "by_board": lambda t: t.board_label,
        "by_price_tick_tier": lambda t: t.price_tick_tier,
        "by_session": lambda t: t.session_bucket,
        "by_side": lambda t: "买先" if t.side.value == "buy" else "卖先",
    }
    tot_notional = max(1.0, sum(t.notional_rmb for t in trades))
    out: dict[str, list[dict[str, Any]]] = {}
    for dname, key_fn in dims.items():
        grp: dict[str, list[SettledTradeRecord]] = {}
        for t in trades:
            grp.setdefault(key_fn(t), []).append(t)
        rows = []
        for k in sorted(grp.keys()):
            lst = grp[k]
            nt = sum(x.notional_rmb for x in lst)
            denom = max(1e-9, nt * 1e-4)
            rows.append(
                {
                    "bucket": k,
                    "trade_count": len(lst),
                    "notional_share_pct": float((nt / tot_notional) * 100.0),
                    "gross_mid_bp": float(sum(x.notional_rmb * x.gross_mid_bp * 1e-4 for x in lst) / denom),
                    "roundtrip_slip_bp": float(
                        sum(x.notional_rmb * (x.entry_slip_bp + x.exit_slip_bp) * 1e-4 for x in lst) / denom
                    ),
                    "fee_bp": float(sum(x.notional_rmb * x.fee_bp * 1e-4 for x in lst) / denom),
                    "net_trade_bp": float(sum(x.net_pnl_rmb for x in lst) / denom),
                    "acct_contrib_bp_per_day": float(
                        (sum(x.net_pnl_rmb for x in lst) / (equity_rmb * max(1, n_days))) * 1e4
                    ),
                }
            )
        out[dname] = rows
    return out


def run_paired_hac_comparison(
    cand_daily_bp: Sequence[float],
    base_daily_bp: Sequence[float],
    *,
    max_lag: int = 5,
    n_comparisons: int = 7,
) -> dict[str, Any]:
    """配对日收益差值 Newey-West HAC 检验（含 Sidak 有限样本家族校正置信区间）。"""
    c = np.asarray(cand_daily_bp, dtype=np.float64)
    b = np.asarray(base_daily_bp, dtype=np.float64)
    if len(c) != len(b):
        raise ValueError(f"配对序列长度不一致: {len(c)} vs {len(b)}")
    diff = c - b
    n_d = int(len(diff))
    mean_d = float(np.mean(diff))
    se_d = compute_newey_west_se(diff, max_lag=max_lag)
    se_finite = math.isfinite(se_d)
    t_stat = (mean_d / se_d) if (se_finite and se_d > 0.0) else 0.0
    z_sidak = student_t_finite_sample_z(max(2, n_d), alpha_family=0.05, n_comparisons=max(1, int(n_comparisons)), two_sided=True)
    p_two_sided = float(2.0 * stats.t.sf(abs(t_stat), df=max(4, n_d - 1))) if se_finite and n_d >= 2 else None
    return {
        "n_days": n_d,
        "mean_delta_bp_per_day": mean_d,
        "hac_se_bp_per_day": float(se_d) if se_finite else None,
        "hac_t_stat": float(t_stat),
        "two_sided_p_approx": p_two_sided,
        "ci95_low_bp_per_day": float(mean_d - 1.96 * se_d) if se_finite else None,
        "ci95_high_bp_per_day": float(mean_d + 1.96 * se_d) if se_finite else None,
        "sidak_z_crit": float(z_sidak),
        "sidak_ci95_low_bp_per_day": float(mean_d - z_sidak * se_d) if se_finite else None,
        "sidak_ci95_high_bp_per_day": float(mean_d + z_sidak * se_d) if se_finite else None,
    }


def annotate_holm_bonferroni(
    paired_map: Mapping[str, dict[str, Any]],
    *,
    alpha_family: float = 0.05,
) -> dict[str, dict[str, Any]]:
    """Annotate paired HAC results with Holm-Bonferroni step-down significance thresholds."""
    out: dict[str, dict[str, Any]] = {k: dict(v) for k, v in paired_map.items()}
    valid_keys = [k for k, v in out.items() if v.get("two_sided_p_approx") is not None]
    valid_keys.sort(key=lambda k: float(out[k]["two_sided_p_approx"]))
    m = len(valid_keys)
    rejected_prefix = True
    for rank, k in enumerate(valid_keys):
        adj_alpha = float(alpha_family) / float(max(1, m - rank))
        pval = float(out[k]["two_sided_p_approx"])
        is_sig = bool(rejected_prefix and pval <= adj_alpha)
        if not is_sig:
            rejected_prefix = False
        out[k]["holm_adjusted_alpha"] = adj_alpha
        out[k]["holm_significant"] = is_sig
    for k in out:
        if k not in valid_keys:
            out[k]["holm_adjusted_alpha"] = None
            out[k]["holm_significant"] = False
    return out


def run_red_team_four_questions(
    *,
    dates: Sequence[str],
    daily_net_bp: Sequence[float],
    daily_stressed_net_bp: Sequence[float],
    passive_full_denom_bp: float,
    active_sweep_full_denom_bp: float,
    signal_scores: np.ndarray,
    realized_gross_bp: np.ndarray,
    control_matrix: np.ndarray,
) -> dict[str, Any]:
    """AI 红队四问强制证伪检验（去极值、延迟摩擦劣化、全分母幸存偏差、简单属性控制）。"""
    # Q1：删去最好 3 天与最好 1 个自然月
    vals = list(daily_net_bp)
    ex_top3 = _ex_top_k_mean(vals, 3)
    by_month: dict[str, list[float]] = {}
    by_q: dict[str, float] = {}
    for d, v in zip(dates, vals):
        by_month.setdefault(d[:7], []).append(float(v))
        qk = _quarter_key(d)
        by_q[qk] = by_q.get(qk, 0.0) + float(v)
    best_month = max(by_month.keys(), key=lambda m: sum(by_month[m])) if by_month else None
    ex_month_vals = [v for d, v in zip(dates, vals) if d[:7] != best_month]
    ex_best_month = float(sum(ex_month_vals) / max(1, len(ex_month_vals)))
    n_pos_q = sum(1 for v in by_q.values() if v > 0.0)

    # Q2：+2s 延迟与 +0.5 跳劣化
    stress_mean = float(np.mean(daily_stressed_net_bp)) if len(daily_stressed_net_bp) else 0.0

    # Q3：100% 意图单全分母对比
    q3_delta = float(passive_full_denom_bp) - float(active_sweep_full_denom_bp)

    # Q4：对 (1/Price, 20d Vol, log MktCap, past 5m ret) 做 OLS 残差控制后检验相关性
    s = np.asarray(signal_scores, dtype=np.float64)
    y = np.asarray(realized_gross_bp, dtype=np.float64)
    cmat = np.asarray(control_matrix, dtype=np.float64)
    ok = np.isfinite(s) & np.isfinite(y) & np.all(np.isfinite(cmat), axis=1)
    resid_corr = 0.0
    if int(np.sum(ok)) >= 30:
        so, yo, co = s[ok], y[ok], cmat[ok]
        design = np.column_stack([np.ones(len(so)), co])
        beta_s, *_ = np.linalg.lstsq(design, so, rcond=None)
        beta_y, *_ = np.linalg.lstsq(design, yo, rcond=None)
        rs = so - design @ beta_s
        ry = yo - design @ beta_y
        denom = float(np.std(rs) * np.std(ry))
        resid_corr = float(np.mean((rs - np.mean(rs)) * (ry - np.mean(ry))) / denom) if denom > 1e-12 else 0.0

    report = {
        "q1_extremes_removed": {
            "mean_all_bp": float(np.mean(vals)) if vals else 0.0,
            "mean_ex_top3_days_bp": ex_top3,
            "best_month_removed": best_month,
            "mean_ex_best_month_bp": ex_best_month,
            "positive_quarters": int(n_pos_q),
            "total_quarters": int(len(by_q)),
            "passed": bool(ex_top3 > 0.0 and ex_best_month > 0.0),
        },
        "q2_latency_and_tick_stress": {
            "stressed_mean_bp": stress_mean,
            "passed": bool(stress_mean > 0.0),
        },
        "q3_full_intention_denominator": {
            "passive_full_denom_bp": float(passive_full_denom_bp),
            "active_sweep_full_denom_bp": float(active_sweep_full_denom_bp),
            "delta_bp": q3_delta,
            "passed": bool(q3_delta >= 0.0),
        },
        "q4_simple_attribute_control": {
            "residual_pearson_corr": resid_corr,
            "passed": bool(resid_corr > 0.01),
        },
    }
    assert_zero_security_codes(report, context="red_team_four_questions")
    return report
