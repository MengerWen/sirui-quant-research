"""Source-bound market-day reductions and comparisons for round 20."""
from __future__ import annotations

from collections import defaultdict
from functools import partial
import json
import re
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

from algobench.artifact_io import sha256
from algobench.factor_candidates_gap import TIME_BASES, normalized_snapshots
import factor_candidates_batch4 as math4
import factor_candidates_batch4_sources as sources
from snapshot import io as gateway
from snapshot.external_snapshot import event_time_sql, external_gateway
from snapshot.io import StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan

SUPPLEMENT = sources.REPO / "PLAN/factor_candidates_batch4c_clock_supplement_v1.json"
MAX_DECODED = 512 << 20
FIELDS = ("mapping_status", "schema_version")
METRICS = ("query_count", "read_rows", "retained_rows", "bytes_read",
           "sql_lock_wait_seconds", "trading_window_wait_seconds", "parse_seconds")
KEY_FIELDS = ["date", "market", "source_identity", "code"]
CORE_FIELDS = [*KEY_FIELDS, *math4.PRIMITIVES]
BOOK = ("bid", "ask", "bid_qty", "ask_qty")
COMPARISON_FIELDS = {
    "grid_path": ("grid_path",),
    "auction": ("auction",),
    "two_sided_book": BOOK,
    "book_age_seconds": ("book_age_seconds",),
    "event_auction": ("event_auction",),
    "event_two_sided_book": tuple("event_" + field for field in BOOK),
    "event_book_age_seconds": ("event_book_age_seconds",),
}


def supplemental_clocks(base):
    doc = json.loads(SUPPLEMENT.read_bytes())
    if (doc["schema"] != "factor-candidates-batch4c-clock-supplement-v1"
            or doc["r15_sha256"] != sources.CLOCK_SHA or doc["selection"] is not None):
        raise ValueError("batch 4c supplement is not clock-only or not based on signed R15")
    result = {}
    for row in doc["entries"]:
        basis, run = row["source_time_basis"], row["run_id"]
        identity = f"{basis}|{run}"
        key = row["date"], row["market"]
        offset = row["offset_hours"]
        if (key[1] not in ("sse", "szse") or basis not in TIME_BASES
                or not re.fullmatch(r"[A-Za-z0-9_-]+", run) or type(offset) is not int or offset not in (0, 8)):
            raise ValueError("invalid date-market clock supplement")
        if identity in base["base_rules"] or identity in base["by_date"].get(key[0], {}):
            raise ValueError("a supplement cannot override R15")
        additions = result.setdefault(key, {})
        if identity in additions:
            raise ValueError("duplicate date-market clock supplement")
        evidence = json.loads((sources.REPO / row["evidence"]).read_bytes())
        probe = evidence["offset_probe"]
        if (evidence["date"] != key[0] or evidence["market"] != key[1]
                or evidence["census_receipt"]["sha256"] != row["native_receipt_sha256"]
                or probe["identity"] != identity or probe["offset_hours"] != offset
                or len(probe["samples"]) != 5 or any(s["offset_hours"] != offset for s in probe["samples"])):
            raise ValueError("clock supplement does not match five signed samples")
        additions[identity] = offset
    return result, sha256(SUPPLEMENT)


def bounded_clock_sql(spec, rules):
    """Restrict even unregistered sources to the requested raw clock encodings."""
    windows = []
    for offset in (0, 8):
        for interval in spec.data_time_intervals:
            start = pd.Timestamp(interval.start_inclusive) + pd.Timedelta(hours=offset)
            end = pd.Timestamp(interval.end_exclusive) + pd.Timedelta(hours=offset)
            windows.append(f"(source_event_time >= '{start}' AND source_event_time < '{end}')")
    if not windows:
        raise ValueError("source-only snapshot queries require explicit half-open windows")
    return event_time_sql(spec, rules) + " AND (" + " OR ".join(windows) + ")"


