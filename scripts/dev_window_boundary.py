"""全308/248日冻结权重对称边界（4%-6% ceil）局部重排复验与无证券维度逐日总差表生成。"""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from dev_f54_days import BANK, PIN
from dev_window_inputs import PINS, RECEIPT_SCHEMA, axes, require, signed, write
from dev_window_value import (
    ARM_COLS,
    FITTED_ARMS,
    LEGACY_NAMES,
    NAMES as FULL_NAMES,
    _month_stats,
    decisions,
    describe_slice,
    fit,
    labels,
    load_day,
    population,
    prior_info,
    select,
    selftest as base_selftest,
    summarize,
    train,
)

LOCAL_BASE_ARMS = ("B", "T", "C")
LOCAL_ARMS = ("B_loc", "T_loc", "C_loc")
ALL_ARMS = FULL_NAMES + LOCAL_ARMS
BOUNDARY_PAIRS = (
    ("C_loc", "D4b"),
    ("C_loc", "B_loc"),
    ("T_loc", "B_loc"),
    ("C_loc", "T_loc"),
    ("B_loc", "D4b"),
    ("T_loc", "D4b"),
    ("B_loc", "B"),
    ("T_loc", "T"),
    ("C_loc", "C"),
    ("C", "B"),
    ("C", "D4b"),
    ("T", "B"),
)


def boundary_cuts(pool_size):
    k2 = (pool_size * 2 + 99) // 100
    k4 = (pool_size * 4 + 99) // 100
    k5 = (pool_size * 5 + 99) // 100
    k6 = (pool_size * 6 + 99) // 100
    require(0 < k2 < k4 < k5 < k6 <= pool_size, f"boundary cut order violated for pool={pool_size}")
    return k2, k4, k5, k6


def select_with_boundary(x, models):
    """使用冻结的同一折权重，生成全池臂及4%-6%对称边界局部重排臂。"""
    picks = select(x, models)
    pool_size = len(x["head"]) + len(x["other"])
    k2, k4, k5, k6 = boundary_cuts(pool_size)
    require(len(x["head"]) == k2 and x["width"] == k5 - k2, "head/width mismatch with boundary cuts")
    protected = np.arange(k4 - k2, dtype=int)
    zone = np.arange(k4 - k2, k6 - k2, dtype=int)
    need = k5 - k4
    require(len(protected) + need == x["width"] and 0 < need < len(zone), "boundary slot geometry")

    mean, scale, weights = models
    z = np.where(np.isfinite(x["x"]), (x["x"] - mean) / scale, 0.)
    for base_arm, loc_arm in zip(LOCAL_BASE_ARMS, LOCAL_ARMS, strict=True):
        cols = ARM_COLS[base_arm]
        values = z[:, cols] @ weights[base_arm]
        require(np.isfinite(values).all(), "finite local ranking")
        zone_scores = values[zone]
        picked_zone = zone[np.argsort(-zone_scores, kind="stable")[:need]]
        loc_idx = np.concatenate([protected, picked_zone])
        require(
            len(loc_idx) == x["width"]
            and len(set(loc_idx.tolist())) == x["width"]
            and np.array_equal(loc_idx[:len(protected)], protected)
            and int(loc_idx.max()) < k6 - k2
            and not np.intersect1d(x["head"], x["other"][loc_idx]).size,
            f"boundary conservation failed for {loc_arm}",
        )
        picks[loc_arm] = loc_idx
    return picks, dict(
        pool=pool_size,
        head_slots=k2,
        protected_slots=k4 - k2,
        boundary_candidates=k6 - k4,
        fillable_slots=need,
        tail_slots=k5 - k2,
        top5_slots=k5,
    )


