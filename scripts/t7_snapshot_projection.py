"""T7 input projection through the existing single-day bounded Doris gateway."""
from dataclasses import asdict
from datetime import date
import argparse
import hashlib
import json
from pathlib import Path
import re
from threading import Lock
from time import monotonic
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa

from snapshot import io
from snapshot.account_sql import account_sql_limit
from snapshot.external_snapshot import external_gateway
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

EVENT = "source_event_time"
RECEIPT = ("capture_received_utc_us", "source_receive_time")
LEVELS = tuple(
    f"{side}_{kind}_{index}"
    for side in ("bid", "ask")
    for kind in ("price", "qty")
    for index in range(1, 6)
)
COLUMNS = ("code", EVENT, *RECEIPT, *LEVELS)
CLOCKS = (
    "09:35:00", "09:35:05", "09:35:15", "09:35:30", "09:36:00",
    "11:00:00", "11:15:00", "11:29:59", "14:27:00", "14:42:00", "14:56:59",
)
INPUTS = (
    "code", "adv", "liq", "limit_up", "limit_down",
    "g2", "raw_25ens", "residual_25ens", "residual_neutral_25ens",
)
ROOT = Path("/tmp/wangly-t7-24day-l5-20261204")
DAY_SHA = "bde51ace2c172ea32686ca52a4556397d1ce1743dd7991df478ef09ab0b61f19"
AUDIT_LOCK = Lock()


def day_intervals(day):
    merged = []
    for clock in CLOCKS:
        target = pd.Timestamp(f"{day} {clock}")
        start, end = target - pd.Timedelta(seconds=9), target + pd.Timedelta(seconds=1)
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return tuple(io.DataTimeInterval(str(start), str(end)) for start, end in merged)


