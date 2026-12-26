"""Freeze signed relay differences before opening any execution evidence."""
import argparse
from collections import Counter
from datetime import date
import gc
import hashlib
import json
import os
from pathlib import Path

from .seal import digest, fingerprint, require

DAY = "2024-09-27"
S = 10**9
OUT = Path("/tmp/wenjie-t0ia-exec-w21")
ROOT = Path("/tmp/wenjie-t0ia-join-w15")
GATE = "f4455b8b11f19d7036dc4387fd4623cefc7657bd77811830bb77abe62171385b"
SUMMARY = "5ab03850ca86f8687e49b0eecda76fd6080b19d2b3cf9590f0141d1fe13549c2"
JOIN = "1706c3b428d95063449c7d765fdd8b771eb73f4c"
PRODUCER = "b67ef873bd958b382ab94d9cfea0e4957f5413da"
ARMS = ("without", "with_receipts")


def checked(path, pin):
    require(path.is_file() and not path.is_symlink(), "regular file")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin, "checksum")
    return json.loads(data)


def publish(path, value):
    tmp = path.with_suffix(".part")
    with tmp.open("xb") as f:
        f.write(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
        f.flush()
        os.fsync(f.fileno())
    os.link(tmp, path)
    tmp.unlink()
    return digest(path)


def verify_source(source):
    base = source.BASE.parent
    cfg = dict(stage="step4-b-signals-bundle", oof_dates=["2024-07-01", "2025-09-30", 308],
               readiness_sha256=digest(base/"wenjie_w4_phase_a_readiness_receipt.json"),
               warmup_curves_sha256=digest(base/"real_warmup117d_w4_capital_curves.json"))
    result = {}
    for m, pins in source.PINS.items():
        path = source.BASE/f"step4b_{m}_signals_bundle_manifest.json"
        doc = checked(path, pins[0])
        sha = fingerprint(dict(cfg, market=m.upper()))
        require(doc["config_sha256"] == sha and doc["git_revision"] == PRODUCER
                and doc["stage"] == cfg["stage"]+"-"+m, "development bounds")
        result[m] = sha
    return result


def original():
    from research.t0_index_alpha.join.relay_check import __main__ as rc
    from research.t0_index_alpha.join.relay_check import demand
    pins = rc.identity()
    require(pins["revisions"]["code"] == JOIN and pins["producer"] == PRODUCER, "versions")
    gate = rc.read(ROOT/"gate.json", GATE)
    summary = rc.read(ROOT/"summary.json", SUMMARY)
    require(gate["pins"] == pins and summary["pins"] == dict(pins, gate_sha=GATE), "gate")
    return rc, demand, gate["result"][DAY], summary["result"]["days"][DAY]


def changed(rows, arms):
    keys = [i.code for i, _, _ in rows]
    require(len(keys) == len(set(keys)) and all(set(a) == set(keys) for a in arms), "arm keys")
    out = []
    for pos, (i, qty, up) in enumerate(rows):
        a, b = [m[i.code][0] for m in arms]
        require(0 <= a <= b <= qty, "displacement or overfill")
        if a == b:
            continue
        out.append(dict(idea=vars(i), priority=pos, requested=qty, up=up,
                        limit=round(i.limit*100), quantities=[a, b],
                        funding_fen=[m[i.code][1] for m in arms]))
    return out


def freeze(rc, demand, day, ref):
    class Skip:
        def append(self, item):
            pass

    by_day = dict.fromkeys(rc.morning.feed.DAYS, Skip())
    by_day[DAY] = []
    for m in rc.source.PINS:
        rc.source.collect(m, by_day)
        gc.collect()
    ideas, early, first = demand.first(by_day[DAY])
    require(first == ref["first"] and len(ideas) == 76, "first ideas")
    doc = rc.morning.valuation.load_reference(rc.morning.ROOT, date.fromisoformat(DAY),
                                              day["reference"])
    account = day["board_T"]
    candidates, _ = demand.candidates(DAY, ideas, early, account, rc.morning.feed.by_code(doc["rows"]))
    rows = [x[:3] for x in candidates if x[3]]
    plan = demand.compare(rows, account, False, True)
    require(plan == ref["board_T"]["tests"]["quote_round"] and
            [plan[a]["shares"] for a in ARMS] == [158085, 174075], "original comparison")
    arms = [demand.allocate(rows, account, False, relay, True)[0] for relay in (False, True)]
    delta = changed(rows, arms)
    require(len(delta) == 11 and sum(b-a for a, b in (d["quantities"] for d in delta)) == 15990,
            "fixed difference")
    return dict(day=DAY, first=first, comparison=plan, orders=delta, all_allocations=fingerprint(arms),
                gate=GATE, summary=SUMMARY, join=JOIN, rule="board_T/quote_round")


def exit_evidence(source, m, orders):
    """Second restricted decode after signing the keys. Only recover exit provenance."""
    class Trace(source.Record):
        __slots__ = ("tag", "planned", "checkpoints")

        def __setstate__(self, state):
            if state.get("date") == DAY and state.get("code") in orders:
                self.tag = state.get("horizon_tag")
                info = state.get("w4_horizon_exec_meta") or {}
                self.planned = info.get(self.tag, {}).get("exit_at_ns")
                self.checkpoints = len(state.get("w4_bellman_checkpoints") or ())
            for k in source.Record.__slots__:
                if k in state:
                    setattr(self, k, state[k])
            state.clear()

    class Reader(source.Loader):
        def find_class(self, module, name):
            allowed = super().find_class(module, name)
            return Trace if allowed is source.Record else allowed

    _, sha, size, count = source.PINS[m]
    path = source.BASE/f"step4b_{m}_signals_bundle.pkl"
    with path.open("rb") as f:
        require(not path.is_symlink() and os.fstat(f.fileno()).st_size == size
                and hashlib.file_digest(f, "sha256").hexdigest() == sha, "trace source")
        f.seek(0)
        data = Reader(f).load()
        require(not f.read(1) and len(data["w4_sigs"]) == count, "trace records")
    result = {}
    for s in data["w4_sigs"]:
        if s.date != DAY or s.code not in orders or s.pool_slice != "CSI2000":
            continue
        i = orders[s.code]
        if s.decision_at_ns != i["ns"]:
            continue
        sp = s.w4_sizing_spec
        require(s.code not in result and i["side"] == s.side and i["exit_ns"] == s.exit_at_ns
                and i["available"] == s.info_available_at_ns and i["requested"] == s.suggested_order_rmb
                and i["limit"] == s.order_limit_px and i["price"] == sp.ref_price
                and abs(sp.ref_price-(sp.ask1+sp.bid1)/2) < 1e-6, "signal terms")
        result[s.code] = dict(tag=s.tag, planned=int(s.planned) if s.planned else None,
                              checkpoints=s.checkpoints, ask=float(sp.ask1), bid=float(sp.bid1),
                              exit_limit=None)
    require(result.keys() == orders.keys(), "trace coverage")
    return result


def gate_reason(ns):
    if not (46800*S <= ns and ns+6*S < 53820*S):
        return "session_boundary"
    if ns % S:
        return "subsecond_decision"
    return "whole_second"


def classify(frozen, trace):
    counts = Counter()
    for row in frozen["orders"]:
        i = row["idea"]
        t = trace[i["code"]]
        a, b = row["quantities"]
        counts.update({i["exchange"]: 1, i["side"]: 1, "added_"+i["side"]: b-a,
                       "partial_before": int(0 < a < row["requested"]),
                       "partial_after": int(b < row["requested"]),
                       "new": int(not a), "entry_"+gate_reason(i["ns"]): 1,
                       "recorded_exit_"+gate_reason(i["exit_ns"]): 1,
                       "with_checkpoints": int(t["checkpoints"] > 0)})
        counts["horizon_"+str(t["tag"])] += 1
        if not t["planned"]:
            counts["unknown_schedule"] += 1
        elif i["exit_ns"] != t["planned"]:
            counts["changed_schedule"] += 1
        else:
            counts["matches_schedule"] += 1
            counts["scheduled_"+gate_reason(i["exit_ns"])] += 1
    return dict(counts)


def main():
    cli = argparse.ArgumentParser()
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--receipt-sha")
    group.add_argument("--frozen-sha")
    args = cli.parse_args()
    pin = args.receipt_sha
    require(Path(os.environ["TMPDIR"]) == OUT == OUT.resolve()
            and "guard-t0ia-exec-w21-" in Path("/proc/self/cgroup").read_text(), "guard")
    rc, demand, day, ref = original()
    configs = verify_source(rc.source)
    if pin:
        old = checked(OUT/"preflight.json", pin)
        frozen = checked(OUT/"frozen.json", old["frozen"])
        trace = checked(OUT/"trace.json", old["trace"])
    else:
        if args.frozen_sha:
            frozen = checked(OUT/"frozen.json", args.frozen_sha)
            require(frozen["gate"] == GATE and frozen["summary"] == SUMMARY and
                    frozen["first"] == ref["first"] and frozen["day"] == DAY and
                    frozen["comparison"] == ref["board_T"]["tests"]["quote_round"], "binding")
        else:
            require(not (OUT/"frozen.json").exists(), "use signed reentry")
            frozen = freeze(rc, demand, day, ref)
            publish(OUT/"frozen.json", frozen)
        trace = {}
        for m in rc.source.PINS:
            orders = {i["code"]: i for row in frozen["orders"] if
                      (i := row["idea"])["exchange"] == m.upper()}
            if orders:
                trace.update(exit_evidence(rc.source, m, orders))
                gc.collect()
        publish(OUT/"trace.json", trace)
    result = dict(frozen=digest(OUT/"frozen.json"), trace=digest(OUT/"trace.json"),
                  configs=configs, first=frozen["first"], comparison=frozen["comparison"],
                  audit=classify(frozen, trace), gate=GATE, summary=SUMMARY, join=JOIN,
                  producer=PRODUCER, probe=digest(Path(__file__)), day=DAY, real_ready_ns=None,
                  research_only=True, trading_eligible=False, queries=0)
    if pin:
        require(old == result, "reentry")
    else:
        publish(OUT/"preflight.json", result)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
