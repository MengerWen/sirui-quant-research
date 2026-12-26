"""Bounded XSHE clock/depth prerequisite check. Never emits a certified factor row."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time

from .seal import digest, fingerprint, require

S = 10**9
UNIT = 10**6
D = 34505*S
STEP = 15*S//2
AT = (D-2*STEP, D-STEP, D)
DAYS = ("2024-07-09", "2024-08-30", "2024-09-25")
CODES = ("000001", "300001")
OLD = Path("/tmp/wenjie-t0ia-exec-w16")
OUT = Path("/tmp/wenjie-t0ia-exec-w18")
PIN = "f1a783c3eac7fd15c4437d03fe422d231d1cc3af6da6d476ca4afa050f7441b7"
FACTOR = "200dfa96ce0aaf44a580b54b3ea93a4ed439914e"
MAX_Q = (2**63-1)//UNIT


def ladder(row):
    """W16 gateway DECIMAL units. Retain short contiguous ladders separately."""
    result = {}
    for side, i, direction in (("ask", 2, 1), ("bid", 22, -1)):
        levels = []
        for k in range(10):
            p, q = row[i+k], row[i+10+k]
            if (p, q) == (0, 0):
                continue
            if min(p, q) <= 0 or p % 10000 or q % UNIT or p//10000 > 10**7:
                return side+"_units", {}
            if len(levels) != k:
                return side+"_hole", {}
            if levels and (p//10000-levels[-1][0])*direction <= 0:
                return side+"_order", {}
            levels.append([p//10000, q//UNIT])
        total = sum(pair[1] for pair in levels)
        if not 0 < total <= MAX_Q:
            return side+"_quantity", {}
        require(total*UNIT == sum(row[i+10:i+20]), "raw quantity mismatch")
        result[side+"10"] = total
        result[side] = levels
    if result["bid"][0][0] >= result["ask"][0][0]:
        return "crossed", {}
    return "ok", result


def inspect(rows):
    # Select before testing depth. A bad latest batch cannot expose an earlier one.
    by_r = defaultdict(list)
    for row in rows:
        require(len(row) == 42 and 34200*S <= row[0] < 34515*S, "page schema or time")
        e, r = row[:2]
        if e < r <= D:
            by_r[r].append(row)
    times = sorted(by_r)
    anchors = []
    for t in AT:
        r = max((v for v in times if v <= t), default=None)
        item = dict(at=t, reason="absent", feature_available_ns=None)
        anchors.append(item)
        if r is None:
            continue
        batch = by_r[r]
        item.update(source_received_ns=r)
        if len(batch) != 1:
            item.update(reason="same_r")
            continue
        e = batch[0][0]
        reason, data = ladder(batch[0])
        item.update(data, event_ns=e, reason="stale" if t-e >= STEP else reason)
    start, mid, end = (x.get("source_received_ns") for x in anchors)
    span = [by_r[r] for r in times if start is not None and r >= start]
    order = bool(span) and all(len(g) == 1 for g in span) and all(
        a[0][0] < b[0][0] for a, b in zip(span, span[1:]))
    halves = start is not None and start < mid < end
    bbo = all(0 < g[0][22] < g[0][2] <= 10**7*10000
              and all(g[0][k] > 0 and not g[0][k] % scale
                      for k, scale in ((2, 10000), (12, UNIT), (22, 10000), (32, UNIT))) for g in span)
    valid = order and halves and bbo and all(a["reason"] == "ok" for a in anchors)
    return dict(anchors=anchors, distinct_halves=halves, ordered_unique=order, valid_bbo=bool(span) and bbo,
                clock_depth_only=valid, feature_complete_ns=None, covered=None,
                window_sequences=None, strict_eligible=False)


def checked(path, pin):
    require(not path.is_symlink() and digest(path) == pin, "receipt drift")
    return json.loads(path.read_bytes())


def archive():
    old = checked(OLD/"acceptance.json", PIN)
    for key in ("probe", "page.cpp", "ready.py", "analyze.py"):
        require(digest(OLD/key) == old["scripts"][key], "gateway drift")
    for key, pin in old["native"].items():
        require(digest(Path("lv2_snapshot_workspace")/key) == pin, "control version")
    require(old["inputs"]["field_count"] == 42 and old["inputs"]["days"] == list(DAYS)
            and old["inputs"]["cache_hits"] == 0, "scope")
    plans = checked(OLD/"preflight.json", old["inputs"]["preflight_sha256"])["date_code_plan_sha"]
    receipts = {}
    for d in DAYS:
        hashes, inputs = [], []
        for i, code in enumerate(CODES):
            f = OLD/f"{d}_{i}.json"
            x = checked(f, f.with_suffix(".sha256").read_text())
            parts = [digest(f), digest(f.with_suffix(".started"))]
            if d != DAYS[0]:
                parts.append(digest(f.with_suffix(".clock")))
            hashes.append(parts)
            inputs.append(x["input"]["input_sha256"])
            require((x["date"], x["id"], x["plan"]) == (d, i, plans[d][i]), "page identity")
            counts = x["audit"]["counts"]
            require(counts["rows"] == x["input"]["rows"] and counts["rows"] > 0, "coverage")
            if d != DAYS[-1]:
                require(counts["outside_am"] == counts["rows"] and not counts["causal"], "clock")
            else:
                require(counts["rows"] == counts["causal"] and
                        all("bid10" not in (x["audit"][k] or {}) for k in ("prior", "latest")),
                        "unexpected coverage")
            receipts[d, code] = x
        require(fingerprint(hashes) == old["days"][d]["receipts_sha256"]
                and fingerprint(inputs) == old["days"][d]["inputs_sha256"], "signed pages")
    return old, receipts


def save(path, data):
    with path.open("x", encoding="ascii") as out:
        json.dump(data, out, sort_keys=True, separators=(",", ":"), allow_nan=False)
        out.flush()
        os.fsync(out.fileno())


def acquire(folder, code, prior, fetch):
    """A durable start marker prevents retries after an ambiguous disconnect."""
    target = folder/(code+".json")
    identity = dict(date=DAYS[-1], code=code, plan=prior["plan"],
                    expected=prior["input"]["input_sha256"], reader=digest(Path(__file__)))
    marker = target.with_suffix(".started")
    if not target.exists():
        save(marker, identity)
        meta, rows = fetch()
        require(meta["queries"] == 1 and 0 < meta["bytes"] < 4194304
                and len(rows) == meta["rows"] <= 50000 and meta["rows"] == prior["input"]["rows"]
                and meta["input_sha256"] == identity["expected"], "page drift")
        t = time.perf_counter_ns()
        result = inspect(rows)
        elapsed = time.perf_counter_ns()-t
        require(result == inspect(reversed(rows)), "input order dependence")
        # Independently reproduce the three positional lookups in replenish._flow.
        visible = sorted((r, e) for e, r, *_ in rows if e < r <= D)
        if result["clock_depth_only"]:
            for a in result["anchors"]:
                idx = sum(r <= a["at"] for r, _ in visible)-1
                require(idx >= 0 and visible[idx] == (a["source_received_ns"], a["event_ns"]),
                        "anchor mismatch")
        save(target, dict(identity=identity, meta=meta, result=result, replay_ns=elapsed))
        save(target.with_suffix(".seal"), digest(target))
    require(json.loads(marker.read_bytes()) == identity, "marker drift")
    doc = checked(target, json.loads(target.with_suffix(".seal").read_bytes()))
    require(doc["identity"] == identity and doc["meta"]["input_sha256"] == identity["expected"],
            "resume drift")
    return doc


def fetch(code, plan):
    require(code in CODES, "code scope")
    now = datetime.now(timezone(timedelta(hours=8))).isoformat()
    require("2026-12-26T19:35" <= now < "2026-12-26T20:15", "lease")
    cap = Path(f"/tmp/sirui-doris-sql-{os.getuid()}.json")
    require(not cap.exists() or json.loads(cap.read_bytes())["limit"] == 2, "shared gate")
    proc = subprocess.run([OLD/"probe", DAYS[-1], code, plan], capture_output=True)
    require(proc.returncode == 0, "gateway stopped")
    header, *lines = proc.stdout.splitlines()
    return json.loads(header), [tuple(map(int, line.split())) for line in lines]


def roll(details):
    summary = []
    for i, t in enumerate(AT):
        pick = [d["anchors"][i] for d in details]
        ok = [x for x in pick if x["reason"] == "ok"]
        stats = dict(anchor_ns=t, reasons=dict(Counter(x["reason"] for x in pick)))
        for side in ("ask", "bid"):
            stats[side+"_full10"] = sum(len(x[side]) == 10 for x in ok)
            stats[side+"_share_checksum"] = sum(
                x[side+"10"] == sum(n for _, n in x[side]) for x in ok)
        for field in ("event_ns", "source_received_ns"):
            age = [t-x[field] for x in ok]
            stats[field+"_age_range_ns"] = [min(age), max(age)] if len(age) == 2 else None
        summary.append(stats)
    return dict(anchors=summary, paired=sum(x["clock_depth_only"] for x in details),
                prerequisites={k: sum(x[k] for x in details) for k in
                               ("ordered_unique", "distinct_halves", "valid_bbo")}, strict_eligible=0)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--gate-sha")
    cli.add_argument("--receipt-sha")
    args = cli.parse_args()
    require(args.gate_sha or not args.receipt_sha, "gate required")
    require(OUT.resolve() == OUT and OLD.resolve() == OLD and Path(os.environ["TMPDIR"]) == OUT
            and "guard-t0ia-exec-w18-" in Path("/proc/self/cgroup").read_text(), "guard")
    base, signed = archive()
    for code in CODES:
        plan = subprocess.check_output([OLD/"probe", DAYS[-1], code, "plan"])
        require(sha256(plan).hexdigest() == signed[DAYS[-1], code]["plan"], "plan mismatch")
    gate = dict(reader=digest(Path(__file__)), old=PIN, factor=FACTOR, slots=2, local_inflight=1,
                days=list(DAYS), old_raw_pages=False, retained="anchors_only",
                max_pages=2, max_bytes=2*4194303,
                max_rows=100000, approved_day=DAYS[-1], real_completion=False)
    ticket = OUT/"gate.json"
    if not args.gate_sha:
        save(ticket, gate)
        print(digest(ticket))
        return
    require(checked(ticket, args.gate_sha) == gate, "wrong gate")
    final = OUT/"summary.json"
    if args.receipt_sha:
        prior = checked(final, args.receipt_sha)
        for c in CODES:
            require((OUT/(c+".json")).exists(), "missing anchor receipt")
    else:
        require(not final.exists(), "external receipt required")
    pages = []
    for code in CODES:
        entry = signed[DAYS[-1], code]

        def read(c=code, plan=entry["plan"]):
            require(not args.receipt_sha, "offline reentry")
            return fetch(c, plan)

        pages.append(acquire(OUT, code, entry, read))
    daily = {}
    for d in DAYS:
        details = [p["result"] for p in pages] if d == DAYS[-1] else [inspect([]) for _ in CODES]
        counts = base["days"][d]["rows_by_quality"]
        daily[d] = dict(roll(details), total=counts["rows"], outside_am=counts["outside_am"],
                        causal=counts["causal"], new_pages=2 if d == DAYS[-1] else 0)
    report = dict(gate_sha=args.gate_sha, days=daily, research_only=True, trading_eligible=False,
                  detail_sha=fingerprint([digest(OUT/(c+".json")) for c in CODES]),
                  query_count=len(pages), replay_ns=sum(p["replay_ns"] for p in pages),
                  bytes=sum(p["meta"]["bytes"] for p in pages),
                  rows=sum(p["meta"]["rows"] for p in pages),
                  uncovered=["sequence", "time_basis", "independent_watermark", "input_available",
                             "historical_completion", "side_totals", "turnover", "volume"])
    if args.receipt_sha:
        require(prior == report, "summary drift")
    else:
        save(final, report)
    print(json.dumps(dict(sha256=digest(final), offline=bool(args.receipt_sha))))


if __name__ == "__main__":
    main()
