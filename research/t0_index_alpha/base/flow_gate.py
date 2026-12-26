"""Single guarded day. Checkpoint only derived panels and anonymous source statistics."""

import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pandas as pd
import pyarrow as pa
from snapshot import io
from snapshot.account_sql import account_sql_limit
from snapshot.page_density import density_width
from snapshot.query_plan import QueryPlan

from .flow import DAYS, DECISION, FIELDS, LAG_MS, stock
from .gate import ROOT, private_panel, publish
from .ledger import require, sha

BOARDS = {"main": (0, 4000), "growth": (300000, 303000)}


def plan(day, board):
    require(day in DAYS and board in BOARDS, "scope")
    window = io.DataTimeInterval(day + " 09:15:00", day + " 09:35:00")
    codes = tuple(f"{i:06d}" for i in range(*BOARDS[board]))
    return QueryPlan.for_research(
        day,
        codes,
        tables=tuple(FIELDS),
        columns_by_table=FIELDS,
        data_time_intervals_by_table={k: (window,) for k in FIELDS},
    )


def counters():
    return {k: {s: Counter() for s in ("auction", "open", "raw")} for k in FIELDS} | {
        "status": Counter(),
        "quality": Counter(),
        "gateway": Counter(),
    }


def merge(total, part):
    for k, v in part.items():
        if k in FIELDS:
            for win, values in v.items():
                total[k][win].update(values)
        else:
            total[k].update(v)


def page_data(q, codes, load, stats):
    frames = {}
    observations = []
    sql = []
    for kind in FIELDS:
        spec = q.code_range_spec(kind, codes)
        sql.append(io.build_select_sql(spec))
        metrics = io.StreamMetrics()
        frames[kind] = load(
            spec,
            metrics=metrics,
            arrow_frames=True,
            arrow_threads=4,
            query_timeout_seconds=20,
        )
        require(
            set(frames[kind]).issubset(codes)
            and metrics.retained_rows == sum(map(len, frames[kind].values())),
            "unexpected gateway page",
        )
        stats["gateway"].update(
            {
                k: getattr(metrics, k)
                for k in (
                    "query_count",
                    "read_rows",
                    "retained_rows",
                    "discarded_rows",
                    "bytes_read",
                    "drain_seconds",
                    "parse_seconds",
                    "grouping_seconds",
                    "sql_lock_wait_seconds",
                    "elapsed_seconds",
                )
            }
        )
        observations.append(
            {
                "rows": metrics.read_rows,
                "bytes": metrics.bytes_read,
                "codes": len(codes),
            }
        )
    start = time.perf_counter()
    rows = []
    for code in codes:
        row = stock(q.date, code, {k: f.get(code) for k, f in frames.items()}, stats)
        if row is not None:
            stats["gateway"]["amount_ns"] += row.pop("compute_ns")
            if row["status"] == "ok":
                for name in ("net", "order", "cancel"):
                    stats["quality"][name + "_pairs"] += int(
                        row[name + "_buy"] is not None
                    )
            rows.append(row)
    stats["gateway"]["audit_seconds"] += time.perf_counter() - start
    return rows, density_width(512, observations), sha("\n".join(sql).encode())


def checkpoint(root, q, offset, codes, load):
    stem = root / str(offset)
    receipt = stem.with_suffix(".json")
    panel = stem.with_suffix(".parquet")
    if receipt.exists():
        part = json.loads(receipt.read_bytes())
        require(
            part["width"] == len(codes)
            and part["offset"] == offset
            and part["date"] == q.date
            and part["codes_sha256"] == sha("".join(codes).encode()),
            "page keys",
        )
        if part["panel"]:
            require(sha(panel.read_bytes()) == part["panel"]["sha256"], "damaged panel")
        return part
    start = time.perf_counter()
    stats = counters()
    rows, width, sql = page_data(q, codes, load, stats)
    panel_info = None
    if rows:
        # Preserve integer watermarks and 1e-4 yuan amounts even for missing legs.
        frame = pd.DataFrame(rows, dtype=object)
        for k in frame:
            if k.endswith(("_ns", "_used", "_opening", "_1e4")):
                frame[k] = pd.array(frame[k], dtype="Int64")
        panel_info = private_panel(panel, frame)
    part = {
        "offset": offset,
        "width": len(codes),
        "date": q.date,
        "codes_sha256": sha("".join(codes).encode()),
        "next_width": width,
        "sql_sha256": sql,
        "panel": panel_info,
        "stats": stats,
        "wall": time.perf_counter() - start,
    }
    publish(receipt, part)
    return part


