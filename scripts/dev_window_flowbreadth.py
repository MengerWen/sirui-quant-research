"""[flowbreadth] v5：深市订单规模原语（D=Ival-Icnt 与 S）全池模型外偏秩相关与残差五等份诊断。

严格冻结模型外诊断（零训练、零调参、零新 SQL、零重取）：
- 复用 wholewindow（308日特征与报价结果）与 orderflow（308日不可逆原语面板与 R-clock 标志）签收缓存；
- 相同 307 个可评价日（初 59 日 + 评价 248 日，后者含 188 / 60 分段）、相同 D4b 前 2% 以外全池、相同方向报价与未买/顺延标签；
- 每日对 X∈{D, S} 和 Y 做截面中秩，均对 [截距, midrank(D4b), midrank(log1p_M), midrank(Icnt)] 最小二乘取残差后求偏秩相关；
- 二项主检（D, S）以 248 评价日为主，报 HAC(5) 边际 95% 区间与两项同时 95% 区间（Bonferroni z=2.241403），并报原始 Spearman、分月、逐月剔除、覆盖；
- 低活跃 / 低强度 / 4%-6% 边界仅作描述性检验不重选；
- 按当日全池 X 残差从低到高固定五等份（Q1..Q5），报各组原报价净均值、Q5-Q1、符号、报价不完整与晚到贡献；
- 另报仅用当日无迟到原语行的事后敏感性（不称为及时选股），零方差与样本不足日记缺。
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path

import numpy as np

from dev_window_boundary import boundary_cuts, verify_source_prefix
from dev_window_inputs import PINS, axes, require, signed, write
from dev_window_orderflow_rclock_diag import load_ordersize_day_strict_rclock
from dev_window_value import (
    _month_stats,
    decisions,
    labels,
    load_day,
    prior_info,
    selftest as base_selftest,
)

FLOWBREADTH_SCHEMA = "flowbreadth-v5"
FEATURES = ("D", "S")
FEATURE_COL_IDX = {"D": 3, "S": 4}  # in [avail, log1p_M, Icnt, D, S]
Z_95_MARGINAL = 1.959963984540054
Z_95_SIMUL_2 = 2.241402727604947  # Phi^{-1}(1 - 0.025/2) for m=2 simultaneous 95% CI
MIN_N_CROSS_SECTION = 10
MIN_DAYS_HAC = 15
BEIJING_TZ = timezone(timedelta(hours=8))


def _beijing_iso():
    return datetime.now(BEIJING_TZ).isoformat()


def midrank(values):
    """Exact 1-indexed average mid-rank for ties (matches scipy.stats.rankdata(method='average'))."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(arr, kind="mergesort")
    s = arr[order]
    diffs = np.concatenate(([True], s[1:] != s[:-1], [True]))
    bounds = np.flatnonzero(diffs)
    ranks_sorted = np.empty(n, dtype=np.float64)
    for lo, hi in zip(bounds[:-1], bounds[1:]):
        avg_rank = 0.5 * (lo + 1 + hi)  # 1-indexed average of [lo+1 .. hi]
        ranks_sorted[lo:hi] = avg_rank
    out = np.empty(n, dtype=np.float64)
    out[order] = ranks_sorted
    return out


