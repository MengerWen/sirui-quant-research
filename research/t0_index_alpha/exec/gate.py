"""Daily, read-only market inputs and crash-safe engineering receipts."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[3]
DAYS = ("2024-10-08", "2025-05-19", "2025-09-30")
SPEC = "2A878C01BE09A96DB55BF98AD7C7505A607F2A22A2CD7CF811C71BEAE39A3618"


def check_day(day):
    if not "2024-01-02" <= day <= "2025-09-30" or dt.date.fromisoformat(day).isoformat() != day:
        raise ValueError("development boundary")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def recover(out, identity):
    manifest = out.with_suffix(".json")
    if not manifest.exists():
        return None
    doc = json.loads(manifest.read_bytes())
    if doc["identity"] != identity or doc["sha256"] != digest(out):
        raise ValueError("sealed shard mismatch")
    return doc


def commit(out, staging, identity, report):
    if out.with_suffix(".json").exists():
        raise FileExistsError("already signed")
    sha = digest(staging)
    os.replace(staging, out)
    if digest(out) != sha:
        raise ValueError("readback mismatch")
    doc = dict(identity=identity, sha256=sha, bytes=out.stat().st_size, report=report)
    tmp = out.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, sort_keys=True))
    os.replace(tmp, out.with_suffix(".json"))
    return recover(out, identity)


def load(day, market, s3, catalog, smoke):
    check_day(day)
    if market not in ("XSHE", "XSHG"):
        raise ValueError("exchange")
    import numpy as np
    import pyarrow.compute as pc

    info = {}
    tables = []
    keys = ["date", "code", "decision_at_ns", "slot_id", "trigger_kind"]
    for family, clock in (("snap-v4", "max_feature_available_at_ns"),
                          ("l2-v3", "max_l2_available_at_ns")):
        prefix = f"outputs/sirui/trials/t0fp-wave4-{market.lower()}-{family}-20261224"
        key = f"{prefix}/{day}.parquet"
        head = s3.head(key)
        if not head:
            raise ValueError("absent day")
        raw = s3.get_large(key)
        if head != s3.head(key) or head["bytes"] != len(raw):
            raise ValueError("source changed")
        info[family] = dict(head, sha256=hashlib.sha256(raw).hexdigest())
        cols = keys + [clock]
        t = catalog.read_parquet_bytes(raw, columns=cols, source_label=key, partition_date=day)
        if not len(t) or any(c.null_count for c in t.columns) or set(t["date"].to_pylist()) != {day}:
            raise ValueError("incomplete or foreign day")
        t = t.set_column(1, "code", pc.cast(t["code"], "string"))
        idx = np.lexsort((t["decision_at_ns"].to_numpy(), t["code"].to_numpy()))
        tables.append(t.take(idx))
    snap, l2 = tables
    if any(not snap[k].equals(l2[k]) for k in keys):
        raise ValueError("snap/L2 exact key mismatch")
    codes = snap["code"].to_numpy()
    if smoke:
        # Transport check only. This shard cannot be resumed as a gate.
        _, first = np.unique([s[:2] for s in codes], return_index=True)
        keep = np.flatnonzero(np.isin(codes, codes[first]))
        snap, l2 = snap.take(keep), l2.take(keep)
    data = [snap[k].to_numpy() for k in keys[1:]]
    data.extend([snap[-1].to_numpy(), l2[-1].to_numpy()])
    lines = "".join("%s %d %d %d %d %d\n" % row for row in zip(*data, strict=True))
    return lines.encode("ascii"), info, len(snap)


def run(work, smoke):
    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
    import pyarrow
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_joint_oof.data_loader import LargeObjectNativeS3

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    catalog = DevSealedCatalog(max_date="2025-09-30")
    s3 = LargeObjectNativeS3("wenjie")
    binary = work / "replay"
    scope = "transport" if smoke else "engineering"
    root = work / scope
    root.mkdir(exist_ok=True)
    summary = []
    for day in DAYS:
        for market in ("XSHE", "XSHG"):
            started = time.monotonic()
            lines, sources, count = load(day, market, s3, catalog, smoke)
            identity = dict(day=day, market=market, sources=sources, spec=SPEC, scope=scope,
                            git=revision, binary=digest(binary), python=sys.version,
                            pyarrow=pyarrow.__version__, events=count,
                            request_sha=hashlib.sha256(lines).hexdigest())
            out = root / f"{day}-{market}.csv"
            doc = recover(out, identity)
            if doc is None:
                stage = out.with_suffix(".csv.part")
                result = subprocess.run([binary, day, market, stage], input=lines,
                                        stdout=subprocess.PIPE, check=True)
                report = json.loads(result.stdout)
                boards = report["boards"]
                if report["date"] != day or report["market"] != market or len(boards) != 2:
                    raise ValueError("partition identity")
                if sum(b["intents"] for b in boards.values()) < count:
                    raise ValueError("missing requests")
                if not smoke and not all(b["usable_books"] and b["trade_rows"] and
                                         b["anchor_received"] and b["tail"] for b in boards.values()):
                    raise ValueError("market coverage")
                report["input_and_execution_s"] = time.monotonic() - started
                doc = commit(out, stage, identity, report)
            summary.append(doc)
            print(day, market, doc["sha256"], time.monotonic() - started, flush=True)
            if sum(d["bytes"] for d in summary) > 4 * 1024**3:
                raise RuntimeError("engineering storage envelope")
    tmp = root / "summary.part"
    tmp.write_text(json.dumps(summary, indent=2))
    os.replace(tmp, root / "summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("--transport-only", action="store_true")
    args = parser.parse_args()
    run(args.work, args.transport_only)
