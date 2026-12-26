"""Read-only morning feed reconciliation. No matching, account or return calculation."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
from itertools import islice, zip_longest
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from . import account_feed as feed
else:
    import account_feed as feed

require = feed.require
HANDOFF = "34f9202901d2498316bb6855a1903b078e410b3fa8b96a1165732512936353cc"
READER = "39844517b77a0418fffacd9aecd3544acad80356"
READER_SHA = "cbaa9196d9709eb620cb4f35f3b63f7906caf575d8460a06118ad0d225a02e8a"
CAPACITY = "d4632c95a1a747a4c4e962dc98a11ec87119114a"
CAP_SHA = "86051c6dd21dc30614cfa4956b93a317d6374ce4bf7ba95819a41d98a58ea6f0"
JOIN = "95dca38eece051717b9393e98add52e47d13b5c2"
TIERS = ("pool", "head", "tail")
BOARDS = {"00": "XSHE.main", "30": "XSHE.chinext", "60": "XSHG.main", "68": "XSHG.star"}


def capacity(root):
    """Load only the separately pinned Python package from the capacity checkout."""
    base = Path(root).resolve()
    folder = base / "capacity"
    hashes = {p.name: feed.digest(p) for p in folder.glob("*.py") if not p.name.startswith("test")}
    require(feed.sim.fingerprint(hashes) == CAP_SHA, "capacity source")
    sys.path.insert(0, str(base))
    try:
        from capacity import roster
        require(Path(roster.__file__).resolve() == folder / "roster.py", "capacity import")
        return roster, CAP_SHA
    finally:
        sys.path.pop(0)


def bound_batches(cap, day, root, parent, usable, expected, usable_sha):
    """Consume each pre batch and freeze requests before advancing to its post batch.

    Each yield is (decision_ns, kind, original, valid). Exhaust before signing the day.
    """
    require(day in feed.prior.PRIOR, "engineering day")
    when = date.fromisoformat(day)
    pair = feed.verify_pair(root, day, expected)
    require(pair["reader_sha256"] == READER_SHA, "feed reader")
    codes, _ = feed.prior.universe(day, Path(parent)/(day+".json"), expected["roster"])
    kept = cap.load_usable(parent, usable, when, usable_sha)
    pre = feed.read_pre(root, day, expected["pre"])
    post = None
    for ns in feed.DECISIONS:
        for kind in ("pre", "post"):
            if kind == "post" and post is None:
                post = feed.read_post(root, day, expected["post"])
            stream = pre if kind == "pre" else post
            raw = tuple(islice(stream, len(codes)))
            valid = cap.bind_batch(when, codes, ns, raw)
            require(tuple(r["code"] for r in valid) == kept, "usable order")
            if ns == feed.DECISIONS[-1]:
                sentinel = object()
                require(next(stream, sentinel) is sentinel, "trailing rows")
            yield ns, kind, raw, valid


# Exact join.agreement.rank at JOIN. The independent checkouts share no account imports.
def rank(audit):
    pools = defaultdict(list)
    for c, row in audit.items():
        if row["reason"] != "ok":
            row["reject"] = row["book_reason"] or row["reason"]
            continue
        side = "buy" if row["strength"] > 0 else "sell"
        exchange = "XSHG" if c.startswith("6") else "XSHE"
        row.update(side=side, exchange=exchange)
        pools[exchange, side].append(c)
    selected = []
    for codes in pools.values():
        n = len(codes)
        for i, c in enumerate(
            sorted(codes, key=lambda c: (-abs(audit[c]["strength"]), c)), 1
        ):
            row = audit[c]
            tier = (
                "head"
                if i <= (2 * n + 99) // 100
                else "tail"
                if i <= (5 * n + 99) // 100
                else "outside"
            )
            row.update(rank=i, pool=n, tier=tier, reject="")
            if tier == "outside":
                row["reject"] = "not_selected"
            else:
                selected.append((tier, Fraction(i, n), row["side"], row["exchange"], c))
    return [item[-1] for item in sorted(selected)]


def delta(before, after):
    return dict(before=len(before), after=len(after), added=len(set(after)-set(before)),
                removed=len(set(before)-set(after)), same_order=before == after,
                changed_positions=sum(a != b for a, b in zip_longest(before, after)))


def _groups(rows):
    audit = {r["code"]: dict(reason=r["reason"], strength=r["strength"], book_reason="")
             for r in rows}
    selected = rank(audit)
    groups = {name+"."+side: {k: [] for k in TIERS}
              for name in ("XSHE", "XSHG", *BOARDS.values()) for side in ("buy", "sell")}
    for c in sorted((c for c in audit if "rank" in audit[c]), key=lambda c: audit[c]["rank"]):
        r = audit[c]
        for name in (r["exchange"], BOARDS[c[:2]]):
            group = groups[name+"."+r["side"]]
            group["pool"].append(c)
            if r["tier"] != "outside":
                group[r["tier"]].append(c)
    return groups, selected


def compare(raw, valid):
    before, old = _groups(raw)
    after, new = _groups(valid)
    result = {name: {t: delta(before[name][t], after[name][t]) for t in TIERS}
              for name in before}
    result["selected"] = delta(old, new)
    result["selected"].update(before_sha256=feed.sim.fingerprint(old),
                              after_sha256=feed.sim.fingerprint(new))
    result["selected"]["excluded_selected"] = len(set(old) - {r["code"] for r in valid})
    return result


def inspect_day(cap, day, root, parent, usable, expected, usable_sha):
    cuts = {}
    out = dict(day=day, cuts=cuts)
    for ns, kind, raw, valid in bound_batches(cap, day, root, parent, usable, expected, usable_sha):
        if ns == feed.prior.D and kind == "pre":
            out["ranking"] = compare(raw, valid)
        kept = {r["code"] for r in valid}
        excluded = [r for r in raw if r["code"] not in kept]
        if ns == feed.prior.D and kind == "pre":
            # join.agreement_feed.snapshot prioritizes explicit failures over missing_book.
            explicit = {"same_r", "invalid_clock", "missing_clock", "invalid_depth"}
            out["excluded_rank_reject"] = dict(Counter(
                r["reason"] if r["reason"] in explicit else
                "missing_book" if r["book"] is None else "requires_join_book_validation"
                for r in excluded))

        def coverage(rows):
            return dict(n=len(rows), reasons=dict(Counter(r["reason"] for r in rows)),
                        books=sum(bool(r["books"] if kind == "post" else r["book"]) for r in rows))
        cuts.setdefault(str(ns), {})[kind] = dict(
            original=coverage(raw), usable=coverage(valid), excluded=coverage(excluded))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--capacity", type=Path, required=True)
    parser.add_argument("--day", choices=feed.prior.PRIOR, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = args.handoff.read_bytes()
    require(sha256(data).hexdigest() == HANDOFF, "external pins")
    h = json.loads(data, object_pairs_hook=feed.prior.unique)
    require((h["reader_git"], h["capacity_git"]) == (READER, CAPACITY), "versions")
    cap, cap_sha = capacity(args.capacity)
    day = args.day
    expected = h["approved_days"][day]
    child = h["roster"][day]
    require(expected["mode"] == "snapshot" and expected["roster"] == child["parent_sha256"]
            and child["date"] == day, "day identity")
    report = inspect_day(cap, day, h["feed_root"], h["roster_root"], h["usable_root"],
                         expected, child["sha256"])
    report.update(covered=child["covered"], positive_covered=child["positive_covered"],
                  missing_active=child["missing_active"], coverage_source="capacity-w11-verified",
                  research_only=True, trading_eligible=False, handoff=HANDOFF,
                  producer_git=expected["git"], summary=expected["summary"],
                  usable=child["sha256"], parent=expected["roster"],
                  reader_git=READER, reader_sha256=READER_SHA, rank_git=JOIN,
                  capacity_git=CAPACITY, capacity_sha256=cap_sha, entry=feed.digest(Path(__file__)))
    path = args.out / (day + ".json")
    cap.commit_bytes(path, cap.encode(report))
    print(json.dumps({"day": day, "sha256": feed.digest(path)}))


if __name__ == "__main__":
    main()