def verify_source_prefix(folder, days):
    src_path = folder / "source-308.json"
    src = json.loads(src_path.read_bytes())
    require(src.get("schema") == RECEIPT_SCHEMA, "source schema")
    require(src["index"] == PIN and src["axis"] == PINS, "source index/axis pins")
    require(src["day_count"] == len(days) == 308, "source day count")
    require(src["first_day"] == days[0] == "2024-07-01" and src["last_day"] == days[-1] == "2025-09-30",
            "source dev date bounds")
    require([d["day"] for d in src["days"]] == days, "source calendar order")
    bank = src["bank"]
    spec = src["spec"]
    for d in src["days"]:
        day = d["day"]
        require(day <= "2025-09-30", "dev cutoff")
        rec = json.loads((folder / "days" / f"{day}.receipt.json").read_bytes())
        require(
            rec.get("schema") == RECEIPT_SCHEMA
            and rec["day"] == day
            and rec["bank"] == bank
            and rec["spec"] == spec
            and rec["features"] == d["features"]
            and rec["outcomes"] == d["outcomes"]
            and rec["receipt"] == d["receipt"]
            and rec["panel"] == d["panel"],
            f"day receipt mismatch on {day}",
        )
    return dict(
        source_sha256=signed(src_path),
        index=PIN,
        bank_prefix=BANK,
        bank_acceptance_sha256=bank,
        spec=spec,
        identity=src["identity"],
        days_verified=len(days),
        max_date=days[-1],
    )


def forecast_boundary(folder, days, *, initial=60, step=20):
    require(len(days) > initial >= 2 and step >= 1, "expanding schedule")
    cuts = tuple(range(initial, len(days), step))
    frame, chosen, geometry, folds = {}, {}, {}, []
    for fold_id, start in enumerate(cuts):
        stop = min(start + step, len(days))
        for i in range(1, start):
            if i not in frame:
                frame[i] = decisions(load_day(folder, days[i], "features"), prior_info(folder, days[i - 1]))
        # Strict causal truncation: labels strictly within days[:start], final=False.
        land = labels(folder, days[:start], final=False)
        models, n = train(frame, land, start)
        sig_all = sha256()
        sig_legacy = sha256()
        sig_local = sha256()
        for t in range(start, stop):
            row = decisions(load_day(folder, days[t], "features"), prior_info(folder, days[t - 1]))
            frame[t] = row
            picks, geom = select_with_boundary(row, models)
            geom["fold"] = fold_id
            chosen[t] = picks
            geometry[t] = geom
            for idx in (row["head"], *(row["other"][picks[key]] for key in FULL_NAMES)):
                sig_all.update(np.asarray(idx, dtype="<i4").tobytes())
            for idx in (row["head"], *(row["other"][picks[key]] for key in LEGACY_NAMES)):
                sig_legacy.update(np.asarray(idx, dtype="<i4").tobytes())
            for idx in (row["head"], *(row["other"][picks[key]] for key in LOCAL_ARMS)):
                sig_local.update(np.asarray(idx, dtype="<i4").tobytes())
        means, scale, weights = models
        legacy_fit = sha256(
            np.concatenate([means, scale, weights["A"], weights["B"], weights["C"]]).tobytes()
        ).hexdigest()
        full_fit = sha256(
            np.concatenate([means, scale, *(weights[a] for a in FITTED_ARMS)]).tobytes()
        ).hexdigest()
        folds.append(dict(
            fold=fold_id,
            start=days[start],
            end=days[stop - 1],
            eval_days=stop - start,
            training_through=days[start - 1],
            training_days=start - 1,
            mature_rows=n,
            pending_excluded=sum(len(frame[j]["other"]) for j in range(1, start)) - n,
            prediction_sha256=sig_all.hexdigest(),
            legacy_prediction_sha256=sig_legacy.hexdigest(),
            local_prediction_sha256=sig_local.hexdigest(),
            fit_sha256=full_fit,
            legacy_fit_sha256=legacy_fit,
        ))
    require(len(chosen) == len(days) - initial, "held dates")
    return frame, chosen, geometry, folds


