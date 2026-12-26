"""Compare two recorded XSHE clocks. Never infer a capture location or a tradable time."""

import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from snapshot import io
from snapshot.external_snapshot import external_gateway
from snapshot.page_density import density_width
from snapshot.query_plan import QueryPlan

from .flow import DAYS, DECISION, END, FIELDS, LAG_MS, NS, OPEN
from .flow_gate import BOARDS
from .gate import ROOT, publish
from .ledger import require, sha

PRIOR = "cda2fa7176ff2f5656112d344293a9e170879431"
PINS = {
    "2024-09-25": "c8d699911f2fe8745fdc34a4f64e0be72c84120d2fc7496a89694e72dc6fa976",
    "2024-09-26": "184c13234f8bf9f87f9fd31a75f0d4150691ed6496bc4b04b8164d4636b9ac0c",
    "2024-09-27": "cb97365e157731bb32a1cdc397d585fe972c344a2353f07f9a15d1ce3eb20b70",
    "2024-09-30": "1ee249e7259647f6dcbac1863b4bd60c9515339611ffb3f5b2d5e1fb5d4bc759",
}
SNAP = ("code", "source_event_time", "source_receive_time")
TICK = ("code", "data_time", "received_time")
MINUTE = END - 60 * NS


def quantiles(values):
    if not len(values):
        return None
    return dict(
        zip(
            ("min", "p50", "p90", "p99", "max"),
            (
                np.quantile(values, [0, 0.5, 0.9, 0.99, 1], method="higher") / 1e6
            ).tolist(),
            strict=True,
        )
    )


def lag_summary(e, r):
    known = r != np.iinfo("int64").min
    lag = r[known] - e[known]
    positive = lag[lag > 0]
    timely = (r > e) & (r <= DECISION)
    _, counts = np.unique(r[known], return_counts=True)
    return {
        "rows": len(e),
        "null": int((~known).sum()),
        "negative": int((lag < 0).sum()),
        "equal": int((lag == 0).sum()),
        "other_date": int((known & ((r < 0) | (r >= 86400 * NS))).sum()),
        "late": int((r > DECISION).sum()),
        "late_fraction": float((r > DECISION).mean()) if len(r) else None,
        "timely": int(timely.sum()),
        "positive_delay_ms": quantiles(positive),
        "bins": np.bincount(
            np.searchsorted(LAG_MS * 10**6, positive, side="right"),
            minlength=len(LAG_MS) + 1,
        ).tolist(),
        "delay_ge_60s": int((lag >= 60 * NS).sum()),
        "event_sub_ms": int(np.count_nonzero(e % 10**6)),
        "receive_sub_ms": int(np.count_nonzero(r[known] % 10**6)),
        "receive_sub_us": int(np.count_nonzero(r[known] % 1000)),
        "distinct_r": len(counts),
        "shared_r_rows": int(counts[counts > 1].sum()),
        "max_rows_per_r": int(counts.max(initial=0)),
    }


