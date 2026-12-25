"""沪深 1 亿 T0 金融物理常识硬探针（任一违约直接阻断运行，严禁静默带病跑完）。"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np


class FinancialPhysicsInvariantError(RuntimeError):
    """金融物理常识或试错台账保护红线违约。"""


def count_legacy_factor_columns(feature_names: Sequence[str], market: str) -> int:
    """统计入树/挂载特征中真正属于原版早盘老因子底座（SZSE-344 / SSE-340）的列数。"""
    mkt = str(market).strip().upper()
    if mkt == "XSHE":
        # 原版 SZSE-344 经封存导出后统一保留原列名或 fc__/F 前缀（不含波次 2 的 5 个压缩标量）
        legacy_prefixes = ("fc__", "F", "szse344_")
        exclude_compressed = {
            "morning_szse344_prior_score_decayed",
            "szse344_dir_taker_sweep_minus_maker_prior",
            "szse344_dir_cancel_phase_impact_prior",
            "trait20d_szse344_quantile_mean",
            "surprise_szse344_vs_trait20d",
        }
        return sum(
            1
            for c in feature_names
            if (str(c) not in exclude_compressed)
            and (
                str(c).startswith(legacy_prefixes)
                or str(c).startswith("sz344__")
                or str(c).startswith("depth__dm")
                or "__win_0930_0935" in str(c)
            )
            and not str(c).startswith(("w3_", "w4_", "barra_", "l2_pre60s_"))
        )
    if mkt == "XSHG":
        return sum(
            1
            for c in feature_names
            if (
                str(c).startswith(("fc__", "F", "sse340__", "sse_"))
                or (
                    "__mkt_sse" in str(c)
                    or "__mkt_sh" in str(c)
                    or "__win_0930_0935" in str(c)
                )
            )
            and not str(c).startswith(("w3_", "w4_", "barra_", "l2_pre60s_"))
        )
    raise ValueError(f"未知市场 market={market!r}")


def assert_legacy_factor_coverage(
    *,
    market: str,
    feature_names: Sequence[str],
    regime_mode: str,
    min_xshe_cols: int = 300,
    min_xshg_cols: int = 250,
    explicit_legacy_col_count: int | None = None,
) -> dict[str, Any]:
    """探针 1：看家老因子列数门。早盘专职模式下深市 >=300、沪市 >=250。"""
    mkt = str(market).strip().upper()
    mode = str(regime_mode).strip().lower()
    if mode not in ("opening_anchor_only", "dual_specialist"):
        return {"probe": "legacy_factor_coverage", "checked": False, "market": mkt, "regime_mode": mode, "passed": True}
    cnt = int(explicit_legacy_col_count) if explicit_legacy_col_count is not None else count_legacy_factor_columns(feature_names, mkt)
    req = int(min_xshe_cols if mkt == "XSHE" else min_xshg_cols)
    if cnt < req:
        raise FinancialPhysicsInvariantError(
            f"[探针1-老因子列数门] {mkt} 在 {mode} 模式下老因子有效列数不足: actual={cnt} < required={req}。"
            "严禁以压缩标量或 24 列截断替代原版 SZSE-344 / SSE-340 底座！"
        )
    return {
        "probe": "legacy_factor_coverage",
        "checked": True,
        "market": mkt,
        "regime_mode": mode,
        "legacy_col_count": cnt,
        "required_min_cols": req,
        "passed": True,
    }


def assert_true_lock_and_tail_prior_physics(
    *,
    market: str,
    total_rows: int,
    locked_rows: int,
    km_prior_by_stratum_bp: Mapping[str, float] | None = None,
    km_counts_by_stratum: Mapping[str, int] | None = None,
    max_lock_rate: float = 0.05,
    min_20pct_tail_obs: int = 50,
    min_20pct_tail_loss_bp: float = 15.0,
) -> dict[str, Any]:
    """探针 2：真涨跌停物理常识门。拦住 15s 安静盘口假锁死回潮与 20% 板尾损被 0 bp 稀释。"""
    mkt = str(market).strip().upper()
    tot = max(0, int(total_rows))
    lck = max(0, int(locked_rows))
    rate = (float(lck) / float(tot)) if tot > 0 else 0.0
    if tot >= 100 and rate > float(max_lock_rate):
        raise FinancialPhysicsInvariantError(
            f"[探针2-真涨跌停物理门] {mkt} 连续竞价面板锁死率异常过高: {lck}/{tot} = {rate:.2%} > {max_lock_rate:.2%}。"
            "疑似 15s 安静盘口被误判为涨跌停封死！"
        )
    checked_20 = False
    tail_20_val: float | None = None
    tail_20_cnt: int = 0
    if km_prior_by_stratum_bp and km_counts_by_stratum:
        sk20 = f"{mkt}.20pct"
        if sk20 in km_prior_by_stratum_bp and sk20 in km_counts_by_stratum:
            tail_20_cnt = int(km_counts_by_stratum[sk20])
            tail_20_val = float(km_prior_by_stratum_bp[sk20])
            if tail_20_cnt >= int(min_20pct_tail_obs):
                checked_20 = True
                if (not math.isfinite(tail_20_val)) or tail_20_val < float(min_20pct_tail_loss_bp):
                    raise FinancialPhysicsInvariantError(
                        f"[探针2-真涨跌停物理门] {sk20} 成熟锁死样本 {tail_20_cnt} 条，"
                        f"但 KM 隔夜额外尾损先验仅 {tail_20_val:.2f} bp < {min_20pct_tail_loss_bp:.2f} bp！"
                        "疑似假锁死样本混入稀释了 20% 板真实尾损。"
                    )
    return {
        "probe": "true_lock_and_tail_prior",
        "market": mkt,
        "total_rows": tot,
        "locked_rows": lck,
        "lock_rate": rate,
        "checked_20pct_tail": checked_20,
        "tail_20pct_obs": tail_20_cnt,
        "tail_20pct_bp": tail_20_val,
        "passed": True,
    }


def assert_phi_calibration_nonempty(
    phi_calibration: Mapping[str, Any] | None,
    *,
    allow_synthetic_phi_fallback: bool = False,
) -> dict[str, Any]:
    """探针 3：盘口留存率 phi 标定非空门。严禁实盘/预热回放中硬传 None 导致 n_obs=0。"""
    n_obs = int((phi_calibration or {}).get("n_obs", 0))
    src = str((phi_calibration or {}).get("source", "missing"))
    if n_obs <= 0 and not allow_synthetic_phi_fallback:
        raise FinancialPhysicsInvariantError(
            f"[探针3-标定非空门] phi 标定有效样本数 n_obs={n_obs} (source={src!r})！"
            "严禁以默认 0.70 占位替代预热期真实盘口留存率标定。"
        )
    return {
        "probe": "phi_calibration_nonempty",
        "n_obs": n_obs,
        "source": src,
        "allow_synthetic_phi_fallback": bool(allow_synthetic_phi_fallback),
        "passed": True,
    }


def assert_prediction_amplitude_sane(
    *,
    label: str,
    preds_bp: Sequence[float] | np.ndarray,
    prior_vol_iqr_bp: float | None = None,
    max_mean_abs_bp: float = 120.0,
    max_vol_iqr_mult: float = 3.0,
) -> dict[str, Any]:
    """探针 4：预测波幅常识门。拦住 +335.92 bp 式 PAVA 跨牛熊极值锁死。"""
    arr = np.asarray(preds_bp, dtype=np.float64)
    fin = arr[np.isfinite(arr)]
    if len(fin) == 0:
        return {"probe": "prediction_amplitude", "label": label, "n_finite": 0, "mean_abs_bp": 0.0, "passed": True}
    mean_abs = float(np.mean(np.abs(fin)))
    p95_abs = float(np.quantile(np.abs(fin), 0.95))
    if mean_abs > float(max_mean_abs_bp):
        raise FinancialPhysicsInvariantError(
            f"[探针4-预测波幅常识门] {label} 预测绝对均值飙至 {mean_abs:.2f} bp > {max_mean_abs_bp:.2f} bp "
            f"(p95={p95_abs:.2f} bp)，疑似 PAVA 跨制度极值锁死！"
        )
    if prior_vol_iqr_bp is not None and math.isfinite(float(prior_vol_iqr_bp)) and float(prior_vol_iqr_bp) > 0.0:
        cap_bp = float(max_vol_iqr_mult) * float(prior_vol_iqr_bp)
        if mean_abs > cap_bp:
            raise FinancialPhysicsInvariantError(
                f"[探针4-预测波幅常识门] {label} 预测绝对均值 {mean_abs:.2f} bp > "
                f"{max_vol_iqr_mult:.1f}x 同期事前波动率四分位差 ({cap_bp:.2f} bp)！"
            )
    return {
        "probe": "prediction_amplitude",
        "label": label,
        "n_finite": int(len(fin)),
        "mean_abs_bp": mean_abs,
        "p95_abs_bp": p95_abs,
        "prior_vol_iqr_bp": (float(prior_vol_iqr_bp) if prior_vol_iqr_bp is not None else None),
        "passed": True,
    }


def assert_fold_balance_and_activity(
    *,
    market: str,
    signals_by_fold: Mapping[str, int],
    buy_count: int,
    sell_count: int,
    max_zero_fold_ratio: float = 0.25,
    max_side_ratio: float = 50.0,
    bidirectional: bool = True,
) -> dict[str, Any]:
    """探针 5：旱涝与单边坍塌门。拦住 3/5 折零信号或 721:1 单边失衡。"""
    mkt = str(market).strip().upper()
    n_folds = len(signals_by_fold)
    zero_folds = sum(1 for v in signals_by_fold.values() if int(v) <= 0)
    zero_ratio = (float(zero_folds) / float(n_folds)) if n_folds > 0 else 0.0
    if n_folds >= 2 and zero_ratio > float(max_zero_fold_ratio):
        raise FinancialPhysicsInvariantError(
            f"[探针5-旱涝阻断门] {mkt} 活跃折零信号占比过高: {zero_folds}/{n_folds} = {zero_ratio:.1%} > {max_zero_fold_ratio:.1%}。"
        )
    b_c = max(0, int(buy_count))
    s_c = max(0, int(sell_count))
    tot = b_c + s_c
    side_ratio: float | None = None
    if bidirectional and tot >= 50:
        lo = min(b_c, s_c)
        hi = max(b_c, s_c)
        if lo == 0 or (float(hi) / float(lo)) > float(max_side_ratio):
            side_ratio = float("inf") if lo == 0 else (float(hi) / float(lo))
            raise FinancialPhysicsInvariantError(
                f"[探针5-单边失衡阻断门] {mkt} 双向模式下买卖严重失衡: buy={b_c}, sell={s_c} "
                f"(ratio={side_ratio:.1f} > {max_side_ratio:.1f})。"
            )
        side_ratio = float(hi) / float(lo)
    return {
        "probe": "fold_balance_and_activity",
        "market": mkt,
        "n_folds": n_folds,
        "zero_folds": zero_folds,
        "zero_fold_ratio": zero_ratio,
        "buy_count": b_c,
        "sell_count": s_c,
        "side_ratio": side_ratio,
        "passed": True,
    }


def assert_formal_trial_ledger_burn_guard(
    *,
    allow_formal_trial_ledger_burn: bool = False,
    context: str = "trial_ledger_burn",
) -> dict[str, Any]:
    """探针 6：正式 308 天 OOF TrialLedger 保护锁。默认 False，未显式授权严禁烧正式台账。"""
    if not bool(allow_formal_trial_ledger_burn):
        raise FinancialPhysicsInvariantError(
            f"[探针6-正式台账保护锁] 拦截未授权的正式试错台账递增操作: context={context!r} "
            "(allow_formal_trial_ledger_burn=False)。"
        )
    return {
        "probe": "formal_trial_ledger_guard",
        "context": str(context),
        "allow_formal_trial_ledger_burn": True,
        "passed": True,
    }


def assert_financial_physics_invariants(
    *,
    market: str,
    regime_mode: str,
    feature_names: Sequence[str],
    total_rows: int,
    locked_rows: int,
    phi_calibration: Mapping[str, Any] | None,
    signals_by_fold: Mapping[str, int],
    buy_count: int,
    sell_count: int,
    preds_bp: Sequence[float] | np.ndarray = (),
    prior_vol_iqr_bp: float | None = None,
    km_prior_by_stratum_bp: Mapping[str, float] | None = None,
    km_counts_by_stratum: Mapping[str, int] | None = None,
    explicit_legacy_col_count: int | None = None,
    allow_synthetic_phi_fallback: bool = False,
    allow_formal_trial_ledger_burn: bool = False,
    bidirectional: bool = True,
    check_zero_fold_and_side: bool = True,
) -> dict[str, Any]:
    """统一执行全部 6 项金融物理常识硬探针并输出审计摘要。"""
    p1 = assert_legacy_factor_coverage(
        market=market,
        feature_names=feature_names,
        regime_mode=regime_mode,
        explicit_legacy_col_count=explicit_legacy_col_count,
    )
    p2 = assert_true_lock_and_tail_prior_physics(
        market=market,
        total_rows=total_rows,
        locked_rows=locked_rows,
        km_prior_by_stratum_bp=km_prior_by_stratum_bp,
        km_counts_by_stratum=km_counts_by_stratum,
    )
    p3 = assert_phi_calibration_nonempty(
        phi_calibration,
        allow_synthetic_phi_fallback=allow_synthetic_phi_fallback,
    )
    p4 = assert_prediction_amplitude_sane(
        label=f"{market}.{regime_mode}",
        preds_bp=preds_bp,
        prior_vol_iqr_bp=prior_vol_iqr_bp,
    )
    if check_zero_fold_and_side:
        p5 = assert_fold_balance_and_activity(
            market=market,
            signals_by_fold=signals_by_fold,
            buy_count=buy_count,
            sell_count=sell_count,
            bidirectional=bidirectional,
        )
    else:
        p5 = {"probe": "fold_balance_and_activity", "checked": False, "passed": True}
    p6 = (
        {"probe": "formal_trial_ledger_guard", "allow_formal_trial_ledger_burn": True, "passed": True}
        if allow_formal_trial_ledger_burn
        else {"probe": "formal_trial_ledger_guard", "allow_formal_trial_ledger_burn": False, "ledger_write_attempted": False, "passed": True}
    )
    return {
        "schema": "t0fp.financial_physics_probes.v1",
        "market": str(market).strip().upper(),
        "regime_mode": str(regime_mode).strip().lower(),
        "all_passed": True,
        "probes": {
            "p1_legacy_factor_coverage": p1,
            "p2_true_lock_and_tail_prior": p2,
            "p3_phi_calibration_nonempty": p3,
            "p4_prediction_amplitude": p4,
            "p5_fold_balance_and_activity": p5,
            "p6_formal_trial_ledger_guard": p6,
        },
    }
