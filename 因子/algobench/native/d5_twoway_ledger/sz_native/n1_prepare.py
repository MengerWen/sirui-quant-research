"""Verify signed Arrow inputs and serialize the read-only N1 replay panel."""
from hashlib import file_digest
from pathlib import Path
import json
import struct
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


COMPONENT_SHA = "e724d64481882b58c6049095a72b0139270f85429dfa3b6a52e4ff1ab94640dd"
IM_TAPE_SHA = "d4a79de45d3188a025590373c834a2374ef23c5dfb6ba3b511d5f3ec946f34b8"
T7_SHA = "3c328c3db6c5d555f8fac8351bce3368f18404908bfabbc8c1012dae16b056a1"
T2_SIGNALS = ("raw_25ens", "residual_25ens", "residual_neutral_25ens")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pin(path, expected):
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    require(digest == expected, f"Bad SHA-256: {path}")
    return digest


def signed(path, expected, columns, *, first="2024-07-01", last="2026-10-30"):
    file = pq.ParquetFile(path)
    index = file.schema.names.index("date")
    for i in range(file.num_row_groups):
        stats = file.metadata.row_group(i).column(index).statistics
        require(stats is not None and stats.has_min_max and first <= str(stats.min)
                <= str(stats.max) <= last, f"Out-of-bounds Arrow date statistics: {path}")
    pin(path, expected)
    return file.read(columns=columns, use_threads=False).to_pandas()


def score_to_panel(path, sha, base):
    scores = signed(path, sha, ["date", "code", "score"])
    require(scores.code.str.fullmatch(r"[0-9]{6}").all() and scores.date.nunique() == 566, path)
    col = scores.set_index(["date", "code"], verify_integrity=True).score
    require(len(col.index.difference(base.index)) == 0 and np.isfinite(col.dropna()).all(), path)
    return col.reindex(base.index)


def neutralize(panel):
    """Day-level OLS with SW1 intercepts and a common slope for lagged log cap."""
    covariates = ["score", "industry_id", "log_mcap"]
    common = panel.dropna(subset=covariates)
    within = common[["score", "log_mcap"]] - common.groupby(
        ["date", "industry_id"], sort=False)[["score", "log_mcap"]].transform("mean")
    x, y = within.log_mcap, within.score
    denominator = x.pow(2).groupby(level="date").sum()
    require(len(denominator) == 566 and denominator.gt(0).all(), "Degenerate G2 cross-section")
    slope = x.mul(y).groupby(level="date").sum() / denominator
    residual = y - x * slope
    report = {
        "keys": len(panel), "g2_finite": int(panel.score.count()),
        "g2_industry_matched": int(panel.loc[panel.score.notna(), "industry_id"].count()),
        "g2_cap_matched": int(panel.loc[panel.score.notna(), "log_mcap"].count()),
        "g2_common": len(residual),
        "g2_common_min_per_day": int(residual.groupby(level="date").size().min()),
        "max_absolute_group_mean": float(residual.groupby(
            [common.index.get_level_values("date"), common.industry_id]).mean().abs().max()),
        "max_absolute_centered_size_cross_product": float(residual.mul(x).groupby(level="date").sum().abs().max()),
    }
    require(report["g2_industry_matched"] > .99 * report["g2_finite"] and
            report["max_absolute_group_mean"] < 1e-10 and
            report["max_absolute_centered_size_cross_product"] < 1e-7, report)
    return residual, report


