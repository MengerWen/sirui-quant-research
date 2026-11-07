"""Audit one Shanghai snapshot market-day against the signed R15 event clocks."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import time

import pandas as pd

from algobench.audits.server_inputs import Budget
from check_factor_candidates_batch4 import admission, moment, publish
from factor_candidates_batch4_sources import CLOCK_SHA, clock_document
from run_factor_candidates_gap import verify_page_clocks
from snapshot import bounded_page_io, io as gateway
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan

DAY = "2026-10-16"
MARKET = "sse"
IDENTITY = "SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS|e514c6381015402693dbe97bc1c15736"
COLUMNS = ("code", "source_event_time", "source_time_basis", "run_id")
RANGES = ((600000, 605999), (688000, 689999))
OFFSETS = (0, 8)
MAX_QUERIES = 40


def windows(day):
    start = pd.Timestamp(f"{day} 09:15:00")
    end = pd.Timestamp(f"{day} 09:35:00")
    return {hours: (start + pd.Timedelta(hours=hours), end + pd.Timedelta(hours=hours))
            for hours in OFFSETS}


def market_codes():
    return tuple(f"{n:06d}" for left, right in RANGES for n in range(left, right + 1))


def census(day, budget):
    """Read nonoverlapping A-share code pages, with no SQL-side aggregation."""
    candidates = windows(day)
    intervals = tuple(DataTimeInterval(str(a), str(b)) for a, b in candidates.values())
    groups = defaultdict(lambda: [0, set()])
    pages = []
    original = bounded_page_io._read_one
    try:
        budget.install("batch4c-clock-identity-census")
        with external_gateway(day, COLUMNS, history=False, date_column="date", physical={}):
            plan = QueryPlan.for_research(
                day, market_codes(), tables=("snapshot",), columns_by_table={"snapshot": COLUMNS},
                data_time_intervals_by_table={"snapshot": intervals}, code_range_page_size=400)
            for codes in plan.code_range_pages():
                spec = plan.code_range_spec("snapshot", codes)
                metrics = StreamMetrics()
                frames = load_table_code_range(spec, arrow_threads=1, metrics=metrics)
                pages.append(dict(code_range=spec.code_range, **{k:getattr(metrics,k) for k in
                    ("query_count","read_rows","retained_rows","bytes_read","max_completed_query_rows")}))
                if metrics.read_rows != metrics.retained_rows and metrics.query_count == 1:
                    raise ValueError("snapshot census returned codes outside its complete page")
                if not frames:
                    continue
                frame = pd.concat(list(frames.values()), ignore_index=True)
                stamps = pd.to_datetime(frame["source_event_time"], format="ISO8601", errors="raise")
                in_any_window = pd.Series(False, index=frame.index)
                for hours, (start, end) in candidates.items():
                    within = stamps.ge(start) & stamps.lt(end)
                    in_any_window |= within
                    for (basis, run), part in frame.loc[within].groupby(
                            ["source_time_basis", "run_id"], dropna=False, sort=False):
                        if pd.isna(basis) or pd.isna(run):
                            raise ValueError("snapshot census contains an empty identity")
                        key = f"{basis}|{run}", hours
                        record = groups[key]
                        record[0] += len(part)
                        record[1].update(part.code.astype(str))
                if not in_any_window.all():
                    raise ValueError("snapshot census returned a timestamp outside both source encodings")
    finally:
        bounded_page_io._read_one = original
    return groups, pages


def probe(day, identity, groups, budget):
    basis, run_id = identity.split("|", 1)
    stocks = set().union(*(record[1] for (key, _), record in groups.items() if key == identity))
    # R15 sampled 600000. If absent in the census, use the first observed stock for this identity.
    code = "600000" if "600000" in stocks or not stocks else min(stocks)
    target = pd.DataFrame([dict(code=code, source_time_basis=basis, run_id=run_id)])
    proof, = verify_page_clocks(target, day, force=True, query_budget=budget)
    samples = proof["samples"]
    if (proof["identity"] != identity or len(samples) != 5 or proof["offset_hours"] not in OFFSETS
            or any(r["code"] != code or r["source_time_basis"] != basis or r["run_id"] != run_id
                   or r["offset_hours"] != proof["offset_hours"] for r in samples)):
        raise ValueError("R15 five-sample, same-stock and same-identity check failed")
    return proof


def classify(groups, rules, probe_result, identity):
    """Use proven offsets. A candidate with an unresolved clock prevents admission."""
    mapping = dict(rules)
    if probe_result:
        mapping[identity] = probe_result["offset_hours"]
    observed = []
    confirmed = []
    unresolved = []
    for (key, hours), (rows, codes) in sorted(groups.items()):
        resolved = mapping.get(key)
        record = dict(identity=key, raw_window_offset_hours=hours, rows=rows, stocks=len(codes),
                      clock_offset_hours=resolved)
        observed.append(record)
        if resolved == hours:
            confirmed.append(record)
        elif resolved is None:
            unresolved.append(record)
    passes = (probe_result is not None and not unresolved
              and {r["identity"] for r in confirmed} == {identity})
    return observed, confirmed, unresolved, passes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--hot", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--day", default=DAY)
    parser.add_argument("--identity", default=IDENTITY)
    parser.add_argument("--probe-only", action="store_true",
                        help="Verify five raw clocks for an identity already covered by a source census")
    args = parser.parse_args()
    day, identity = args.day, args.identity
    if (day, identity) not in ((DAY, IDENTITY), ("2026-10-14",
            "xtp_data_time;receiver_unavailable|zt_20261014_7a319c29415785d2")):
        parser.error("clock audit must match an authorized Shanghai market-day identity")
    if (args.hot.parent != Path("/tmp") or not args.hot.name.startswith("wenjie-fc-round20-")
            or args.out.parent not in {Path("/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4c/")
                                      / run / "clock-audit" for run in
                                      ("fc-batch4c-20261106-r01", "fc-batch4c-20261107-r01")}
            or args.out.name != day.replace("-", "") + "-sse.json"):
        parser.error("use the approved wenjie clock audit and hot directories")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.exists() or (args.hot / "budget.json").exists():
        raise ValueError("clock census already attempted; do not repeat the query budget")
    admitted = admission(args)
    document = clock_document()
    rules = dict(document["base_rules"])
    rules.update(document["by_date"].get(day, {}))
    budget = Budget(args.hot)
    budget.value["XSHG"].update(max_queries=MAX_QUERIES, max_bytes=MAX_QUERIES * ((64 << 20) + 1))
    started, start = moment(), time.perf_counter()
    groups, pages, check = {}, [], None
    census_failure = clock_failure = None
    try:
        if not args.probe_only:
            groups, pages = census(day, budget)
    except (ValueError, OSError, RuntimeError, gateway.DorisQueryError) as error:
        census_failure = f"{type(error).__name__}: {error}"
    if not census_failure:
        try:
            check = probe(day, identity, groups, budget)
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, gateway.DorisQueryError) as error:
            clock_failure = f"{type(error).__name__}: {error}"
    observed, confirmed, unresolved, passes = classify(groups, rules, check, identity)
    if args.probe_only:
        passes = check is not None
    data = dict(schema="factor-candidates-batch4c-clock-audit-v1",
                status="passed" if passes and not census_failure else "stopped",
                date=day, market=MARKET, account="wenjie", revision=args.revision, start=started,
                end=moment(), wall_seconds=time.perf_counter() - start, admission=admitted,
                columns=COLUMNS, code_ranges=RANGES, logical_window=["09:15:00","09:35:00"],
                source_encodings=OFFSETS, r15_clock_sha256=CLOCK_SHA, target=identity,
                probe_only=args.probe_only,
                r15_date_probes=[r for r in document["probes"] if r["date"] == day and r["market"] == MARKET],
                r15_target_offset=rules.get(identity), pages=pages, observed=observed, confirmed=confirmed,
                unresolved=unresolved, offset_probe=check, budget=budget.value["XSHG"],
                census_failure=census_failure, clock_failure=clock_failure, raw_rows_persisted=False)
    receipt = publish(args.out, data)
    print(json.dumps(dict(status=data["status"], receipt=receipt,
                          queries=budget.value["XSHG"]["query_count"])), flush=True)


if __name__ == "__main__":
    main()
