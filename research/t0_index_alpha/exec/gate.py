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


REFERENCE = ["state_flags","pre_bid1","pre_ask1","pre_d10_bid_rmb",
             "pre_d10_ask_rmb","snap_flow_signed_15s"]


def key_for(day, market, family):
    check_day(day)
    if market not in ("XSHE", "XSHG") or family not in ("snap-v4", "l2-v3"):
        raise ValueError("partition")
    return f"outputs/sirui/trials/t0fp-wave4-{market.lower()}-{family}-20261224/{day}.parquet"


def load(day, market, s3, catalog, compare):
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
        key = key_for(day,market,family)
        raw, info[family] = read_day(s3, key, day)
        cols = keys + [clock]
        if compare and family=="snap-v4":
            cols += REFERENCE
        t = catalog.read_parquet_bytes(raw, columns=cols, source_label=key, partition_date=day)
        if not len(t) or any(t[k].null_count for k in keys+[clock]) or set(t["date"].to_pylist()) != {day}:
            raise ValueError("incomplete or foreign day")
        t = t.set_column(1, "code", pc.cast(t["code"], "string"))
        idx = np.lexsort((t["decision_at_ns"].to_numpy(), t["code"].to_numpy()))
        tables.append(t.take(idx))
    snap, l2 = tables
    if any(not snap[k].equals(l2[k]) for k in keys):
        raise ValueError("snap/L2 exact key mismatch")
    data = [snap[k].to_numpy() for k in keys[1:]]
    data.extend([snap["max_feature_available_at_ns"].to_numpy(), l2[-1].to_numpy()])
    if compare:
        # Reproduce the adapter's candidate mask only for a numerical cross-check.
        flags, bp, ap, bid, ask, flow = [snap[k].to_numpy() for k in REFERENCE]
        eligible = (((flags & 7)==1) & (data[4]>0) & (bp>0) & (ap>=bp) & np.isfinite(ap)
                    & (bid>0) & (ask>0) & np.isfinite(bid+ask) & np.isfinite(flow))
        data.extend(np.where(eligible,x,0) for x in (bid,ask,flow))
    else:
        data.extend([np.zeros(len(snap))]*3)
    lines = "".join("%s %d %d %d %d %d %.9g %.9g %.9g\n" % row for row in zip(*data, strict=True))
    return lines.encode("ascii"), info, len(snap)


def retained(work):
    return sum(p.stat().st_size for pattern in ("*-v4/*", "engineering-raw-r-v1/*")
               for p in work.glob(pattern) if p.is_file())


def invoke(binary, day, market, stage, lines, raw=False):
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
        result = subprocess.run([binary, "--fixture-raw-r-v1" if raw else "--fixture",
                                 day, market, stage], input=lines,
                                stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, previous)


def run(work, smoke, raw=False):
    import pyarrow
    from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
    from research.t0_wave3_joint_oof.data_loader import LargeObjectNativeS3

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    catalog = DevSealedCatalog(max_date="2025-09-30")
    s3 = PinnedSource(LargeObjectNativeS3("wenjie"))
    binary = work / "replay"
    baseline = dict(spec=SPEC, scope="engineering", git=revision, binary=digest(binary),
                    python=sys.version, pyarrow=pyarrow.__version__, proof_version=1)
    if raw:
        baseline.update(sequence_version="raw-r-v1", capture_source="snapshot_projection",
                        unavailable=["source_sequence", "input_available", "coverage_watermark",
                                     "factor_completion"])
    if smoke:
        for day in DAYS:
            for market in ("XSHE","XSHG"):
                for family in ("snap-v4","l2-v3"):
                    h = s3.head(key_for(day,market,family))
                    if not h or not h["etag"] or not h["bytes"]:
                        raise ValueError("absent input")
        print("12 partitions present")
        return
    root = work / ("engineering-raw-r-v1" if raw else "engineering-v4")
    root.mkdir(exist_ok=True)
    index = root / "summary.json"
    signed = json.loads(index.read_bytes()) if index.exists() else None
    if signed is not None and (not isinstance(signed, list) or len(signed) != len(DAYS)*2):
        raise ValueError("summary coverage")
    summary = []
    for day in DAYS:
        for market in ("XSHE", "XSHG"):
            started = time.monotonic()
            out = root / f"{day}-{market}.csv"
            receipt = out.with_suffix(".json")
            if receipt.exists():
                identity = json.loads(receipt.read_bytes())["identity"]
                if any(identity[k]!=v for k,v in dict(baseline,day=day,market=market).items()):
                    raise ValueError("wrong checkpoint version")
                for family in ("snap-v4","l2-v3"):
                    h = s3.head(key_for(day,market,family))
                    original = identity["sources"][family]
                    if not h or any(original[k]!=h[k] for k in ("key","etag","bytes")):
                        raise ValueError("changed source")
                doc = recover(out, identity)
                if doc is None:
                    raise ValueError("missing checkpoint")
            else:
                if signed is not None:
                    raise ValueError("missing signed shard")
                lines, sources, count = load(day, market, s3, catalog, True)
                identity = dict(baseline,day=day,market=market,sources=sources,events=count,
                                request_sha=hashlib.sha256(lines).hexdigest())
                doc = None
            if signed is not None and doc != signed[len(summary)]:
                raise ValueError("summary mismatch")
            if doc is None:
                stage = out.with_suffix(f".{time.time_ns()}.csv.part")
                report = invoke(binary, day, market, stage, lines, raw)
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
    parser.add_argument("--raw-r-v1", action="store_true")
    args = parser.parse_args()
    run(args.work, args.transport_only, args.raw_r_v1)
