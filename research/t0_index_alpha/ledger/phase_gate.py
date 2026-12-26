"""Offline W10 verification. No order-book decoding or new execution."""

import json
import os
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from . import close_mark as cm
from . import run
from .phase_delta import ARMS, MODES, reconcile, require

W = Path("/tmp/wangly-t0ia-ledger-w10")
HERE = Path(__file__).resolve().parent
EXEC = W.with_name("wangly-t0ia-exec-w24")
JOIN = W.with_name("wangly-t0ia-join-w20") / "private"
MODEL = W.with_name("wangly-t0ia-model-w28") / "daily"
SOURCES = json.loads((HERE / "phase_pins.json").read_bytes())
CLOCKS = {"D": 40800 * 10**9, "D1": 40799 * 10**9, "D2": 40798 * 10**9}


def stamp(rev):
    require(cm.PIN == SOURCES["manifest"] and cm.budget(60) == SOURCES["budget"])
    return {
        "revision": rev,
        "signed": SOURCES,
        "codes": cm.verify_sources(),
        "scripts": {
            k: sha256((HERE / k).read_bytes()).hexdigest()
            for k in (
                "phase_gate.py",
                "phase_delta.py",
                "phase_run.sh",
                "phase_pins.json",
                "tests/test_phase_delta.py",
            )
        },
        "dates": cm.DAYS,
        "arms": ARMS,
        "modes": MODES,
        "decision_ns": CLOCKS,
        "independent": True,
        "attempts": 0,
        "memory_scaling": "resident_linear",
        "units": 4,
        "output": str(W / "private"),
        "receipt": str(W / "receipt.json"),
    }


def commit(path, body, verify=False):
    if not path.exists():
        require(not verify and not path.with_suffix(".tmp").is_symlink())
        run.publish(path, body)
    require(
        path.resolve() == path
        and path.read_bytes() == run.encode({"body": body, "sha256": run.digest(body)})
    )
    return sha256(path.read_bytes()).hexdigest()


def daily_payload(path, pin):
    # Validate the entire sealed file, then decode only the saved report sections.
    require(path.resolve() == path and path.stat().st_size < 64 << 20)
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == pin)
    head, sep, tail = raw.partition(b',"frames":')
    require(sep)
    _, key, records = tail.partition(b',"marks":')
    require(key)
    return json.loads(head + key + records)


def inputs():
    parent = cm.sealed.pinned(EXEC / "summary.json", SOURCES["summary"])
    plan = cm.sealed.pinned(EXEC / "plan.json", parent["plan"])
    require(
        plan["git"] == SOURCES["versions"]["exec-w24"]
        and plan["manifest"] == cm.PIN
        and plan["decision_ns"] == CLOCKS
        and plan["days"] == list(cm.DAYS)
        and plan["arms"] == list(ARMS)
        and plan["cost_ppm"] == [90, 590]
        and plan["lag_ms"] == 50
        and plan["latency_s"] == plan["lookback_s"] == 3
        and plan["end_inclusive_s"] == 6
        and plan["intent_rows"] == 381
        and plan["keys"] == 209
        and all(plan["scripts"][k] == v for k, v in SOURCES["scripts"].items())
    )
    require(parent["queries"] == 0 and set(parent["daily"]) == set(cm.DAYS))
    evidence = cm.sealed.pinned(MODEL / "manifest.json", cm.PIN)["data"]["evidence"]["marks"]
    require(
        not evidence["approved_closing_days"]
        and not evidence["raw_reference_overlap"]
        and all(evidence["morning_labels"][d]["verified_close"] is False for d in cm.DAYS)
    )
    return parent, plan


