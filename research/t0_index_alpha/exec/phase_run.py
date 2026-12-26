"""Fixed-clock experiment. Publish anonymous counters only after successful reentry."""

import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

from . import exit_phase as ex
from . import phase_inputs as inp
from .phase_inputs import (
    ARMS,
    DAYS,
    DECISIONS,
    JOIN,
    D,
    S,
    digest,
    fingerprint,
    load,
    pg,
    require,
)

ROOT = Path("/tmp/wangly-t0ia-exec-w24")
HERE = Path(__file__).resolve().parent
SIGNATURE = "5a5186a8af5cea7fbba1b97756ebeb70101b0660594cc7a5dfda66a9d0ce5475"


def commit(path, data, verify=False):
    if not path.exists():
        require(not verify, "checkpoint")
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            t = Path(tmp) / "sealed"
            with t.open("xb") as f:
                f.write(
                    json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
                )
                f.flush()
                os.fsync(f.fileno())
            os.link(t, path)
    pin = fingerprint(data)
    require(path.resolve() == path and digest(path) == pin, "drift")
    return pin


def register(rev):
    files = (
        "phase_run.py",
        "exit_phase.py",
        "phase_inputs.py",
        "phase_build.py",
        "phase_run.sh",
        "test_exit_phase.py",
        "EXIT_PHASE.md",
        "after_pages.py",
        "after_compare.py",
        "close_audit.py",
        "relay_page.cpp",
        "replay.hpp",
        "seal.py",
    )
    return {
        "signature": SIGNATURE,
        "git": rev,
        "scripts": {f: digest(HERE / f) for f in files},
        "binary": digest(ROOT / "project"),
        "days": list(DAYS),
        "arms": list(ARMS),
        "decision_ns": DECISIONS,
        "sample": inp.SAMPLE,
        "capture": inp.CLOCK,
        "manifest": inp.MANIFEST,
        "reader": inp.READER,
        "parents": {str(n): pin for n, pin in pg.SUMS.items()},
        "archive": pg.SOURCES,
        "intent_rows": 381,
        "keys": 209,
        "lag_ms": 50,
        "cost_ppm": [90, 590],
        "lookback_s": 3,
        "latency_s": 3,
        "end_inclusive_s": 6,
        "consumer": "ledger.close_mark",
        "memory": "resident_linear",
        "queries": 0,
    }


def inventory(book, q, counts, d, old_limit):
    result = Counter(counts)
    result["keys"] = 1
    result["price_changed"] = q["price"] != old_limit
    result["lost_quote"] = q["price"] is None and old_limit is not None
    result["new_quote"] = q["price"] is not None and old_limit is None
    result["quote_" + q["reason"]] = 1
    result["book_" + book["reason"]] = 1
    result["quote_late_rows"] = q.get("counts", {}).get("late", 0)
    if book["reason"] == "ok":
        result["event_lag_ns"] = book["e"] - d - 3 * S
        result["receipt_lag_ns"] = book["r"] - d - 3 * S
        result["on_right_edge"] = book["r"] == d + 6 * S
        result["joint"] = int(q["price"] is not None)
    return result


