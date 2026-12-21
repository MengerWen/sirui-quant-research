"""[orderflow] v4 只读附加归因诊断：4%-6% 整区接收时钟暴露、换入换出双向拆解与 13 折训练期暴露。

严格只读复用已签收 308 日特征缓存（out/days）、308 日不可逆原语面板（orderflow/days）与冻结 13 折预测：
- 零 SQL、零重取、不改动任何原条件/时点/模型/选股/原基线分母与签名；
- 缺 R-clock 标志严禁静默补 0（strict 模式报错，diag 模式显式标 flag_unknown 并排除出洁净日）；
- 区分无成交（valid_legs==0）、有成交但 M<2（avail==0）、缺实收标志（flag_unknown）；
- 所有标记仅描述深市订单规模原语（l2.trade [09:30,09:35)），不证明其他输入时钟；
- 不得称为及时重排、核证实收或可执行策略。
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from dev_window_boundary import boundary_cuts, verify_source_prefix
from dev_window_inputs import axes, require, signed, write
from dev_window_ordersize import (
    ORDERSIZE_ALL_ARMS,
    ORDERSIZE_FEATURE_NAMES,
    PRIMITIVE_SCHEMA,
    decisions_with_ordersize,
    fit_ordersize,
    select_ordersize_boundary,
)
from dev_window_value import (
    labels,
    load_day,
    prior_info,
    selftest as base_selftest,
    summarize,
)

DIAG_SCHEMA = "orderflow-rclock-diag-v4"
DIAG_PAIRS = ("V-K", "V-D4b", "K-B_loc")
ALL_REF_PAIRS = ("V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b")
REQUIRED_RCLOCK_KEYS = (
    "valid_legs",
    "r_any_after_0935",
    "r_any_missing",
    "r_any_before_e",
    "r_any_anomaly",
    "r_all_clean",
)
MIN_DAYS_FOR_HAC_INFERENCE = 15
BEIJING_TZ = timezone(timedelta(hours=8))


def _beijing_iso():
    return datetime.now(BEIJING_TZ).isoformat()


def load_ordersize_day_strict_rclock(ordersize_folder, day, n_codes, *, strict_flags=True):
    """严格读取单日签收原语面板及 R-clock 标志；缺标志时报错或显式标 flag_unknown，严禁静默补 0。"""
    path = ordersize_folder / "days" / f"{day}.ordersize.npz"
    rec_path = ordersize_folder / "days" / f"{day}.ordersize.receipt.json"
    rec = json.loads(rec_path.read_bytes())
    require(
        rec.get("schema") == PRIMITIVE_SCHEMA and rec["day"] == day and signed(path) == rec["sha256"],
        f"signed ordersize day {day}",
    )
    with np.load(path, allow_pickle=False) as d:
        mat = np.column_stack([d[k] for k in ORDERSIZE_FEATURE_NAMES]).astype(np.float64)
        require(mat.shape == (n_codes, 5) and not np.isinf(mat).any(), f"ordersize shape {day}")
        missing_keys = [k for k in REQUIRED_RCLOCK_KEYS if k not in d.files]
        if missing_keys:
            if strict_flags:
                raise ValueError(f"missing R-clock flag arrays on {day}: {missing_keys}")
            # Fail-closed unknown marking: NEVER silently fill 0/False as clean!
            unknown = np.ones(n_codes, dtype=bool)
            zero_b = np.zeros(n_codes, dtype=bool)
            valid_legs = np.full(n_codes, -1, dtype=np.int32)
            rinfo = dict(
                flags_present=False,
                missing_keys=missing_keys,
                valid_legs=valid_legs,
                no_trade=zero_b.copy(),
                flag_unknown=unknown,
                r_any_after_0935=zero_b.copy(),
                r_any_missing=zero_b.copy(),
                r_any_before_e=zero_b.copy(),
                r_any_anomaly=zero_b.copy(),
                r_all_clean=zero_b.copy(),
                r_clean_proven=zero_b.copy(),
            )
            return mat, rinfo

        valid_legs = np.asarray(d["valid_legs"], dtype=np.int32)
        after_0935 = np.asarray(d["r_any_after_0935"], dtype=bool)
        missing_r = np.asarray(d["r_any_missing"], dtype=bool)
        before_e = np.asarray(d["r_any_before_e"], dtype=bool)
        any_anom = np.asarray(d["r_any_anomaly"], dtype=bool)
        all_clean = np.asarray(d["r_all_clean"], dtype=bool)
        for name, arr in (
            ("valid_legs", valid_legs),
            ("r_any_after_0935", after_0935),
            ("r_any_missing", missing_r),
            ("r_any_before_e", before_e),
            ("r_any_anomaly", any_anom),
            ("r_all_clean", all_clean),
        ):
            require(arr.shape == (n_codes,), f"{name} shape mismatch on {day}")

        union_anom = after_0935 | missing_r | before_e
        require(np.array_equal(any_anom, union_anom), f"r_any_anomaly union mismatch on {day}")
        no_trade = valid_legs <= 0
        # Consistent clean check: must have >=1 trade leg and zero anomalies
        expected_clean = (~no_trade) & (~union_anom)
        require(np.array_equal(all_clean, expected_clean), f"r_all_clean consistency mismatch on {day}")
        flag_unknown = np.zeros(n_codes, dtype=bool)
        rinfo = dict(
            flags_present=True,
            missing_keys=[],
            valid_legs=valid_legs,
            no_trade=no_trade,
            flag_unknown=flag_unknown,
            r_any_after_0935=after_0935,
            r_any_missing=missing_r,
            r_any_before_e=before_e,
            r_any_anomaly=union_anom,
            r_all_clean=all_clean,
            r_clean_proven=expected_clean,
        )
        return mat, rinfo


def _safe_hac_summary(values, *, min_days=MIN_DAYS_FOR_HAC_INFERENCE):
    arr = np.asarray(values, dtype=np.float64)
    n = int(len(arr))
    if n == 0:
        return dict(
            days=0,
            mean_bp=None,
            hac95_bp=None,
            positive_days=0,
            inference_skipped=True,
            inference_note="zero_days",
        )
    mean_bp = float(arr.mean())
    pos = int(np.sum(arr > 0.0))
    if n < min_days:
        return dict(
            days=n,
            mean_bp=mean_bp,
            hac95_bp=None,
            positive_days=pos,
            inference_skipped=True,
            inference_note=f"days<{min_days}_no_hac_inference",
        )
    s = summarize(arr)
    return dict(
        days=n,
        mean_bp=float(s["mean_bp"]),
        hac95_bp=[float(s["hac95_bp"][0]), float(s["hac95_bp"][1])],
        positive_days=int(s["positive_days"]),
        inference_skipped=False,
        inference_note=None,
    )


def _summarize_bucket(day_rows, mask_fn, label):
    sub = [r for r in day_rows if mask_fn(r)]
    n = len(sub)
    out = dict(
        bucket=label,
        days=n,
        tail_slots=int(sum(r["tail_slots"] for r in sub)),
        zone_candidates=int(sum(r["zone_candidates"] for r in sub)),
        zone_fillable=int(sum(r["zone_fillable"] for r in sub)),
        zone_ordersize_avail=int(sum(r["zone_ordersize_avail"] for r in sub)),
        zone_ordersize_unavail=int(sum(r["zone_ordersize_unavail"] for r in sub)),
        zone_no_trade=int(sum(r["zone_no_trade"] for r in sub)),
        zone_has_trade_unavail=int(sum(r["zone_has_trade_unavail"] for r in sub)),
        zone_r_after_0935=int(sum(r["zone_r_after_0935"] for r in sub)),
        zone_r_missing=int(sum(r["zone_r_missing"] for r in sub)),
        zone_r_before_e=int(sum(r["zone_r_before_e"] for r in sub)),
        zone_r_any_anomaly=int(sum(r["zone_r_any_anomaly"] for r in sub)),
        zone_r_flag_unknown=int(sum(r["zone_r_flag_unknown"] for r in sub)),
        pairs={},
    )
    for pair in ALL_REF_PAIRS:
        diffs = [r[f"diff_{pair}_bp"] for r in sub]
        stat = _safe_hac_summary(diffs)
        if pair in DIAG_PAIRS:
            stat["changed_slots"] = int(sum(r[f"{pair}_changed_slots"] for r in sub))
            stat["zero_replacement_days"] = int(sum(1 for r in sub if r[f"{pair}_changed_slots"] == 0))
            stat["no_buy_in_slots"] = int(sum(r[f"{pair}_no_buy_in"] for r in sub))
            stat["no_buy_out_slots"] = int(sum(r[f"{pair}_no_buy_out"] for r in sub))
            stat["carried_in_slots"] = int(sum(r[f"{pair}_carried_in"] for r in sub))
            stat["carried_out_slots"] = int(sum(r[f"{pair}_carried_out"] for r in sub))
        out["pairs"][pair] = stat
    return out


def compute_rclock_diagnostics(
    cache_folder,
    ordersize_folder,
    days,
    *,
    initial=60,
    step=20,
    strict_flags=True,
    ref_comparison=None,
):
    """只读复算冻结 13 折 248 日预测并输出整区 R-clock 暴露、双向换仓拆解与训练期暴露。"""
    require(len(days) > initial >= 2 and step >= 1, "expanding schedule")
    cuts = tuple(range(initial, len(days), step))
    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    land_final = labels(cache_folder, days, final=True)
    old_start = len(days) - 60

    frame = {}
    os_cache = {}
    rinfo_cache = {}
    day_rows = []
    fold_reports = []

    def _ensure_day(i):
        if i not in frame:
            os_mat, rinfo = load_ordersize_day_strict_rclock(
                ordersize_folder, days[i], n_codes, strict_flags=strict_flags
            )
            os_cache[i] = os_mat
            rinfo_cache[i] = rinfo
            rflags_for_dec = {
                k: rinfo[k]
                for k in ("r_any_anomaly", "r_any_missing", "r_any_before_e", "r_any_after_0935", "r_all_clean")
            }
            frame[i] = decisions_with_ordersize(
                load_day(cache_folder, days[i], "features"),
                prior_info(cache_folder, days[i - 1]),
                os_mat,
                rflags_for_dec,
            )

    for fold_id, start in enumerate(cuts):
        stop = min(start + step, len(days))
        for i in range(1, start):
            _ensure_day(i)

        land_tr = labels(cache_folder, days[:start], final=False)
        xx, yy = [], []
        tr_mature_rows = 0
        tr_avail = 0
        tr_unavail = 0
        tr_no_trade = 0
        tr_has_trade_unavail = 0
        tr_flag_unknown = 0
        tr_after_0935 = 0
        tr_missing = 0
        tr_before_e = 0
        tr_any_anom = 0
        tr_clean_proven = 0
        tr_days_any_late = 0
        tr_days_late_gt_1pct = 0
        tr_days_any_anom = 0
        tr_days_flag_unknown = 0

        for i in range(1, start):
            ids = frame[i]["other"]
            ok = land_tr["matured"][i, ids] < start
            realized = land_tr["net"][i, ids[ok]]
            require(len(realized) > 0, "mature risk set")
            xx.append(frame[i]["x"][ok])
            yy.append(realized - realized.mean())

            m_ids = ids[ok]
            n_m = int(len(m_ids))
            tr_mature_rows += n_m
            os_i = os_cache[i]
            ri = rinfo_cache[i]
            av = os_i[m_ids, 0] == 1.0
            nt = ri["no_trade"][m_ids]
            fu = ri["flag_unknown"][m_ids]
            la = ri["r_any_after_0935"][m_ids]
            mi = ri["r_any_missing"][m_ids]
            be = ri["r_any_before_e"][m_ids]
            an = ri["r_any_anomaly"][m_ids]
            cl = ri["r_clean_proven"][m_ids]
            tr_avail += int(av.sum())
            tr_unavail += int((~av).sum())
            tr_no_trade += int(nt.sum())
            tr_has_trade_unavail += int(((~av) & (~nt) & (~fu)).sum())
            tr_flag_unknown += int(fu.sum())
            tr_after_0935 += int(la.sum())
            tr_missing += int(mi.sum())
            tr_before_e += int(be.sum())
            tr_any_anom += int(an.sum())
            tr_clean_proven += int(cl.sum())
            if la.any():
                tr_days_any_late += 1
            if n_m > 0 and (float(la.sum()) / n_m) > 0.01:
                tr_days_late_gt_1pct += 1
            if (an | fu | nt).any():
                tr_days_any_anom += 1
            if fu.any():
                tr_days_flag_unknown += 1

        models = fit_ordersize(np.vstack(xx), np.concatenate(yy))
        means, scale, weights = models
        fit_sha = sha256(
            np.concatenate([means, scale, *(weights[a] for a in ("B_loc", "K", "V", "C_loc"))]).tobytes()
        ).hexdigest()

        sig_all = sha256()
        fold_eval_zone_clean = 0
        fold_eval_zone_late = 0
        fold_eval_zone_affected = 0

        for t in range(start, stop):
            _ensure_day(t)
            row = frame[t]
            picks, geom = select_ordersize_boundary(row, models)
            for idx in (row["head"], *(row["other"][picks[k]] for k in ORDERSIZE_ALL_ARMS)):
                sig_all.update(np.asarray(idx, dtype="<i4").tobytes())

            # Full 4%-6% (ceil) boundary candidate zone (INCLUDING unselected!)
            pool_size = len(row["head"]) + len(row["other"])
            k2, k4, k5, k6 = boundary_cuts(pool_size)
            zone_local = np.arange(k4 - k2, k6 - k2, dtype=int)
            zone_codes = row["other"][zone_local]
            n_zone = int(len(zone_codes))
            require(n_zone == k6 - k4 and geom["boundary_candidates"] == n_zone, "zone size match")
            width = int(k5 - k2)
            require(width == geom["tail_slots"], "tail slots match")

            os_t = os_cache[t]
            ri_t = rinfo_cache[t]
            z_avail = os_t[zone_codes, 0] == 1.0
            z_no_trade = ri_t["no_trade"][zone_codes]
            z_flag_unk = ri_t["flag_unknown"][zone_codes]
            z_has_trade_unavail = (~z_avail) & (~z_no_trade) & (~z_flag_unk)
            z_after = ri_t["r_any_after_0935"][zone_codes]
            z_miss = ri_t["r_any_missing"][zone_codes]
            z_bef = ri_t["r_any_before_e"][zone_codes]
            z_anom = ri_t["r_any_anomaly"][zone_codes]
            z_clean = ri_t["r_clean_proven"][zone_codes]

            c_avail = int(z_avail.sum())
            c_unavail = int((~z_avail).sum())
            c_no_trade = int(z_no_trade.sum())
            c_ht_unavail = int(z_has_trade_unavail.sum())
            c_flag_unk = int(z_flag_unk.sum())
            c_after = int(z_after.sum())
            c_miss = int(z_miss.sum())
            c_bef = int(z_bef.sum())
            c_anom = int(z_anom.sum())
            c_clean = int(z_clean.sum())

            # Mutual consistency checks on zone
            require(c_avail + c_unavail == n_zone, "zone avail sum")
            require(c_clean + c_anom + c_no_trade + c_flag_unk == n_zone, "zone rclock partition")

            zone_no_late_proven = bool(c_after == 0 and c_flag_unk == 0 and c_no_trade == 0)
            zone_clean_complete = bool(
                c_anom == 0 and c_flag_unk == 0 and c_no_trade == 0 and c_avail == n_zone
            )
            zone_zero_avail = bool(c_avail == 0)
            zone_has_late = bool(c_after > 0)
            zone_affected_any_anom = bool(c_anom > 0 or c_flag_unk > 0 or c_no_trade > 0)

            if zone_clean_complete:
                fold_eval_zone_clean += 1
            if zone_has_late:
                fold_eval_zone_late += 1
            if zone_affected_any_anom:
                fold_eval_zone_affected += 1

            # Selected masks over full code axis for exact pairing
            net_t = land_final["net"][t]
            no_buy_t = ~land_final["bought"][t]
            carried_t = land_final["carried"][t]
            sel_codes = {arm: np.zeros(n_codes, dtype=bool) for arm in ORDERSIZE_ALL_ARMS}
            for arm in ORDERSIZE_ALL_ARMS:
                sel_codes[arm][row["other"][picks[arm]]] = True

            # Stock-level masks for two-sided decomposition
            s_late = ri_t["r_any_after_0935"]
            s_unk = ri_t["flag_unknown"]
            s_nonlate = (~s_late) & (~s_unk)
            s_anom_ext = ri_t["r_any_anomaly"] | ri_t["flag_unknown"] | ri_t["no_trade"]
            s_clean_ext = ri_t["r_clean_proven"]
            require(np.array_equal(s_anom_ext | s_clean_ext, np.ones(n_codes, dtype=bool)), "stock anom partition")
            require(not (s_anom_ext & s_clean_ext).any(), "stock anom disjoint")

            rec_day = dict(
                date=days[t],
                month=days[t][:7],
                fold=fold_id,
                subperiod="old_last60" if t >= old_start else "other_188",
                pool=pool_size,
                head_slots=int(k2),
                tail_slots=width,
                zone_candidates=n_zone,
                zone_fillable=int(k5 - k4),
                zone_ordersize_avail=c_avail,
                zone_ordersize_unavail=c_unavail,
                zone_no_trade=c_no_trade,
                zone_has_trade_unavail=c_ht_unavail,
                zone_r_after_0935=c_after,
                zone_r_missing=c_miss,
                zone_r_before_e=c_bef,
                zone_r_any_anomaly=c_anom,
                zone_r_flag_unknown=c_flag_unk,
                zone_r_clean_proven=c_clean,
                zone_no_late_proven=int(zone_no_late_proven),
                zone_clean_complete_evidence=int(zone_clean_complete),
                zone_zero_avail=int(zone_zero_avail),
                zone_has_late=int(zone_has_late),
                zone_affected_any_anom=int(zone_affected_any_anom),
            )

            for pair in ALL_REF_PAIRS:
                left, right = pair.split("-")
                add = sel_codes[left] & (~sel_codes[right])
                rem = sel_codes[right] & (~sel_codes[left])
                require(int(add.sum()) == int(rem.sum()), f"matched swap count {pair} {days[t]}")
                diff_bp = float((np.where(add, net_t, 0.0).sum() - np.where(rem, net_t, 0.0).sum()) / width)
                rec_day[f"diff_{pair}_bp"] = diff_bp

                if pair in DIAG_PAIRS:
                    chg = int(add.sum())
                    in_late = add & s_late
                    in_nonlate = add & s_nonlate
                    in_unk = add & s_unk
                    out_late = rem & s_late
                    out_nonlate = rem & s_nonlate
                    out_unk = rem & s_unk

                    in_late_bp = float(np.where(in_late, net_t, 0.0).sum() / width)
                    in_nonlate_bp = float(np.where(in_nonlate, net_t, 0.0).sum() / width)
                    in_unk_bp = float(np.where(in_unk, net_t, 0.0).sum() / width)
                    out_late_bp = float(-np.where(out_late, net_t, 0.0).sum() / width)
                    out_nonlate_bp = float(-np.where(out_nonlate, net_t, 0.0).sum() / width)
                    out_unk_bp = float(-np.where(out_unk, net_t, 0.0).sum() / width)
                    recon_late = in_late_bp + in_nonlate_bp + in_unk_bp + out_late_bp + out_nonlate_bp + out_unk_bp
                    require(abs(recon_late - diff_bp) < 1e-11, f"late two-sided recon {pair} {days[t]}")

                    in_anom = add & s_anom_ext
                    in_cln = add & s_clean_ext
                    out_anom = rem & s_anom_ext
                    out_cln = rem & s_clean_ext
                    in_anom_bp = float(np.where(in_anom, net_t, 0.0).sum() / width)
                    in_cln_bp = float(np.where(in_cln, net_t, 0.0).sum() / width)
                    out_anom_bp = float(-np.where(out_anom, net_t, 0.0).sum() / width)
                    out_cln_bp = float(-np.where(out_cln, net_t, 0.0).sum() / width)
                    recon_anom = in_anom_bp + in_cln_bp + out_anom_bp + out_cln_bp
                    require(abs(recon_anom - diff_bp) < 1e-11, f"anom two-sided recon {pair} {days[t]}")

                    endpoints_no_late = int(in_late.sum()) == 0 and int(out_late.sum()) == 0 and int(in_unk.sum()) == 0 and int(out_unk.sum()) == 0
                    endpoints_no_anom = int(in_anom.sum()) == 0 and int(out_anom.sum()) == 0

                    rec_day.update({
                        f"{pair}_changed_slots": chg,
                        f"{pair}_no_buy_in": int((add & no_buy_t).sum()),
                        f"{pair}_no_buy_out": int((rem & no_buy_t).sum()),
                        f"{pair}_carried_in": int((add & carried_t).sum()),
                        f"{pair}_carried_out": int((rem & carried_t).sum()),
                        f"{pair}_in_late_slots": int(in_late.sum()),
                        f"{pair}_in_late_bp": in_late_bp,
                        f"{pair}_in_nonlate_slots": int(in_nonlate.sum()),
                        f"{pair}_in_nonlate_bp": in_nonlate_bp,
                        f"{pair}_in_unk_slots": int(in_unk.sum()),
                        f"{pair}_in_unk_bp": in_unk_bp,
                        f"{pair}_out_late_slots": int(out_late.sum()),
                        f"{pair}_out_late_bp": out_late_bp,
                        f"{pair}_out_nonlate_slots": int(out_nonlate.sum()),
                        f"{pair}_out_nonlate_bp": out_nonlate_bp,
                        f"{pair}_out_unk_slots": int(out_unk.sum()),
                        f"{pair}_out_unk_bp": out_unk_bp,
                        f"{pair}_in_anom_slots": int(in_anom.sum()),
                        f"{pair}_in_anom_bp": in_anom_bp,
                        f"{pair}_in_clean_slots": int(in_cln.sum()),
                        f"{pair}_in_clean_bp": in_cln_bp,
                        f"{pair}_out_anom_slots": int(out_anom.sum()),
                        f"{pair}_out_anom_bp": out_anom_bp,
                        f"{pair}_out_clean_slots": int(out_cln.sum()),
                        f"{pair}_out_clean_bp": out_cln_bp,
                        f"{pair}_zone_late_endpoints_clean": int(zone_has_late and endpoints_no_late),
                        f"{pair}_zone_anom_endpoints_clean": int(zone_affected_any_anom and endpoints_no_anom),
                    })
            day_rows.append(rec_day)

        pred_sha = sig_all.hexdigest()
        if ref_comparison is not None:
            ref_fold = ref_comparison["folds"][fold_id]
            require(
                ref_fold["fit_sha256"] == fit_sha and ref_fold["prediction_sha256"] == pred_sha,
                f"frozen prediction/fit SHA drift on fold {fold_id}",
            )

        fold_reports.append(dict(
            fold=fold_id,
            training_first=days[1],
            training_through=days[start - 1],
            training_days=start - 1,
            training_days_with_any_late=tr_days_any_late,
            training_days_with_late_gt_1pct=tr_days_late_gt_1pct,
            training_days_with_any_anom_or_unproven=tr_days_any_anom,
            training_days_with_flag_unknown=tr_days_flag_unknown,
            training_mature_rows=tr_mature_rows,
            training_mature_ordersize_avail=tr_avail,
            training_mature_ordersize_unavail=tr_unavail,
            training_mature_no_trade=tr_no_trade,
            training_mature_has_trade_unavail=tr_has_trade_unavail,
            training_mature_flag_unknown=tr_flag_unknown,
            training_mature_r_after_0935=tr_after_0935,
            training_mature_r_after_0935_share=float(tr_after_0935 / tr_mature_rows),
            training_mature_r_missing=tr_missing,
            training_mature_r_before_e=tr_before_e,
            training_mature_r_any_anomaly=tr_any_anom,
            training_mature_r_any_anomaly_share=float(tr_any_anom / tr_mature_rows),
            training_mature_r_clean_proven=tr_clean_proven,
            training_mature_r_clean_proven_share=float(tr_clean_proven / tr_mature_rows),
            eval_start=days[start],
            eval_end=days[stop - 1],
            eval_days=stop - start,
            eval_zone_clean_complete_days=fold_eval_zone_clean,
            eval_zone_has_late_days=fold_eval_zone_late,
            eval_zone_affected_any_anom_days=fold_eval_zone_affected,
            fit_sha256=fit_sha,
            prediction_sha256=pred_sha,
        ))

    # Build day-bucket summaries over full eval_248 and subperiods
    def _build_slice_report(rows_slice, slice_name):
        buckets = dict(
            all_days=_summarize_bucket(rows_slice, lambda r: True, "all_days"),
            zone_no_late_proven=_summarize_bucket(rows_slice, lambda r: r["zone_no_late_proven"] == 1, "zone_no_late_proven"),
            zone_clean_complete_evidence=_summarize_bucket(rows_slice, lambda r: r["zone_clean_complete_evidence"] == 1, "zone_clean_complete_evidence"),
            zone_zero_avail=_summarize_bucket(rows_slice, lambda r: r["zone_zero_avail"] == 1, "zone_zero_avail"),
            zone_has_late=_summarize_bucket(rows_slice, lambda r: r["zone_has_late"] == 1, "zone_has_late"),
            zone_affected_any_anom=_summarize_bucket(rows_slice, lambda r: r["zone_affected_any_anom"] == 1, "zone_affected_any_anom"),
        )
        pair_details = {}
        whole_day_zero_sensitivity = {}
        n_s = len(rows_slice)
        for pair in DIAG_PAIRS:
            zl_ec_all = [r for r in rows_slice if r[f"{pair}_zone_late_endpoints_clean"] == 1]
            zl_ec_chg = [r for r in zl_ec_all if r[f"{pair}_changed_slots"] > 0]
            za_ec_all = [r for r in rows_slice if r[f"{pair}_zone_anom_endpoints_clean"] == 1]
            za_ec_chg = [r for r in za_ec_all if r[f"{pair}_changed_slots"] > 0]

            # Aggregate two-sided sums & daily mean contributions (original 2%-5% denom)
            two_sided = dict(
                total_mean_bp=float(np.mean([r[f"diff_{pair}_bp"] for r in rows_slice])),
                late_split=dict(
                    in_late_slots=int(sum(r[f"{pair}_in_late_slots"] for r in rows_slice)),
                    in_late_mean_bp=float(np.mean([r[f"{pair}_in_late_bp"] for r in rows_slice])),
                    in_nonlate_slots=int(sum(r[f"{pair}_in_nonlate_slots"] for r in rows_slice)),
                    in_nonlate_mean_bp=float(np.mean([r[f"{pair}_in_nonlate_bp"] for r in rows_slice])),
                    in_unk_slots=int(sum(r[f"{pair}_in_unk_slots"] for r in rows_slice)),
                    in_unk_mean_bp=float(np.mean([r[f"{pair}_in_unk_bp"] for r in rows_slice])),
                    out_late_slots=int(sum(r[f"{pair}_out_late_slots"] for r in rows_slice)),
                    out_late_mean_bp=float(np.mean([r[f"{pair}_out_late_bp"] for r in rows_slice])),
                    out_nonlate_slots=int(sum(r[f"{pair}_out_nonlate_slots"] for r in rows_slice)),
                    out_nonlate_mean_bp=float(np.mean([r[f"{pair}_out_nonlate_bp"] for r in rows_slice])),
                    out_unk_slots=int(sum(r[f"{pair}_out_unk_slots"] for r in rows_slice)),
                    out_unk_mean_bp=float(np.mean([r[f"{pair}_out_unk_bp"] for r in rows_slice])),
                ),
                anom_split=dict(
                    in_anom_slots=int(sum(r[f"{pair}_in_anom_slots"] for r in rows_slice)),
                    in_anom_mean_bp=float(np.mean([r[f"{pair}_in_anom_bp"] for r in rows_slice])),
                    in_clean_slots=int(sum(r[f"{pair}_in_clean_slots"] for r in rows_slice)),
                    in_clean_mean_bp=float(np.mean([r[f"{pair}_in_clean_bp"] for r in rows_slice])),
                    out_anom_slots=int(sum(r[f"{pair}_out_anom_slots"] for r in rows_slice)),
                    out_anom_mean_bp=float(np.mean([r[f"{pair}_out_anom_bp"] for r in rows_slice])),
                    out_clean_slots=int(sum(r[f"{pair}_out_clean_slots"] for r in rows_slice)),
                    out_clean_mean_bp=float(np.mean([r[f"{pair}_out_clean_bp"] for r in rows_slice])),
                ),
            )
            ls = two_sided["late_split"]
            recon_l = (ls["in_late_mean_bp"] + ls["in_nonlate_mean_bp"] + ls["in_unk_mean_bp"]
                       + ls["out_late_mean_bp"] + ls["out_nonlate_mean_bp"] + ls["out_unk_mean_bp"])
            require(abs(recon_l - two_sided["total_mean_bp"]) < 1e-11, f"slice late recon {slice_name} {pair}")
            ans = two_sided["anom_split"]
            recon_a = ans["in_anom_mean_bp"] + ans["in_clean_mean_bp"] + ans["out_anom_mean_bp"] + ans["out_clean_mean_bp"]
            require(abs(recon_a - two_sided["total_mean_bp"]) < 1e-11, f"slice anom recon {slice_name} {pair}")

            pair_details[pair] = dict(
                two_sided_decomposition=two_sided,
                zone_late_endpoints_clean_all=dict(
                    **_safe_hac_summary([r[f"diff_{pair}_bp"] for r in zl_ec_all]),
                    tail_slots=int(sum(r["tail_slots"] for r in zl_ec_all)),
                    changed_slots=int(sum(r[f"{pair}_changed_slots"] for r in zl_ec_all)),
                    zero_replacement_days=int(sum(1 for r in zl_ec_all if r[f"{pair}_changed_slots"] == 0)),
                ),
                zone_late_endpoints_clean_with_swaps=dict(
                    **_safe_hac_summary([r[f"diff_{pair}_bp"] for r in zl_ec_chg]),
                    tail_slots=int(sum(r["tail_slots"] for r in zl_ec_chg)),
                    changed_slots=int(sum(r[f"{pair}_changed_slots"] for r in zl_ec_chg)),
                ),
                zone_anom_endpoints_clean_all=dict(
                    **_safe_hac_summary([r[f"diff_{pair}_bp"] for r in za_ec_all]),
                    tail_slots=int(sum(r["tail_slots"] for r in za_ec_all)),
                    changed_slots=int(sum(r[f"{pair}_changed_slots"] for r in za_ec_all)),
                ),
                zone_anom_endpoints_clean_with_swaps=dict(
                    **_safe_hac_summary([r[f"diff_{pair}_bp"] for r in za_ec_chg]),
                    tail_slots=int(sum(r["tail_slots"] for r in za_ec_chg)),
                    changed_slots=int(sum(r[f"{pair}_changed_slots"] for r in za_ec_chg)),
                ),
            )

            # Whole-day zeroing sensitivity (keep full N denominator; NOT real trading!)
            zeroed_late = [0.0 if (r["zone_has_late"] == 1 or r["zone_r_flag_unknown"] > 0 or r["zone_no_trade"] > 0) else r[f"diff_{pair}_bp"] for r in rows_slice]
            zeroed_anom = [0.0 if r["zone_affected_any_anom"] == 1 else r[f"diff_{pair}_bp"] for r in rows_slice]
            whole_day_zero_sensitivity[pair] = dict(
                not_real_trading_simulation=True,
                original_all_days_mean_bp=float(np.mean([r[f"diff_{pair}_bp"] for r in rows_slice])),
                zero_whole_day_if_zone_late_or_unproven=dict(
                    **_safe_hac_summary(zeroed_late),
                    zeroed_days=int(sum(1 for r in rows_slice if (r["zone_has_late"] == 1 or r["zone_r_flag_unknown"] > 0 or r["zone_no_trade"] > 0))),
                    kept_days=int(n_s - sum(1 for r in rows_slice if (r["zone_has_late"] == 1 or r["zone_r_flag_unknown"] > 0 or r["zone_no_trade"] > 0))),
                ),
                zero_whole_day_if_zone_affected_any_anom=dict(
                    **_safe_hac_summary(zeroed_anom),
                    zeroed_days=int(sum(1 for r in rows_slice if r["zone_affected_any_anom"] == 1)),
                    kept_days=int(n_s - sum(1 for r in rows_slice if r["zone_affected_any_anom"] == 1)),
                ),
            )

        return dict(
            slice=slice_name,
            first=rows_slice[0]["date"],
            last=rows_slice[-1]["date"],
            sessions=n_s,
            day_buckets=buckets,
            pair_diagnostics=pair_details,
            whole_day_zeroing_sensitivity=whole_day_zero_sensitivity,
        )

    rows_188 = [r for r in day_rows if r["subperiod"] == "other_188"]
    rows_60 = [r for r in day_rows if r["subperiod"] == "old_last60"]
    summary = dict(
        schema=DIAG_SCHEMA,
        at=_beijing_iso(),
        scope_note="R-clock flags ONLY describe the SZSE ordersize primitive (l2.trade [09:30,09:35)); clocks of all other features/inputs are NOT proven by these flags.",
        is_timely_reranking_or_executable=False,
        not_real_trading_simulation_for_zeroing=True,
        r_clock_certified=False,
        min_days_for_hac_inference=MIN_DAYS_FOR_HAC_INFERENCE,
        frozen_predictions_verified=ref_comparison is not None,
        folds_training_exposure=fold_reports,
        eval_248=_build_slice_report(day_rows, "eval_248"),
        subperiods=dict(
            other_188=_build_slice_report(rows_188, "other_188") if rows_188 else None,
            old_last60=_build_slice_report(rows_60, "old_last60") if rows_60 else None,
        ),
    )
    return summary, day_rows


def write_rclock_daily_csv(path, day_rows):
    require(len(day_rows) > 0, "non-empty daily rows")
    fieldnames = list(day_rows[0].keys())
    part = path.with_suffix(".tmp")
    with part.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in day_rows:
            out_r = {k: (repr(float(v)) if isinstance(v, float) else v) for k, v in r.items()}
            writer.writerow(out_r)
    part.replace(path)
    return signed(path)


def run_rclock_diag(work, cache_folder, ordersize_folder, out_folder, *, ref_comparison_path=None):
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, _ = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    ref_comp = None
    ref_sha = None
    if ref_comparison_path is not None:
        ref_comp = json.loads(ref_comparison_path.read_bytes())
        ref_sha = signed(ref_comparison_path)

    summary, day_rows = compute_rclock_diagnostics(
        cache_folder, ordersize_folder, days, initial=60, step=20, strict_flags=True, ref_comparison=ref_comp
    )
    csv_path = out_folder / "rclock-zone-daily.csv"
    csv_sha = write_rclock_daily_csv(csv_path, day_rows)
    summary["source_check"] = src_check
    summary["ref_ordersize_comparison_sha256"] = ref_sha
    summary["rclock_zone_daily_csv"] = "rclock-zone-daily.csv"
    summary["rclock_zone_daily_csv_sha256"] = csv_sha
    json_path = out_folder / "rclock-zone-diag.json"
    write(json_path, summary)
    print(
        "RCLOCK_DIAG_COMPLETE",
        json.dumps(dict(
            json_sha256=signed(json_path),
            csv_sha256=csv_sha,
            clean_days=summary["eval_248"]["day_buckets"]["zone_clean_complete_evidence"]["days"],
            late_days=summary["eval_248"]["day_buckets"]["zone_has_late"]["days"],
            zero_avail_days=summary["eval_248"]["day_buckets"]["zone_zero_avail"]["days"],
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
    parser.add_argument("--ref-comparison", type=Path, default=None)
    args = parser.parse_args(argv)
    run_rclock_diag(
        args.work, args.cache_folder, args.ordersize_folder, args.out_folder,
        ref_comparison_path=args.ref_comparison,
    )


if __name__ == "__main__":
    main()
