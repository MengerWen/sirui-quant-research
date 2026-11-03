"""Validate batch3 review drafts and collect the authorized eight snapshot samples."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "因子/algobench/src"),
               str(REPO / "lv2_snapshot_workspace/src")]
import validate_factor_candidates as catalog

FAMILIES = tuple("FAM-" + key for key in (
    "AUCTION-IMBALANCE-001", "AUCTION-INSTABILITY-001", "AUCTION-REVISION-001",
    "ETF-PRESSURE-001", "ETF-LEAD-001", "BREADTH-CONSTRAINT-001",
    "LIQUIDITY-COMMON-001", "LIQCOMMON-INDUSTRY-002", "CLOSEAUC-RESID-002"))
PROBE_DAYS = ("2026-07-03", "2026-07-06")
PROBE_CODES = ("000001", "159915", "600000", "510300")
CLOCK_PATH = Path("/home/wangly/hdd-store/outputs/sirui/factor-candidates/"
                  "batch1a/fc-batch1a-20261102-r02/coverage/clock-map.json")
CLOCK_SHA = "c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_review(payload, source, scratch):
    """Apply drafts only to a new external catalog, preserving source bytes."""
    source, scratch = Path(source).resolve(), Path(scratch).resolve()
    if scratch == source or source in scratch.parents or scratch in source.parents:
        raise ValueError("scratch must be separate from the source catalog")
    if scratch.exists():
        raise ValueError("scratch must not exist")
    entries = payload["families"]
    ids = [entry["family_id"] for entry in entries]
    if len(ids) != len(FAMILIES) or set(ids) != set(FAMILIES):
        raise ValueError("review must cover exactly the nine batch3 families")
    original = catalog.load_catalog(source)
    by_id = {f["family_id"]: f for f in original.families}
    existing = {v["variant_id"] for f in original.families for v in f.get("variants", [])}
    checks = catalog.Checks()
    seen = set(existing)
    for entry in entries:
        family = by_id[entry["family_id"]]
        for variant in entry["variants"]:
            label = entry["family_id"]
            checks.required(variant, ("variant_id", "family_id", "definition", "inputs",
                                      "computed_form", "basis"), label)
            checks.identifier(variant.get("variant_id"), "variant_id", label)
            identifier = variant.get("variant_id")
            if identifier in seen:
                checks.error(label, "variant_id", "ID 重复或已登记")
            seen.add(identifier)
            if variant.get("family_id") != entry["family_id"]:
                checks.error(label, "family_id", "须属于所在族")
            for field in ("definition", "basis"):
                checks.text(variant.get(field), label, field)
            checks.texts(variant.get("inputs"), label, "inputs")
            form = variant.get("computed_form")
            checks.choice(form, catalog.FORMS, label, "computed_form")
            if form == "cs_rank":
                checks.error(label, "computed_form", "cs_rank 不单独登记")
            if family["scope"] == "market" and form not in ("raw", "ts_zscore_own_history", "change_vs_prev_day"):
                checks.error(label, "computed_form", "market 只登记原量、自身历史标准化和已明确的逐日变化")
            if family["scope"] == "industry" and form == "industry_relative":
                checks.error(label, "computed_form", "industry 不能使用 industry_relative")
    if checks.errors:
        raise catalog.ValidationError(checks.errors)
    scratch.mkdir(parents=True)
    shutil.copy2(source / "dimensions.yaml", scratch / "dimensions.yaml")
    shutil.copytree(source / "families", scratch / "families")
    for entry in entries:
        if not entry["variants"]:
            continue
        family = deepcopy(by_id[entry["family_id"]])
        family["variants"] = family.get("variants", []) + entry["variants"]
        (scratch / "families" / (entry["family_id"] + ".yaml")).write_text(
            yaml.safe_dump(family, allow_unicode=True, sort_keys=False), encoding="utf-8")
    checked = catalog.load_catalog(scratch)
    return {"status": "passed", "dimensions": len(checked.dimensions),
            "families": len(checked.families), "draft_variants": len(seen) - len(existing),
            "scratch": str(scratch), "validator_sha256": digest(Path(catalog.__file__))}


def summarize_snapshot(frame, day):
    """Report field presence and indicative layout, without computing factors."""
    import pandas as pd
    result = {}
    stamps = pd.to_datetime(frame.source_event_time, errors="raise")
    for label, start, end in (("091500_092500", "09:15:00", "09:25:00"),
                              ("093000_093500", "09:30:00", "09:35:00"),
                              ("145700_150000", "14:57:00", "15:00:00")):
        selected = frame.loc[stamps.ge(pd.Timestamp(day + " " + start)) &
                             stamps.lt(pd.Timestamp(day + " " + end))].copy()
        values = selected.apply(lambda col: pd.to_numeric(col, errors="coerce"))
        fields = [c for c in frame.columns if c.startswith(("bid_", "ask_"))]
        item = {"rows": len(selected), "non_null": {c: int(values[c].notna().sum()) for c in fields},
                "positive": {c: int(values[c].gt(0).sum()) for c in fields}}
        if label in ("091500_092500", "145700_150000"):
            complete = values[["bid_price_1", "ask_price_1", "bid_qty_1", "ask_qty_1",
                               "bid_qty_2", "ask_qty_2"]].notna().all(axis=1)
            item.update(complete_layout_rows=int(complete.sum()),
                        same_positive_price_rows=int((complete & values.bid_price_1.gt(0) &
                                                      values.bid_price_1.eq(values.ask_price_1)).sum()),
                        equal_matched_quantity_rows=int((complete & values.bid_qty_1.eq(values.ask_qty_1)).sum()),
                        both_unmatched_positive_rows=int((complete & values.bid_qty_2.gt(0) & values.ask_qty_2.gt(0)).sum()),
                        both_unmatched_zero_rows=int((complete & values.bid_qty_2.eq(0) & values.ask_qty_2.eq(0)).sum()))
        result[label] = item
    return result


def collect_snapshots(revision, output):
    import os
    import pandas as pd
    import pyarrow as pa
    from algobench.factor_candidates_gap import normalized_snapshots
    from snapshot.external_snapshot import external_gateway
    from snapshot.query_plan import QueryPlan
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    from snapshot.account_sql import account_sql_limit
    from sirui_trading_window import BEIJING, seconds_until_allowed
    from factor_candidates_round10_support import scopes

    def admit():
        if os.getuid() != 1007 or Path.home() != Path("/home/wangly"):
            raise ValueError("wangly required")
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
        if actual != revision or seconds_until_allowed(datetime.now(BEIJING)):
            raise ValueError("execution SHA or trading-window admission failed")
        peers = scopes()
        own = Path("/proc/self/cgroup").read_text().strip().split(":")[-1]
        if sum(p["cpu"] for p in peers) > 16 or not any(p["group"] == own and p["cpu"] <= 1 for p in peers):
            raise ValueError("one-core guard and aggregate account admission required")
        return peers

    output = Path(output)
    if output.exists():
        raise ValueError("output must not exist; query attempts cannot be overwritten")
    peers = admit()
    if digest(CLOCK_PATH) != CLOCK_SHA:
        raise ValueError("accepted native event-clock map differs")
    clocks = json.loads(CLOCK_PATH.read_text())
    if not clocks["complete"]:
        raise ValueError("event-clock map incomplete")
    rules = clocks["rules"]
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    columns = ("code", "source_event_time", "source_time_basis", "run_id",
               *(f"{side}_{kind}_{level}" for side in ("bid", "ask")
                 for kind in ("price", "qty") for level in range(1, 6)))
    result = {"account": "wangly", "revision": revision, "started_at": datetime.now(BEIJING).isoformat(),
              "clock_map_sha256": CLOCK_SHA, "cpu_limit": 1, "peers": peers,
              "shared_sql_limit": account_sql_limit(), "query_attempts": 0, "samples": []}
    output.parent.mkdir(parents=True, exist_ok=True)
    started, cpu = time.perf_counter(), time.process_time()

    def save():
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def bounded_popen(*args, **kwargs):
        if result["query_attempts"] >= 10:
            raise ValueError("ten-query ceiling reached")
        admit()
        result["query_attempts"] += 1
        save()
        return subprocess.Popen(*args, **kwargs)

    save()
    try:
        for day in PROBE_DAYS:
            for code in PROBE_CODES:
                metrics = StreamMetrics()
                with external_gateway(day, columns, history=False, date_column="date", physical={}, clock_rules=rules):
                    intervals = tuple(DataTimeInterval(day + " " + start, day + " " + end)
                                      for start, end in (("09:15:00", "09:25:00"),
                                                         ("09:30:00", "09:35:00"), ("14:57:00", "15:00:00")))
                    plan = QueryPlan.for_research(day, [code], tables=("snapshot",),
                        columns_by_table={"snapshot": columns}, data_time_intervals_by_table={"snapshot": intervals})
                    parts = load_table_code_range(plan.code_range_spec("snapshot", [code]), arrow_threads=1,
                        metrics=metrics, max_rows=20000, max_bytes=8 << 20, query_timeout_seconds=60,
                        popen_factory=bounded_popen)
                frame = pd.concat(list(parts.values()), ignore_index=True) if parts else pd.DataFrame(columns=columns)
                frame = normalized_snapshots(frame, rules)
                result["samples"].append({"date": day, "code": code, "telemetry": asdict(metrics),
                                           "fields": summarize_snapshot(frame, day)})
                save()
        result["status"] = "completed_samples_only"
    except Exception as exc:
        result.update(status="blocked", error_type=type(exc).__name__, error=str(exc)[:1000])
        raise
    finally:
        result.update(completed_at=datetime.now(BEIJING).isoformat(), wall_seconds=time.perf_counter() - started,
                      cpu_seconds=time.process_time() - cpu, raw_rows_persisted=False)
        save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("review", type=Path)
    validate.add_argument("--source", type=Path, default=catalog.DEFAULT_ROOT)
    validate.add_argument("--scratch", type=Path, required=True)
    query = sub.add_parser("snapshots")
    query.add_argument("--revision", required=True)
    query.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = (validate_review(json.loads(args.review.read_text(encoding="utf-8")), args.source, args.scratch)
              if args.action == "validate" else collect_snapshots(args.revision, args.output))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