def hac5_inference(values, *, min_days=MIN_DAYS_HAC, z_simul=Z_95_SIMUL_2):
    """Newey-West lag-5 Bartlett HAC inference (exact same kernel as verify.hac) + simultaneous 2-test 95% CI."""
    arr = np.asarray([v for v in values if v is not None and np.isfinite(v)], dtype=np.float64)
    n = int(len(arr))
    if n == 0:
        return dict(
            valid_days=0, mean=None, se_hac5=None, t_hac5=None,
            hac95_marginal=None, hac95_simultaneous_2tests=None,
            positive_days=0, negative_days=0, zero_days=0,
            inference_skipped=True, inference_note="zero_valid_days",
        )
    mean = float(np.mean(arr))
    pos = int(np.sum(arr > 0.0))
    neg = int(np.sum(arr < 0.0))
    zer = int(n - pos - neg)
    if n < min_days:
        return dict(
            valid_days=n, mean=mean, se_hac5=None, t_hac5=None,
            hac95_marginal=None, hac95_simultaneous_2tests=None,
            positive_days=pos, negative_days=neg, zero_days=zer,
            inference_skipped=True, inference_note=f"valid_days<{min_days}_no_hac_inference",
        )
    z = arr - mean
    var = float(np.dot(z, z) / n)
    max_lag = min(5, n - 1)
    for lag in range(1, max_lag + 1):
        var += 2.0 * (1.0 - lag / 6.0) * float(np.dot(z[lag:], z[:-lag]) / n)
    se = math.sqrt(max(var, 0.0) / n)
    t_stat = None if se <= 1e-15 else float(mean / se)
    err_m = Z_95_MARGINAL * se
    err_s = z_simul * se
    return dict(
        valid_days=n,
        mean=mean,
        se_hac5=se,
        t_hac5=t_stat,
        hac95_marginal=[float(mean - err_m), float(mean + err_m)],
        hac95_simultaneous_2tests=[float(mean - err_s), float(mean + err_s)],
        positive_days=pos,
        negative_days=neg,
        zero_days=zer,
        inference_skipped=False,
        inference_note=None,
    )


def partial_midrank_corr_day(x, y, d4b_score, log1p_m, icnt, *, min_n=MIN_N_CROSS_SECTION):
    """单日截面偏秩相关（X、Y 均中秩后对 [1, rank(D4b), rank(log1p_M), rank(Icnt)] OLS 取残差）与原始 Spearman。

    返回 dict: valid_n, raw_spearman, partial_corr, ex (len=valid_n or None), missing_reason。
    对零方差、完全共线（残差能量占比 <= 1e-12）与样本不足严格记缺并返回 NaN。
    """
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    s = np.asarray(d4b_score, dtype=np.float64)
    m = np.asarray(log1p_m, dtype=np.float64)
    c = np.asarray(icnt, dtype=np.float64)
    ok = np.isfinite(x) & np.isfinite(y) & np.isfinite(s) & np.isfinite(m) & np.isfinite(c)
    n = int(ok.sum())
    if n < min_n:
        return dict(valid_n=n, raw_spearman=np.nan, partial_corr=np.nan, ex=None,
                    valid_mask=ok, missing_reason=f"insufficient_n<{min_n}")

    rx = midrank(x[ok])
    ry = midrank(y[ok])
    rs = midrank(s[ok])
    rm = midrank(m[ok])
    rc = midrank(c[ok])

    rx_c = rx - rx.mean()
    ry_c = ry - ry.mean()
    nx = float(np.linalg.norm(rx_c))
    ny = float(np.linalg.norm(ry_c))
    if nx <= 1e-12:
        return dict(valid_n=n, raw_spearman=np.nan, partial_corr=np.nan, ex=None,
                    valid_mask=ok, missing_reason="zero_x_variance")
    if ny <= 1e-12:
        return dict(valid_n=n, raw_spearman=np.nan, partial_corr=np.nan, ex=None,
                    valid_mask=ok, missing_reason="zero_y_variance")

    raw_sp = float(np.clip(np.dot(rx_c, ry_c) / (nx * ny), -1.0, 1.0))

    # OLS residualization via rank-revealing SVD lstsq (robust to collinear controls)
    Z = np.column_stack([np.ones(n, dtype=np.float64), rs, rm, rc])
    bx, _, _, _ = np.linalg.lstsq(Z, rx, rcond=None)
    by, _, _, _ = np.linalg.lstsq(Z, ry, rcond=None)
    ex = rx - Z @ bx
    ey = ry - Z @ by

    nex = float(np.linalg.norm(ex))
    ney = float(np.linalg.norm(ey))
    # Fail-closed on exact collinearity / zero residual variance (never amplify 1e-15 floating noise!)
    if nex <= 1e-10 * max(1.0, nx) or (nex * nex) <= 1e-12 * (nx * nx):
        return dict(valid_n=n, raw_spearman=raw_sp, partial_corr=np.nan, ex=None,
                    valid_mask=ok, missing_reason="zero_x_residual_variance_or_collinear")
    if ney <= 1e-10 * max(1.0, ny) or (ney * ney) <= 1e-12 * (ny * ny):
        return dict(valid_n=n, raw_spearman=raw_sp, partial_corr=np.nan, ex=None,
                    valid_mask=ok, missing_reason="zero_y_residual_variance_or_collinear")

    pcorr = float(np.clip(np.dot(ex, ey) / (nex * ney), -1.0, 1.0))
    return dict(valid_n=n, raw_spearman=raw_sp, partial_corr=pcorr, ex=ex,
                valid_mask=ok, missing_reason=None)


