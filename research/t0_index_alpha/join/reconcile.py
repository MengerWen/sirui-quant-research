"""Four approved sessions. Verify the signed source before one account replay."""

import argparse
import hashlib
import json
import time
from datetime import date
from pathlib import Path

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import run

from . import active, native_gate
from . import agreement as am
from . import agreement_feed as feed
from . import score_feed as sf

HANDOFF = "0967ca7a90efe886ca4b45517f53212392bbe4af4a59beeb6917ba9c8ec68329d"
LABEL = {"research_only": True, "trading_eligible": False, "formal_days": 0}


def require(ok, what):
    if not ok:
        raise ValueError(what)


def read(path, external=None, body_sha=None):
    require(path.is_file() and not path.is_symlink(), "regular input")
    data = path.read_bytes()
    if external is not None:
        require(hashlib.sha256(data).hexdigest() == external, "external digest")
    record = json.loads(data, object_pairs_hook=feed.prior.unique)
    if body_sha is None and "body" not in record:
        return record
    require(
        run.digest(record["body"]) == record["sha256"]
        and (body_sha is None or record["sha256"] == body_sha),
        "body digest",
    )
    return record["body"]


def control(folder):
    doc = read(folder / "join-w10-handoff.json", HANDOFF)

    def load(name):
        filename = name + ".json"
        return read(folder / filename, doc["external_pins"][filename])

    base = load("join-w8-handoff")
    verified = load("join-w8-verified")
    execution = load("exec-w12-handoff")
    roster = load("capacity-w11-verified")
    ranking = load("exec-w12-verified")
    original = Path(doc["original"])
    anchors = dict(x.split() for x in verified["verified"])
    require(anchors["handover.json"] == doc["original_sha256"], "old external pin")
    old = read(original / "handover.json", anchors["handover.json"])
    require(
        old["commit"] == base["git"]
        and old["quarantined"] is True
        and old["root"] == str(original)
        and old["trading_eligible"] is False,
        "old origin",
    )
    for key, pin in anchors.items():
        if key != "handover.json":
            require(
                old["handoff"][key] == pin and feed.prior.digest(original / key) == pin,
                "old evidence",
            )
    primary = original / "paired"
    receipt = read(primary / "receipt.json", anchors["paired/receipt.json"])
    require(
        receipt["synthetic"] is False
        and receipt["binary_sha256"] == old["execution"]["native_sha256"]
        and receipt["initial_sha256"] == base["initial_sha256"]
        and tuple(x["date"] for x in receipt["days"]) == feed.DAYS,
        "old baseline",
    )
    require(
        execution["roster"] == roster["days"]
        and execution["capacity_git"] == roster["git"]
        and all(base[k] == execution[k] for k in ("feed_root", "roster_root"))
        and base["synthetic"] is False,
        "input origins",
    )
    for day in feed.DAYS:
        pair = execution["approved_days"][day]
        require(
            pair["mode"] == "snapshot"
            and pair["git"] == base["exec_git"]
            and pair["binary"] == base["feed_binary"]
            and pair["summary"] == base["source_summary"][day]
            and all(pair[k] == base["days"][day][k] for k in ("pre", "post", "roster")),
            "pair seal",
        )
    market = feed.Inputs(
        *(Path(base[k]) for k in ("valuation_root", "roster_root", "feed_root")),
        base["initial_sha256"],
        base["days"],
        False,
    )
    inputs = sf.BoundInputs(
        market,
        Path(execution["usable_root"]),
        {k: v["sha256"] for k, v in roster["days"].items()},
        execution["approved_days"],
    )
    return (
        inputs,
        primary,
        receipt,
        base["off_nav_fen"],
        roster["days"],
        ranking["days"],
    )


def inspect(inputs, expected, selection):
    """Verify all rows and the independent day ranking. No account or order is run."""
    api = sf.readers(inputs, None)
    src = inputs.market
    initial, _ = feed.initialize(src)
    days = []
    for d in valuation.DECISIONS:
        day = d.isoformat()
        parent, usable, _, proof = sf.verify(inputs, api, d, initial)
        stats = expected[day]
        require(
            proof["codes_sha256"] == stats["codes_sha256"]
            and proof["raw"] == stats["parent_count"]
            and proof["valid"] == stats["count"]
            and all(proof["coverage"][k] == stats[k] for k in proof["coverage"]),
            "coverage",
        )
        pre = iter(api.pair.read_pre(src.feed_root, day, src.pins(day)["pre"]))
        post = None
        for ns in feed.CUTS:
            audit, _ = feed.snapshot(sf.bound_batch(api, d, ns, parent, usable, pre))
            if ns == feed.CUTS[0]:
                selected = am.rank(audit)
                proof["selection"] = run.digest(selected)
                proof["selected"] = len(selected)
                require(
                    proof["selection"] == selection[day]["selection"],
                    "external ranking",
                )
                post = iter(
                    api.pair.read_post(src.feed_root, day, src.pins(day)["post"])
                )
            reports, _ = feed.candidates(
                sf.bound_batch(api, d, ns, parent, usable, post), set()
            )
            require(len(reports) == len(audit) == len(usable), "complete cuts")
        require(not any((am.has_extra(pre), am.has_extra(post))), "source end")
        days.append(dict(proof, date=day, rows_per_stream=2 * len(parent)))
    return days