def describe_boundary_slice(frame, chosen, geometry, land, days, start_idx, end_idx, *, block_ranges=None):
    require(1 <= start_idx < end_idx <= len(days), "slice bounds")
    n_days = end_idx - start_idx
    slice_days = days[start_idx:end_idx]
    net = land["net"][start_idx:end_idx]
    other = np.zeros_like(net, bool)
    head = other.copy()
    selected = {arm: other.copy() for arm in ALL_ARMS}
    group_keys = list(frame[start_idx]["groups"].keys())
    groups = {k: other.copy() for k in group_keys}
    for i in range(n_days):
        x = frame[start_idx + i]
        other[i, x["other"]] = True
        head[i, x["head"]] = True
        for arm in ALL_ARMS:
            selected[arm][i, x["other"][chosen[start_idx + i][arm]]] = True
        for k, v in x["groups"].items():
            groups[k][i, x["other"]] = v

    width = selected["D4b"].sum(axis=1)
    flags = dict(
        no_buy=~land["bought"][start_idx:end_idx],
        carried=land["carried"][start_idx:end_idx],
        terminal_mark=land["marked"][start_idx:end_idx],
        quote_incomplete=land["incomplete"][start_idx:end_idx],
    )
    groups.update(flags)
    groups["normal_exit"] = ~(flags["no_buy"] | flags["carried"])

    def stats(mask):
        return population(net, flags, mask)

    def grouped(mask):
        return dict(total=stats(mask), groups={k: stats(mask & group) for k, group in groups.items()})

    def contribution(mask, denom=width):
        return np.where(mask, net, 0.).sum(axis=1) / denom

    def slots(mask):
        daily_vals = contribution(mask, mask.sum(axis=1))
        m_bp, m_days, om_bp = _month_stats(daily_vals, slice_days)
        return dict(
            **grouped(mask),
            daily=dict(**summarize(daily_vals, block_ranges), months_bp=m_bp, months_days=m_days, omit_month_bp=om_bp),
        )

    cards = {}
    arm_daily = {}
    for arm, m in selected.items():
        require(np.array_equal(m.sum(axis=1), width) and not (m & head).any(), f"slot conservation {arm}")
        old = selected["D4b"]
        arm_daily[arm] = contribution(m, width)
        comb_daily = contribution(m | head, (m | head).sum(axis=1))
        cm_bp, cm_days, com_bp = _month_stats(comb_daily, slice_days)
        cards[arm] = dict(
            tail=slots(m),
            combined=dict(
                **stats(m | head),
                daily=dict(**summarize(comb_daily, block_ranges), months_bp=cm_bp, months_days=cm_days,
                           omit_month_bp=com_bp),
            ),
            new_to_5=grouped(m & ~old),
            removed_from_5=grouped(old & ~m),
            retained=stats(m & old),
        )

    geom_totals = {
        k: int(sum(geometry[i][k] for i in range(start_idx, end_idx)))
        for k in ("pool", "head_slots", "protected_slots", "boundary_candidates",
                  "fillable_slots", "tail_slots", "top5_slots")
    }
    require(geom_totals["protected_slots"] + geom_totals["fillable_slots"] == geom_totals["tail_slots"],
            "geometry sum")
    require(geom_totals["tail_slots"] == int(width.sum()), "tail slot sum")

    comparisons = {}
    counterfactual_zero = {}
    pair_daily = {}
    pair_comb_daily = {}
    pair_changed_daily = {}
    pair_incomp_daily = {}
    for left, right in BOUNDARY_PAIRS:
        key = f"{left}-{right}"
        a, b = selected[left], selected[right]
        add, remove = a & ~b, b & ~a
        require(np.array_equal(add.sum(axis=1), remove.sum(axis=1)), f"matched changes {key}")
        diff = add.astype(float) - remove
        contrib = net * diff / width[:, None]
        delta = contrib.sum(axis=1)
        require(np.max(np.abs(delta - contribution(a) + contribution(b))) < 1e-9, f"paired decomposition {key}")
        omit = delta.mean() - contrib.mean(axis=0)
        m_bp, m_days, om_bp = _month_stats(delta, slice_days)
        breakdown = {}
        for gname, mask in groups.items():
            breakdown[gname] = dict(
                incoming=stats(add & mask),
                outgoing=stats(remove & mask),
                delta_per_slot_bp=float(np.where(mask, contrib, 0.).sum(axis=1).mean()),
            )
        combined = np.sum(diff * net, axis=1) / (head.sum(axis=1) + width)
        cm_bp, _, com_bp = _month_stats(combined, slice_days)
        incomp_daily = np.where(flags["quote_incomplete"], contrib, 0.).sum(axis=1)
        cf_delta = np.where(~flags["quote_incomplete"], contrib, 0.).sum(axis=1)
        require(np.max(np.abs(delta - incomp_daily - cf_delta)) < 1e-9, f"incomplete split {key}")
        counterfactual_zero[key] = float(cf_delta.mean())
        pair_daily[key] = delta
        pair_comb_daily[key] = combined
        pair_changed_daily[key] = add.sum(axis=1)
        pair_incomp_daily[key] = incomp_daily
        comparisons[key] = dict(
            **summarize(delta, block_ranges),
            changed=stats(add),
            replaced=stats(remove),
            share_changed=float(add.sum() / width.sum()),
            share_changed_of_fillable=float(add.sum() / geom_totals["fillable_slots"]),
            combined=dict(**summarize(combined, block_ranges), months_bp=cm_bp, omit_month_bp=com_bp),
            omit_one_as_cash_bp=[float(omit.min()), float(omit.max())],
            omit_month_bp=om_bp,
            months_bp=m_bp,
            months_days=m_days,
            group_effects=breakdown,
        )

    aligned = {
        k: sum(frame[i]["alignment"][k] for i in range(start_idx, end_idx))
        for k in frame[start_idx]["alignment"]
    }
    require(aligned["scored"] == int((head | other).sum()), "common denominators")
    head_daily = contribution(head, head.sum(axis=1))
    hm_bp, hm_days, hom_bp = _month_stats(head_daily, slice_days)
    summary = dict(
        first=slice_days[0],
        last=slice_days[-1],
        sessions=n_days,
        alignment=aligned,
        boundary_geometry=geom_totals,
        head=dict(
            **stats(head),
            daily=dict(**summarize(head_daily, block_ranges), months_bp=hm_bp, months_days=hm_days,
                       omit_month_bp=hom_bp),
        ),
        eligible=stats(head | other),
        nonhead=grouped(other),
        arms=cards,
        paired=comparisons,
        counterfactual_incomplete_zero_same_denominator=counterfactual_zero,
    )
    daily_series = dict(
        head=head_daily,
        arms=arm_daily,
        paired=pair_daily,
        combined=pair_comb_daily,
        changed=pair_changed_daily,
        incomp=pair_incomp_daily,
    )
    return summary, daily_series