def prior_industry(core, component, frame):
    from bisect import bisect_right

    files = core / "source-receipts"
    manifest_path = files / "industry-manifest.json"
    pin(manifest_path, component["source_receipts"]["industry-manifest.json"]["sha256"])
    manifest = json.loads(manifest_path.read_bytes())
    records = {r["snapshot_date"]: r for r in manifest["files"] if r["kind"] == "industry"
               and r["snapshot_date"] <= "2026-10-30"}
    available = sorted(records)
    asof = {day: available[bisect_right(available, day) - 1] for day in frame.risk_date.unique()}
    require(all(stamp <= day for day, stamp in asof.items()), "Missing lagged industry")
    tables = []
    for stamp in sorted(set(asof.values())):
        part = signed(files / f"industry-{stamp}.parquet", records[stamp]["sha256"],
                      ["code", "date", "industry", "mode"], first=stamp, last=stamp)
        require(part.code.str.fullmatch(r"[0-9]{6}").all() and part.code.is_unique, stamp)
        part["sw1"] = part.industry.map(component["industry_ids"]).where(part["mode"].eq("historical"))
        tables.append(part.rename(columns={"date": "snapshot"})[["code", "snapshot", "sw1"]])
    frame["snapshot"] = frame.risk_date.map(asof)
    frame = frame.merge(pd.concat(tables), on=["code", "snapshot"], how="left", validate="many_to_one")
    audit = {"snapshot_files": len(tables), "prior_source_rows_after_t_minus_1":
             int(frame.industry_asof.gt(frame.risk_date).sum()),
             "industry_changed_nonmissing": int((frame.sw1.notna() & frame.industry_id.notna() &
                                                  frame.sw1.ne(frame.industry_id)).sum())}
    frame["industry_id"] = frame.pop("sw1")
    return frame, audit


def impact_data(root, work):
    path = root / "active/t7-24day-l5-latency-calib-20261204/metrics.json"
    pin(path, T7_SHA)
    tables = json.loads(path.read_bytes())["tables"]
    fit = pd.DataFrame(tables["impact_fit"]["rows"], columns=tables["impact_fit"]["columns"])
    fit = fit.loc[fit.clock.eq(0)].set_index(["slot", "liquidity", "buy"], verify_integrity=True)
    depth = pd.DataFrame(tables["depth"]["rows"], columns=tables["depth"]["columns"])
    depth = depth.loc[depth.clock.eq(0) & depth.period.eq("dev_oof")].set_index(
        ["slot", "liquidity", "buy", "amount"], verify_integrity=True)
    packed = []
    records = []
    for slot in (0, 6, 9):
        for group in range(1, 4):
            for buy in (0, 1):
                ref = fit.loc[(slot, group, buy)]
                small = depth.loc[(slot, group, buy, 50000)]
                large = depth.loc[(slot, group, buy, 100000)]
                row = [float(ref[k]) for k in ("intercept", "log_q_over_100k", "log_100k_over_ADV20",
                                               "residual_bp_p50")]
                row.extend((float(small.visible_yuan_p05), float(small.best_bp_mean), float(large.best_bp_mean)))
                require(np.isfinite(row).all() and row[4] > 0, (slot, group, buy))
                packed.extend(row)
                records.append(dict(slot=slot, liquidity=group, buy=buy, values=row,
                                    usable=int(small.usable), through_50k=int(small.through),
                                    through_100k=int(large.through)))
    (work / "impact.bin").write_bytes(struct.pack("<" + "d" * len(packed), *packed))
    return records


def im_data(core, component, dates):
    record = component["artifacts"]["futures"]
    scheduled = signed(core / "inputs" / record["path"], record["sha256"], None).set_index("date")
    require(list(scheduled.index) == dates, "Expected the frozen IM calendar")
    tape = signed(core / "source-receipts/future-daily.parquet", IM_TAPE_SHA,
                  ["date", "rq_code", "settlement", "close"], first="2023-12-01")
    require(tape.rq_code.str.fullmatch(r"(IC|IF|IH|IM)[0-9]{4}").all(), "Unknown futures products")
    tape = tape.set_index(["date", "rq_code"], verify_integrity=True)
    calendar = component["trading_calendar"]
    prior = dict(zip(calendar[1:], calendar))
    rows = {}
    for day, row in scheduled.iterrows():
        current = tape.loc[(day, row.contract)]
        previous = scheduled.loc[prior[day], "contract"] if prior[day] in scheduled.index else row.contract
        old = tape.loc[(day, previous)]
        reference = tape.loc[(prior[day], row.contract), "settlement"]
        require(row.contract.startswith("IM") and current.settlement == row.settle and current.close == row.close
                and row.multiplier == 200 and row.margin_rate == .15 and
                bool(row.is_roll_day) == (previous != row.contract) and
                (not row.is_roll_day or old.settlement == row.old_settle), day)
        values = (reference, current.close, old.close)
        require(np.isfinite(values).all() and min(values) > 0, (day, "missing IM marks"))
        rows[day] = values
    return rows