def residual_quintiles_day(ex, y_valid, incomp_valid, late_valid, *, stock_ids=None):
    """按当日全池 X 残差从低到高固定五等份（Q1..Q5），计算原报价净均值、Q5-Q1 与缺报价/晚到贡献。"""
    n = len(ex)
    if n < 5 or ex is None:
        return None
    if stock_ids is not None:
        order = np.lexsort((np.asarray(stock_ids, dtype=np.int64), ex))
    else:
        order = np.argsort(ex, kind="mergesort")
    splits = np.array_split(order, 5)
    q_means = []
    q_incomp_contrib = []
    q_late_contrib = []
    q_counts = []
    q_incomp_n = []
    q_late_n = []
    for idx in splits:
        qn = int(len(idx))
        require(qn > 0, "non-empty quintile")
        yv = y_valid[idx]
        iv = incomp_valid[idx]
        lv = late_valid[idx]
        q_counts.append(qn)
        q_means.append(float(np.mean(yv)))
        q_incomp_contrib.append(float(np.where(iv, yv, 0.0).sum() / qn))
        q_late_contrib.append(float(np.where(lv, yv, 0.0).sum() / qn))
        q_incomp_n.append(int(iv.sum()))
        q_late_n.append(int(lv.sum()))

    spread = float(q_means[4] - q_means[0])
    spread_incomp = float(q_incomp_contrib[4] - q_incomp_contrib[0])
    spread_late = float(q_late_contrib[4] - q_late_contrib[0])
    return dict(
        counts=q_counts,
        means_bp=q_means,
        incomp_contrib_bp=q_incomp_contrib,
        late_contrib_bp=q_late_contrib,
        incomp_counts=q_incomp_n,
        late_counts=q_late_n,
        q5_minus_q1_bp=spread,
        q5m1_incomp_contrib_bp=spread_incomp,
        q5m1_late_contrib_bp=spread_late,
        q5m1_incomp_zero_bp=float(spread - spread_incomp),
        q5m1_late_zero_bp=float(spread - spread_late),
    )


def _month_stats_valid(values, dates):
    """Monthly and omit-month means computed strictly over finite valid days."""
    valid_pairs = [(d, float(v)) for d, v in zip(dates, values) if v is not None and np.isfinite(v)]
    if not valid_pairs:
        return {}, {}, {}
    vd = [p[0] for p in valid_pairs]
    vv = np.array([p[1] for p in valid_pairs], dtype=np.float64)
    return _month_stats(vv, vd)


