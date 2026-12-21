"""[flowshape] v6：S 带方向金额集中度两端风险形态检验（事后探索，冻结 v5 分组与 09:35 前控制回归）。

严格只读复用已签收 308 日开发缓存（wholewindow out/days + orderflow/days）：
- 零 SQL、零重取、不训练、不调参、不换仓；
- 先逐位复现 v5 同日非头部 S 残差五等份与 248 日 Q3-(Q1+Q5)/2 = 10.879912 bp（188/60 = 11.589994 / 8.654987 bp）；
- 唯一主解释量 x：Q3=+1，Q2/Q4=0，Q1/Q5=-1；
- 主检按日非头部截面 OLS 回归原净报价 bp，报 2*beta_x 与 HAC(5)，对照无控制 Q3-(Q1+Q5)/2；
- 控制仅用 8 项 09:35 前已知字段（D4b、log1pM、Icnt、F54强度、F95冲击、F96价差、F92、F93开盘实现波动代理）
  各自的日截面居中百分秩、平方与缺失哑变量（缺值中性），严禁任何事后报价/收益/收盘/实成交进入控制；
- 用 Frisch-Waugh-Lovell 分步正交化在控制矩阵秩亏时验证 x 可识别性与最小自由度；
- 附 Q3-Q1、Q3-Q5、逐月/删月、固定分母下未买/顺延/双侧报价不完整/迟到贡献及置零、整日异常归因、
  以及原 D4b 第 2%-5% 池沿用全池 x 的同分母描述性对照（不换仓）。
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import numpy as np

from dev_window_flowbreadth import (
    MIN_DAYS_HAC,
    MIN_N_CROSS_SECTION,
    hac5_inference,
    midrank,
    partial_midrank_corr_day,
    residual_quintiles_day,
)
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

FLOWSHAPE_SCHEMA = "flowshape-v6"
CONTROL_SPECS = (
    ("D4b", "x_day['score'] (morning D4b score, pre-09:35)"),
    ("log1pM", "orderflow log(1+M) from SZSE l2.trade [09:30,09:35)"),
    ("Icnt", "orderflow Icnt from SZSE l2.trade [09:30,09:35)"),
    ("F54_strength", "max(F54_buy, F54_sell) old__f54_algo_union_strength win_0930_0935"),
    ("F95_impact", "recovered state F95 old__f95_algo_trade_count_impact_illiquidity win_0930_0935"),
    ("F96_spread", "recovered state F96 old__f96_algo_time_weighted_spread_wide win_0930_0935"),
    ("F92_align", "recovered state F92 old__f92_algo_trade_direction_price_change_alignment win_0930_0935"),
    ("F93_open_vol", "recovered state F93 old__f93_algo_spread_normalized_realized_volatility win_0930_0935"),
)
MIN_N_REG = 30
MIN_DF_REG = 10
BEIJING_TZ = timezone(timedelta(hours=8))


def _beijing_iso():
    return datetime.now(BEIJING_TZ).isoformat()


def build_pre0935_control_matrix(controls_dict):
    """把每项 09:35 前控制变量转为 [居中百分秩 u, 居中平方 u2, 缺失哑变量 miss]，缺值中性填 0。

    对于每项控制 c：
    - miss = ~isfinite(c)
    - 观测值上 u = (midrank(c[obs]) - 0.5) / n_obs - 0.5 ∈ [-0.5, +0.5]（均值为 0）
    - 观测值上 u2 = u^2 - mean(u^2[obs])（均值为 0，数值良态；与未居中 u^2 张成完全同子空间）
    - 缺失值上 u = 0.0, u2 = 0.0（中性填充，截距偏移由 miss 哑变量完整吸收）
    """
    n = None
    cols = []
    col_names = []
    missing_counts = {}
    for name, arr in controls_dict.items():
        v = np.asarray(arr, dtype=np.float64)
        if n is None:
            n = len(v)
        else:
            require(len(v) == n, f"control length mismatch {name}")
        obs = np.isfinite(v)
        n_obs = int(obs.sum())
        miss = (~obs).astype(np.float64)
        missing_counts[name] = int(n - n_obs)
        u = np.zeros(n, dtype=np.float64)
        u2 = np.zeros(n, dtype=np.float64)
        if n_obs >= 2:
            r = midrank(v[obs])
            u_obs = (r - 0.5) / float(n_obs) - 0.5
            u2_obs = u_obs * u_obs
            u2_obs = u2_obs - float(np.mean(u2_obs))
            u[obs] = u_obs
            u2[obs] = u2_obs
        cols.extend([u, u2, miss])
        col_names.extend([f"{name}_u", f"{name}_u2", f"{name}_miss"])
    C = np.column_stack([np.ones(n, dtype=np.float64), *cols])
    return C, ["intercept", *col_names], missing_counts


def fit_flowshape_day_regression(x, y, C, *, min_n=MIN_N_REG, min_df=MIN_DF_REG):
    """Frisch-Waugh-Lovell 日截面 OLS：即使控制矩阵 C 秩亏，严格校验 x 可识别性与最小自由度。

    返回 dict:
      valid, missing_reason, n, rank_controls, df_resid, x_r2_on_controls,
      beta_x, two_beta_x, weights_2b (使 sum(weights_2b * y) == two_beta_x，供固定分母分解).
    """
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    C = np.asarray(C, dtype=np.float64)
    n = int(len(x))
    require(len(y) == n and C.shape[0] == n, "regression shape match")
    require(np.isfinite(x).all() and np.isfinite(y).all() and np.isfinite(C).all(), "finite regression inputs")

    if n < min_n:
        return dict(
            valid=False, missing_reason=f"insufficient_n<{min_n}",
            n=n, rank_controls=0, df_resid=0, x_r2_on_controls=np.nan,
            beta_x=np.nan, two_beta_x=np.nan, weights_2b=None,
        )

    xc = x - float(np.mean(x))
    ss_xc = float(np.dot(xc, xc))
    if ss_xc <= 1e-12:
        return dict(
            valid=False, missing_reason="zero_x_variance",
            n=n, rank_controls=0, df_resid=0, x_r2_on_controls=np.nan,
            beta_x=np.nan, two_beta_x=np.nan, weights_2b=None,
        )

    # Rank-revealing SVD least squares on C (handles zero/duplicate/collinear control columns cleanly!)
    ax, _, rank_c, _ = np.linalg.lstsq(C, x, rcond=None)
    rank_c = int(rank_c)
    df_resid = int(n - rank_c - 1)
    if df_resid < min_df:
        return dict(
            valid=False, missing_reason=f"insufficient_df<{min_df}",
            n=n, rank_controls=rank_c, df_resid=df_resid, x_r2_on_controls=np.nan,
            beta_x=np.nan, two_beta_x=np.nan, weights_2b=None,
        )

    x_res = x - C @ ax
    ss_xres = float(np.dot(x_res, x_res))
    x_r2 = float(np.clip(1.0 - ss_xres / ss_xc, 0.0, 1.0))
    if ss_xres <= 1e-10 * ss_xc or ss_xres <= 1e-12:
        return dict(
            valid=False, missing_reason="x_unidentifiable_collinear_with_controls",
            n=n, rank_controls=rank_c, df_resid=df_resid, x_r2_on_controls=x_r2,
            beta_x=np.nan, two_beta_x=np.nan, weights_2b=None,
        )

    # Since x_res is orthogonal to col(C), x_res^T y == x_res^T y_res identically!
    # Therefore w_2b = 2 * x_res / ss_xres gives exact 2*beta_x = sum(w_2b * y) for fixed-denominator decomposition!
    w_2b = (2.0 / ss_xres) * x_res
    two_beta_x = float(np.dot(w_2b, y))
    # Cross-verify against explicit residualized y_res
    ay, _, _, _ = np.linalg.lstsq(C, y, rcond=None)
    y_res = y - C @ ay
    two_beta_check = float(2.0 * np.dot(x_res, y_res) / ss_xres)
    require(abs(two_beta_x - two_beta_check) <= 1e-8 * max(1.0, abs(two_beta_x)), "FWL identity check")

    return dict(
        valid=True,
        missing_reason=None,
        n=n,
        rank_controls=rank_c,
        df_resid=df_resid,
        x_r2_on_controls=x_r2,
        beta_x=0.5 * two_beta_x,
        two_beta_x=two_beta_x,
        weights_2b=w_2b,
    )


def _month_stats_valid(values, dates):
    valid_pairs = [(d, float(v)) for d, v in zip(dates, values) if v is not None and np.isfinite(v)]
    if not valid_pairs:
        return {}, {}, {}
    vd = [p[0] for p in valid_pairs]
    vv = np.array([p[1] for p in valid_pairs], dtype=np.float64)
    return _month_stats(vv, vd)


def _series_card(rows, col, *, include_months=False):
    vals = [r[col] for r in rows]
    inf = hac5_inference(vals, min_days=MIN_DAYS_HAC)
    if include_months:
        m, md, om = _month_stats_valid(vals, [r["date"] for r in rows])
        inf["months_bp"] = m
        inf["months_valid_days"] = md
        inf["omit_month_bp"] = om
    return inf


def compute_flowshape(
    cache_folder,
    ordersize_folder,
    days,
    *,
    initial=60,
    min_n_reg=MIN_N_REG,
    min_df_reg=MIN_DF_REG,
    strict_flags=True,
    verify_v5_anchors=False,
):
    """在全 307 可评价日（初 59 / 评 248 / 188 / 60）执行 S 两端风险形态检验与固定分母归因。"""
    require(len(days) > initial >= 2, "calendar length")
    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    land = labels(cache_folder, days, final=True)
    old_start = len(days) - 60

    day_rows = []
    slice_names = ("all_307", "init_59", "eval_248", "other_188", "old_last60")
    # Track D4b 2%-5% pool coverage & distinct stocks per x-group and per quintile
    d4b_tail_stats = {
        sn: {
            g: dict(slots=0, distinct=set(), days_present=0, sum_net_bp=0.0,
                    no_buy=0, carried=0, quote_incomplete=0, r_after_0935=0)
            for g in ("all_tail", "x_pos_Q3", "x_zero_Q24", "x_neg_Q15", "Q1", "Q2", "Q3", "Q4", "Q5")
        }
        for sn in slice_names
    }
    ctrl_missing_totals = {sn: {name: 0 for name, _ in CONTROL_SPECS} for sn in slice_names}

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
        width = int(row["width"])  # exact D4b 2%-5% tail slot count
        pool_size = len(row["head"]) + n_other
        k2, k4, k5, k6 = boundary_cuts(pool_size)
        require(width == k5 - k2, "tail width match")

        y_other = land["net"][t, other]
        incomp_other = land["incomplete"][t, other]
        no_buy_other = ~land["bought"][t, other]
        carried_other = land["carried"][t, other]
        score_other = x_day["score"][other]
        raw_other = x_day["raw"][other]  # shape (n_other, 35): [0..23 raw, 24..34 11 states]

        os_other = os_mat[other]
        avail_other = os_other[:, 0] == 1.0
        log1p_m_other = os_other[:, 1]
        icnt_other = os_other[:, 2]
        s_other = np.where(avail_other, os_other[:, 4], np.nan)

        r_after_other = rinfo["r_any_after_0935"][other]
        r_anom_other = rinfo["r_any_anomaly"][other]
        r_unk_other = rinfo["flag_unknown"][other]
        r_notrade_other = rinfo["no_trade"][other]

        # Zone 4%-6% anomaly indicator for whole-day anomaly grouping (attribution only)
        zone_local = np.arange(k4 - k2, k6 - k2, dtype=int)
        zone46_has_anom = bool((r_anom_other[zone_local] | r_unk_other[zone_local] | r_notrade_other[zone_local]).any())
        nonhead_late_share = float(np.mean(r_after_other)) if n_other else 0.0
        nonhead_anom_share = float(np.mean(r_anom_other | r_unk_other | r_notrade_other)) if n_other else 0.0

        # Step 1: Reproduce exact v5 S residual quintiles on full non-head pool
        res_s = partial_midrank_corr_day(
            s_other, y_other, score_other, log1p_m_other, icnt_other, min_n=MIN_N_CROSS_SECTION
        )
        require(res_s["missing_reason"] is None, f"S residual failed on {day}: {res_s['missing_reason']}")
        vmask = res_s["valid_mask"]
        v_ids = other[vmask]
        ex = res_s["ex"]
        order = np.lexsort((v_ids.astype(np.int64), ex))
        splits = np.array_split(order, 5)
        n_valid = int(len(v_ids))

        # Assign quintile 1..5 and primary regressor x ∈ {-1, 0, +1} on valid non-head stocks
        q_label = np.zeros(n_valid, dtype=np.int8)
        for qi, idx in enumerate(splits, 1):
            q_label[idx] = qi
        x_reg = np.where(q_label == 3, 1.0, np.where((q_label == 1) | (q_label == 5), -1.0, 0.0))

        yv = y_other[vmask]
        iv = incomp_other[vmask]
        nbv = no_buy_other[vmask]
        cv = carried_other[vmask]
        lv = r_after_other[vmask]
        av = r_anom_other[vmask]

        # Exact quintile means & contrasts (uncontrolled)
        q_means = [float(np.mean(yv[q_label == qi])) for qi in range(1, 6)]
        raw_q3_m_ends = float(q_means[2] - 0.5 * (q_means[0] + q_means[4]))
        raw_q3_m_q1 = float(q_means[2] - q_means[0])
        raw_q3_m_q5 = float(q_means[2] - q_means[4])

        # Fixed-denominator mask weights for raw Q3 - (Q1+Q5)/2, Q3-Q1, Q3-Q5
        w_raw_ends = np.zeros(n_valid, dtype=np.float64)
        n1, n3, n5 = int(np.sum(q_label == 1)), int(np.sum(q_label == 3)), int(np.sum(q_label == 5))
        w_raw_ends[q_label == 3] = 1.0 / n3
        w_raw_ends[q_label == 1] = -0.5 / n1
        w_raw_ends[q_label == 5] = -0.5 / n5
        require(abs(float(np.dot(w_raw_ends, yv)) - raw_q3_m_ends) < 1e-11, "raw ends weight identity")

        # Uncontrolled OLS Y = a + b*x
        C_intercept = np.ones((n_valid, 1), dtype=np.float64)
        reg_un = fit_flowshape_day_regression(x_reg, yv, C_intercept, min_n=min_n_reg, min_df=min_df_reg)

        # Controlled OLS using ONLY the 8 verified pre-09:35 controls!
        f54_str = np.fmax(raw_other[vmask, 0], raw_other[vmask, 1])
        states_v = raw_other[vmask, 24:]  # [F87..F96, F135] -> F92=5, F93=6, F95=8, F96=9
        controls_dict = {
            "D4b": score_other[vmask],
            "log1pM": log1p_m_other[vmask],
            "Icnt": icnt_other[vmask],
            "F54_strength": f54_str,
            "F95_impact": states_v[:, 8],
            "F96_spread": states_v[:, 9],
            "F92_align": states_v[:, 5],
            "F93_open_vol": states_v[:, 6],
        }
        C_ctrl, _, miss_cnts = build_pre0935_control_matrix(controls_dict)
        reg_ctrl = fit_flowshape_day_regression(x_reg, yv, C_ctrl, min_n=min_n_reg, min_df=min_df_reg)

        period = "init_59" if t < initial else ("old_last60" if t >= old_start else "other_188")
        in_eval_248 = int(t >= initial)
        active_slices = ["all_307", period] + (["eval_248"] if in_eval_248 else [])
        for sn in active_slices:
            for cname, mcnt in miss_cnts.items():
                ctrl_missing_totals[sn][cname] += int(mcnt)

        def _decomp(w_vec, total_val):
            if w_vec is None or not np.isfinite(total_val):
                return {k: np.nan for k in ("nobuy", "carried", "incomp", "late", "anom")}
            return dict(
                nobuy=float(np.dot(w_vec[nbv], yv[nbv])),
                carried=float(np.dot(w_vec[cv], yv[cv])),
                incomp=float(np.dot(w_vec[iv], yv[iv])),
                late=float(np.dot(w_vec[lv], yv[lv])),
                anom=float(np.dot(w_vec[av], yv[av])),
            )

        raw_d = _decomp(w_raw_ends, raw_q3_m_ends)
        ctrl_d = _decomp(reg_ctrl["weights_2b"], reg_ctrl["two_beta_x"])

        # Step 2: Carry full-pool quintile/x into original D4b 2%-5% daily pool (other[:width], NO re-selection!)
        q_on_other = np.zeros(n_other, dtype=np.int8)
        q_on_other[vmask] = q_label
        tail_q = q_on_other[:width]
        tail_codes = other[:width]
        tail_y = y_other[:width]
        tail_nb = no_buy_other[:width]
        tail_car = carried_other[:width]
        tail_inc = incomp_other[:width]
        tail_late = r_after_other[:width]

        tail_masks = {
            "all_tail": np.ones(width, dtype=bool),
            "x_pos_Q3": tail_q == 3,
            "x_zero_Q24": (tail_q == 2) | (tail_q == 4),
            "x_neg_Q15": (tail_q == 1) | (tail_q == 5),
            "Q1": tail_q == 1,
            "Q2": tail_q == 2,
            "Q3": tail_q == 3,
            "Q4": tail_q == 4,
            "Q5": tail_q == 5,
        }
        for sn in active_slices:
            for gname, m in tail_masks.items():
                cnt = int(m.sum())
                st = d4b_tail_stats[sn][gname]
                st["slots"] += cnt
                if cnt > 0:
                    st["days_present"] += 1
                    st["distinct"].update(tail_codes[m].tolist())
                    st["sum_net_bp"] += float(np.sum(tail_y[m]))
                    st["no_buy"] += int(np.sum(tail_nb[m]))
                    st["carried"] += int(np.sum(tail_car[m]))
                    st["quote_incomplete"] += int(np.sum(tail_inc[m]))
                    st["r_after_0935"] += int(np.sum(tail_late[m]))

        # Same-denominator (1/width) contributions inside D4b 2%-5% + conditional daily means
        tail_contrib_q3 = float(np.sum(tail_y[tail_masks["x_pos_Q3"]]) / width)
        tail_contrib_q24 = float(np.sum(tail_y[tail_masks["x_zero_Q24"]]) / width)
        tail_contrib_q15 = float(np.sum(tail_y[tail_masks["x_neg_Q15"]]) / width)
        tail_total_bp = float(np.mean(tail_y))
        require(abs((tail_contrib_q3 + tail_contrib_q24 + tail_contrib_q15) - tail_total_bp) < 1e-11, "tail sum identity")

        n_t_pos = int(tail_masks["x_pos_Q3"].sum())
        n_t_neg = int(tail_masks["x_neg_Q15"].sum())
        t_mean_pos = float(np.mean(tail_y[tail_masks["x_pos_Q3"]])) if n_t_pos > 0 else np.nan
        t_mean_neg = float(np.mean(tail_y[tail_masks["x_neg_Q15"]])) if n_t_neg > 0 else np.nan
        t_cond_diff = (t_mean_pos - t_mean_neg) if (n_t_pos > 0 and n_t_neg > 0) else np.nan

        rec = dict(
            date=day,
            month=day[:7],
            period=period,
            in_eval_248=in_eval_248,
            nonhead_n=n_valid,
            tail_slots=width,
            nonhead_late_share=nonhead_late_share,
            nonhead_anom_share=nonhead_anom_share,
            zone46_has_anom=int(zone46_has_anom),
            day_anom_bucket=("late_gt_1pct" if nonhead_late_share > 0.01 else ("late_le_1pct" if nonhead_late_share > 0.0 else "no_late")),
            q1_bp=q_means[0],
            q2_bp=q_means[1],
            q3_bp=q_means[2],
            q4_bp=q_means[3],
            q5_bp=q_means[4],
            raw_q3_minus_ends_bp=raw_q3_m_ends,
            raw_q3_minus_q1_bp=raw_q3_m_q1,
            raw_q3_minus_q5_bp=raw_q3_m_q5,
            uncontrolled_2bx_bp=reg_un["two_beta_x"],
            controlled_2bx_bp=reg_ctrl["two_beta_x"],
            reg_valid=int(reg_ctrl["valid"]),
            reg_missing_reason=reg_ctrl["missing_reason"] or "",
            reg_rank_controls=reg_ctrl["rank_controls"],
            reg_df_resid=reg_ctrl["df_resid"],
            reg_x_r2_on_controls=reg_ctrl["x_r2_on_controls"],
            raw_nobuy_contrib_bp=raw_d["nobuy"],
            raw_carried_contrib_bp=raw_d["carried"],
            raw_incomp_contrib_bp=raw_d["incomp"],
            raw_late_contrib_bp=raw_d["late"],
            raw_anom_contrib_bp=raw_d["anom"],
            ctrl_nobuy_contrib_bp=ctrl_d["nobuy"],
            ctrl_carried_contrib_bp=ctrl_d["carried"],
            ctrl_incomp_contrib_bp=ctrl_d["incomp"],
            ctrl_late_contrib_bp=ctrl_d["late"],
            ctrl_anom_contrib_bp=ctrl_d["anom"],
            ctrl_incomp_zero_bp=reg_ctrl["two_beta_x"] - ctrl_d["incomp"] if reg_ctrl["valid"] else np.nan,
            ctrl_late_zero_bp=reg_ctrl["two_beta_x"] - ctrl_d["late"] if reg_ctrl["valid"] else np.nan,
            ctrl_carried_zero_bp=reg_ctrl["two_beta_x"] - ctrl_d["carried"] if reg_ctrl["valid"] else np.nan,
            raw_incomp_zero_bp=raw_q3_m_ends - raw_d["incomp"],
            raw_late_zero_bp=raw_q3_m_ends - raw_d["late"],
            raw_carried_zero_bp=raw_q3_m_ends - raw_d["carried"],
            d4b_tail_total_bp=tail_total_bp,
            d4b_tail_q3_slots=n_t_pos,
            d4b_tail_q24_slots=int(tail_masks["x_zero_Q24"].sum()),
            d4b_tail_q15_slots=n_t_neg,
            d4b_tail_q3_contrib_bp=tail_contrib_q3,
            d4b_tail_q24_contrib_bp=tail_contrib_q24,
            d4b_tail_q15_contrib_bp=tail_contrib_q15,
            d4b_tail_q3_cond_mean_bp=t_mean_pos,
            d4b_tail_q15_cond_mean_bp=t_mean_neg,
            d4b_tail_cond_q3_minus_q15_bp=t_cond_diff,
        )
        day_rows.append(rec)

    rows_by_slice = {
        "all_307": day_rows,
        "init_59": [r for r in day_rows if r["period"] == "init_59"],
        "eval_248": [r for r in day_rows if r["in_eval_248"] == 1],
        "other_188": [r for r in day_rows if r["period"] == "other_188"],
        "old_last60": [r for r in day_rows if r["period"] == "old_last60"],
    }

    # Verify exact v5 anchor reproduction if requested
    v5_anchor = dict(
        eval_248_raw_q3_minus_ends_bp=float(np.mean([r["raw_q3_minus_ends_bp"] for r in rows_by_slice["eval_248"]])),
        other_188_raw_q3_minus_ends_bp=float(np.mean([r["raw_q3_minus_ends_bp"] for r in rows_by_slice["other_188"]])) if rows_by_slice["other_188"] else None,
        old_last60_raw_q3_minus_ends_bp=float(np.mean([r["raw_q3_minus_ends_bp"] for r in rows_by_slice["old_last60"]])) if rows_by_slice["old_last60"] else None,
    )
    if verify_v5_anchors:
        require(abs(v5_anchor["eval_248_raw_q3_minus_ends_bp"] - 10.879912) < 1e-4, f"v5 anchor 248: {v5_anchor}")
        require(abs(v5_anchor["other_188_raw_q3_minus_ends_bp"] - 11.589994) < 1e-4, f"v5 anchor 188: {v5_anchor}")
        require(abs(v5_anchor["old_last60_raw_q3_minus_ends_bp"] - 8.654987) < 1e-4, f"v5 anchor 60: {v5_anchor}")
        v5_anchor["anchors_verified_exact"] = True

    slices_out = {}
    for sn in slice_names:
        srows = rows_by_slice[sn]
        if not srows:
            slices_out[sn] = None
            continue
        # Whole-day anomaly grouping (attribution only!)
        day_groups = {}
        for gname, fn in (
            ("zone46_clean_days", lambda r: r["zone46_has_anom"] == 0),
            ("zone46_anom_days", lambda r: r["zone46_has_anom"] == 1),
            ("nonhead_no_late_days", lambda r: r["day_anom_bucket"] == "no_late"),
            ("nonhead_late_le_1pct_days", lambda r: r["day_anom_bucket"] == "late_le_1pct"),
            ("nonhead_late_gt_1pct_days", lambda r: r["day_anom_bucket"] == "late_gt_1pct"),
        ):
            sub = [r for r in srows if fn(r)]
            day_groups[gname] = dict(
                attribution_only_not_timely_selection=True,
                days=len(sub),
                raw_q3_minus_ends_bp=_series_card(sub, "raw_q3_minus_ends_bp"),
                controlled_2bx_bp=_series_card(sub, "controlled_2bx_bp"),
                controlled_incomp_zero_bp=_series_card(sub, "ctrl_incomp_zero_bp"),
            )

        # Format D4b 2%-5% pool descriptive summary
        tail_tot_slots = d4b_tail_stats[sn]["all_tail"]["slots"]
        d4b_desc = {}
        for gname, st in d4b_tail_stats[sn].items():
            d4b_desc[gname] = dict(
                slots=st["slots"],
                slot_share=0.0 if tail_tot_slots == 0 else float(st["slots"] / tail_tot_slots),
                distinct_stocks=len(st["distinct"]),
                days_present=st["days_present"],
                pooled_mean_bp=None if st["slots"] == 0 else float(st["sum_net_bp"] / st["slots"]),
                no_buy=st["no_buy"],
                carried=st["carried"],
                quote_incomplete=st["quote_incomplete"],
                r_after_0935=st["r_after_0935"],
            )

        slices_out[sn] = dict(
            first=srows[0]["date"],
            last=srows[-1]["date"],
            sessions=len(srows),
            reg_valid_days=int(sum(r["reg_valid"] for r in srows)),
            reg_mean_rank_controls=float(np.mean([r["reg_rank_controls"] for r in srows])),
            reg_mean_df_resid=float(np.mean([r["reg_df_resid"] for r in srows])),
            reg_mean_x_r2_on_controls=float(np.mean([r["reg_x_r2_on_controls"] for r in srows if np.isfinite(r["reg_x_r2_on_controls"])])),
            control_missing_stock_days=ctrl_missing_totals[sn],
            quintiles_bp={f"Q{i}": _series_card(srows, f"q{i}_bp") for i in range(1, 6)},
            primary_controlled_2bx_bp=_series_card(srows, "controlled_2bx_bp", include_months=True),
            uncontrolled_q3_minus_ends_bp=_series_card(srows, "raw_q3_minus_ends_bp", include_months=True),
            uncontrolled_2bx_bp=_series_card(srows, "uncontrolled_2bx_bp"),
            uncontrolled_q3_minus_q1_bp=_series_card(srows, "raw_q3_minus_q1_bp", include_months=True),
            uncontrolled_q3_minus_q5_bp=_series_card(srows, "raw_q3_minus_q5_bp", include_months=True),
            fixed_denom_decomposition=dict(
                controlled_2bx=dict(
                    nobuy_contrib_bp=_series_card(srows, "ctrl_nobuy_contrib_bp"),
                    carried_contrib_bp=_series_card(srows, "ctrl_carried_contrib_bp"),
                    quote_incomplete_contrib_bp=_series_card(srows, "ctrl_incomp_contrib_bp"),
                    r_after_0935_contrib_bp=_series_card(srows, "ctrl_late_contrib_bp"),
                    r_any_anomaly_contrib_bp=_series_card(srows, "ctrl_anom_contrib_bp"),
                    cf_quote_incomplete_zero_bp=_series_card(srows, "ctrl_incomp_zero_bp"),
                    cf_r_after_0935_zero_bp=_series_card(srows, "ctrl_late_zero_bp"),
                    cf_carried_zero_bp=_series_card(srows, "ctrl_carried_zero_bp"),
                ),
                raw_q3_minus_ends=dict(
                    nobuy_contrib_bp=_series_card(srows, "raw_nobuy_contrib_bp"),
                    carried_contrib_bp=_series_card(srows, "raw_carried_contrib_bp"),
                    quote_incomplete_contrib_bp=_series_card(srows, "raw_incomp_contrib_bp"),
                    r_after_0935_contrib_bp=_series_card(srows, "raw_late_contrib_bp"),
                    r_any_anomaly_contrib_bp=_series_card(srows, "raw_anom_contrib_bp"),
                    cf_quote_incomplete_zero_bp=_series_card(srows, "raw_incomp_zero_bp"),
                    cf_r_after_0935_zero_bp=_series_card(srows, "raw_late_zero_bp"),
                    cf_carried_zero_bp=_series_card(srows, "raw_carried_zero_bp"),
                ),
            ),
            whole_day_anomaly_attribution=day_groups,
            d4b_tail_2_5_descriptive=dict(
                descriptive_only_no_reselection=True,
                groups=d4b_desc,
                daily_same_denom_contrib_bp=dict(
                    total_tail=_series_card(srows, "d4b_tail_total_bp"),
                    x_pos_Q3=_series_card(srows, "d4b_tail_q3_contrib_bp"),
                    x_zero_Q24=_series_card(srows, "d4b_tail_q24_contrib_bp"),
                    x_neg_Q15=_series_card(srows, "d4b_tail_q15_contrib_bp"),
                ),
                daily_conditional_mean_bp=dict(
                    x_pos_Q3=_series_card(srows, "d4b_tail_q3_cond_mean_bp"),
                    x_neg_Q15=_series_card(srows, "d4b_tail_q15_cond_mean_bp"),
                    q3_minus_q15=_series_card(srows, "d4b_tail_cond_q3_minus_q15_bp"),
                ),
            ),
        )

    summary = dict(
        schema=FLOWSHAPE_SCHEMA,
        at=_beijing_iso(),
        posthoc_exploratory_diagnostic=True,
        no_training_no_tuning_no_reselection=True,
        r_clock_certified=False,
        live_trading_claim=False,
        primary_regressor="x = +1 (S residual Q3), 0 (Q2/Q4), -1 (Q1/Q5)",
        primary_estimand="2 * beta_x (daily cross-sectional OLS on original net quote bp, pre-09:35 controls)",
        controls_verified_pre_0935=[dict(name=k, definition=v) for k, v in CONTROL_SPECS],
        missing_requested_controls=[],
        control_transform="per-day centered percentile rank u in [-0.5,+0.5], centered u^2, and missingness dummy; missing neutral-filled 0",
        forbidden_controls_excluded="post-09:35 quotes/returns, close state, realized fills strictly excluded",
        v5_anchor_reproduction=v5_anchor,
        slices=slices_out,
    )
    return summary, day_rows


def write_flowshape_csv(path, day_rows):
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


def run_flowshape(work, cache_folder, ordersize_folder, out_folder):
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, _ = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    summary, day_rows = compute_flowshape(
        cache_folder, ordersize_folder, days,
        initial=60, min_n_reg=MIN_N_REG, min_df_reg=MIN_DF_REG,
        strict_flags=True, verify_v5_anchors=True,
    )
    csv_path = out_folder / "flowshape-daily.csv"
    csv_sha = write_flowshape_csv(csv_path, day_rows)
    summary["source_check"] = src_check
    summary["work_pins"] = PINS
    summary["flowshape_daily_csv"] = "flowshape-daily.csv"
    summary["flowshape_daily_csv_sha256"] = csv_sha
    json_path = out_folder / "flowshape-summary.json"
    write(json_path, summary)
    e248 = summary["slices"]["eval_248"]
    print(
        "FLOWSHAPE_COMPLETE",
        json.dumps(dict(
            json_sha256=signed(json_path),
            csv_sha256=csv_sha,
            v5_anchor_248=round(summary["v5_anchor_reproduction"]["eval_248_raw_q3_minus_ends_bp"], 6),
            ctrl_2bx_248=round(e248["primary_controlled_2bx_bp"]["mean"], 4),
            ctrl_2bx_incomp0=round(e248["fixed_denom_decomposition"]["controlled_2bx"]["cf_quote_incomplete_zero_bp"]["mean"], 4),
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
    run_flowshape(args.work, args.cache_folder, args.ordersize_folder, args.out_folder)


if __name__ == "__main__":
    main()