def main(work, root, score_export_only=False):
    core = root / "master-plan-ops/n04-arena-phase1"
    component_path = core / "inputs/component_manifest.json"
    pin(component_path, COMPONENT_SHA)
    component = json.loads(component_path.read_bytes())
    dates = (work / "calendar.txt").read_text(encoding="ascii").split()
    codes = (work / "codes.txt").read_text(encoding="ascii").split()
    require(len(dates) == 566 and dates[-1] == "2026-10-30", "Replay calendar")
    basic = component["artifacts"]["days"]
    frame = signed(core / "inputs" / basic["path"], basic["sha256"],
                   ["date", "code", "industry_id", "industry_asof", "log_mcap", "risk_date",
                    "adv_20d_yuan", "liquidity_rank"])
    require(frame.code.str.fullmatch(r"[0-9]{6}").all(), "Expected the six-digit stock keys")
    prior = dict(zip(component["trading_calendar"][1:], component["trading_calendar"]))
    require(frame.risk_date.eq(frame.date.map(prior)).all(), "Float capitalization not lagged")
    frame, industry_audit = prior_industry(core, component, frame)
    frame = frame.set_index(["date", "code"], verify_integrity=True)
    raw = component["artifacts"]["g2_morning"]
    frame["score"] = score_to_panel(core / "inputs" / raw["path"], raw["sha256"], frame)
    frame["neutral"], audit = neutralize(frame)
    frame["g2_common"] = frame.score.where(frame.neutral.notna())
    neutral_scores = frame.loc[frame.score.notna(), ["neutral"]]
    neutral_scores.rename(columns={"neutral": "score"}).reset_index().sort_values(
        ["date", "code"]).to_parquet(work / "g2-neutral-morning.parquet", index=False)
    if score_export_only:
        return
    t2 = root / "active/t2-stage1c-25ens-20261204"
    pred = json.loads((t2 / "manifest.json").read_bytes())
    hashes = {r["path"]: r["sha256"] for r in pred["artifacts"]}
    for name in T2_SIGNALS:
        relative = f"predictions/morning/{name}.parquet"
        frame[name] = score_to_panel(t2 / relative, hashes[relative], frame)
    im_marks = im_data(core, component, dates)
    state = json.loads((work / "state.json").read_bytes())
    require(state["cutoff"] == "10:59" and [row[0] for row in state["state"]] == dates,
            "Pre-11 calendar mismatch")
    groups = dict(iter(frame.groupby(level="date", sort=False)))
    ids = pd.Index(codes)
    columns = ("score", "neutral", "g2_common", *T2_SIGNALS, "adv_20d_yuan", "liquidity_rank",
               "industry_id", "log_mcap")
    with (work / "arena.bin").open("wb") as stream:
        stream.write(struct.pack("<II", len(dates), len(codes)))
        for day, count, value in state["state"]:
            group = groups[day].droplevel("date")
            require(group.index.isin(ids).all(), (day, "unknown code"))
            stream.write(struct.pack("<10sId3d", day.encode("ascii"), count,
                                     np.nan if value is None else value, *im_marks[day]))
            stream.write(group.reindex(ids)[list(columns)].to_numpy(dtype="<f8").tobytes())
    impact = impact_data(root, work)
    audit.update(industry_audit=industry_audit,
                 input_sha256={"component_manifest": COMPONENT_SHA, "stock_day": basic["sha256"],
                               "g2_morning": raw["sha256"], "im_daily_receipt": IM_TAPE_SHA,
                               "im_calendar": component["artifacts"]["futures"]["sha256"], "t7": T7_SHA,
                               **{name: hashes[f"predictions/morning/{name}.parquet"] for name in T2_SIGNALS}},
                 score_counts={c: int(frame[c].count()) for c in columns[:6]},
                 im_days=len(im_marks), im_rolls=component["im_rolls"],
                 state_coverage={"usable_days": sum(r[2] is not None for r in state["state"]),
                                 "minimum_stocks": min(r[1] for r in state["state"])},
                 impact_parameters=impact)
    (work / "arena-inputs.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), "--neutral-only" in sys.argv[3:])