def record_inventory(raw, inventory):
    for (basis, run), frame in raw.groupby(["source_time_basis", "run_id"], sort=False, dropna=False):
        identity = f"{'<NULL>' if pd.isna(basis) else basis}|{'<NULL>' if pd.isna(run) else run}"
        total = inventory.setdefault(identity, dict(rows=0, codes=set(), layouts={}))
        total["rows"] += len(frame)
        total["codes"].update(frame.code.astype(str))
        for pair, count in frame.groupby(list(FIELDS), dropna=False).size().items():
            layout = tuple(None if pd.isna(value) else str(value) for value in pair)
            total["layouts"][layout] = total["layouts"].get(layout, 0) + int(count)


def summarize_inventory(inventory):
    return [
        dict(identity=key, rows=state["rows"], stocks=len(state["codes"]),
             layouts=[dict(mapping_status=layout[0], schema_version=layout[1], rows=count)
                      for layout, count in sorted(state["layouts"].items(), key=lambda x: repr(x[0]))])
        for key, state in sorted(inventory.items())
    ]


def acquire_market_day(day, market, codes, clocks, supplements):
    started, cpu = time.perf_counter(), time.process_time()
    if not codes:
        raise ValueError(f"empty signed stock pool for {day}/{market}")
    rules = dict(clocks["base_rules"])
    rules.update(clocks["by_date"].get(day, {}))
    rules.update(supplements.get((day, market), {}))
    formal = day >= sources.FORMAL_FIRST
    columns = (*(sources.SNAPSHOT_COLUMNS if formal else sources.COLUMNS), *FIELDS)
    inventory = {}
    reductions = defaultdict(list)
    metrics_total = dict.fromkeys(METRICS, 0)
    max_rows = split_pages = 0
    with external_gateway(day, columns, history=False, date_column="date", physical={}, clock_rules=rules), \
            patch.object(gateway, "build_select_sql", partial(bounded_clock_sql, rules=rules)):
        plan = QueryPlan.for_research(day, codes, tables=("snapshot",), columns_by_table={"snapshot": columns},
                                      data_time_intervals_by_table={"snapshot": sources.snapshot_intervals(day)})
        for block in plan.code_range_blocks():
            pos, width = 0, 128
            while pos < len(block):
                page = block[pos:pos + width]
                metrics = StreamMetrics()
                pieces = load_table_code_range(plan.code_range_spec("snapshot", page),
                                               arrow_threads=1, metrics=metrics)
                for key in METRICS:
                    metrics_total[key] += getattr(metrics, key)
                max_rows = max(max_rows, metrics.max_completed_query_rows)
                if not pieces:
                    pos += len(page)
                    continue
                frame = pd.concat(list(pieces.values()), ignore_index=True)
                used = int(frame.memory_usage(index=True, deep=True).sum())
                if used > MAX_DECODED:
                    if len(page) == 1:
                        raise ValueError(f"decoded snapshot page exceeds its memory cap: {day}/{market}/{page[0]}")
                    width = len(page) // 2
                    split_pages += 1
                    del pieces, frame
                    continue
                record_inventory(frame, inventory)
                if set(inventory) <= rules.keys():
                    for (basis, run), part in frame.groupby(["source_time_basis", "run_id"], sort=False):
                        key = f"{basis}|{run}"
                        normalized = normalized_snapshots(part, rules)
                        if formal:
                            normalized["arrival_time"] = sources.arrival_times(normalized, day)
                        reductions[key].extend(sources.snapshot_page(normalized, day, keep_comparison=True))
                pos += len(page)
                width = max(1, min(512, width * 2,
                    int(800_000 * len(page) / max(1, metrics.read_rows)),
                    int((48 << 20) * len(page) / max(1, metrics.bytes_read)),
                    int(MAX_DECODED * len(page) / max(1, used))))
                del pieces, frame
    if not inventory:
        raise ValueError(f"no snapshots in allowed windows for {day}/{market}")
    unknown = sorted(set(inventory) - rules.keys())
    if unknown:
        status, tables = "skipped_unknown_clock", {}
    else:
        status = "mixed" if len(inventory) > 1 else "single"
        tables = {}
        for identity, values in sorted(reductions.items()):
            f = pd.DataFrame(values).assign(market=market, source_identity=identity)
            if f.duplicated(KEY_FIELDS).any() or len(f) != len(inventory[identity]["codes"]):
                raise ValueError(f"source coverage or duplicate market-day key: {day}/{market}/{identity}")
            tables[identity] = (f.reindex(columns=CORE_FIELDS) if status == "single"
                                else f.reindex(columns=list(dict.fromkeys(
                                    [*CORE_FIELDS, *(c for cols in COMPARISON_FIELDS.values() for c in cols),
                                     "event_auction_ambiguous"]))))
        if set(tables) != set(inventory):
            raise ValueError(f"a known identity did not produce a market-day reduction: {day}/{market}")
    return tables, dict(date=day, market=market, status=status, unknown=unknown, pool_stocks=len(codes),
                        identities=summarize_inventory(inventory), **metrics_total,
                        max_page_rows=max_rows, decoded_page_splits=split_pages,
                        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)