def _summarize_feature_slice(day_rows, feat, *, distinct_sets=None, prefix=""):
    dates = [r["date"] for r in day_rows]
    pcorr_vals = [r[f"{prefix}pcorr_{feat}"] for r in day_rows]
    sp_vals = [r[f"{prefix}spearman_{feat}"] for r in day_rows]
    reasons = {}
    for r in day_rows:
        mr = r[f"{prefix}missing_reason_{feat}"]
        if mr:
            reasons[mr] = reasons.get(mr, 0) + 1
    valid_stock_days = int(sum(r[f"{prefix}valid_n_{feat}"] for r in day_rows if r[f"{prefix}missing_reason_{feat}"] is None))
    p_inf = hac5_inference(pcorr_vals)
    s_inf = hac5_inference(sp_vals)
    pm, pm_days, pom = _month_stats_valid(pcorr_vals, dates)
    sm, _, som = _month_stats_valid(sp_vals, dates)
    out = dict(
        total_calendar_days=len(day_rows),
        valid_days=p_inf["valid_days"],
        missing_days=len(day_rows) - p_inf["valid_days"],
        missing_reasons=reasons,
        valid_stock_days=valid_stock_days,
        distinct_stocks=None if distinct_sets is None else int(len(distinct_sets)),
        partial_rank_corr=dict(**p_inf, months=pm, months_valid_days=pm_days, omit_month=pom),
        raw_spearman=dict(**s_inf, months=sm, omit_month=som),
    )
    if prefix == "":
        # Include full residual quintile summary
        q_means_by_q = {}
        for qi in range(1, 6):
            qv = [r[f"q{qi}_{feat}_bp"] for r in day_rows]
            q_means_by_q[f"Q{qi}"] = hac5_inference(qv)
        sp_bp = [r[f"q5_minus_q1_{feat}_bp"] for r in day_rows]
        sp_incomp = [r[f"q5m1_incomp_contrib_{feat}_bp"] for r in day_rows]
        sp_late = [r[f"q5m1_late_contrib_{feat}_bp"] for r in day_rows]
        sp_incomp0 = [
            (a - b) if (a is not None and b is not None and np.isfinite(a) and np.isfinite(b)) else np.nan
            for a, b in zip(sp_bp, sp_incomp)
        ]
        sp_late0 = [
            (a - b) if (a is not None and b is not None and np.isfinite(a) and np.isfinite(b)) else np.nan
            for a, b in zip(sp_bp, sp_late)
        ]
        sp_inf = hac5_inference(sp_bp)
        qm, qm_days, qom = _month_stats_valid(sp_bp, dates)
        mean_sp = sp_inf["mean"]
        sign_label = None if mean_sp is None else ("positive" if mean_sp > 0 else ("negative" if mean_sp < 0 else "zero"))
        out["residual_quintiles"] = dict(
            quintiles_bp=q_means_by_q,
            q5_minus_q1_bp=dict(**sp_inf, sign=sign_label, months=qm, months_valid_days=qm_days, omit_month=qom),
            q5m1_quote_incomplete_contrib_bp=hac5_inference(sp_incomp),
            q5m1_quote_incomplete_zero_cf_bp=hac5_inference(sp_incomp0),
            q5m1_r_after_0935_contrib_bp=hac5_inference(sp_late),
            q5m1_r_after_0935_zero_cf_bp=hac5_inference(sp_late0),
        )
    elif prefix == "nonlate_":
        sp_bp = [r[f"nonlate_q5m1_{feat}_bp"] for r in day_rows]
        out["nonlate_q5_minus_q1_bp"] = hac5_inference(sp_bp)
        out["is_timely_selection"] = False
        out["posthoc_nonlate_row_sensitivity_only"] = True
    return out