def prior_board(folder, day, name, audit):
    board = audit["boards"][name]
    entries = []
    hashes = []
    offset = 0
    start, stop = BOARDS[name]
    for _ in range(board["pages"]):
        path = folder / name / f"{offset}.json"
        raw = path.read_bytes()
        hashes.append(sha(raw))
        entry = json.loads(raw)
        require(
            entry["date"] == day
            and entry["offset"] == offset
            and 1 <= entry["width"] <= 512,
            "flow page",
        )
        entries.append(entry)
        offset += entry["width"]
    require(
        start + offset == stop
        and sha("".join(hashes).encode()) == board["chain_sha256"],
        "flow chain",
    )
    frames = []
    for part in entries:
        if not part["panel"]:
            continue
        path = folder / name / str(part["panel"]["file"])
        require(
            path.resolve() == folder / name / f"{part['offset']}.parquet", "panel path"
        )
        raw = path.read_bytes()
        require(sha(raw) == part["panel"]["sha256"], "panel digest")
        pf = pq.ParquetFile(pa.BufferReader(raw))
        i = pf.schema.names.index("date")
        for j in range(pf.num_row_groups):
            s = pf.metadata.row_group(j).column(i).statistics
            require(
                s and s.has_min_max and s.null_count == 0 and s.min == s.max == day,
                "panel day",
            )
        columns = [
            "code",
            "date",
            "status",
            *[
                k + "_" + clock + "_ns"
                for k in FIELDS
                for clock in ("event", "received")
            ],
        ]
        frames.append(
            pf.read(columns=columns, use_threads=False).to_pandas(use_threads=False)
        )
    data = pd.concat(frames, ignore_index=True).set_index("code", verify_integrity=True)
    require(
        data.date.eq(day).all()
        and data.index.astype(int).to_series().between(start, stop - 1).all(),
        "panel universe",
    )
    data = data.loc[data.status.eq("ok")]
    stats = board["stats"]
    require(len(data) == stats["status"]["ok"] > 0, "flow coverage")
    summary = {}
    for k in FIELDS:
        e = data[k + "_event_ns"]
        r = data[k + "_received_ns"]
        require(
            (e.ge(OPEN) & e.lt(END) & r.gt(e) & r.le(DECISION)).fillna(False).all(),
            "flow clocks",
        )
        w = stats[k]["open"]
        summary[k] = {
            "rows": w["rows"],
            "late": w["late"],
            "delay_ge_60s": sum(w.get(f"lag{i}", 0) for i in range(15, 19)),
            "event_age_ms": quantiles((DECISION - e).to_numpy(dtype=np.int64)),
            "receive_age_ms": quantiles((DECISION - r).to_numpy(dtype=np.int64)),
        }
    # A lower bound only. Missing packets and processing latency cannot be certified here.
    floor = data[[k + "_received_ns" for k in FIELDS]].max(axis=1).clip(lower=END)
    summary["input_floor_slack_ms"] = quantiles(
        (DECISION - floor).to_numpy(dtype=np.int64)
    )
    summary["at_decision"] = int(floor.eq(DECISION).sum())
    return data.index, summary


def times(column, day):
    if pa.types.is_string(column.type):
        missing = pc.is_in(column, value_set=pa.array(["NULL", r"\N", ""]))
        column = pc.if_else(missing, pa.scalar(None, type=pa.string()), column)
        require(
            pc.all(
                pc.fill_null(
                    pc.match_substring_regex(
                        column, r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(\.\d{1,9})?$"
                    ),
                    True,
                )
            ).as_py(),
            "naive timestamp required",
        )
        column = pc.cast(column, pa.timestamp("ns"))
    require(column.type == pa.timestamp("ns"), "clock precision")
    raw = column.to_numpy().view("i8").copy()
    valid = raw != np.iinfo("int64").min
    raw[valid] -= pd.Timestamp(day).value
    return raw


def read_range(q, codes, k, metrics, load):
    spec = q.code_range_spec(k, codes)
    sql = io.build_select_sql(spec)
    tick = k != "snapshot"
    fields = TICK if tick else SNAP
    table = "`order`" if k == "order" else k
    require(
        q.date in DAYS
        and sql.startswith("SELECT " + ", ".join(fields) + "\nFROM " + table + "\n")
        and f"date = '{q.date}'" in sql
        and f"{fields[1]} >= '{q.date} {'09:34' if tick else '09:30'}:00'" in sql
        and f"{fields[1]} < '{q.date} {'09:35:00' if tick else '09:35:05'}'" in sql
        and f"code >= '{codes[0]}' AND code <= '{codes[-1]}'" in sql,
        "gateway projection",
    )
    m = io.StreamMetrics()
    parts = load(
        spec, metrics=m, arrow_frames=True, arrow_threads=4, query_timeout_seconds=20
    )
    require(
        set(parts).issubset(codes) and sum(map(len, parts.values())) == m.retained_rows,
        "gateway coverage",
    )
    metrics.update(
        {
            key: getattr(m, key)
            for key in (
                "query_count",
                "read_rows",
                "retained_rows",
                "discarded_rows",
                "bytes_read",
                "drain_seconds",
                "parse_seconds",
                "grouping_seconds",
                "elapsed_seconds",
            )
        }
    )
    require(
        metrics["query_count"] <= 160 and metrics["bytes_read"] <= 512 << 20,
        "read budget",
    )
    width = density_width(
        512, [{"bytes": m.bytes_read, "rows": m.read_rows, "codes": len(codes)}]
    )
    if not parts:
        return None, width
    tbl = pa.concat_tables(list(parts.values()))
    e, r = (times(tbl[k], q.date) for k in fields[1:])
    require(
        ((e >= (MINUTE if tick else OPEN)) & (e < (END if tick else DECISION))).all(),
        "time window",
    )
    return pd.DataFrame({"code": tbl["code"].to_numpy(), "e": e, "r": r}), width


