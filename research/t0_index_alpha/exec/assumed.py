"""One diagnostic day. No account, official evidence or order writer."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__:
    from .seal import digest, fingerprint, require
else:
    from seal import digest, fingerprint, require


NAME = "receipt_flow_assumed_1s_v1"
SEC = 10**9
TIMES = (93100, 93500, 93505, 94000, 94500, 95500, 100500, 102000, 103500, 105000,
         110500, 112000, 130500, 132500, 135000, 141500, 143500, 144500, 145000)
GRID = tuple(((t//10000*60+t//100%100)*60+t%100)*SEC for t in TIMES)
KEY = "experiment,research_only,trading_eligible,date,exchange,code,decision_ns,side"
FIELDS = {
    "signals": "cutoff_ns,reason,frames,first_r_ns,last_r_ns,bid10_rmb,ask10_rmb,"
               "depth_bias,flow_15s,strength,input_digest",
    "probes": "requested,arrival_ns,event_ns,received_ns,price_cents,shares,cash_cents,"
              "impact_cents,fee_1e7,ack_ns,terminal_ack_ns,reason,exit_status,pending",
}
HEX = re.compile("[0-9a-f]{64}")


def universe(day, path, pin):
    require("2024-01-02" <= day <= "2025-09-30" and dt.date.fromisoformat(day).isoformat() == day,
            "development day")
    require(path.name == day+".json" and not path.is_symlink() and path.stat().st_size <= 256*1024,
            "universe partition")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin, "universe digest")
    u = json.loads(data)
    require(set(u) == {"date", "scope", "source_sha256", "received_ns", "available_ns", "codes"}
            and u["date"] == day and u["scope"] == "all_preopen_a_shares"
            and HEX.fullmatch(u["source_sha256"]), "universe identity")
    codes = u["codes"]
    require(type(codes) is list and 4 <= len(codes) <= 8192
            and all(re.fullmatch(r"(?:00|30|60)[0-9]{4}|688[0-9]{3}", k) for k in codes)
            and codes == sorted(set(codes)) and {k[:2] for k in codes} == {"00","30","60","68"},
            "universe coverage")
    r, a = u["received_ns"], u["available_ns"]
    require(type(r) is type(a) is int and 0 < r <= a < 34200*SEC, "pre-open clocks")
    return codes, (f"{r} {a} {len(codes)}\n"+"\n".join(codes)+"\n").encode("ascii")


def validate(row, kind, day, code, d, side):
    market = "XSHG" if code[0] == "6" else "XSHE"
    require(row[:8] == [NAME, "true", "false", day, market, code, str(d), side], "complete key")
    if kind == "signals":
        cutoff, reason, n, first, last, *values, sha = row[8:]
        c = d-SEC
        require(int(cutoff) == c and reason and len(values) == 5, "cutoff")
        if reason not in ("ok", "neutral"):
            require(not any(values) and not sha, "missing signal")
            return reason
        require(int(n) >= 2 and (34200 if d < 43200*SEC else 46800)*SEC <= int(first)
                <= c-15*SEC < int(last) <= c and HEX.fullmatch(sha), "window")
        bid, ask, depth, flow, strength = map(float, values)
        require(min(bid, ask) > 0 and math.isclose(depth, (bid-ask)/(bid+ask), abs_tol=1e-14)
                and abs(flow) <= 1, "depth or flow")
        expected = math.copysign(min(abs(depth), abs(flow)), depth) if depth*flow > 0 else 0
        require(strength == (expected if side == "buy" else -expected)
                and (expected == 0) == (reason == "neutral"), "direction")
        return reason
    qty, arrival, e, r, price, n, cash, impact, fee, ack, terminal = map(int, row[8:19])
    reason, exit_status, pending = row[19:]
    require(qty == (200 if code.startswith("688") else 100) and 0 <= n <= qty
            and n == int(pending) and exit_status == "pending_rule" and arrival == d+3*SEC,
            "probe quantity or arrival")
    if r:
        require(d < e < r and arrival <= r <= d+6*SEC and terminal == r+50_000_000, "receipt")
    else:
        require(not e and not n and terminal == d+6*SEC+50_000_000, "expiry")
    require(impact >= 0 and fee == cash*(9 if side == "buy" else 59), "fee")
    if n:
        require(r and ack == r+50_000_000 and price > 0 and cash > 0
                and cash == price*n+(impact if side == "buy" else -impact)
                and reason == ("filled" if n == qty else "partial"), "settlement")
    else:
        require(not (ack or cash or impact) and reason in
                ("no_fresh_book", "same_r", "no_quote", "depth_exhausted"), "empty")
    return reason


def sign(path, record):
    doc = dict(record, seal=fingerprint(record))
    if path.exists():
        require(json.loads(path.read_bytes()) == doc, "signed record drift")
    else:
        part = path.with_suffix(".json.part")
        require(not part.is_symlink(), "unsafe stage")
        part.write_text(json.dumps(doc, sort_keys=True), encoding="ascii")
        os.replace(part, path)
    return doc


def table(stream, root, kind, identity, codes, *, grid=GRID, fields=None, check=validate):
    stage = root/(kind+".csv.gz.part")
    final = root/(kind+".csv.gz")
    marker = root/(kind+".json")
    require(not any(p.is_symlink() for p in (stage, final, marker)), "unsafe table path")
    sha = hashlib.sha256()
    reasons = {}
    with stage.open("wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f,
                                            compresslevel=1, mtime=0) as out:
        def line():
            raw = stream.readline(1025)
            require(len(raw) <= 1024 and raw.endswith(b"\n"), "incomplete native row")
            sha.update(raw)
            out.write(raw)
            return raw[:-1].decode("ascii")
        require(line() == KEY+","+(fields or FIELDS[kind]), "schema")
        for code in codes:
            for d in grid:
                for side in ("buy", "sell"):
                    reason = check(line().split(","), kind, identity["day"], code, d, side)
                    reasons[reason] = reasons.get(reason, 0)+1
    require(stream.readline(100) == f"END {sha.hexdigest()}\n".encode(), "native digest")
    doc = dict(kind=kind, identity=identity, rows=len(codes)*len(grid)*2, reasons=reasons,
               stream_sha256=sha.hexdigest(), bytes=stage.stat().st_size, sha256=digest(stage))
    if marker.exists():
        require(digest(final) == doc["sha256"], "signed table drift")
        stage.unlink()
    else:
        os.replace(stage, final)
    require(digest(final) == doc["sha256"], "table readback")
    return sign(marker, doc)


def recover(root, identity):
    marker = root/"summary.json"
    require(not marker.is_symlink(), "unsafe summary")
    tables = list(FIELDS)
    if identity.get("roster_scope") == "prior_session_reference":
        tables.append("exit1120")
    for idx, kind in enumerate(tables):
        path = root/(kind+".json")
        require(not path.is_symlink(), "unsafe marker")
        if not path.exists():
            require(not marker.exists() and not any((root/(k+".json")).exists() for k in tables[idx+1:]),
                    "missing signed table")
            continue
        doc = json.loads(path.read_bytes())
        seal = doc.pop("seal")
        data = root/(kind+".csv.gz")
        require(not data.is_symlink() and seal == fingerprint(doc) and doc["kind"] == kind
                and doc["identity"] == identity and doc["rows"] == identity["stocks"]*(2 if kind=="exit1120" else 38)
                and sum(doc["reasons"].values()) == doc["rows"] and data.stat().st_size == doc["bytes"]
                and digest(data) == doc["sha256"], "checkpoint mismatch")
    if marker.exists():
        summary = json.loads(marker.read_bytes())
        seal = summary.pop("seal")
        require(seal == fingerprint(summary) and summary["identity"] == identity and
                all(summary[k] == digest(root/(k+".json")) for k in tables), "summary mismatch")
        return dict(summary, seal=seal)


def run(day, roster, pin, binary, out, synthetic=False):
    codes, request = universe(day, roster, pin)
    return _execute(day, pin, binary, out, synthetic, codes, request)


def _execute(day, pin, binary, out, synthetic, codes, request, prior=None):
    import fcntl

    mode = "synthetic" if synthetic else "snapshot"
    root = out/NAME/mode/day if prior is None else out/prior.SCOPE/prior.NAME/mode/day
    require(root.resolve().is_relative_to(out.resolve()), "output path")
    root.mkdir(parents=True, exist_ok=True)
    require(not (root/"writer.lock").is_symlink(), "unsafe lock")
    identity = dict(experiment=NAME, day=day, mode=mode, research_only=True, trading_eligible=False,
                    roster_sha256=pin, stocks=len(codes), binary=digest(binary), driver=digest(Path(__file__)),
                    cutoff_lag_ns=SEC, source_identity_proven=False, coverage_proven=False,
                    factor_completion_proven=False, exit_status="pending_rule")
    if prior is not None:
        identity.update(prior.identity(day))
    if not synthetic:
        identity["git"] = subprocess.check_output(["git","rev-parse","HEAD"], text=True).strip()
    with (root/"writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signed = recover(root, identity)
        if signed:
            return signed
        started = time.monotonic()
        command = [str(binary.resolve()), day, mode]
        if prior is not None:
            command.append(prior.SCOPE)
        with subprocess.Popen(command, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(request)
                proc.stdin.flush()
                signals = table(proc.stdout, root, "signals", identity, codes)
                proc.stdin.write((signals["stream_sha256"]+"\n").encode())
                proc.stdin.flush()
                if prior is None:
                    proc.stdin.close()
                probes = table(proc.stdout, root, "probes", identity, codes)
                extra = {}
                if prior is not None:
                    proc.stdin.write((probes["stream_sha256"]+"\n").encode())
                    proc.stdin.close()
                    prior.receive(proc.stdout, root, identity, codes)
                    extra["exit1120"] = digest(root/"exit1120.json")
                report = json.loads(proc.stdout.readline(4096))
                require(not proc.stdout.read(1) and proc.wait() == 0, "native failed")
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                raise
        require(report["day"] == day and report["stocks"] == len(codes)
                and report["max_rows"] <= 1_000_000 and report["max_bytes"] <= 64*1024**2
                and report["max_stock_rows"] <= 32000 and report["book_cache_bytes"] <= 128*1024**2
                and report["source"] == ("synthetic" if synthetic else "l2.snapshot")
                and (synthetic or (report["queries"] > 0 and HEX.fullmatch(report["source_sha256"]))),
                "snapshot source")
        require(signals["rows"] == probes["rows"] == len(codes)*38, "row coverage")
        if prior is not None:
            extra["quality"] = prior.quality(root, identity, report, codes)
        sign(root/"summary.json", dict(identity=identity, source=report, **extra, wall_s=time.monotonic()-started,
             signals=digest(root/"signals.json"), probes=digest(root/"probes.json")))
        return recover(root, identity)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--roster-sha256", required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--synthetic", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.day, args.roster, args.roster_sha256, args.binary, args.out, args.synthetic)))