def differences(old, new, parent, usable):
    """Compare each economic field byte-for-byte under canonical JSON."""
    tests = {}

    def check(key, a, b):
        tests[key] = run.encode(a) == run.encode(b)

    check("updates", old["updates"], new["updates"])
    check("all_accounts", old["accounts"], new["accounts"])
    for k in ("on", "off"):
        a, b = (x["accounts"][k] for x in (old, new))
        check(k + ".metrics", a["metrics"], b["metrics"])
        check(k + ".state", a["state"], b["state"])
        check(k + ".orders", a["orders"], b["orders"])
        for key in ("shares", "free", "nav", "legs", "basis", "marks"):
            check(k + "." + key, a["state"][key], b["state"][key])
        for key in (
            "stock_fees",
            "reserve",
            "remaining_shares",
            "close_nav",
            "prev_nav",
            "daily_total_net_bp",
        ):
            check(k + "." + key, a["metrics"][key], b["metrics"][key])
        for key in (
            "report",
            "confirmed_qty",
            "release_ns",
            "fee_1e7",
            "cancelled",
            "free_after_ack",
            "reserve_after_ack",
        ):
            check(k + "." + key, *[[r.get(key) for r in x["orders"]] for x in (a, b)])
    excluded = set(parent) - set(usable)
    adjusted = []
    excluded_ranked = 0
    for i, (left, right) in enumerate(zip(old["cuts"], new["cuts"], strict=True)):
        prefix = str(i) + "."
        common = {}
        for key in ("pre", "post"):
            require(
                set(left[key]) == set(parent) and set(right[key]) == set(usable),
                "cut identity",
            )
            common[key] = {c: left[key][c] for c in usable}
            check(prefix + key, common[key], right[key])
        excluded_ranked += sum("rank" in left["pre"][c] for c in excluded)
        for key in (
            "submitted",
            "submitted_sha256",
            "budget",
            "exits",
            "excluded_clocks",
            "decision_ns",
            "cutoff_ns",
        ):
            check(prefix + key, left[key], right[key])
        check(
            prefix + "ranking",
            *[
                sorted(
                    (r["exchange"], r["side"], r["rank"], r["pool"], r["tier"], c)
                    for c, r in audit.items()
                    if "rank" in r
                )
                for audit in (common["pre"], right["pre"])
            ],
        )
        adjusted.append(dict(left, **common))
    check("cut_count", len(adjusted), 2)
    check("all_cut_fields", adjusted, new["cuts"])
    check(
        "other_fields",
        {
            k: v
            for k, v in old.items()
            if k not in ("identity", "cuts", "accounts", "updates")
        },
        {
            k: v
            for k, v in new.items()
            if k
            not in (
                "identity",
                "cuts",
                "accounts",
                "updates",
                "external",
                "verification",
            )
        },
    )
    return {
        "date": new["date"],
        "tests": tests,
        "equal": all(tests.values()) and excluded_ranked == 0,
        "excluded_per_cut": len(excluded),
        "excluded_ranked": excluded_ranked,
        "identity_changed": old["identity"] != new["identity"],
        "orders": len(new["accounts"]["on"]["orders"]),
        "updates": len(new["updates"]),
        "metrics": new["accounts"]["on"]["metrics"],
        "off_nav_fen": new["off_nav_fen"],
        "increment_bp": new["increment_bp"],
        "old_sha256": run.digest(old),
        "new_sha256": run.digest(new),
    }


def execute(root, phase, engine):
    start = time.monotonic()
    inputs, primary, receipt, nav, coverage, selection = control(root / "control")
    manifest = native_gate.manifest()
    header = dict(
        LABEL,
        handoff=HANDOFF,
        source_sha256=run.digest(manifest),
        canonical_sha256=manifest["canonical_sha256"],
        binary=engine.binary_sha256,
        prior_binary=receipt["binary_sha256"],
    )
    if phase == "gate":
        days = inspect(inputs, coverage, selection)
        require(engine.requests == 0, "gate emitted orders")
        run.publish(
            root / "gate.json",
            dict(header, days=days, seconds=time.monotonic() - start, orders=0),
        )
        return
    gate = read(root / "gate.json")
    require(
        all(gate[k] == v for k, v in header.items()) and gate["orders"] == 0,
        "gate version",
    )
    output = root / "paired"
    if phase == "resume":
        require(
            all((output / (d + ".json")).is_file() for d in feed.DAYS),
            "incomplete replay",
        )
    report, dates = am.diagnose(inputs, output, engine)
    if phase == "resume":
        require(not dates and engine.requests == 0, "repeated matching")
        run.publish(
            root / "reentry.json",
            dict(
                header,
                replayed=dates,
                calls=engine.requests,
                receipt=run.digest(report),
            ),
        )
        return
    checks = []
    for old, new in zip(receipt["days"], report["days"], strict=True):
        day = new["date"]
        require(day == old["date"] and new["off_nav_fen"] == nav[day], "control NAV")
        a = read(primary / (day + ".json"), body_sha=old["sha256"])
        b = read(output / (day + ".json"), body_sha=new["sha256"])
        parent, _ = feed.prior.universe(
            day,
            inputs.market.roster_root / (day + ".json"),
            inputs.market.pins(day)["roster"],
        )
        usable = sf.cap.usable_codes(date.fromisoformat(day), parent)
        checks.append(differences(a, b, parent, usable))
    run.publish(
        root / "comparison.json",
        dict(
            header,
            days=checks,
            receipt=run.digest(report),
            calls=engine.requests,
            computed=dates,
            seconds=time.monotonic() - start,
            identical=all(x["equal"] for x in checks),
            quarantined=True,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("gate", "account", "resume"))
    args = parser.parse_args()
    with active.worker() as worker:
        execute(Path("/tmp/wenjie-t0ia-join-w10"), args.phase, worker)