def snapshots(day, name, metrics, load):
    start, stop = BOARDS[name]
    codes = tuple(f"{i:06d}" for i in range(start, stop))
    chunks = []
    with external_gateway(day, SNAP, history=False, date_column="date", physical={}):
        q = QueryPlan.for_research(
            day,
            codes,
            tables=("snapshot",),
            columns_by_table={"snapshot": SNAP},
            data_time_intervals_by_table={
                "snapshot": (io.DataTimeInterval(day + " 09:30:00", day + " 09:35:05"),)
            },
        )
        offset, width, count = 0, 80, 0
        while offset < len(codes):
            selected = codes[offset : offset + width]
            row, width = read_range(q, selected, "snapshot", metrics, load)
            if row is not None:
                count += len(row)
                require(count <= 2_000_000, "snapshot memory budget")
                chunks.append(row)
            offset += len(selected)
    require(chunks, "empty snapshot board")
    return pd.concat(chunks, ignore_index=True)


def compare(frame, flow_codes):
    e, r = frame.e.to_numpy(), frame.r.to_numpy()
    valid = (r > e) & (r <= DECISION)
    fresh = frame.loc[valid]
    by = fresh.groupby("code")
    last_e = by.e.max()
    last_r = by.r.max()
    ties = (
        fresh.loc[fresh.r.eq(by.r.transform("max"))]
        .groupby("code")
        .e.agg(["min", "max", "size"])
    )
    newest = DECISION - last_e
    return {
        "all": lag_summary(e, r),
        "opening": lag_summary(e[e < END], r[e < END]),
        "frame_codes": int(frame.code.nunique()),
        "visible_codes": len(last_e),
        "flow_codes": len(flow_codes),
        "flow_visible": int(flow_codes.isin(last_e.index).sum()),
        "flow_without_frame": int((~flow_codes.isin(frame.code)).sum()),
        "fresh_3s": int((newest <= 3 * NS).sum()),
        "fresh_6s": int((newest <= 6 * NS).sum()),
        "fresh_60s": int((newest <= 60 * NS).sum()),
        "latest_event_age_ms": quantiles(newest.to_numpy()),
        "last_receive_age_ms": quantiles((DECISION - last_r).to_numpy()),
        "last_receive_worst_event_age_ms": quantiles(
            (DECISION - ties["min"]).to_numpy()
        ),
        "last_receive_tied_codes": int((ties["size"] > 1).sum()),
        "same_code_r_rows": int(fresh.duplicated(["code", "r"], keep=False).sum()),
        "same_code_r_multi_event_groups": int(
            (fresh.groupby(["code", "r"]).e.nunique() > 1).sum()
        ),
        "visible_r_at_decision": int((last_r == DECISION).sum()),
    }


