"""Pin the protocol before auditing local, anonymous model receipts."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .after_compare import ARMS, MODES, audit
from .after_pages import BIN, DAYS, EXEC, MODEL, SOURCES, SUMS, TIMES
from .close_audit import load, publish
from .relay_evidence import publish as create
from .seal import digest, fingerprint, require

SIGNATURE = "07edf583e26df22dad2fd2b966440ca75012a030fa63c99f157510d5dbd6b98f"
HERE = Path(__file__).resolve().parent


def plan(task):
    issue = json.loads((task / "successor25.json").read_bytes())
    (job,) = [j for j in issue["shift_left"] if j["key"] == "exec" and j["revision"] == "w23"]
    c = job["contract"]
    raw = json.dumps(
        {k: c[k] for k in ("inputs", "deps", "sample", "method", "access")},
        ensure_ascii=False,
        sort_keys=True,
    ).encode()
    require(
        sha256(raw).hexdigest() == job["signature"] == SIGNATURE and c["access"] == "local", "contract"
    )
    require(
        digest(task / "wave_spec.json")
        == "d3d4ef5ff5d241420b4d50ca8ca1c59c0af75dc5996a1bd229aef04ff1aa441d",
        "spec",
    )
    names = [
        "after_compare.py",
        "after_pages.py",
        "after_check.py",
        "AFTER.md",
        "test_after.py",
        "after_fixture.sh",
        "close_audit.py",
        "relay_evidence.py",
        "seal.py",
    ]
    return {
        "signature": SIGNATURE,
        "signed": c["inputs"] | c["deps"],
        "sample": c["sample"],
        "method": c["method"],
        "model": MODEL,
        "execution": EXEC,
        "days": list(DAYS),
        "decisions_ns": list(TIMES),
        "arrival_seconds": 3,
        "end_inclusive_seconds": 6,
        "arms": list(ARMS),
        "modes": list(MODES),
        "inputs": SOURCES,
        "original_binary": BIN,
        "summaries": {str(k): v for k, v in SUMS.items()},
        "code": {n: digest(HERE / n) for n in names},
    }


def check(task, protocol):
    receipts = {}
    pins = {}
    for k, h in protocol["signed"].items():
        v = load(task / (k + "-verified.json"), h)
        z = load(Path(v["source"]), v["digest"])
        pins[k] = {"sha": v["digest"], "revision": v["revision"]}
        if k.startswith("model"):
            i = int(k[-2:])
            require(
                z["proof_hashes"]["summary.json"] == SUMS[i]
                and z["exec_revision"] == EXEC
                and z["revision"] == v["revision"],
                "receipt",
            )
            g, summary = z["gate"], z["summary"]
            for data, identity, pin in (
                (g, g.get("identity", g.get("model")), summary["gate"]),
                (summary, summary["gate"], SUMS[i]),
            ):
                require(
                    fingerprint({"identity": identity, "data": data, "sha256": fingerprint(data)})
                    == pin,
                    "canonical producer seal",
                )
            receipts[i] = z
    u = receipts[27]
    require(u["revision"] == MODEL and receipts[25]["gate"]["binary"] == BIN, "source")
    s = u["summary"]
    ids = {k: u["proof_hashes"][k + ".json"] for k in ("gate", "lock", "prior", "details")}
    require(
        all(ids[k] == s[k] for k in ("gate", "prior", "details"))
        and ids["lock"] == u["gate"]["locked"],
        "chain",
    )
    require(
        sorted(s["daily"]) == list(DAYS) and sum(s["arms"][k]["totals"]["keys"] for k in ARMS) == 381,
        "sample",
    )
    cols = (
        "keys",
        "submitted_shares",
        "entry_filled",
        "exit_filled",
        "pending_shares",
        "unknown_exit_shares",
        "unknown_entry_shares",
        "entry_fee_1e7",
        "exit_fee_1e7",
        "fees_1e7",
        "entry_gross_fen",
        "exit_gross_fen",
        "entry_limit_loss",
        "exit_limit_loss",
        "entry_depth_loss",
        "exit_depth_loss",
        "odd_shares",
        "unpriced",
        "below_lot",
    )

    def totals(g):
        t = g["totals"]
        audit(t)
        return {k: t.get(k, 0) for k in cols}

    daily = {d: {k: totals(v) for k, v in s["daily"][d].items()} for d in DAYS}
    arms = {k: totals(g) for k, g in s["arms"].items()}
    for k in ARMS:
        require(arms[k] == {n: sum(daily[d][k][n] for d in DAYS) for n in cols}, "daily")
    pages = Counter()
    for pin, q in zip(s["pages"], u["gate"]["plans"], strict=True):
        require(q["day"] in DAYS and pin["retained"] + pin["discarded"] == pin["rows"], "page")
        pages.update(
            {q["phase"] + "_keys": q["keys"], q["phase"] + "_retained": pin["retained"], "pages": 1}
        )
    require(
        pages["pre_keys"] == pages["post_keys"] == 201
        and all(len(receipts[i]["summary"]["pages"]) == 16 for i in (25, 26)),
        "page coverage",
    )
    return {
        "verified": pins,
        "canonical_gate_summary_pairs": 3,
        "known_pending_shares": {
            k: t["pending_shares"] - t["unknown_exit_shares"] for k, t in arms.items()
        },
        "anchors": ids,
        "coverage": u["coverage"],
        "range_pages": pages,
        "original_books": s["post"],
        "daily": daily,
        "arms": arms,
        "source": "signed_aggregates_only",
        "strict_support": None,
        "same_event_attribution": None,
        "account_net": None,
        "queries": 0,
        "trading_eligible": False,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("task", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--plan-sha")
    cli.add_argument("--receipt-sha")
    args = cli.parse_args()
    file = args.out / "plan.json"
    protocol = plan(args.task)
    if args.plan_sha:
        require(load(file, args.plan_sha) == protocol, "plan")
        print(
            publish(args.out, dict(plan=args.plan_sha, **check(args.task, protocol)), args.receipt_sha)
        )
    else:
        print(create(file, protocol))
