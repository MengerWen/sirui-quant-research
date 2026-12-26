"""Verify the anonymous counts locally. An explicit archive enables read-only daily checks."""

import argparse
from pathlib import Path

from .. import agreement_feed as feed
from .. import score_feed as sf
from ..reconcile import read, require
from . import audit


def inputs(root, proof):
    handover = read(root / "handover.json", proof["receipt_sha256"])
    require(
        handover["sha"] == audit.REVISION
        and handover["files"]["paired/receipt.json"] == proof["paired_sha256"],
        "archive",
    )

    def load(name):
        key = f"control/{name}.json"
        return read(root / key, handover["files"][key])

    base = load("join-w8-handoff")
    pair = load("exec-w12-handoff")
    roster = load("capacity-w11-verified")
    require(roster["days"] == pair["roster"] and base["synthetic"] is False, "metadata")
    src = feed.Inputs(
        *(Path(base[k]) for k in ("valuation_root", "roster_root", "feed_root")),
        base["initial_sha256"],
        base["days"],
        False,
    )
    return sf.BoundInputs(
        src,
        Path(pair["usable_root"]),
        {day: v["sha256"] for day, v in roster["days"].items()},
        pair["approved_days"],
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    proof = audit.reference(args.evidence)
    out = args.out.resolve()
    require(not out.is_relative_to(args.evidence.resolve()), "read-only evidence")
    if args.archive is not None:
        root = args.archive.resolve()
        require(not out.is_relative_to(root), "read-only archive")
        report, computed = audit.inspect_series(
            inputs(root, proof),
            root / "paired",
            out,
            receipt_pin=proof["paired_sha256"],
            expected=proof,
        )
        print(report["unsubmitted"], len(computed))
    else:
        out.mkdir(parents=True, exist_ok=True)
        audit.publish(out / "reference.json", proof)
        print(proof["total"], proof["scope"])


if __name__ == "__main__":
    main()