def sample(day, name, frame, metrics, load):
    # One fixed name per board. W4 retained maxima, not per-event receive batches.
    code = f"{BOARDS[name][0] + 1:06d}"
    q = QueryPlan.for_research(
        day,
        (code,),
        tables=tuple(FIELDS),
        columns_by_table={k: TICK for k in FIELDS},
        data_time_intervals_by_table={
            k: (io.DataTimeInterval(day + " 09:34:00", day + " 09:35:00"),)
            for k in FIELDS
        },
    )
    selected = frame.loc[(frame.code == code) & (frame.e >= MINUTE) & (frame.e < END)]
    records = {"snapshot": selected}
    for k in FIELDS:
        records[k] = read_range(q, (code,), k, metrics, load)[0]
    result = {}
    for k, data in records.items():
        if data is None or data.empty:
            result[k] = {"rows": 0}
            continue
        e, r = data.e.to_numpy(), data.r.to_numpy()
        result[k] = lag_summary(e, r)
        result[k]["r_shared_with_other_sources"] = int(
            np.isin(
                r[r > e],
                np.concatenate(
                    [
                        np.empty(0, dtype="int64"),
                        *[
                            v.r.to_numpy()
                            for j, v in records.items()
                            if j != k and v is not None
                        ],
                    ]
                ),
            ).sum()
        )
    return result


def run_day(day, source, output, revision, load):
    require(day in DAYS and source.name == output.name == day, "isolated day")
    old = (source / "audit.json").read_bytes()
    require(sha(old) == PINS[day], "flow receipt")
    prior = json.loads(old)
    require(
        prior["date"] == day
        and prior["identity"]["revision"] == PRIOR
        and prior["lag_ms_lower_bounds"] == LAG_MS.tolist()
        and prior["decision_ns"] == DECISION
        and prior["identity"]["gateway_sha256"] == sha(Path(io.__file__).read_bytes()),
        "flow version",
    )
    identity = {
        "date": day,
        "revision": revision,
        "flow_sha256": PINS[day],
        "database": io.DB_NAME,
        "gateway_sha256": prior["identity"]["gateway_sha256"],
        "source_sha256": sha(Path(__file__).read_bytes()),
        "arrow": pa.__version__,
        "pandas": pd.__version__,
    }
    output.mkdir(parents=True, exist_ok=True)
    publish(output / "identity.json", identity)
    result = {
        "schema": "xshe.clock.comparison.v1",
        "identity": identity,
        "snapshot_fields": SNAP,
        "tick_fields": TICK,
        "decision_ns": DECISION,
        "lag_ms_lower_bounds": LAG_MS.tolist(),
        "source_capture_verified": False,
        "trading_eligible": False,
        "boards": {},
    }
    for name in BOARDS:
        codes, flow = prior_board(source, day, name, prior)
        path = output / (name + ".json")
        if not path.exists():
            start = time.perf_counter()
            metrics = Counter()
            frame = snapshots(day, name, metrics, load)
            metrics["main_projection_rows"] = len(frame)
            board = {
                "flow": flow,
                "snapshot": compare(frame, codes),
                "minute_probe": sample(day, name, frame, metrics, load),
                "gateway": dict(metrics),
                "wall": time.perf_counter() - start,
            }
            del frame
            publish(path, board)
        part = json.loads(path.read_bytes())
        require(
            part["flow"] == flow
            and part["gateway"]["main_projection_rows"]
            == part["snapshot"]["all"]["rows"],
            "board receipt",
        )
        result["boards"][name] = part
    publish(output / "audit.json", result)
    return sha((output / "audit.json").read_bytes())


def main(day):
    import pwd

    require(
        day in DAYS
        and Path.cwd() == ROOT / "repo"
        and pwd.getpwuid(os.getuid()).pw_name == "wangly"
        and "guard-" in Path("/proc/self/cgroup").read_text()
        and io.DB_NAME == "l2",
        "guard identity",
    )
    require(
        Path(io.__file__).resolve()
        == Path.cwd() / "lv2_snapshot_workspace/src/snapshot/io.py"
        and shutil.disk_usage(ROOT).free >= 8 << 30,
        "gateway or storage",
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    output = ROOT / ("clocks-" + revision[:12]) / day
    digest = run_day(
        day,
        ROOT / ("flow-" + PRIOR[:12]) / day,
        output,
        revision,
        io.load_table_code_range,
    )
    print(json.dumps({"day": day, "digest": digest, "revision": revision}))


if __name__ == "__main__":
    main(sys.argv[1])