def write_daily_diffs_csv(path, days, geometry, daily_series, start_idx, old_start_idx):
    """输出无证券维度的每日组合总差表，便于独立复核。"""
    n_days = len(days) - start_idx
    pair_keys = [f"{l}-{r}" for l, r in BOUNDARY_PAIRS]
    comb_keys = ["C_loc-D4b", "C_loc-B_loc", "T_loc-B_loc", "C_loc-C", "B_loc-B", "T_loc-T"]
    chg_keys = ["C_loc-D4b", "C_loc-B_loc", "T_loc-B_loc", "C_loc-C", "B_loc-B", "T_loc-T", "C-D4b", "C-B"]
    incomp_keys = ["C_loc-D4b", "C_loc-B_loc", "T_loc-B_loc", "C_loc-C", "B_loc-B", "T_loc-T"]

    fieldnames = [
        "date", "month", "fold", "subperiod",
        "pool", "head_slots", "protected_slots", "boundary_candidates",
        "fillable_slots", "tail_slots", "top5_slots",
        "head_bp",
        *(f"tail_{arm}_bp" for arm in ALL_ARMS),
        *(f"diff_{k}_bp" for k in pair_keys),
        *(f"comb_diff_{k}_bp" for k in comb_keys),
        *(f"changed_{k}" for k in chg_keys),
        *(f"incomp_delta_{k}_bp" for k in incomp_keys),
    ]
    part = path.with_suffix(".tmp")
    with part.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for i in range(n_days):
            day_idx = start_idx + i
            day = days[day_idx]
            g = geometry[day_idx]
            row = dict(
                date=day,
                month=day[:7],
                fold=g["fold"],
                subperiod="old_last60" if day_idx >= old_start_idx else "other_188",
                pool=g["pool"],
                head_slots=g["head_slots"],
                protected_slots=g["protected_slots"],
                boundary_candidates=g["boundary_candidates"],
                fillable_slots=g["fillable_slots"],
                tail_slots=g["tail_slots"],
                top5_slots=g["top5_slots"],
                head_bp=repr(float(daily_series["head"][i])),
            )
            for arm in ALL_ARMS:
                row[f"tail_{arm}_bp"] = repr(float(daily_series["arms"][arm][i]))
            for k in pair_keys:
                row[f"diff_{k}_bp"] = repr(float(daily_series["paired"][k][i]))
            for k in comb_keys:
                row[f"comb_diff_{k}_bp"] = repr(float(daily_series["combined"][k][i]))
            for k in chg_keys:
                row[f"changed_{k}"] = int(daily_series["changed"][k][i])
            for k in incomp_keys:
                row[f"incomp_delta_{k}_bp"] = repr(float(daily_series["incomp"][k][i]))
            writer.writerow(row)
    part.replace(path)
    return signed(path)