def project_day(root, day, pool):
    expected = tuple(pool.code)
    allowed = set(expected)
    telemetry = []
    frames = []
    audit = root / "sql.jsonl"
    started = monotonic()
    with external_gateway(day, COLUMNS, history=False, date_column="date", physical={}):
        existing_renderer = io.build_select_sql

        def audited_sql(spec):
            sql = re.sub(r"\bFROM\s+snapshot\b", "FROM l2.snapshot", existing_renderer(spec))
            dates = re.findall(r"\bdate\s*=\s*'([^']+)'", sql)
            lo, hi = spec.code_range
            if (dates != [day] or "FROM l2.snapshot" not in sql
                or f"code >= '{lo}'" not in sql or f"code <= '{hi}'" not in sql
                or not {lo, hi} <= allowed
                or re.search(r"\b(?:OFFSET|LIMIT|JOIN|UNION|BETWEEN)\b|\bIN\s*\(", sql, re.I)):
                raise ValueError("unexpected query shape")
            record = dict(date=day, range_start=lo, range_end=hi, seconds=monotonic()-started,
                          sql_sha256=hashlib.sha256(sql.encode()).hexdigest())
            with AUDIT_LOCK, audit.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record) + "\n")
            return sql

        plan = QueryPlan.for_research(
            day, expected, tables=("snapshot",), columns_by_table={"snapshot": COLUMNS},
            data_time_intervals_by_table={"snapshot": day_intervals(day)},
        )
        with patch.object(io, "build_select_sql", audited_sql):
            for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry.append):
                if not stock.snapshot.empty:
                    frames.append(stock.snapshot)
    if len(telemetry) != 1:
        raise ValueError("one snapshot stream per date is required")
    raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)
    raw[EVENT] = pd.to_datetime(raw[EVENT], format="mixed", errors="raise")
    origin = pd.Timestamp(day)
    if not raw[EVENT].dt.normalize().eq(origin).all():
        raise ValueError("unexpected snapshot date")
    # Receipt semantics mirror factor_candidates_batch4_sources.arrival_times.
    # Capture is a UTC epoch in microseconds. A fallback source stamp needs an
    # explicit timezone and is admissible only on the same date at/after event.
    capture = pd.to_numeric(raw[RECEIPT[0]], errors="coerce")
    epoch = pd.to_datetime(capture.where(capture.gt(0)), unit="us", utc=True, errors="coerce")
    receipt = raw[RECEIPT[1]].astype("string")
    zoned = receipt.where(receipt.str.contains(r"(?:Z|[+-][0-9]{2}:?[0-9]{2})$", na=False))
    reported = pd.to_datetime(zoned, format="ISO8601", utc=True, errors="coerce")
    arrival = epoch.fillna(reported).dt.tz_localize(None) + pd.Timedelta(hours=8)
    valid = arrival.dt.normalize().eq(origin) & arrival.ge(raw[EVENT])
    arrival = arrival.where(valid)
    code_index = pd.Index(expected).get_indexer(raw.code)
    if np.any(code_index < 0):
        raise ValueError("gateway returned an out-of-pool code")
    matrix = np.column_stack((
        code_index,
        (raw[EVENT] - origin).dt.total_seconds().to_numpy(),
        (arrival - origin).dt.total_seconds().to_numpy(),
        raw[list(LEVELS)].apply(pd.to_numeric, errors="raise").to_numpy(dtype=float, na_value=np.nan),
    ))
    receipt_sample = {
        "raw_rows": len(matrix),
        "verified_receipts": int(valid.sum()),
        "capture_rejected_or_missing": int((~epoch.notna()).sum()),
        "source_zoned_present": int(reported.notna().sum()),
    }
    if valid.any():
        delays = (arrival[valid] - raw.loc[valid, EVENT]).dt.total_seconds().to_numpy()
        receipt_sample.update(p50_seconds=float(np.median(delays)), p99_seconds=float(np.quantile(delays, .99)))
    work = root / f"{day}.partial"
    with work.open("wb") as out:
        np.asarray([len(pool), len(raw)], dtype="<u8").tofile(out)
        pool[list(INPUTS)].to_numpy(dtype="<f8", na_value=np.nan).tofile(out)
        matrix.astype("<f8", copy=False).tofile(out)
    info = dict(sql=asdict(telemetry[0]), receipts=receipt_sample,
                wall_seconds=monotonic()-started, pool=len(pool),
                bytes=work.stat().st_size, sha256=hashlib.file_digest(work.open("rb"), "sha256").hexdigest())
    sidecar = root / f"{day}.json.partial"
    sidecar.write_text(json.dumps(info, allow_nan=False), encoding="utf-8")
    work.replace(root / f"{day}.bin")
    sidecar.replace(root / f"{day}.json")
    print(json.dumps({"date": day, "queries": info["sql"]["query_count"],
                      "wall_seconds": info["wall_seconds"], **receipt_sample}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only")
    args = parser.parse_args()
    if ROOT.resolve() != ROOT or account_sql_limit() != 2:
        raise ValueError("task root or shared account SQL limit differs")
    selection_file = ROOT / "selection.json"
    if hashlib.sha256(selection_file.read_bytes()).hexdigest() != DAY_SHA:
        raise ValueError("pre-registered day selection SHA differs")
    dates = sorted(json.loads(selection_file.read_bytes()))
    if len(dates) != 24 or not all(
        date.fromisoformat(day).isoformat() == day and "2024-07-01" <= day <= "2026-10-30"
        for day in dates
    ):
        raise ValueError("authorized exactly 24 historical days")
    if args.only and args.only not in dates:
        raise ValueError("probe must belong to the registered 24-day sample")
    pool = pd.read_csv(ROOT / "pool.csv.gz", dtype={"date": "string", "code": "string"})
    if set(pool.date) != set(dates) or pool.duplicated(["date", "code"]).any():
        raise ValueError("input pool must match all authorized dates")
    if not pool.code.str.fullmatch(r"(?:00|30)[0-9]{4}").all():
        raise ValueError("unexpected security in Shenzhen stock pool")
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    for day in [args.only] if args.only else dates:
        data_file, info_file = (ROOT / f"{day}.bin", ROOT / f"{day}.json")
        if data_file.exists() and info_file.exists():
            info = json.loads(info_file.read_text(encoding="utf-8"))
            with data_file.open("rb") as body:
                if (data_file.stat().st_size != info["bytes"]
                    or hashlib.file_digest(body, "sha256").hexdigest() != info["sha256"]):
                    raise ValueError("completed day payload integrity differs")
            continue
        project_day(ROOT, day, pool.loc[pool.date.eq(day)].sort_values("code"))


if __name__ == "__main__":
    main()