def reconcile(lib, keys, pairs, pre, post, quotes, old, anon, binary, save):
    after = {k: ex.lines(lib, k, v, D, D + 6 * S) if v is not None else None for k, v in post.items()}
    jobs = {(m, k): ex.select(lib, k, pre[k], after[k], d) for k in keys for m, d in DECISIONS.items()}
    books = {}
    counts = {}
    for m, k, b, v in ex.decode(binary, jobs):
        books[m, k] = b
        counts[m, k] = v
    axis = {k[:2]: v["order"]["sell"] for k, v in old.items()}
    require(
        sorted(axis) == keys and all(axis[k[:2]] == v["order"]["sell"] for k, v in old.items()),
        "reference",
    )
    clocks = {}
    for m, d in DECISIONS.items():
        stats = {key: Counter() for key in ("all", "old8", "new201", *DAYS)}
        for k in keys:
            ct = inventory(books[m, k], quotes[m][k], counts[m, k], d, axis[k])
            for scope in ("all", "old8" if k in pairs else "new201", k[0]):
                stats[scope].update(ct)
        clocks[m] = stats
    all_groups = {a: {} for a in ARMS}
    dates = {}
    hashes = {}
    for day in DAYS:
        groups = {a: {} for a in ARMS}
        detail = []
        for (dt, c, a), line in sorted(old.items()):
            if dt != day:
                continue
            key = (dt, c)
            row = groups[a][c] = {}
            for base in ("original", "exit_after"):
                row[base] = ex.scenario(
                    line, {"price": axis[key], "reason": "reference"}, line["results"][base]
                )
            for m in DECISIONS:
                b = books[m, key]
                q = quotes[m][key]
                x = ex.settle(lib, line, q, b)
                row[m] = ex.scenario(line, q, x)
                if m == "D" and pre[key] is not None and post[key] is not None:
                    ref = line["clocks"]["exit_after"][1]
                    require(
                        all(b.get(name) == ref[name] for name in ("e", "r", "reason")), "clock check"
                    )
                    if axis[key] == q["price"]:
                        require(x == line["results"]["exit_after"], "D replay")
            detail.append({"code": c, "arm": a, "outcomes": {m: row[m]["result"] for m in DECISIONS}})
            all_groups[a][key] = row
        totals, effects = ex.reduce_groups(lib, groups)
        for m, d in DECISIONS.items():
            for a, g in groups.items():
                selected = Counter()
                for c in g:
                    key = (day, c)
                    selected.update(
                        inventory(books[m, key], quotes[m][key], counts[m, key], d, axis[key])
                    )
                totals[m][a]["clock"] = selected
        private, marks = ex.marks(groups, totals)
        for mode in ("original", "exit_after"):
            base = anon["days"][day][mode]
            require(
                all(
                    marks[mode][f] == base[f]
                    for f in ("unique", "difference_keys", "arm_rows", "pairs")
                ),
                "inventory check",
            )
            for a in ARMS:
                require(
                    all(
                        totals[mode][a][f] == base[a].get(f, 0)
                        for f in (
                            "entry_filled",
                            "exit_filled",
                            "pending_shares",
                            "entry_fee_1e7",
                            "exit_fee_1e7",
                            "cash_delta_1e7",
                        )
                    ),
                    "cash check",
                )
        hashes[day] = save(
            day,
            {
                "day": day,
                "orders": detail,
                "marks": private,
                "frames": [
                    {"code": k[1], "variants": {m: books[m, k] for m in DECISIONS}}
                    for k in keys
                    if k[0] == day
                ],
            },
        )
        dates[day] = {"arms": totals, "effects": effects, "marks": marks}
    totals, effects = ex.reduce_groups(lib, all_groups)
    return {
        "daily": dates,
        "clocks": clocks,
        "totals": totals,
        "effects": effects,
        "hashes": hashes,
        "account_net": None,
        "ready_ns": None,
        "sellable": None,
        "reusable_cash": None,
        "queries": 0,
        "formal_days": 0,
    }


def run(folder, plan, binary, verify):
    lib = pg.library(JOIN / "archive", None)
    source = inp.Archive()
    entries = inp.entry_rows()
    intents, pre, quotes = ex.lock(lib, source.read("pre"), entries)
    pin = commit(
        folder / "orders.json", {"plan": plan, "decisions": DECISIONS, "intents": intents}, verify
    )
    anon, old = inp.original(entries)

    def save(day, data):
        return commit(folder / (day + ".json"), {"orders_sha": pin, "data": data}, verify)

    report = reconcile(
        lib, source.keys, source.pairs, pre, source.read("post"), quotes, old, anon, binary, save
    )
    report.update(orders_sha=pin, plan=plan)
    return report


def main():
    mode, rev, *params = sys.argv[1:]
    require(
        ROOT.resolve() == ROOT
        and Path.cwd() == ROOT / "repo"
        and mode in ("stage", "gate", "verify", "resume"),
        "deployment",
    )
    verify = mode in ("verify", "resume")
    pin = commit(ROOT / "plan.json", register(rev), mode != "stage")
    if mode == "stage":
        print(pin)
        return
    require(
        params[0] == pin
        and os.environ["TMPDIR"] == str(ROOT)
        and "exec-w24" in Path("/proc/self/cgroup").read_text(),
        "guard",
    )
    folder = ROOT / "private"
    folder.mkdir(exist_ok=True)
    if verify:
        require(load(ROOT / "gate.json", params[1])["plan"] == pin, "acceptance")
    value = run(folder, pin, ROOT / "project", verify)
    stamp = commit(ROOT / "gate.json", value, verify)
    if verify:
        require(stamp == params[1], "immutable")
        commit(ROOT / "summary.json", value, mode == "resume")


if __name__ == "__main__":
    main()