def verify_wholewindow_baseline(folds, full_summary, ref_fits, ref_comp, tol=1e-11):
    """核对原13折拟合与预测SHA以及关键248日全池指标与冻结wholewindow产物完全一致。"""
    report = dict(
        folds_exact=True,
        metrics_exact=True,
        max_abs_diff=0.0,
        mismatches=[],
        checked_pairs={},
    )
    require(len(folds) == len(ref_fits["folds"]) == 13, "13 folds expected")
    for k, (got_f, ref_f) in enumerate(zip(folds, ref_fits["folds"], strict=True)):
        for fld in ("start", "end", "eval_days", "training_through", "training_days",
                    "mature_rows", "pending_excluded", "prediction_sha256",
                    "legacy_prediction_sha256", "fit_sha256", "legacy_fit_sha256"):
            if got_f[fld] != ref_f[fld]:
                report["folds_exact"] = False
                report["mismatches"].append(dict(field=f"fold[{k}].{fld}", got=got_f[fld], expected=ref_f[fld]))

    def cmp_float(label, got, exp):
        diff = abs(float(got) - float(exp))
        report["max_abs_diff"] = max(report["max_abs_diff"], diff)
        if diff > tol:
            report["metrics_exact"] = False
            report["mismatches"].append(dict(field=label, got=got, expected=exp, diff=diff))

    def cmp_exact(label, got, exp):
        if got != exp:
            report["metrics_exact"] = False
            report["mismatches"].append(dict(field=label, got=got, expected=exp))

    for arm in FULL_NAMES:
        cmp_exact(f"arm.{arm}.tail.slots", full_summary["arms"][arm]["tail"]["total"]["slots"],
                  ref_comp["arms"][arm]["tail"]["total"]["slots"])
        cmp_exact(f"arm.{arm}.tail.distinct", full_summary["arms"][arm]["tail"]["total"]["distinct"],
                  ref_comp["arms"][arm]["tail"]["total"]["distinct"])
        cmp_float(f"arm.{arm}.tail.daily.mean_bp", full_summary["arms"][arm]["tail"]["daily"]["mean_bp"],
                  ref_comp["arms"][arm]["tail"]["daily"]["mean_bp"])
    for key in ("C-B", "C-D4b", "T-B"):
        gp = full_summary["paired"][key]
        rp = ref_comp["paired"][key]
        cmp_float(f"paired.{key}.mean_bp", gp["mean_bp"], rp["mean_bp"])
        cmp_float(f"paired.{key}.hac95[0]", gp["hac95_bp"][0], rp["hac95_bp"][0])
        cmp_float(f"paired.{key}.hac95[1]", gp["hac95_bp"][1], rp["hac95_bp"][1])
        cmp_exact(f"paired.{key}.changed.slots", gp["changed"]["slots"], rp["changed"]["slots"])
        cmp_exact(f"paired.{key}.replaced.slots", gp["replaced"]["slots"], rp["replaced"]["slots"])
        report["checked_pairs"][key] = dict(
            mean_bp=gp["mean_bp"],
            changed_slots=gp["changed"]["slots"],
            tail_slots=full_summary["boundary_geometry"]["tail_slots"],
        )
    require(report["folds_exact"] and report["metrics_exact"], f"baseline verification failed: {report['mismatches'][:3]}")
    return report