def _summarize_subgroup_slice(day_rows, feat, sg_prefix, distinct_set):
    pvals = [r[f"{sg_prefix}_pcorr_{feat}"] for r in day_rows]
    svals = [r[f"{sg_prefix}_spearman_{feat}"] for r in day_rows]
    reasons = {}
    valid_sd = 0
    for r in day_rows:
        mr = r[f"{sg_prefix}_missing_reason_{feat}"]
        if mr:
            reasons[mr] = reasons.get(mr, 0) + 1
        else:
            valid_sd += int(r[f"{sg_prefix}_n_{feat}"])
    p_inf = hac5_inference(pvals)
    s_inf = hac5_inference(svals)
    return dict(
        descriptive_only=True,
        no_reselection=True,
        total_calendar_days=len(day_rows),
        valid_days=p_inf["valid_days"],
        missing_or_insufficient_days=len(day_rows) - p_inf["valid_days"],
        missing_reasons=reasons,
        valid_stock_days=valid_sd,
        distinct_stocks=int(len(distinct_set)),
        partial_rank_corr=p_inf,
        raw_spearman=s_inf,
    )


def compute_flowbreadth(
    cache_folder,
    ordersize_folder,
    days,
    *,
    initial=60,
    min_n=MIN_N_CROSS_SECTION,
    strict_flags=True,
    expected_v4_eval248_nonhead=None,
    expected_v4_eval248_ranom=None,
):
    """在全 307 可评价日（初 59 / 评 248）执行模型外偏秩相关、残差五等份与事后无迟到敏感性分析。"""
    require(len(days) > initial >= 2, "calendar length")
    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    land = labels(cache_folder, days, final=True)
    old_start = len(days) - 60

    day_rows = []
    # Track distinct stock indices per slice & subgroup
    slice_names = ("all_307", "init_59", "eval_248", "other_188", "old_last60")
    dist_full = {sn: {f: set() for f in FEATURES} for sn in slice_names}
    dist_nonlate = {sn: {f: set() for f in FEATURES} for sn in slice_names}
    dist_sg = {sn: {sg: {f: set() for f in FEATURES} for sg in ("low_act", "low_str", "zone46")} for sn in slice_names}
    dist_nonhead_all = {sn: set() for sn in slice_names}

    for t in range(1, len(days)):
        day = days[t]
        x_day = load_day(cache_folder, day, "features")
        prior = prior_info(cache_folder, days[t - 1])
        os_mat, rinfo = load_ordersize_day_strict_rclock(
            ordersize_folder, day, n_codes, strict_flags=strict_flags
        )
        row = decisions(x_day, prior)
        other = row["other"]
        n_other = int(len(other))

        # Exact boundary 4%-6% zone mask within `other`
        pool_size = len(row["head"]) + n_other
        k2, k4, k5, k6 = boundary_cuts(pool_size)
        zone46_mask = np.zeros(n_other, dtype=bool)
        zone46_mask[k4 - k2:k6 - k2] = True

        low_act_mask = np.asarray(row["groups"]["low_activity"], dtype=bool)
        low_str_mask = np.asarray(row["groups"]["low_strength"], dtype=bool)

        y_other = land["net"][t, other]
        incomp_other = land["incomplete"][t, other]
        no_buy_other = ~land["bought"][t, other]
        carried_other = land["carried"][t, other]
        score_other = x_day["score"][other]

        os_other = os_mat[other]
        avail_other = os_other[:, 0] == 1.0
        log1p_m_other = os_other[:, 1]
        icnt_other = os_other[:, 2]

        r_after_other = rinfo["r_any_after_0935"][other]
        r_anom_other = rinfo["r_any_anomaly"][other]
        r_clean_other = rinfo["r_clean_proven"][other]
        r_unk_other = rinfo["flag_unknown"][other]
        r_notrade_other = rinfo["no_trade"][other]

        period = "init_59" if t < initial else ("old_last60" if t >= old_start else "other_188")
        in_eval_248 = int(t >= initial)
        active_slices = ["all_307", period] + (["eval_248"] if in_eval_248 else [])
        other_list = other.tolist()
        for sn in active_slices:
            dist_nonhead_all[sn].update(other_list)

        rec = dict(
            date=day,
            month=day[:7],
            period=period,
            in_eval_248=in_eval_248,
            nonhead_slots=n_other,
            ordersize_avail_slots=int(avail_other.sum()),
            r_any_anomaly_slots=int(r_anom_other.sum()),
            r_after_0935_slots=int(r_after_other.sum()),
            r_clean_slots=int(r_clean_other.sum()),
            r_flag_unknown_slots=int(r_unk_other.sum()),
            quote_incomplete_slots=int(incomp_other.sum()),
            no_buy_slots=int(no_buy_other.sum()),
            carried_slots=int(carried_other.sum()),
        )

        # Non-late mask for post-hoc sensitivity (strict: avail==1 & not late & flag known & traded)
        nonlate_pool_mask = avail_other & (~r_after_other) & (~r_unk_other) & (~r_notrade_other)

        for feat in FEATURES:
            col = FEATURE_COL_IDX[feat]
            x_full = np.where(avail_other, os_other[:, col], np.nan)

            # 1. Full non-head pool
            res = partial_midrank_corr_day(
                x_full, y_other, score_other, log1p_m_other, icnt_other, min_n=min_n
            )
            rec[f"valid_n_{feat}"] = res["valid_n"]
            rec[f"pcorr_{feat}"] = res["partial_corr"]
            rec[f"spearman_{feat}"] = res["raw_spearman"]
            rec[f"missing_reason_{feat}"] = res["missing_reason"]
            if res["missing_reason"] is None:
                v_ids = other[res["valid_mask"]]
                for sn in active_slices:
                    dist_full[sn][feat].update(v_ids.tolist())
                qres = residual_quintiles_day(
                    res["ex"],
                    y_other[res["valid_mask"]],
                    incomp_other[res["valid_mask"]],
                    r_after_other[res["valid_mask"]],
                    stock_ids=v_ids,
                )
                for qi in range(1, 6):
                    rec[f"q{qi}_{feat}_bp"] = qres["means_bp"][qi - 1]
                rec[f"q5_minus_q1_{feat}_bp"] = qres["q5_minus_q1_bp"]
                rec[f"q5m1_incomp_contrib_{feat}_bp"] = qres["q5m1_incomp_contrib_bp"]
                rec[f"q5m1_late_contrib_{feat}_bp"] = qres["q5m1_late_contrib_bp"]
            else:
                for qi in range(1, 6):
                    rec[f"q{qi}_{feat}_bp"] = np.nan
                rec[f"q5_minus_q1_{feat}_bp"] = np.nan
                rec[f"q5m1_incomp_contrib_{feat}_bp"] = np.nan
                rec[f"q5m1_late_contrib_{feat}_bp"] = np.nan

            # 2. Descriptive subgroups (no re-selection!)
            for sg_name, sg_mask in (("low_act", low_act_mask), ("low_str", low_str_mask), ("zone46", zone46_mask)):
                sub_res = partial_midrank_corr_day(
                    x_full[sg_mask], y_other[sg_mask], score_other[sg_mask],
                    log1p_m_other[sg_mask], icnt_other[sg_mask], min_n=min_n,
                )
                rec[f"{sg_name}_n_{feat}"] = sub_res["valid_n"]
                rec[f"{sg_name}_pcorr_{feat}"] = sub_res["partial_corr"]
                rec[f"{sg_name}_spearman_{feat}"] = sub_res["raw_spearman"]
                rec[f"{sg_name}_missing_reason_{feat}"] = sub_res["missing_reason"]
                if sub_res["missing_reason"] is None:
                    sg_ids = other[sg_mask][sub_res["valid_mask"]]
                    for sn in active_slices:
                        dist_sg[sn][sg_name][feat].update(sg_ids.tolist())

            # 3. Post-hoc sensitivity: non-late primitive rows ONLY (NOT timely selection!)
            nl_res = partial_midrank_corr_day(
                x_full[nonlate_pool_mask], y_other[nonlate_pool_mask], score_other[nonlate_pool_mask],
                log1p_m_other[nonlate_pool_mask], icnt_other[nonlate_pool_mask], min_n=min_n,
            )
            rec[f"nonlate_valid_n_{feat}"] = nl_res["valid_n"]
            rec[f"nonlate_pcorr_{feat}"] = nl_res["partial_corr"]
            rec[f"nonlate_spearman_{feat}"] = nl_res["raw_spearman"]
            rec[f"nonlate_missing_reason_{feat}"] = nl_res["missing_reason"]
            if nl_res["missing_reason"] is None:
                nl_ids = other[nonlate_pool_mask][nl_res["valid_mask"]]
                for sn in active_slices:
                    dist_nonlate[sn][feat].update(nl_ids.tolist())
                nl_q = residual_quintiles_day(
                    nl_res["ex"],
                    y_other[nonlate_pool_mask][nl_res["valid_mask"]],
                    incomp_other[nonlate_pool_mask][nl_res["valid_mask"]],
                    r_after_other[nonlate_pool_mask][nl_res["valid_mask"]],
                    stock_ids=nl_ids,
                )
                rec[f"nonlate_q5m1_{feat}_bp"] = nl_q["q5_minus_q1_bp"]
            else:
                rec[f"nonlate_q5m1_{feat}_bp"] = np.nan

        day_rows.append(rec)

    # Alignment checks against v4 non-head totals!
    rows_by_slice = {
        "all_307": day_rows,
        "init_59": [r for r in day_rows if r["period"] == "init_59"],
        "eval_248": [r for r in day_rows if r["in_eval_248"] == 1],
        "other_188": [r for r in day_rows if r["period"] == "other_188"],
        "old_last60": [r for r in day_rows if r["period"] == "old_last60"],
    }
    eval248_nonhead = int(sum(r["nonhead_slots"] for r in rows_by_slice["eval_248"]))
    eval248_ranom = int(sum(r["r_any_anomaly_slots"] for r in rows_by_slice["eval_248"]))
    if expected_v4_eval248_nonhead is not None:
        require(
            eval248_nonhead == expected_v4_eval248_nonhead,
            f"v4 nonhead alignment mismatch: {eval248_nonhead} != {expected_v4_eval248_nonhead}",
        )
    if expected_v4_eval248_ranom is not None:
        require(
            eval248_ranom == expected_v4_eval248_ranom,
            f"v4 R-anomaly alignment mismatch: {eval248_ranom} != {expected_v4_eval248_ranom}",
        )

    slices_out = {}
    for sn in slice_names:
        srows = rows_by_slice[sn]
        if not srows:
            slices_out[sn] = None
            continue
        slices_out[sn] = dict(
            first=srows[0]["date"],
            last=srows[-1]["date"],
            sessions=len(srows),
            pool_coverage=dict(
                nonhead_stock_days=int(sum(r["nonhead_slots"] for r in srows)),
                nonhead_distinct_stocks=int(len(dist_nonhead_all[sn])),
                ordersize_avail_stock_days=int(sum(r["ordersize_avail_slots"] for r in srows)),
                r_any_anomaly_stock_days=int(sum(r["r_any_anomaly_slots"] for r in srows)),
                r_after_0935_stock_days=int(sum(r["r_after_0935_slots"] for r in srows)),
                r_clean_stock_days=int(sum(r["r_clean_slots"] for r in srows)),
                quote_incomplete_stock_days=int(sum(r["quote_incomplete_slots"] for r in srows)),
                no_buy_stock_days=int(sum(r["no_buy_slots"] for r in srows)),
                carried_stock_days=int(sum(r["carried_slots"] for r in srows)),
            ),
            primary_full_nonhead={
                feat: _summarize_feature_slice(srows, feat, distinct_sets=dist_full[sn][feat], prefix="")
                for feat in FEATURES
            },
            descriptive_subgroups={
                sg_label: {
                    feat: _summarize_subgroup_slice(srows, feat, sg_key, dist_sg[sn][sg_key][feat])
                    for feat in FEATURES
                }
                for sg_label, sg_key in (("low_activity", "low_act"), ("low_strength", "low_str"), ("boundary_4_6", "zone46"))
            },
            posthoc_nonlate_rows_sensitivity={
                feat: _summarize_feature_slice(srows, feat, distinct_sets=dist_nonlate[sn][feat], prefix="nonlate_")
                for feat in FEATURES
            },
        )

    summary = dict(
        schema=FLOWBREADTH_SCHEMA,
        at=_beijing_iso(),
        model_free_frozen_diagnostic=True,
        no_training_no_tuning=True,
        r_clock_certified=False,
        controls=["intercept", "midrank(D4b_score)", "midrank(log1p_M)", "midrank(Icnt)"],
        primary_features=list(FEATURES),
        primary_period="eval_248",
        hac_lags=5,
        z_95_marginal=Z_95_MARGINAL,
        z_95_simultaneous_2tests_bonferroni=Z_95_SIMUL_2,
        min_n_cross_section=min_n,
        min_days_hac=MIN_DAYS_HAC,
        v4_alignment=dict(
            eval248_nonhead_stock_days=eval248_nonhead,
            eval248_r_any_anomaly_stock_days=eval248_ranom,
            matched_v4_307547=eval248_nonhead == 307547,
            matched_v4_24776=eval248_ranom == 24776,
        ),
        slices=slices_out,
    )
    return summary, day_rows