def validate_day(d, summary):
    src = summary["daily"][d]
    raw = daily_payload(EXEC / "private" / (d + ".json"), summary["hashes"][d])
    require(raw["orders_sha"] == summary["orders_sha"] and raw["data"]["day"] == d)
    marks = raw["data"]["marks"]
    pins = SOURCES["stages"]
    stage = cm.sealed.pinned(JOIN / (d + ".json"), pins[d + ".json"])
    require(stage["sha256"] == cm.sealed.fp(stage["data"]))
    baseline = stage["data"]
    join = cm.sealed.pinned(JOIN / (d + "-marks.json"), pins[d + "-marks.json"])
    require(join["day"] == d and join["source"] == pins[d + ".json"])
    orders = {(r["arm"], r["code"]): r["outcomes"] for r in raw["data"]["orders"]}
    require(len(orders) == len(raw["data"]["orders"]))
    keys = set()
    expected = set()
    for arm in ARMS:
        data = cm.sealed.read_phase(MODEL, cm.PIN, d, arm, "terminal")
        orig, metrics = cm._arm(d, arm, data)
        require(
            orig == baseline["holdings"][arm]
            and metrics["cash_delta_1e7"] == baseline["amounts"][arm]["cash_delta_1e7"]
        )
        for t in data:
            c = t["code"]
            expected.add((arm, c))
            keys.add(c)
            for mode in CLOCKS:
                entry = orders[arm, c][mode]["entry"]
                require(
                    (entry["gross_fen"] * 100009 if entry and entry["filled"] is not None else None)
                    == t["paid_1e7"]
                )
    require(expected == orders.keys())
    for mode in MODES:
        book = marks["modes"][mode]
        for arm in ARMS:
            pos = book["arms"][arm]
            t = src["arms"][mode][arm]
            require(
                t["pending_shares"] == sum(pos["holdings"].values())
                and t["cash_delta_1e7"] == book["cash_1e7"][arm]
                and t["known_pending"] == sum(pos["known"].values())
                and t["unknown_exit_shares"] == sum(q or 0 for q in pos["unknown"].values())
            )
            if mode == "original":
                require(pos["holdings"] == baseline["holdings"][arm])
                # W20 exit_after freezes the old quote. W24 D has its own quote.
                for reference in ("original", "exit_after"):
                    prior = join["modes"][reference]
                    ref = marks["modes"][reference]["arms"][arm]
                    require(
                        ref["holdings"] == prior["holdings"][arm]
                        and ref["unknown"].keys() == prior["unknown"][arm].keys()
                    )
            else:
                verify_outcomes(arm, mode, orders, pos, book["cash_1e7"][arm])
    return marks, len(keys), len(orders)


