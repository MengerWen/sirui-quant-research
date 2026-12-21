"""[flowaccount] v7 Part A：纯当日特征 S 残差五分组提取、v6 匿名逐日对拍与无约束尾部报价转移诊断。

严格只读复用已签收 308 日开发缓存（wholewindow out/days + orderflow/days）：
- 零 SQL、零重取、零训练、零调参、零未来信息；
- 纯特征分组函数 assign_s_quintiles_feature_only 严禁接收或访问任何 y、未来价、事后报价/成交/完整标记；
- 按原非头部范围（prior_member & eligible & isfinite(D4b)，去前 2% ceil）以 [1, midrank(D4b), midrank(log1pM), midrank(Icnt)]
  对 midrank(S) 做 OLS 残差并按原同秩 lexsort((stock_id, ex)) + array_split(..., 5) 划分 Q1..Q5；
- 逐日对拍 v6 匿名分组、槽位和报价差，缺失日严格隔离；
- 核对 D4b 2%-5% 尾部 Q1/5 向 Q3 按原等权整额转移（任一组为空不动）的无约束报价诊断（预期 248 日 +3.458324 bp）；
- 时钟仍为事件钟 [09:30,09:35)，迟到暴露（R>=09:35）单列披露，不宣称已核实收；
- 在公司同机输出紧凑签名二进制分组表 flowgroups.bin（仅 panel 整数下标，绝不跨机外传）。
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import struct

import numpy as np

from dev_window_boundary import verify_source_prefix
from dev_window_flowbreadth import (
    MIN_DAYS_HAC,
    MIN_N_CROSS_SECTION,
    hac5_inference,
    midrank,
    partial_midrank_corr_day,
)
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

FLOWGROUPS_SCHEMA = "flowaccount-groups-v7"
FLOWGROUPS_MAGIC = b"FLWG0001"
EXPECTED_QUOTE_TRANSFER_248_BP = 3.458324
BEIJING_TZ = timezone(timedelta(hours=8))

# High-nibble reason codes packed into uint8 = (reason << 4) | quintile
REASON_MAPPED = 0
REASON_NOT_IN_QUOTE_POOL = 1
REASON_IN_QUOTE_HEAD = 2
REASON_MISSING_ORDERSIZE = 3
REASON_OTHER_MISSING_OR_DEGENERATE = 4


def _beijing_iso():
    return datetime.now(BEIJING_TZ).isoformat()


def assign_s_quintiles_feature_only(
    s,
    d4b_score,
    log1p_m,
    icnt,
    stock_ids,
    *,
    min_n=MIN_N_CROSS_SECTION,
):
    """严格纯当日特征（<=09:35）S 中秩 OLS 残差五分组函数。

    严禁接收任何 y、未来价格、事后报价完整/未买/顺延或 R-clock 事后标签！
    仅在特征全有限集合 ok = isfinite(s) & isfinite(d4b) & isfinite(log1p_m) & isfinite(icnt) 上拟合
    midrank(S) ~ [1, midrank(D4b), midrank(log1pM), midrank(Icnt)]，按原 lexsort((stock_id, ex))
    与 np.array_split(order, 5) 划分 Q1..Q5；未入组行返回 0。
    """
    s_arr = np.asarray(s, dtype=np.float64)
    d_arr = np.asarray(d4b_score, dtype=np.float64)
    m_arr = np.asarray(log1p_m, dtype=np.float64)
    c_arr = np.asarray(icnt, dtype=np.float64)
    ids_arr = np.asarray(stock_ids, dtype=np.int64)
    n_total = len(s_arr)
    require(
        len(d_arr) == n_total and len(m_arr) == n_total and len(c_arr) == n_total and len(ids_arr) == n_total,
        "feature_only length mismatch",
    )

    ok = np.isfinite(s_arr) & np.isfinite(d_arr) & np.isfinite(m_arr) & np.isfinite(c_arr)
    n = int(ok.sum())
    q_labels = np.zeros(n_total, dtype=np.uint8)
    if n < min_n:
        return dict(
            valid=False,
            missing_reason=f"insufficient_n<{min_n}",
            valid_n=n,
            valid_mask=ok,
            q_labels=q_labels,
            ex=None,
        )

    rx = midrank(s_arr[ok])
    rs = midrank(d_arr[ok])
    rm = midrank(m_arr[ok])
    rc = midrank(c_arr[ok])

    rx_c = rx - rx.mean()
    nx = float(np.linalg.norm(rx_c))
    if nx <= 1e-12:
        return dict(
            valid=False,
            missing_reason="zero_s_variance",
            valid_n=n,
            valid_mask=ok,
            q_labels=q_labels,
            ex=None,
        )

    Z = np.column_stack([np.ones(n, dtype=np.float64), rs, rm, rc])
    bx, _, _, _ = np.linalg.lstsq(Z, rx, rcond=None)
    ex = rx - Z @ bx
    nex = float(np.linalg.norm(ex))
    if nex <= 1e-10 * max(1.0, nx) or (nex * nex) <= 1e-12 * (nx * nx):
        return dict(
            valid=False,
            missing_reason="zero_s_residual_variance_or_collinear",
            valid_n=n,
            valid_mask=ok,
            q_labels=q_labels,
            ex=None,
        )

    ok_idx = np.flatnonzero(ok)
    order = np.lexsort((ids_arr[ok], ex))
    splits = np.array_split(order, 5)
    for qi, idx in enumerate(splits, 1):
        q_labels[ok_idx[idx]] = qi

    return dict(
        valid=True,
        missing_reason=None,
        valid_n=n,
        valid_mask=ok,
        q_labels=q_labels,
        ex=ex,
    )


def unconstrained_tail_quote_transfer_day(tail_y, tail_q, tail_late=None, tail_incomp=None):
    """单日 D4b 2%-5% 尾部无约束报价转移诊断（原等权整额转移，任一组为空不动）。

    - A: 等权 w_A = 1/width
    - B: 若尾部同时存在 Q1/5 与 Q3，把 Q1/5 原等权份额全部等分给尾部 Q3（w_B 求和仍为 1）；否则不动
    - C: 若尾部同时存在 Q1/5 与 Q3，把 Q1/5 置 0 留现金（报价口径 0 bp，不转给 Q3）；否则不动
    """
    y = np.asarray(tail_y, dtype=np.float64)
    q = np.asarray(tail_q, dtype=np.uint8)
    width = int(len(y))
    require(width > 0 and len(q) == width, "tail arrays")

    is_q15 = (q == 1) | (q == 5)
    is_q3 = q == 3
    is_q24 = (q == 2) | (q == 4)
    is_unmapped = q == 0
    n_q15 = int(is_q15.sum())
    n_q3 = int(is_q3.sum())
    n_q24 = int(is_q24.sum())
    n_unmapped = int(is_unmapped.sum())
    require(n_q15 + n_q3 + n_q24 + n_unmapped == width, "tail partition")

    w_a = np.full(width, 1.0 / width, dtype=np.float64)
    w_b = w_a.copy()
    w_c = w_a.copy()
    active = (n_q15 > 0) and (n_q3 > 0)
    if active:
        transfer_weight = float(n_q15) / float(width)
        w_b[is_q15] = 0.0
        w_b[is_q3] += transfer_weight / float(n_q3)
        w_c[is_q15] = 0.0
    require(abs(float(w_b.sum()) - 1.0) < 1e-12, "B weight conservation")

    ret_a = float(np.dot(w_a, y))
    ret_b = float(np.dot(w_b, y))
    ret_c = float(np.dot(w_c, y))
    diff_ba = float(np.dot(w_b - w_a, y))
    diff_ca = float(np.dot(w_c - w_a, y))

    out = dict(
        width=width,
        n_q15=n_q15,
        n_q3=n_q3,
        n_q24=n_q24,
        n_unmapped=n_unmapped,
        active_day=int(active),
        empty_q15_day=int(n_q15 == 0),
        empty_q3_day=int(n_q3 == 0),
        ret_a_bp=ret_a,
        ret_b_bp=ret_b,
        ret_c_bp=ret_c,
        diff_ba_bp=diff_ba,
        diff_ca_bp=diff_ca,
    )
    if tail_late is not None:
        lv = np.asarray(tail_late, dtype=bool)
        out["late_tail_slots"] = int(lv.sum())
        out["late_q15_slots"] = int((lv & is_q15).sum())
        out["late_q3_slots"] = int((lv & is_q3).sum())
        out["late_unmapped_slots"] = int((lv & is_unmapped).sum())
        out["diff_ba_late_contrib_bp"] = float(np.dot((w_b - w_a)[lv], y[lv]))
        out["diff_ca_late_contrib_bp"] = float(np.dot((w_c - w_a)[lv], y[lv]))
        out["diff_ba_late_zero_bp"] = diff_ba - out["diff_ba_late_contrib_bp"]
    if tail_incomp is not None:
        iv = np.asarray(tail_incomp, dtype=bool)
        out["incomp_tail_slots"] = int(iv.sum())
        out["diff_ba_incomp_contrib_bp"] = float(np.dot((w_b - w_a)[iv], y[iv]))
        out["diff_ba_incomp_zero_bp"] = diff_ba - out["diff_ba_incomp_contrib_bp"]
    return out


def write_flowgroups_bin(path, days, packed_matrix):
    """写出紧凑二进制日×股分组文件：magic FLWG0001 + uint32 ndays + uint32 nsz + 每日(10B date + nszB uint8)."""
    mat = np.asarray(packed_matrix, dtype=np.uint8)
    ndays, nsz = mat.shape
    require(ndays == len(days) and nsz > 0, "flowgroups shape")
    part = path.with_suffix(".tmp")
    with part.open("wb") as f:
        f.write(FLOWGROUPS_MAGIC)
        f.write(struct.pack("<II", ndays, nsz))
        for t, day in enumerate(days):
            bday = day.encode("ascii")
            require(len(bday) == 10, "date width")
            f.write(bday)
            f.write(mat[t].tobytes())
    part.replace(path)
    return signed(path)


def read_flowgroups_bin(path):
    data = path.read_bytes()
    require(len(data) >= 16 and data[:8] == FLOWGROUPS_MAGIC, "flowgroups magic")
    ndays, nsz = struct.unpack_from("<II", data, 8)
    expected_len = 16 + ndays * (10 + nsz)
    require(len(data) == expected_len, "flowgroups exact length")
    days = []
    mat = np.empty((ndays, nsz), dtype=np.uint8)
    off = 16
    for t in range(ndays):
        days.append(data[off:off + 10].decode("ascii"))
        off += 10
        mat[t] = np.frombuffer(data, dtype=np.uint8, count=nsz, offset=off)
        off += nsz
    return days, mat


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


def build_flowaccount_groups(
    cache_folder,
    ordersize_folder,
    days,
    *,
    initial=60,
    strict_flags=True,
    v6_daily_csv=None,
    verify_anchor=False,
):
    """生成全 308 日纯特征分组矩阵、对拍 v6 匿名日表并计算无约束尾部报价转移诊断。"""
    require(len(days) > initial >= 2, "calendar length")
    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    land = labels(cache_folder, days, final=True)
    old_start = len(days) - 60

    # Day 0 has no prior CSI2000 constituent membership -> all REASON_NOT_IN_QUOTE_POOL, q=0
    packed = np.full((len(days), n_codes), np.uint8(REASON_NOT_IN_QUOTE_POOL << 4), dtype=np.uint8)

    v6_ref = {}
    if v6_daily_csv is not None:
        with Path(v6_daily_csv).open("r", encoding="utf8", newline="") as f:
            for r in csv.DictReader(f):
                v6_ref[r["date"]] = r
        require(len(v6_ref) == len(days) - 1, f"v6 daily csv day count {len(v6_ref)} != {len(days) - 1}")

    day_rows = []
    parity_checks = dict(
        days_checked=0,
        feature_only_vs_v5_exact_days=0,
        feature_only_vs_v5_mismatch_days=0,
        feature_only_invalid_days=0,
        v6_csv_checked_days=0,
        v6_csv_max_abs_bp_diff=0.0,
        v6_csv_slot_mismatches=0,
        v6_csv_nonhead_n_mismatches=0,
    )

    for t in range(1, len(days)):
        day = days[t]
        x_day = load_day(cache_folder, day, "features")
        prior = prior_info(cache_folder, days[t - 1])
        os_mat, rinfo = load_ordersize_day_strict_rclock(
            ordersize_folder, day, n_codes, strict_flags=strict_flags
        )
        row = decisions(x_day, prior)
        head = row["head"]
        other = row["other"]
        width = int(row["width"])

        # Mark quote head as REASON_IN_QUOTE_HEAD (q=0)
        packed[t, head] = np.uint8(REASON_IN_QUOTE_HEAD << 4)

        score_other = x_day["score"][other]
        os_other = os_mat[other]
        avail_other = os_other[:, 0] == 1.0
        log1p_m_other = os_other[:, 1]
        icnt_other = os_other[:, 2]
        s_other = np.where(avail_other, os_other[:, 4], np.nan)

        # STRICT FEATURE-ONLY GROUPING (ZERO y / outcomes / post-09:35 inputs!)
        fg = assign_s_quintiles_feature_only(
            s_other, score_other, log1p_m_other, icnt_other, other, min_n=MIN_N_CROSS_SECTION
        )
        q_other = fg["q_labels"]

        # Pack uint8 = (reason << 4) | q for every non-head stock
        for k_idx, stock_id in enumerate(other):
            qv = int(q_other[k_idx])
            if qv > 0:
                packed[t, stock_id] = np.uint8((REASON_MAPPED << 4) | qv)
            elif not avail_other[k_idx]:
                packed[t, stock_id] = np.uint8(REASON_MISSING_ORDERSIZE << 4)
            else:
                packed[t, stock_id] = np.uint8(REASON_OTHER_MISSING_OR_DEGENERATE << 4)

        # Cross-check against v5/v6 (which used y in valid_mask)
        y_other = land["net"][t, other]
        incomp_other = land["incomplete"][t, other]
        r_after_other = rinfo["r_any_after_0935"][other]
        res_v5 = partial_midrank_corr_day(
            s_other, y_other, score_other, log1p_m_other, icnt_other, min_n=MIN_N_CROSS_SECTION
        )
        parity_checks["days_checked"] += 1
        if not fg["valid"]:
            parity_checks["feature_only_invalid_days"] += 1
        else:
            q_v5 = np.zeros(len(other), dtype=np.uint8)
            if res_v5["missing_reason"] is None:
                v5_idx = np.flatnonzero(res_v5["valid_mask"])
                v5_order = np.lexsort((other[v5_idx].astype(np.int64), res_v5["ex"]))
                for qi, idx in enumerate(np.array_split(v5_order, 5), 1):
                    q_v5[v5_idx[idx]] = qi
            if np.array_equal(q_other, q_v5):
                parity_checks["feature_only_vs_v5_exact_days"] += 1
            else:
                parity_checks["feature_only_vs_v5_mismatch_days"] += 1

        # Anonymous quintile means & v6 CSV day-by-day parity check
        q_means = [float(np.mean(y_other[q_other == qi])) if np.any(q_other == qi) else np.nan for qi in range(1, 6)]
        raw_q3_m_ends = float(q_means[2] - 0.5 * (q_means[0] + q_means[4])) if all(np.isfinite(q_means)) else np.nan

        # Unconstrained D4b 2%-5% tail quote transfer diagnostic
        tail_y = y_other[:width]
        tail_q = q_other[:width]
        tail_late = r_after_other[:width]
        tail_incomp = incomp_other[:width]
        qt = unconstrained_tail_quote_transfer_day(tail_y, tail_q, tail_late=tail_late, tail_incomp=tail_incomp)

        if v6_ref:
            rv = v6_ref[day]
            parity_checks["v6_csv_checked_days"] += 1
            if int(rv["nonhead_n"]) != fg["valid_n"]:
                parity_checks["v6_csv_nonhead_n_mismatches"] += 1
            if (
                int(rv["d4b_tail_q3_slots"]) != qt["n_q3"]
                or int(rv["d4b_tail_q24_slots"]) != qt["n_q24"]
                or int(rv["d4b_tail_q15_slots"]) != qt["n_q15"]
                or int(rv["tail_slots"]) != qt["width"]
            ):
                parity_checks["v6_csv_slot_mismatches"] += 1
            for col_name, val in (
                ("q1_bp", q_means[0]),
                ("q2_bp", q_means[1]),
                ("q3_bp", q_means[2]),
                ("q4_bp", q_means[3]),
                ("q5_bp", q_means[4]),
                ("raw_q3_minus_ends_bp", raw_q3_m_ends),
                ("d4b_tail_total_bp", qt["ret_a_bp"]),
            ):
                diff = abs(float(rv[col_name]) - float(val))
                if diff > parity_checks["v6_csv_max_abs_bp_diff"]:
                    parity_checks["v6_csv_max_abs_bp_diff"] = diff

        period = "init_59" if t < initial else ("old_last60" if t >= old_start else "other_188")
        in_eval_248 = int(t >= initial)
        day_rows.append(dict(
            date=day,
            month=day[:7],
            period=period,
            in_eval_248=in_eval_248,
            pool_size=int(len(head) + len(other)),
            head_slots=int(len(head)),
            nonhead_total=int(len(other)),
            nonhead_mapped=int(fg["valid_n"]),
            nonhead_unmapped=int(len(other) - fg["valid_n"]),
            nonhead_missing_ordersize=int((~avail_other).sum()),
            group_valid=int(fg["valid"]),
            raw_q3_minus_ends_bp=raw_q3_m_ends,
            **qt,
        ))

    if v6_ref:
        require(parity_checks["v6_csv_slot_mismatches"] == 0, f"v6 slot mismatch: {parity_checks}")
        require(parity_checks["v6_csv_nonhead_n_mismatches"] == 0, f"v6 nonhead_n mismatch: {parity_checks}")
        require(parity_checks["v6_csv_max_abs_bp_diff"] < 1e-9, f"v6 bp diff: {parity_checks}")

    rows_by_slice = {
        "all_307": day_rows,
        "init_59": [r for r in day_rows if r["period"] == "init_59"],
        "eval_248": [r for r in day_rows if r["in_eval_248"] == 1],
        "other_188": [r for r in day_rows if r["period"] == "other_188"],
        "old_last60": [r for r in day_rows if r["period"] == "old_last60"],
    }

    anchor_248 = float(np.mean([r["diff_ba_bp"] for r in rows_by_slice["eval_248"]]))
    if verify_anchor:
        require(
            abs(anchor_248 - EXPECTED_QUOTE_TRANSFER_248_BP) < 1e-4,
            f"Unconstrained quote transfer 248d anchor mismatch: got {anchor_248:.6f}, expected {EXPECTED_QUOTE_TRANSFER_248_BP:.6f}",
        )

    slices_out = {}
    for sn, srows in rows_by_slice.items():
        if not srows:
            slices_out[sn] = None
            continue
        slices_out[sn] = dict(
            first=srows[0]["date"],
            last=srows[-1]["date"],
            sessions=len(srows),
            active_transfer_days=int(sum(r["active_day"] for r in srows)),
            empty_q15_days=int(sum(r["empty_q15_day"] for r in srows)),
            empty_q3_days=int(sum(r["empty_q3_day"] for r in srows)),
            tail_slots_total=int(sum(r["width"] for r in srows)),
            tail_q15_slots=int(sum(r["n_q15"] for r in srows)),
            tail_q3_slots=int(sum(r["n_q3"] for r in srows)),
            tail_q24_slots=int(sum(r["n_q24"] for r in srows)),
            tail_unmapped_slots=int(sum(r["n_unmapped"] for r in srows)),
            nonhead_missing_ordersize_slots=int(sum(r["nonhead_missing_ordersize"] for r in srows)),
            late_tail_slots=int(sum(r["late_tail_slots"] for r in srows)),
            late_q15_slots=int(sum(r["late_q15_slots"] for r in srows)),
            late_q3_slots=int(sum(r["late_q3_slots"] for r in srows)),
            late_unmapped_slots=int(sum(r["late_unmapped_slots"] for r in srows)),
            incomp_tail_slots=int(sum(r["incomp_tail_slots"] for r in srows)),
            ret_a_bp=_series_card(srows, "ret_a_bp"),
            ret_b_bp=_series_card(srows, "ret_b_bp"),
            ret_c_bp=_series_card(srows, "ret_c_bp"),
            diff_ba_bp=_series_card(srows, "diff_ba_bp", include_months=True),
            diff_ca_bp=_series_card(srows, "diff_ca_bp", include_months=True),
            diff_ba_late_contrib_bp=_series_card(srows, "diff_ba_late_contrib_bp"),
            diff_ba_late_zero_bp=_series_card(srows, "diff_ba_late_zero_bp"),
            diff_ba_incomp_contrib_bp=_series_card(srows, "diff_ba_incomp_contrib_bp"),
            diff_ba_incomp_zero_bp=_series_card(srows, "diff_ba_incomp_zero_bp"),
            raw_q3_minus_ends_bp=_series_card(srows, "raw_q3_minus_ends_bp"),
        )

    summary = dict(
        schema=FLOWGROUPS_SCHEMA,
        at=_beijing_iso(),
        feature_only_grouping_verified=True,
        y_excluded_from_pool_and_grouping=True,
        clock_basis="event_clock_[09:30,09:35)_only",
        r_clock_certified=False,
        live_trading_claim=False,
        parity_checks=parity_checks,
        unconstrained_quote_transfer_anchor_248_bp=anchor_248,
        expected_anchor_248_bp=EXPECTED_QUOTE_TRANSFER_248_BP,
        anchor_verified=bool(abs(anchor_248 - EXPECTED_QUOTE_TRANSFER_248_BP) < 1e-4),
        slices=slices_out,
    )
    return packed, summary, day_rows


def write_quote_transfer_csv(path, day_rows):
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


def run_flowaccount_groups(work, cache_folder, ordersize_folder, out_folder, *, v6_daily_csv=None):
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, codes = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    packed, summary, day_rows = build_flowaccount_groups(
        cache_folder,
        ordersize_folder,
        days,
        initial=60,
        strict_flags=True,
        v6_daily_csv=v6_daily_csv,
        verify_anchor=True,
    )
    bin_path = out_folder / "flowgroups.bin"
    bin_sha = write_flowgroups_bin(bin_path, days, packed)
    # Round-trip read-back verification
    r_days, r_mat = read_flowgroups_bin(bin_path)
    require(r_days == days and np.array_equal(r_mat, packed), "flowgroups round-trip check")

    csv_path = out_folder / "quote-transfer-daily.csv"
    csv_sha = write_quote_transfer_csv(csv_path, day_rows)
    summary["source_check"] = src_check
    summary["work_pins"] = PINS
    summary["flowgroups_bin"] = dict(
        filename="flowgroups.bin",
        sha256=bin_sha,
        ndays=len(days),
        nsz=len(codes),
        bytes=int(bin_path.stat().st_size),
        local_transfer_forbidden=True,
    )
    summary["quote_transfer_daily_csv"] = "quote-transfer-daily.csv"
    summary["quote_transfer_daily_csv_sha256"] = csv_sha
    json_path = out_folder / "quote-transfer-check.json"
    write(json_path, summary)
    print(
        "FLOWACCOUNT_GROUPS_COMPLETE",
        json.dumps(dict(
            bin_sha256=bin_sha,
            json_sha256=signed(json_path),
            csv_sha256=csv_sha,
            anchor_248_bp=round(summary["unconstrained_quote_transfer_anchor_248_bp"], 6),
            parity_exact_days=summary["parity_checks"]["feature_only_vs_v5_exact_days"],
            v6_max_bp_diff=summary["parity_checks"]["v6_csv_max_abs_bp_diff"],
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
    parser.add_argument("--v6-daily-csv", type=Path, default=None)
    args = parser.parse_args(argv)
    run_flowaccount_groups(
        args.work, args.cache_folder, args.ordersize_folder, args.out_folder,
        v6_daily_csv=args.v6_daily_csv,
    )


if __name__ == "__main__":
    main()