def describe(stats):
    distinct = True
    for kind in FIELDS:
        for window in ("auction", "open"):
            z = stats[kind][window]
            n = z["rows"]
            z["late_fraction"] = z["late"] / n if n else None
            z["timely_fraction"] = z["timely"] / n if n else None
            if window == "open":
                distinct &= z["timely"] > 0
    stats["distinct_timely_all_three"] = distinct
    return stats


def run_day(day, root, identity, load, deadline):
    require(day in DAYS, "day")
    root.mkdir(parents=True, exist_ok=True)
    publish(root / "identity.json", identity)
    result = {
        "schema": "xshe.flow.audit.v1",
        "date": day,
        "identity": identity,
        "fields": FIELDS,
        "lag_ms_lower_bounds": LAG_MS.tolist(),
        "trading_eligible": False,
        "decision_ns": DECISION,
        "timezone": "Asia/Shanghai",
        "boards": {},
    }
    cost = Counter()
    for name in BOARDS:
        q = plan(day, name)
        dest = root / name
        dest.mkdir(exist_ok=True)
        offset, width = 0, 80
        total = counters()
        hashes = []
        while offset < len(q.codes):
            if time.monotonic() > deadline:
                print(
                    json.dumps(
                        {
                            "day": day,
                            "board": name,
                            "checkpoint": offset,
                            "status": "time_budget",
                        }
                    ),
                    flush=True,
                )
                return None
            codes = q.codes[offset : offset + width]
            part = checkpoint(dest, q, offset, codes, load)
            hashes.append(sha((dest / f"{offset}.json").read_bytes()))
            merge(total, part["stats"])
            cost.update(part["stats"]["gateway"])
            cost["page_wall"] += part["wall"]
            require(
                cost["bytes_read"] <= 24 << 30 and cost["query_count"] <= 1200,
                "daily budget",
            )
            width = part["next_width"]
            offset += len(codes)
            if len(hashes) % 10 == 0:
                print(
                    json.dumps(
                        {
                            "date": day,
                            "board": name,
                            "pages": len(hashes),
                            "queried": offset,
                            "bytes": cost["bytes_read"],
                            "seconds": cost["page_wall"],
                        }
                    ),
                    flush=True,
                )
        result["boards"][name] = {
            "stats": describe(total),
            "pages": len(hashes),
            "chain_sha256": sha("".join(hashes).encode()),
        }
    result["cost"] = cost
    result["distinct_timely_all_three"] = all(
        b["stats"]["distinct_timely_all_three"] for b in result["boards"].values()
    )
    publish(root / "audit.json", result)
    return result


def main(day):
    import pwd

    require(
        day in DAYS
        and Path.cwd() == ROOT / "repo"
        and pwd.getpwuid(os.getuid()).pw_name == "wangly",
        "runtime",
    )
    require(
        "guard-" in Path("/proc/self/cgroup").read_text() and io.DB_NAME == "l2",
        "guard or source",
    )
    require(shutil.disk_usage(ROOT).free >= 8 << 30, "free space")
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    source = Path(io.__file__).resolve()
    require(
        source == Path.cwd() / "lv2_snapshot_workspace/src/snapshot/io.py",
        "gateway version",
    )
    ident = {
        "revision": rev,
        "date": day,
        "database": io.DB_NAME,
        "gateway_sha256": sha(source.read_bytes()),
        "sql_limit": account_sql_limit(),
        "serial": True,
        "python": sys.version.split()[0],
        "pandas": pd.__version__,
        "arrow": pa.__version__,
    }
    print(json.dumps(ident), flush=True)
    root = ROOT / ("flow-" + rev[:12]) / day
    result = run_day(day, root, ident, io.load_table_code_range, time.monotonic() + 128)
    if result is None:
        return 75
    print(
        json.dumps(
            {
                "day": day,
                "digest": sha((root / "audit.json").read_bytes()),
                "cost": result["cost"],
                "distinct_timely_all_three": result["distinct_timely_all_three"],
            }
        ),
        flush=True,
    )
    return 0 if result["distinct_timely_all_three"] else 65


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
