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
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from research.t0_index_alpha.exec.seal import commit, digest, recover
from research.t0_index_alpha.exec.source import PinnedSource, read_day


CAP = 4 * 1024**3
DAYS = ("2024-10-08", "2025-05-19", "2025-09-30")
SPEC = "2A878C01BE09A96DB55BF98AD7C7505A607F2A22A2CD7CF811C71BEAE39A3618"


def check_day(day):
    if not "2024-01-02" <= day <= "2025-09-30" or dt.date.fromisoformat(day).isoformat() != day:
        raise ValueError("development boundary")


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
        raw, info[family] = read_day(s3, key, day)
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


def retained(work):
    return sum(p.stat().st_size for p in work.glob("*-v3/*") if p.is_file())


def invoke(binary, day, market, stage, lines):
    import resource

    # Reserve space for checkpoint metadata even if the producer is interrupted.
    remaining = CAP - retained(stage.parent.parent) - 8 * 1024**2
    if remaining <= 0:
        raise RuntimeError("engineering storage envelope")
    previous = resource.getrlimit(resource.RLIMIT_FSIZE)
    if previous[0] != resource.RLIM_INFINITY:
        remaining = min(previous[0], remaining)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (remaining, previous[1]))
        result = subprocess.run([binary, "--fixture", day, market, stage], input=lines,
                                stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, previous)


def run(work, smoke):
    import pyarrow
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_joint_oof.data_loader import LargeObjectNativeS3

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    catalog = DevSealedCatalog(max_date="2025-09-30")
    s3 = PinnedSource(LargeObjectNativeS3("wenjie"))
    binary = work / "replay"
    scope = "transport" if smoke else "engineering"
    root = work / (scope + "-v3")
    root.mkdir(exist_ok=True)
    index = root / "summary.json"
    signed = json.loads(index.read_bytes()) if index.exists() else None
    if signed is not None and (not isinstance(signed, list) or len(signed) != len(DAYS)*2):
        raise ValueError("summary coverage")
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
            if signed is not None and doc != signed[len(summary)]:
                raise ValueError("summary mismatch")
            if doc is None:
                stage = out.with_suffix(f".{time.time_ns()}.csv.part")
                report = invoke(binary, day, market, stage, lines)
                report["input_and_execution_s"] = time.monotonic() - started
                doc = commit(out, stage, identity, report)
            summary.append(doc)
            print(day, market, doc["sha256"], time.monotonic() - started, flush=True)
            if retained(work) > CAP:
                raise RuntimeError("engineering storage envelope")
    if signed is not None:
        return
    tmp = root / "summary.part"
    tmp.write_text(json.dumps(summary, indent=2))
    os.replace(tmp, root / "summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("--transport-only", action="store_true")
    args = parser.parse_args()
    run(args.work, args.transport_only)