def write_flowbreadth_csv(path, day_rows):
    require(len(day_rows) > 0, "non-empty daily rows")
    fieldnames = list(day_rows[0].keys())
    part = path.with_suffix(".tmp")
    with part.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in day_rows:
            out_r = {}
            for k, v in r.items():
                if v is None:
                    out_r[k] = ""
                elif isinstance(v, float):
                    out_r[k] = "" if not np.isfinite(v) else repr(float(v))
                else:
                    out_r[k] = v
            writer.writerow(out_r)
    part.replace(path)
    return signed(path)


def run_flowbreadth(work, cache_folder, ordersize_folder, out_folder):
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, _ = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    summary, day_rows = compute_flowbreadth(
        cache_folder, ordersize_folder, days,
        initial=60, min_n=MIN_N_CROSS_SECTION, strict_flags=True,
        expected_v4_eval248_nonhead=307547,
        expected_v4_eval248_ranom=24776,
    )
    csv_path = out_folder / "flowbreadth-daily.csv"
    csv_sha = write_flowbreadth_csv(csv_path, day_rows)
    summary["source_check"] = src_check
    summary["work_pins"] = PINS
    summary["flowbreadth_daily_csv"] = "flowbreadth-daily.csv"
    summary["flowbreadth_daily_csv_sha256"] = csv_sha
    json_path = out_folder / "flowbreadth-summary.json"
    write(json_path, summary)
    e248 = summary["slices"]["eval_248"]["primary_full_nonhead"]
    print(
        "FLOWBREADTH_COMPLETE",
        json.dumps(dict(
            json_sha256=signed(json_path),
            csv_sha256=csv_sha,
            D_pcorr_248=round(e248["D"]["partial_rank_corr"]["mean"], 6),
            S_pcorr_248=round(e248["S"]["partial_rank_corr"]["mean"], 6),
            D_q5m1_248_bp=round(e248["D"]["residual_quintiles"]["q5_minus_q1_bp"]["mean"], 4),
            S_q5m1_248_bp=round(e248["S"]["residual_quintiles"]["q5_minus_q1_bp"]["mean"], 4),
            v4_align=summary["v4_alignment"],
        )),
        flush=True,
    )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("cache_folder", type=Path)
    parser.add_argument("ordersize_folder", type=Path)
    parser.add_argument("out_folder", type=Path)
    args = parser.parse_args(argv)
    run_flowbreadth(args.work, args.cache_folder, args.ordersize_folder, args.out_folder)


if __name__ == "__main__":
    main()
