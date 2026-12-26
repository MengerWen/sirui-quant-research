"""Four prior-session security rosters and a separate narrow XSHE BBO audit."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.anchors import l1_io
from snapshot import io
from snapshot.external_snapshot import external_gateway
from snapshot.page_density import density_width
from snapshot.query_plan import QueryPlan

from .clocks import SNAP, quantiles, times
from .flow import DAYS, DECISION, NS
from .gate import ROOT, publish
from .ledger import require, sha

PRIOR = dict(zip(DAYS, ("2024-09-24", *DAYS[:3]), strict=True))
SCOPE = "prior_session_reference"
MASTER = (
    "order_book_id",
    "date",
    "exchange",
    "status",
    "listed_date",
    "de_listed_date",
)
RANGES = {
    "XSHG": (("600000", "605999"), ("688000", "688999")),
    "XSHE": (("000000", "003999"), ("300000", "302999")),
}
BOARD = {
    "sh_main": r"60[0135][0-9]{3}",
    "star": r"688[0-9]{3}",
    "sz_main": r"00[0-3][0-9]{3}",
    "growth": r"30[0-2][0-9]{3}",
}
BBO = ("bid_price_1", "ask_price_1", "bid_qty_1", "ask_qty_1")
FIELDS = (*SNAP, *BBO)
CUTOFF = {"04": DECISION - NS, "05": DECISION}


def digest(path):
    return sha(path.read_bytes())


def read(path):
    return json.loads(path.read_bytes())


def members(codes, board):
    return tuple(c for c in codes if re.fullmatch(BOARD[board], c))


def reference(day, source):
    prior = PRIOR[day]
    return derive_parent(day, prior, read(source), digest(source))


def derive_parent(day, prior, raw, source_sha256):
    require(
        raw["date"] == prior
        and raw["provider"] == "DorisL1"
        and raw["table"] == "instrument_daily",
        "master partition",
    )
    df = pd.DataFrame(raw["records"])
    require(
        set(df) == set(MASTER)
        and df.date.notna().all()
        and df.date.eq(prior).all()
        and df[["order_book_id", "exchange"]].notna().all().all()
        and df.order_book_id.is_unique,
        "master identity",
    )
    code = df.order_book_id.str.slice(0, 6)
    require((code + "." + df.exchange).eq(df.order_book_id).all(), "exchange suffix")
    eligible = (
        df.exchange.eq("XSHE") & code.str.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}")
    ) | (df.exchange.eq("XSHG") & code.str.fullmatch(r"(?:60[0135]|688)[0-9]{3}"))
    df = df[eligible].copy()
    df["code"] = code.loc[df.index]
    listed = pd.to_datetime(df.listed_date, errors="coerce")
    end = df.de_listed_date.fillna("").replace(
        {"0000-00-00": "", "None": "", "NaT": ""}
    )
    delisted = pd.to_datetime(end, errors="coerce")
    require(
        listed.notna().all() and (end.eq("") | delisted.notna()).all(), "listing dates"
    )
    keep = listed.le(prior) & (delisted.isna() | delisted.ge(prior))
    selected = df[keep]
    codes = sorted(selected.code.tolist())
    boards = {k: len(members(codes, k)) for k in BOARD}
    require(
        min(boards.values()) > 0
        and len(codes) == sum(boards.values()) == len(set(codes)) <= 8192,
        "four boards",
    )
    packet = {
        "date": day,
        "prior_date": prior,
        "scope": SCOPE,
        "source_sha256": source_sha256,
        "codes": codes,
    }
    counts = {
        "boards": boards,
        "total": len(codes),
        "outside_segments": int((~eligible).sum()),
        "outside_listing": int((~keep).sum()),
        "status": {
            x: dict(
                Counter(
                    selected.loc[selected.exchange.eq(x), "status"].fillna("missing")
                )
            )
            for x in RANGES
        },
    }
    return packet, counts


def fetch_master(prior, identity, reader):
    require(prior in PRIOR.values(), "reference day")
    pages = []
    frames = [
        l1_io.fetch_l1_day(
            "instrument_daily",
            day=prior,
            exchange=x,
            ranges=ranges,
            columns=MASTER,
            telemetry=pages.append,
            reader=partial(reader, timeout_s=20),
        )
        for x, ranges in RANGES.items()
    ]
    frame = pd.concat(frames, ignore_index=True)
    require(
        sum(p["retained_rows"] for p in pages if p["status"] == "complete")
        == len(frame)
        and sum(p["bytes_read"] for p in pages) <= 16 << 20,
        "master coverage",
    )
    return dict(
        **identity,
        date=prior,
        table="instrument_daily",
        pages=pages,
        records=json.loads(frame.to_json(orient="records")),
    )


def freeze(root, revision, reader):
    cache = root / "anchors/raw/reference"
    universe = root / "universe"
    for folder in (cache, universe):
        folder.mkdir(parents=True, exist_ok=True)
    batch = cache / "batch.json"
    if not batch.exists():
        publish(
            batch,
            {
                "provider": "DorisL1",
                "fetched_at": datetime.now(UTC).isoformat(),
                "revision": revision,
            },
        )
    identity = read(batch)
    if any(not (cache / (d + ".json")).exists() for d in PRIOR.values()):
        require(
            datetime.fromisoformat(identity["fetched_at"]).date()
            == datetime.now(UTC).date(),
            "mixed generation dates",
        )
    require(
        identity["revision"] == revision and identity["provider"] == "DorisL1", "batch"
    )
    result = dict(**identity, scope=SCOPE, preopen_verified=False, days={})
    for day, prior in PRIOR.items():
        source = cache / (prior + ".json")
        path = universe / (day + ".json")
        if not source.exists():
            require(
                not path.exists() and not (root / "roster.json").exists(),
                "missing frozen source",
            )
            publish(source, fetch_master(prior, identity, reader))
        raw = read(source)
        require(all(raw[k] == v for k, v in identity.items()), "batch mismatch")
        packet, counts = reference(day, source)
        publish(path, packet)
        result["days"][day] = dict(
            **counts,
            path=str(path),
            prior_date=prior,
            source_sha256=digest(source),
            sha256=digest(path),
            queries=len(raw["pages"]),
            bytes_read=sum(p["bytes_read"] for p in raw["pages"]),
            seconds=sum(p["seconds"] for p in raw["pages"]),
        )
    publish(root / "roster.json", result)
    return digest(root / "roster.json")


def frozen(root, revision, pin):
    manifest = root / "roster.json"
    require(digest(manifest) == pin, "roster pin")
    batch = read(manifest)
    require(
        batch["revision"] == revision
        and batch["scope"] == SCOPE
        and set(batch["days"]) == set(DAYS),
        "roster batch",
    )
    lists = {}
    for day, prior in PRIOR.items():
        path = root / "universe" / (day + ".json")
        source = root / "anchors/raw/reference" / (prior + ".json")
        item = batch["days"][day]
        require(
            digest(path) == item["sha256"] and digest(source) == item["source_sha256"],
            "partition pin",
        )
        packet, counts = reference(day, source)
        require(
            packet == read(path) and counts["boards"] == item["boards"],
            "frozen contents",
        )
        lists[day] = packet["codes"]
    return lists


def fetch_quotes(day, codes, load):
    require(
        day in DAYS
        and codes
        and codes == tuple(sorted(set(codes)))
        and any(members(codes, b) == codes for b in ("sz_main", "growth")),
        "isolated XSHE board",
    )
    start, end = day + " 09:34:40", day + " 09:35:05"
    chunks = []
    metrics = Counter()
    sql_hashes = []
    with external_gateway(day, FIELDS, history=False, date_column="date", physical={}):
        plan = QueryPlan.for_research(
            day,
            codes,
            tables=("snapshot",),
            columns_by_table={"snapshot": FIELDS},
            data_time_intervals_by_table={
                "snapshot": (io.DataTimeInterval(start, end),)
            },
        )
        for block in plan.code_range_blocks():
            offset, width = 0, 80
            while offset < len(block):
                page = block[offset : offset + width]
                spec = plan.code_range_spec("snapshot", page)
                sql = io.build_select_sql(spec)
                require(
                    sql.startswith("SELECT " + ", ".join(FIELDS) + "\nFROM snapshot\n")
                    and f"date = '{day}'" in sql
                    and f"source_event_time >= '{start}'" in sql
                    and f"source_event_time < '{end}'" in sql
                    and f"code >= '{page[0]}' AND code <= '{page[-1]}'" in sql,
                    "snapshot projection",
                )
                sql_hashes.append(sha(sql.encode()))
                m = io.StreamMetrics()
                parts = load(
                    spec,
                    metrics=m,
                    arrow_frames=True,
                    arrow_threads=4,
                    query_timeout_seconds=20,
                )
                require(
                    set(parts).issubset(page)
                    and sum(map(len, parts.values())) == m.retained_rows,
                    "snapshot membership",
                )
                metrics.update(
                    {
                        k: getattr(m, k)
                        for k in (
                            "query_count",
                            "read_rows",
                            "retained_rows",
                            "discarded_rows",
                            "bytes_read",
                            "elapsed_seconds",
                        )
                    }
                )
                require(
                    metrics["bytes_read"] <= 64 << 20
                    and metrics["retained_rows"] <= 100000
                    and metrics["query_count"] <= 64,
                    "snapshot budget",
                )
                chunks.extend(parts.values())
                width = density_width(
                    512,
                    [{"bytes": m.bytes_read, "rows": m.read_rows, "codes": len(page)}],
                )
                offset += len(page)
    rows = pa.concat_tables(chunks).select(FIELDS).to_pylist() if chunks else []
    return {
        "date": day,
        "rows": rows,
        "gateway": dict(metrics),
        "sql_sha256": sql_hashes,
    }


def decode(raw, day, codes):
    require(
        raw["date"] == day
        and day in DAYS
        and len(raw["rows"]) == raw["gateway"]["retained_rows"],
        "snapshot date or rows",
    )
    if not raw["rows"]:
        return pd.DataFrame(columns=["code", "e", "r", *BBO, "valid"])
    table = pa.Table.from_pylist(
        raw["rows"], schema=pa.schema([(c, pa.string()) for c in FIELDS])
    )
    e, r = (times(table[c], day) for c in SNAP[1:])
    df = pd.DataFrame({"code": table["code"].to_numpy(), "e": e, "r": r})
    require(
        df.code.isin(codes).all()
        and ((e >= DECISION - 25 * NS) & (e < DECISION)).all(),
        "snapshot bounds",
    )
    valid = np.ones(len(df), dtype=bool)
    for col, scale in zip(BBO, (100, 100, 1, 1), strict=True):
        value = pd.to_numeric(table[col].to_pandas(), errors="coerce").to_numpy(
            dtype=float
        )
        units = value * scale
        valid &= (
            np.isfinite(units) & (units >= 1) & (np.abs(units - np.rint(units)) < 1e-7)
        )
        df[col] = value
    df["valid"] = valid & (df.bid_price_1 < df.ask_price_1)
    return df


def at_cutoff(df, codes, cut):
    # Resolve the raw last receipt first. A bad or ambiguous last book has no fallback.
    seen = (
        df[(df.r > df.e) & (df.r <= cut)].sort_values(["code", "r", "e", *BBO]).copy()
    )
    keys = ["code", "r"]
    seen["same"] = seen.duplicated(keys, keep=False)
    distinct = seen.drop_duplicates([*keys, "e", *BBO]).copy()
    distinct["conflict"] = distinct.duplicated(keys, keep=False)
    frames = distinct.drop_duplicates(keys, keep="last").copy()
    frames["ok"] = frames.valid.eq(True) & ~frames.same
    last = frames.drop_duplicates("code", keep="last").set_index("code")
    unique = last.loc[~last.conflict]
    ages = DECISION - unique.e.to_numpy(dtype="int64")
    valid = unique.ok.to_numpy(dtype=bool)
    boundary = cut - 15 * NS
    prev = frames[frames.r <= boundary].drop_duplicates("code", keep="last")
    active = frames[frames.r > boundary]
    chain = pd.concat([prev, active], ignore_index=True)
    group = chain.groupby("code")
    ordered = chain.e.gt(group.e.shift()) | group.cumcount().eq(0)
    path = (ordered & chain.ok).groupby(chain.code).all()
    pair = pd.Index(prev.code).intersection(active.code)
    good = pair.intersection(path[path].index)
    stats = {
        "visible": len(last),
        "no_frame": len(codes) - len(last),
        "event_age_ms": quantiles(ages),
        "receive_age_ms": quantiles(DECISION - last.r.to_numpy(dtype="int64")),
        "fresh3": int((ages <= 3 * NS).sum()),
        "fresh6": int((ages <= 6 * NS).sum()),
        "valid": int(valid.sum()),
        "valid3": int(((ages <= 3 * NS) & valid).sum()),
        "valid6": int(((ages <= 6 * NS) & valid).sum()),
        "same_r_codes": int(frames.loc[frames.same, "code"].nunique()),
        "conflict_codes": int(frames.loc[frames.conflict, "code"].nunique()),
        "conflict_groups": int(frames.conflict.sum()),
        "latest_conflict": int(last.conflict.sum()),
        "latest_same": int(last.same.sum()),
        "predecessor": len(prev),
        "predecessor_valid": int(prev.ok.sum()),
        "pair": len(pair),
        "ordered_valid_path": len(good),
        "path_valid3": int((unique.index.isin(good) & (ages <= 3 * NS)).sum()),
        "path_valid6": int((unique.index.isin(good) & (ages <= 6 * NS)).sum()),
        "predecessor_gap_ms": quantiles(boundary - prev.r.to_numpy(dtype="int64")),
    }
    return stats, last


def compare(df, codes):
    a, early = at_cutoff(df, codes, CUTOFF["04"])
    b, late = at_cutoff(df, codes, CUTOFF["05"])
    both = early.index[early.ok].intersection(late.index[late.ok])
    changes = early.loc[both, list(BBO)].ne(late.loc[both, list(BBO)])
    return {
        "total": len(codes),
        "raw_rows": len(df),
        "raw_absent": len(codes) - df.code.nunique(),
        "invalid_clock_rows": int((df.r <= df.e).sum()),
        "late_rows": int((df.r > DECISION).sum()),
        "04": a,
        "05": b,
        "new_visible": len(late) - len(early),
        "new_frame": int(early.r.ne(late.loc[early.index, "r"]).sum()),
        "both_valid": len(both),
        "bbo_changed": int(changes.any(axis=1).sum()),
        "price_changed": int(changes.iloc[:, :2].any(axis=1).sum()),
        "size_changed": int(changes.iloc[:, 2:].any(axis=1).sum()),
        "gained_valid": b["valid"] - len(both),
        "lost_valid": a["valid"] - len(both),
    }


def audit(root, revision, pin, load):
    lists = frozen(root, revision, pin)
    result = {
        "revision": revision,
        "roster_sha256": pin,
        "scope": SCOPE,
        "preopen_verified": False,
        "trade_eligible": False,
        "projection": list(FIELDS),
        "event_window": "[09:34:40,09:35:05)",
        "age_origin": "09:35:05",
        "days": {},
    }
    for day, codes in lists.items():
        folder = root / "bbo" / day
        folder.mkdir(parents=True, exist_ok=True)
        boards = {}
        for board in ("sz_main", "growth"):
            subset = members(codes, board)
            path = folder / (board + ".json")
            if not path.exists():
                require(
                    not (folder / "audit.json").exists()
                    and not (root / "audit.json").exists(),
                    "missing frozen quotes",
                )
                raw = fetch_quotes(day, subset, load)
                decode(raw, day, subset)
                publish(path, dict(**raw, board=board, roster_sha256=pin))
            raw = read(path)
            require(
                raw["board"] == board and raw["roster_sha256"] == pin, "quote binding"
            )
            df = decode(raw, day, subset)
            boards[board] = dict(
                **compare(df, subset), sha256=digest(path), gateway=raw["gateway"]
            )
        publish(folder / "audit.json", boards)
        result["days"][day] = boards
    publish(root / "audit.json", result)
    return digest(root / "audit.json")


def main(stage, pin):
    import pwd

    require(
        stage in ("roster", "quotes")
        and Path.cwd() == ROOT / "repo"
        and pwd.getpwuid(os.getuid()).pw_name == "wangly"
        and "guard-" in Path("/proc/self/cgroup").read_text()
        and io.DB_NAME == "l2"
        and l1_io.default_database() == "l1",
        "guard identity",
    )
    require(
        Path(io.__file__).resolve()
        == Path.cwd() / "lv2_snapshot_workspace/src/snapshot/io.py"
        and Path(l1_io.__file__).resolve()
        == Path.cwd() / "因子/algobench/src/algobench/anchors/l1_io.py"
        and shutil.disk_usage(ROOT).free >= 8 << 30,
        "gateway or storage",
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    root = ROOT / ("reference-" + revision[:12])
    start = time.perf_counter()
    if stage == "roster":
        receipt = freeze(root, revision, l1_io.read_l1_day_page)
    else:
        receipt = audit(root, revision, pin, io.load_table_code_range)
    print(
        json.dumps(
            {
                "stage": stage,
                "digest": receipt,
                "revision": revision,
                "seconds": time.perf_counter() - start,
            }
        )
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