def verify_outcomes(arm, mode, orders, pos, cash):
    amount = 0
    holdings = {}
    for (k, c), outcomes in orders.items():
        if k != arm:
            continue
        x = outcomes[mode]
        entry, sale = x["entry"], x["exit"]
        n = (entry or {}).get("filled") or 0
        sold = (sale or {}).get("filled") or 0
        require(0 <= sold <= n and n - sold == (x["pending"] or 0))
        if n > sold:
            holdings[c] = n - sold
        if sale and sale["filled"] is None:
            require(pos["unknown"][c] == n // 100 * 100)
        for hit, rate, sign in [(entry, 9, -1), (sale, 59, 1)]:
            if hit and hit["filled"] is not None:
                require(hit["fee_1e7"] == rate * hit["gross_fen"])
                amount += sign * hit["gross_fen"] * 100000 - hit["fee_1e7"]
    require(holdings == pos["holdings"] and amount == cash)


def audit_day(pub):
    """Recompute every public balance without holdings or book identifiers."""
    for label, pair in pub["pairs"].items():
        axis, names = label.split("/")
        l, r = names.split("-")
        if not (l in ARMS and r in ARMS):
            a, b = (pub["arms"][m][axis] for m in (l, r))
        else:
            a, b = (pub["arms"][axis][arm] for arm in (l, r))
        cash = a["cash_delta_1e7"] - b["cash_delta_1e7"]
        require(
            pair["cash_1e7"] == cash
            and pair["signed_shares"] == a["pending_shares"] - b["pending_shares"]
        )
        require(pair["required_value_gap_1e7"] == (-cash if pair["difference_keys"] else None))
        require(
            pair["identified_net_1e7"]
            == (None if pair["difference_keys"] or pair["unknown_keys"] else cash)
        )
        for row, side in ((a, "left"), (b, "right")):
            require(
                row["entry_filled"] - row["exit_filled"]
                == row["pending_shares"]
                == row["known_pending"] + pair[side + "_unknown_exit_shares"]
            )
        require(
            a["pending_shares"] + b["pending_shares"]
            == pair["absolute_shares"] + 2 * pair["common_shares"]
        )
        require(
            a["known_pending"] + b["known_pending"]
            == pair["fixed_absolute_shares"] + 2 * pair["fixed_common_shares"]
        )


def execute(plan_pin, verify):
    summary, plan = inputs()
    daily = {}
    pins = {}
    total = Counter()
    inventories = {k: Counter() for k in MODES}
    for d in cm.DAYS:
        marks, n, r = validate_day(d, summary)
        private, pub = reconcile(d, marks)
        for m in MODES:
            state = marks["modes"][m]
            full = set().union(*(p["holdings"] for p in state["arms"].values()))
            gap = set().union(*state["coefficients"].values())
            require(sorted(full) == state["full"] and sorted(gap) == state["difference"])
            inventories[m].update(
                unique=len(full),
                difference_keys=len(gap),
                arm_rows=sum(len(p["holdings"]) for p in state["arms"].values()),
            )
        private.update(plan=plan_pin, source=summary["hashes"][d])
        pins[d] = commit(W / "private" / (d + ".json"), private, verify)
        fields = (
            "pending_shares",
            "known_pending",
            "unknown_exit_shares",
            "unknown_entry_shares",
            "entry_filled",
            "exit_filled",
            "fees_1e7",
            "cash_delta_1e7",
            "matched_yuan",
            "pending_cost_yuan",
        )
        pub["arms"] = {
            m: {a: {k: summary["daily"][d]["arms"][m][a][k] for k in fields} for a in ARMS}
            for m in MODES
        }
        require(
            all(
                v is None or type(v) in (int, float)
                for arms in pub["arms"].values()
                for row in arms.values()
                for v in row.values()
            )
        )
        audit_day(pub)
        daily[d] = pub
        total.update(pub["counts"])
        total.update(
            keys=n, requests=r, identified=pub["identified"], identified_time=pub["identified_time"]
        )
    require(total["keys"] == 209 and total["requests"] == 381 and inventories == SOURCES["marks"])
    return {
        "plan": plan_pin,
        "private": pins,
        "counts": total,
        "reference": inventories,
        "daily": daily,
        "producer": {
            "approved_closing_days": 0,
            "verified_deployment": None,
            "currency_unit": None,
            "halt_and_revision": None,
            "conditional_budget": cm.budget(total["full"]),
            "difference_budget": cm.budget(total["difference"]),
            "resolved_budget": cm.budget(total["resolved_difference"]),
            "requests": 0,
            "budget_authorized": False,
        },
        "summary": SOURCES["summary"],
        "decision_ns": plan["decision_ns"],
        "formal_days": 0,
        "account_net": None,
    }


def main():
    mode, rev = sys.argv[1:]
    require(
        mode in ("stage", "gate", "verify", "resume")
        and Path.cwd() == W / "repo"
        and W.resolve() == W
        and os.environ["TMPDIR"] == str(W)
    )
    p = commit(W / "registration.json", stamp(rev), mode != "stage")
    if mode == "stage":
        return
    require("ledger-w10" in Path("/proc/self/cgroup").read_text())
    (W / "private").mkdir(exist_ok=True)
    verify = mode != "gate"
    if verify:
        require(json.loads((W / "admission.json").read_bytes())["passed"] is True)
    receipt = execute(p, verify)
    commit(W / "gate.json", receipt, verify)
    if verify:
        commit(W / "receipt.json", receipt, mode == "resume")


if __name__ == "__main__":
    main()
