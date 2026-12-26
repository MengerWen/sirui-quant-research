"""Publish one independently pinned native pre-decision stream for factor.day_intents."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter

import pyarrow as pa
import pyarrow.parquet as pq

from .assumed import GRID, SEC
from .prior_session_reference import unique
from .seal import digest, require
from .verify import ANCHOR, check_window

SPEC = "8c55b159ba8465c13e8c036a90cf607fa135e1a046ac6afba76a08220d5d8ab1"
VERSION = "raw-r-completed-v1"
MARKETS = ("XSHE", "XSHG")
FIELDS = """date exchange code decision_ns trigger event_id pre_event_ns pre_ask_cents
pre_bid_cents proof_group proof_session proof_reason same_r_conflicts excluded_frames
input_frames first_e_ns first_r_ns last_e_ns last_r_ns max_spacing_ns window_proven
window_source_received_ns window_asof_ns window_path window_levels window_sha256
window_bid10_rmb window_ask10_rmb window_depth5_rmb window_signed_rmb window_unsigned_rmb
window_depth_bias window_flow_15s window_alignment window_sequences window_r_counts
window_through_ns window_available_ns feature_complete_ns""".split()
EXTRA = ["book_reason", "book_received_ns", "book_levels"]
BOOK = FIELDS[:4] + ["proof_reason", "pre_event_ns", "pre_ask_cents", "pre_bid_cents"] + EXTRA
MAX_BYTES = 4*1024**3
BLOCK = 4096


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _pinned(path, pin):
    require(_sha(pin) and not path.is_symlink() and 0 < path.stat().st_size <= 4*1024**2, "metadata")
    data = path.read_bytes()
    require(sha256(data).hexdigest() == pin, "external digest")
    return json.loads(data, object_pairs_hook=unique)


def _inputs(folder, day, pin):
    info = _pinned(folder/"source.json", pin)
    require(set(info) == {"date", "version", "spec", "producer", "mode", "roster", "markets",
                          "native_sha256", "stream_sha256", "max_age_ns"}
            and info["date"] == day and info["version"] == VERSION and info["spec"] == SPEC
            and re.fullmatch("[0-9a-f]{40}", info["producer"])
            and info["mode"] in ("snapshot", "synthetic", "capture")
            and type(info["max_age_ns"]) is int and 0 < info["max_age_ns"] < 86400*SEC
            and _sha(info["native_sha256"]) and _sha(info["stream_sha256"])
            and set(info["markets"]) == set(MARKETS), "source identity")
    for market, x in info["markets"].items():
        require(set(x) == {"source", "independent_r", "covered", "rows", "timezone"}
                and _sha(x["source"]) and type(x["rows"]) is int and x["rows"] > 0
                and type(x["independent_r"]) is type(x["covered"]) is bool
                and x["timezone"] == "Asia/Shanghai"
                and (info["mode"] != "snapshot" or not x["covered"]), "clock provenance")
    roster = _pinned(folder/"roster.json", info["roster"])
    require(set(roster) == {"date", "scope", "source_sha256", "available_ns", "sigma_bp"}
            and roster["date"] == day and roster["scope"] == "all_date_valid"
            and _sha(roster["source_sha256"]) and type(roster["available_ns"]) is int
            and 0 < roster["available_ns"] <= 34200*SEC, "roster clock")
    codes = roster["sigma_bp"]
    require(isinstance(codes, dict) and 4 <= len(codes) <= 8192
            and {c[:2] for c in codes} == {"00", "30", "60", "68"}
            and all(re.fullmatch(r"(?:00[0-3]|30[0-2]|60[0-9]|688)[0-9]{3}", c)
                    and (v is None or type(v) in (int, float) and math.isfinite(v) and v > 0)
                    for c, v in codes.items()), "full roster")
    stream = folder/"pre.csv"
    require(not stream.is_symlink() and 0 < stream.stat().st_size <= MAX_BYTES, "day stream")
    return info, roster


def _check(row, info, codes):
    market, code, stamp = row["exchange"], row["code"], row["decision_ns"]
    d = int(stamp)
    require(row["date"] == info["date"] and code in codes
            and market == ("XSHG" if code[0] == "6" else "XSHE")
            and stamp == str(d) == row["event_id"], "event identity")
    group, trigger = (("anchor", "-1") if d == ANCHOR else
                      ("grid", "0") if d in GRID else ("tail_frame", "-2"))
    require((d in GRID or 52500*SEC <= d < 53820*SEC)
            and (row["proof_group"], row["trigger"]) == (group, trigger)
            and row["proof_session"] == ("AM" if d < 41400*SEC else "PM"), "event schedule")
    if row["book_reason"] == "ok":
        e, r = int(row["pre_event_ns"]), int(row["book_received_ns"])
        require(0 < e < r <= d and d-e <= info["max_age_ns"] and row["book_levels"], "book clock")
    else:
        require(not row["book_levels"], "rejected reference")
    if row["proof_reason"] == "ok":
        require(info["mode"] != "snapshot" and row["book_reason"] == "ok"
                and row["window_levels"] == row["book_levels"]
                and row["last_r_ns"] == row["book_received_ns"] == row["window_source_received_ns"]
                and stamp == row["window_asof_ns"] == row["window_through_ns"]
                and row["window_proven"] == "1", "proof binding")
        n = check_window(row, d, (34200 if d < 41400*SEC else 46800)*SEC)
        seq, available = (list(map(int, row[k].removesuffix("|").split("|")))
                          for k in ("window_sequences", "window_available_ns"))
        complete = int(row["feature_complete_ns"])
        require(0 < complete <= d and (trigger != "-2" or complete == d)
                and row["window_r_counts"] == "1|"*n and seq[0] > 0
                and seq == list(range(seq[0], seq[0]+n)) and len(available) == n
                and all(int(frame.split(":")[1]) <= a <= complete for frame, a in
                        zip(row["window_path"][:-1].split("|"), available, strict=True)), "raw clocks")
    else:
        require(row["proof_reason"] and row["window_proven"] == "0"
                and not row["feature_complete_ns"] and not row["window_through_ns"], "rejection")
    return market, d, code


def _stage(db, folder, info, roster):
    path = folder/"pre.csv"
    db.execute("PRAGMA cache_size=-32768")
    db.execute("CREATE TABLE inputs(m TEXT,d INTEGER,c TEXT,line TEXT,PRIMARY KEY(m,d,c)) WITHOUT ROWID")
    h, counts, fixed, reasons = sha256(), Counter(), Counter(), Counter()
    with path.open("rb") as src:
        while line := src.readline(1024**2):
            require(line.endswith(b"\n"), "incomplete native row")
            h.update(line)
            text = line.decode("ascii").rstrip("\r\n")
            row = dict(zip(FIELDS+EXTRA, text.split(","), strict=True))
            m, d, c = _check(row, info, roster["sigma_bp"])
            if d in GRID:
                fixed[c] += 1
            reasons[m+"/"+row["proof_reason"]+"/"+row["book_reason"]] += 1
            counts[m] += 1
            db.execute("INSERT INTO inputs VALUES (?,?,?,?)", (m, d, c, text))
    require(h.hexdigest() == info["stream_sha256"], "stream drift")
    require(all(fixed[c] == len(GRID) for c in roster["sigma_bp"])
            and all(counts[m] == info["markets"][m]["rows"] for m in MARKETS), "incomplete keys")
    return dict(reasons)


def _emit(db, root, market, info, source_pin):
    def writer(name, cols):
        schema = pa.schema([(k, pa.string()) for k in cols], metadata={
            "mode": info["mode"], "source_sha256": source_pin, "trading_eligible": "false"})
        return pq.ParquetWriter(root/(market+name), schema, compression="zstd", write_statistics=True)

    cur = db.execute("SELECT line FROM inputs WHERE m=? ORDER BY d,c", (market,))
    with writer(".pre.parquet", FIELDS) as primary, writer(".books.parquet", BOOK) as books:
        while block := cur.fetchmany(BLOCK):
            rows = [dict(zip(FIELDS+EXTRA, line.split(","), strict=True)) for line, in block]
            for sink in (primary, books):
                sink.write_table(pa.Table.from_pylist(rows, schema=sink.schema))


def _save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=True, sort_keys=True, allow_nan=False,
                               separators=(",", ":")), encoding="ascii")


def verify(root, day, pin):
    """Verify published evidence against the external receipt before downstream use."""
    _day(day)
    folder = Path(root)/day
    require(folder.resolve() == folder.absolute(), "day redirect")
    doc = _pinned(folder/"receipt.json", pin)
    require(doc["date"] == day and doc["version"] == VERSION and doc["research_only"] is True
            and doc["trading_eligible"] is False, "receipt")
    manifest = _pinned(folder/"manifest.json", doc["manifest_sha256"])
    require(manifest["date"] == day and manifest["spec"] == SPEC
            and manifest["version"] == VERSION and set(manifest["markets"]) == set(MARKETS), "manifest")
    _pinned(folder/"roster.json", manifest["roster"])
    for m in MARKETS:
        for kind, cols in (("pre", FIELDS), ("books", BOOK)):
            f = folder/f"{m}.{kind}.parquet"
            require(not f.is_symlink(), "redirect")
            with pq.ParquetFile(f) as pf:
                require(pf.schema_arrow.names == cols and pf.num_row_groups > 0
                        and pf.metadata.num_rows == manifest["markets"][m]["rows"]
                        and all(pa.types.is_string(x.type) for x in pf.schema_arrow)
                        and pf.schema_arrow.metadata[b"source_sha256"].decode() == doc["source_sha256"]
                        and pf.schema_arrow.metadata[b"mode"].decode() == doc["mode"],
                        "schema and rows")
                for i in range(pf.num_row_groups):
                    for j, value in enumerate((day, m)):
                        st = pf.metadata.row_group(i).column(j).statistics
                        require(st and st.has_min_max and st.null_count == 0
                                and st.min == st.max == value, "day boundary")
            pin = manifest["markets"][m]["sha256"] if kind == "pre" else doc["books"][m]
            require(digest(f) == pin, "shard drift")
    return doc


def _day(day):
    require("2024-01-02" <= day <= "2025-09-30" and date.fromisoformat(day).isoformat() == day,
            "development date")


def publish(source, root, day, source_pin, *, resume_pin=None):
    _day(day)
    start = perf_counter()
    src, dest = Path(source)/day, Path(root)/day
    require(src.absolute() == src.resolve() and dest.absolute() == dest.resolve()
            and not dest.resolve().is_relative_to(src.resolve())
            and not src.resolve().is_relative_to(dest.resolve()), "separate day directories")
    info, roster = _inputs(src, day, source_pin)
    writer = digest(Path(__file__))
    if dest.exists():
        doc = verify(root, day, resume_pin)
        require(doc["source_sha256"] == source_pin and doc["writer"] == writer
                and digest(src/"pre.csv") == info["stream_sha256"], "resume identity")
        return doc
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=day+".") as tmp:
        folder = Path(tmp)/day
        folder.mkdir()
        (folder/"roster.json").write_bytes((src/"roster.json").read_bytes())
        require(digest(folder/"roster.json") == info["roster"], "roster drift")
        manifest = {k: info[k] for k in ("date", "version", "spec", "producer")}
        manifest.update(roster=digest(folder/"roster.json"), markets={})
        with closing(sqlite3.connect(Path(tmp)/"sort.db")) as db:
            reasons = _stage(db, src, info, roster)
            for m in MARKETS:
                _emit(db, folder, m, info, source_pin)
                manifest["markets"][m] = dict(info["markets"][m], sha256=digest(folder/(m+".pre.parquet")))
        _save(folder/"manifest.json", manifest)
        doc = dict(date=day, version=VERSION, writer=writer, mode=info["mode"],
                   research_only=True, trading_eligible=False, source_sha256=source_pin,
                   manifest_sha256=digest(folder/"manifest.json"), reasons=reasons,
                   books={m: digest(folder/(m+".books.parquet")) for m in MARKETS},
                   publish_seconds=perf_counter()-start)
        _save(folder/"receipt.json", doc)
        verify(Path(tmp), day, digest(folder/"receipt.json"))
        folder.rename(dest)
    return verify(root, day, digest(dest/"receipt.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("source", "root", "day", "source-pin"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--resume-pin")
    args = parser.parse_args()
    doc = publish(**vars(args))
    print(json.dumps(dict(manifest=doc["manifest_sha256"],
                          receipt=digest(Path(args.root)/args.day/"receipt.json"))))