def selftest_boundary():
    base_selftest()
    # Verify exact boundary cut geometry and strict boundary isolation
    k2, k4, k5, k6 = boundary_cuts(1250)
    require((k2, k4, k5, k6) == (25, 50, 63, 75), "boundary cuts 1250")
    k2b, k4b, k5b, k6b = boundary_cuts(1280)
    require((k2b, k4b, k5b, k6b) == (26, 52, 64, 77), "boundary cuts 1280")

    rng = np.random.default_rng(20261221)
    n_pool = 200  # k2=4, k4=8, k5=10, k6=12 => protected=4 (0..3), zone=4..7, need=2
    x_mat = rng.normal(size=(n_pool - 4, 47))
    y = rng.normal(size=n_pool - 4)
    models = fit(x_mat, y)
    row = dict(head=np.arange(4), other=np.arange(4, n_pool), width=6, x=x_mat.copy())
    p1, g1 = select_with_boundary(row, models)
    require(g1["protected_slots"] == 4 and g1["boundary_candidates"] == 4 and g1["fillable_slots"] == 2,
            "synthetic geometry")
    # Perturb rows strictly outside 4%-6% (i.e. inside 2%-4% [0:4] and beyond 6% [8:]) -> local picks MUST NOT change!
    row2 = dict(head=row["head"], other=row["other"], width=6, x=x_mat.copy())
    row2["x"][:4] += 100.0
    row2["x"][8:] -= 100.0
    p2, _ = select_with_boundary(row2, models)
    for loc_arm in LOCAL_ARMS:
        require(np.array_equal(p1[loc_arm], p2[loc_arm]), f"strict boundary isolation {loc_arm}")


def run(work, cache_folder, out_folder):
    out_folder.mkdir(parents=True, exist_ok=True)
    selftest_boundary()
    days, _ = axes(work, tail=None)
    source_check = verify_source_prefix(cache_folder, days)

    ref_fits = json.loads((cache_folder / "fits-comparison-308.json").read_bytes())
    ref_comp = json.loads((cache_folder / "comparison-308.json").read_bytes())

    frame, picks, geometry, folds = forecast_boundary(cache_folder, days, initial=60, step=20)
    land = labels(cache_folder, days, final=True)
    block_ranges = []
    pos = 0
    for f in folds:
        block_ranges.append((pos, pos + f["eval_days"]))
        pos += f["eval_days"]

    full, full_daily = describe_boundary_slice(frame, picks, geometry, land, days, 60, len(days),
                                               block_ranges=block_ranges)
    baseline_check = verify_wholewindow_baseline(folds, full, ref_fits, ref_comp)
    baseline_check["ref_fits_sha256"] = signed(cache_folder / "fits-comparison-308.json")
    baseline_check["ref_comparison_sha256"] = signed(cache_folder / "comparison-308.json")

    old_start = len(days) - 60
    require(days[old_start] == "2025-07-09" and days[-1] == "2025-09-30", "old last 60 alignment")
    sub_188, _ = describe_boundary_slice(frame, picks, geometry, land, days, 60, old_start)
    sub_60, _ = describe_boundary_slice(frame, picks, geometry, land, days, old_start, len(days))

    # Strict additivity check across 188 + 60 = 248
    require(sub_188["eligible"]["slots"] + sub_60["eligible"]["slots"] == full["eligible"]["slots"], "slot additivity")
    for l, r in BOUNDARY_PAIRS:
        k = f"{l}-{r}"
        wmean = (188 * sub_188["paired"][k]["mean_bp"] + 60 * sub_60["paired"][k]["mean_bp"]) / 248.0
        require(abs(wmean - full["paired"][k]["mean_bp"]) < 1e-11, f"subperiod additivity {k}")

    csv_sha = write_daily_diffs_csv(out_folder / "daily-diffs.csv", days, geometry, full_daily, 60, old_start)
    write(out_folder / "fits-boundary.json", dict(folds=folds))
    payload = dict(
        schema="boundary-v2",
        source_check=source_check,
        baseline_verification=baseline_check,
        folds=folds,
        daily_diffs_csv="daily-diffs.csv",
        daily_diffs_csv_sha256=csv_sha,
        eval_248=full,
        subperiods=dict(other_188=sub_188, old_last60=sub_60),
    )
    write(out_folder / "boundary-comparison.json", payload)
    print(
        "BOUNDARY_DONE",
        "folds_exact=", baseline_check["folds_exact"],
        "C_loc-D4b=", round(full["paired"]["C_loc-D4b"]["mean_bp"], 4),
        "C_loc-B_loc=", round(full["paired"]["C_loc-B_loc"]["mean_bp"], 4),
        "T_loc-B_loc=", round(full["paired"]["T_loc-B_loc"]["mean_bp"], 4),
        "C_loc-C=", round(full["paired"]["C_loc-C"]["mean_bp"], 4),
        flush=True,
    )
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("cache_folder", type=Path)
    parser.add_argument("out_folder", type=Path)
    args = parser.parse_args(argv)
    run(args.work, args.cache_folder, args.out_folder)


if __name__ == "__main__":
    main()
