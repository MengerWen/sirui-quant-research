"""In-memory evidence join. Individual keys must stay on the machine of origin."""

import json
from datetime import date

from capacity import usable_codes
from capacity.day_source import _unique

from .day_evidence import BOARDS, VERSION
from .ledger import require, sha
from .morning import CUT, GROUPS, NS, OPEN, D, evidence
from .preopen_evidence import day_sets, prior

DEPENDENCIES = {
    "signals": (*GROUPS["old"], "features", "preprocessing", "inference"),
    "frames": ("ten_level", "first_fresh_replay"),
}
ARMS = (
    "B",
    "D",
    *(m + "_" + t + "_bp" for m in ("R", "T", "TR") for t in ("absolute", "relative")),
)


def timed(row, kind):
    """Prove only the requested stage, using source-attested exact clock bounds."""
    if row.get("covered") is not True:
        return False
    if kind == "frames":
        e, r = row.get("event_ns"), row.get("received_ns")
        return (
            type(e) is type(r) is int
            and D < e <= r
            and D + 3 * NS <= r <= D + 6 * NS
            and row.get("ordered_unique_first") is True
        )
    f, p, i = (row.get(k) for k in ("feature_ns", "preprocessed_ns", "inference_ns"))
    if not (type(f) is type(p) is type(i) is int and CUT <= f <= p <= i <= D):
        return False
    streams = row.get("streams", {})
    if set(streams) != set(GROUPS["old"]):
        return False
    for name, x in streams.items():
        e, r = x.get("event_ns"), x.get("received_ns")
        first = 1 if name == "quote_tick" else OPEN
        if not (
            type(e) is type(r) is int
            and first <= e < CUT
            and e <= r <= f
            and x.get("ordered_complete") is True
        ):
            return False
    return True


def project(day, parent_codes, binding, packets, pins, *, supplements, expected):
    """Independent pins cover day, roster, sources and keys. Absent inputs remain unknown."""
    summary, sets = day_sets(day, parent_codes, binding, packets, pins)
    require(
        supplements.keys() == expected.keys()
        and set(expected) <= {"signals", "frames", "pools", "requests"},
        "supplement pins",
    )

    def checked(codes):
        require(
            type(codes) is list
            and (
                not codes
                or tuple(codes) == usable_codes(date.fromisoformat(day), codes)
            ),
            "dated keys",
        )
        return set(codes)

    pools = None
    requests = None
    proofs = {}
    coverage = {}
    for kind, data in supplements.items():
        require(
            type(data) is bytes and sha(data) == expected[kind], "supplement digest"
        )
        doc = json.loads(data, object_pairs_hook=_unique)
        require(
            doc["schema"] == VERSION
            and doc["date"] == day
            and doc["kind"] == kind
            and doc["dated_sha256"] == binding["dated_sha256"],
            "supplement identity",
        )
        markets = doc["markets"]
        require(
            markets
            and markets == sorted(set(markets))
            and set(markets) <= BOARDS.keys(),
            "market coverage",
        )
        coverage[kind] = markets
        if kind == "pools":
            require(set(doc["rows"]) == set(ARMS), "model masks")
            pools = {arm: checked(v) for arm, v in doc["rows"].items()}
            pools["common"] = set.intersection(*pools.values())
            keys = set.union(*pools.values())
        elif kind == "requests":
            requests = keys = checked(doc["rows"])
        else:
            require(type(doc["rows"]) is dict, "timing rows")
            keys = checked(list(doc["rows"]))
            if (
                doc.get("timezone") == "Asia/Shanghai"
                and doc.get("historical") is True
                and doc.get("precision_certified") is True
                and doc.get("decision_ns") == D
                and evidence(doc, DEPENDENCIES[kind])
            ):
                proofs[kind] = {c for c in keys if timed(doc["rows"][c], kind)}
        require(
            all(("XSHG" if c.startswith("6") else "XSHE") in markets for c in keys),
            "market mismatch",
        )
    result = {}
    for market, boards in BOARDS.items():

        def local(items, boards=boards):
            if items is None:
                return None
            return sorted(c for b in boards for c in prior.ref.members(items, b))

        result[market] = {
            "schema": VERSION,
            "date": day,
            "market": market,
            "prior_date": summary["prior_date"],
            "dated_sha256": binding["dated_sha256"],
            "reference": local(parent_codes),
            "preopen": {k: local(v) for k, v in sets.items()},
            "native": None
            if market not in coverage.get("pools", ())
            else {arm: local(pools[arm]) for arm in ARMS},
            "common": None
            if market not in coverage.get("pools", ())
            else local(pools["common"]),
            "timed_signal": local(proofs.get("signals"))
            if market in coverage.get("signals", ())
            else None,
            "post_frame": local(proofs.get("frames"))
            if market in coverage.get("frames", ())
            else None,
            "preopen_and_timed": local(sets["core"] & proofs.get("signals", set())),
            "requested": local(requests)
            if market in coverage.get("requests", ())
            else None,
            "trading_eligible": False,
        }
    return result