def _grid_array(series):
    missing = np.full(60, np.nan)
    return np.stack([value if isinstance(value, (list, np.ndarray)) else missing for value in series])


def _same_cells(left, right):
    return (left == right) | (np.isnan(left) & np.isnan(right))


def compare_tables(left, right, *, examples=5):
    """Compare all stocks by key. Missing values never enter the agreement denominator."""
    a, b = (x.set_index("code").sort_index() for x in (left, right))
    if not a.index.is_unique or not b.index.is_unique:
        raise ValueError("duplicate stock in a mixed source object")
    keys = a.index.union(b.index)
    a, b = a.reindex(keys), b.reindex(keys)
    output = {}
    for label, cols in COMPARISON_FIELDS.items():
        if label == "grid_path":
            x, y = _grid_array(a[cols[0]]), _grid_array(b[cols[0]])
            if x.shape[1] != 60 or y.shape[1] != 60:
                raise ValueError("grid path does not have 60 slots")
            have_x, have_y = np.isfinite(x).any(axis=1), np.isfinite(y).any(axis=1)
        else:
            x, y = (f[list(cols)].to_numpy(float) for f in (a, b))
            have_x, have_y = np.isfinite(x).all(axis=1), np.isfinite(y).all(axis=1)
        both = have_x & have_y
        same = _same_cells(x, y)
        equal = both & same.all(axis=1)
        pairs = int(both.sum())
        output[label] = dict(compared=pairs, equal=int(equal.sum()),
                             agreement=float(equal.sum()/pairs) if pairs else None,
                             left_only=int((have_x & ~have_y).sum()), right_only=int((~have_x & have_y).sum()),
                             neither=int((~have_x & ~have_y).sum()), examples=[])
        disagree = np.flatnonzero((both & ~equal) | (have_x ^ have_y))
        for i in disagree[:examples]:
            differing = np.flatnonzero(~same[i])
            item = {"code": str(keys[i]), "reason": "value_difference" if both[i] else "one_missing"}
            if label == "grid_path":
                slots = differing[:6]
                item.update(slots=slots.tolist(), differing_slots=len(differing),
                            left=x[i,slots].tolist(), right=y[i,slots].tolist())
            else:
                item.update(left=x[i].tolist(), right=y[i].tolist())
            output[label]["examples"].append(item)
        if label == "grid_path":
            paired_slots = np.isfinite(x) & np.isfinite(y)
            compared_slots = int(paired_slots.sum())
            output[label]["compared_slots"] = compared_slots
            output[label]["equal_slots"] = int((paired_slots & same).sum())
    return dict(left_stocks=len(left), right_stocks=len(right), stock_union=len(keys),
                stocks_on_both=len(set(left.code) & set(right.code)), fields=output)
