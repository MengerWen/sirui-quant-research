"""Externally pinned score-v1, prior-session roster and two independent quote streams."""

import json
import math
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.exec import account_feed
from research.t0_index_alpha.ledger import run

from . import agreement_feed as feed

ARMS = ("D", "T", "R", "TR", "B")
CONTRACT = "a685414432b1f53215eba3b1e2c42b7142f869b3a3d5a01481254105fa4f9dc5"


@dataclass(frozen=True)
class BoundInputs:
    market: feed.Inputs
    usable_root: Path
    usable_pins: dict
    pair_pins: dict


@dataclass(frozen=True)
class ScoreInputs:
    market: feed.Inputs
    usable_root: Path
    score_root: Path
    usable_pins: dict
    score_pins: dict
    pair_pins: dict
    producer_rosters: dict | None = None


@dataclass(frozen=True)
class Readers:
    roster: object
    pair: object


def readers(inputs, injected):
    if injected is not None:
        if inputs.market.synthetic is not True:
            raise ValueError("synthetic injection only")
        return injected
    from research.t0_index_alpha.capacity import roster

    return Readers(roster, account_feed)


def verify(inputs, api, d, initial):
    src = inputs.market
    day = d.isoformat()
    pins = src.pins(day)
    expected = inputs.pair_pins[day]
    mode = "synthetic" if src.synthetic else "snapshot"
    if expected["mode"] != mode or any(
        expected[k] != pins[k] for k in ("roster", "pre", "post")
    ):
        raise ValueError("mixed feed source")
    pair = api.pair.verify_pair(src.feed_root, day, expected)
    if (
        pair["day"] != day
        or pair["mode"] != mode
        or pair["summary"] != expected["summary"]
        or pair["producer_git"] != expected["git"]
        or pair["reader_sha256"] != api.pair.reader_revision()
        or not cap._digest(pair["reader_sha256"])
    ):
        raise ValueError("pair identity")
    parent, market = feed.reference(src, d, pins, initial)
    pin = inputs.usable_pins[day]
    if not cap._digest(pin):
        raise ValueError("missing usable pin")
    usable = tuple(api.roster.load_usable(src.roster_root, inputs.usable_root, d, pin))
    if cap.usable_codes(d, parent) != usable:
        raise ValueError("wrong dated subset")
    coverage = api.roster.coverage(d, usable, list(initial.values()))
    if not initial.keys() <= set(usable) or coverage["absent"]:
        raise ValueError("missing inventory")
    return (
        parent,
        usable,
        market,
        {
            "pair": pair,
            "coverage": coverage,
            "raw": len(parent),
            "valid": len(usable),
            "raw_sz": sum(not c.startswith("6") for c in parent),
            "valid_sz": sum(not c.startswith("6") for c in usable),
            "excluded": len(parent) - len(usable),
            "usable_sha256": pin,
            "codes_sha256": run.digest(usable),
        },
    )


def bound_batch(api, d, ns, parent, usable, stream):
    raw = feed.batch(stream, d.isoformat(), ns, parent)
    if api is None:
        rows = tuple(raw)
        allowed = set(usable)
        bounded = tuple(r for r in rows if r["code"] in allowed)
    else:
        bounded = api.roster.bind_batch(d, parent, ns, raw)
    if tuple(r["code"] for r in bounded) != usable:
        raise ValueError("usable roster order")
    return feed.batch(iter(bounded), d.isoformat(), ns, usable)


def reject_constant(token):
    raise ValueError("nonfinite score JSON")


def score_parent(inputs, day):
    pin = inputs.market.pins(day)["roster"]
    if inputs.producer_rosters is None:
        return pin
    # The two independently extracted master files have different source receipts.
    # Verify the producer's entire ordered parent (before date filtering) against
    # its external hash using the original base.reference / gate.publish encoding.
    meta = inputs.producer_rosters[day]
    codes, _ = feed.prior.universe(
        day, inputs.market.roster_root / (day + ".json"), pin
    )
    if not cap._digest(meta["source_sha256"]):
        raise ValueError("producer reference")
    packet = {
        "date": day,
        "prior_date": feed.prior.PRIOR[day],
        "scope": feed.prior.SCOPE,
        "codes": codes,
        "source_sha256": meta["source_sha256"],
    }
    raw = json.dumps(packet, sort_keys=True, allow_nan=False, indent=2).encode() + b"\n"
    if sha256(raw).hexdigest() != meta["sha256"]:
        raise ValueError("producer parent codes or provenance")
    return meta["sha256"]


def load_scores(inputs, day, usable):
    if day not in feed.DAYS:
        raise ValueError("score date")
    pin = inputs.score_pins[day]
    if pin is None:
        return {}, {arm: "missing_score_partition" for arm in ARMS}
    root = inputs.score_root
    path = root / (day + ".json")
    if (
        not cap._digest(pin)
        or path.is_symlink()
        or root.is_symlink()
        or not 0 < path.stat().st_size <= 32 * 1024**2
    ):
        raise ValueError("score partition")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("score digest")
    doc = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=feed.prior.unique,
        parse_constant=reject_constant,
    )
    sources = doc["sources"]
    if (
        doc["date"] != day
        or doc["roster_sha256"] != score_parent(inputs, day)
        or type(doc["decision_ns"]) is not int
        or doc["decision_ns"] != feed.CUTS[0]
        or doc["research_only"] is not True
        or doc["trading_eligible"] is not False
        or doc.get("synthetic", inputs.market.synthetic) is not inputs.market.synthetic
        or doc["arms"] != list(ARMS)
        or set(sources) != set(ARMS)
        or any(not isinstance(x, str) or not x.strip() for x in sources.values())
    ):
        raise ValueError("score identity")
    rows = {}
    codes = (c for c in usable if not c.startswith("6"))
    for c, r in zip(codes, doc["rows"], strict=True):
        if (
            r["code"] != c
            or r["board"] != c[:2]
            or c[:2] not in ("00", "30")
            or set(r["scores"]) != set(ARMS)
            or set(r["ready_ns"]) != set(ARMS)
        ):
            raise ValueError("score coverage or board")
        for arm in ARMS:
            x = r["scores"][arm]
            ns = r["ready_ns"][arm]
            if x is not None and (
                type(x) not in (int, float)
                or not math.isfinite(x)
                or not cap._digest(sources[arm])
            ):
                raise ValueError("unbound score")
            if ns is not None and (
                type(ns) is not int or not 0 < ns < 86400 * feed.SEC
            ):
                raise ValueError("invalid readiness")
        rows[c] = r
    return rows, sources


def order(rows, pool, arm, board):
    codes = sorted(
        (c for c in pool if c.startswith(board)),
        key=lambda c: (-rows[c]["scores"][arm], c),
    )
    n = len(codes)
    head, slots = (2 * n + 99) // 100, (5 * n + 99) // 100
    return codes, {
        "pool": n,
        "head": head,
        "added": slots - head,
        "slots": slots,
        "pool_sha256": run.digest(sorted(codes)),
        "order_sha256": run.digest(codes),
        "head_sha256": run.digest(codes[:head]),
        "extension_sha256": run.digest(codes[head:slots]),
        "top5_sha256": run.digest(codes[:slots]),
    }


def pools(rows):
    native = {}
    coverage = {}
    for arm in ARMS:
        native[arm] = {
            c
            for c, r in rows.items()
            if r["scores"][arm] is not None
            and (r["ready_ns"][arm] is None or r["ready_ns"][arm] <= feed.CUTS[0])
        }
    for arm, pool in native.items():
        coverage[arm] = {}
        for board in ("00", "30"):
            codes = {c for c in rows if c.startswith(board)}
            present = {c for c in codes if rows[c]["scores"][arm] is not None}
            covered = codes & pool
            coverage[arm][board] = {
                "total": len(codes),
                "missing": len(codes - present),
                "late": len(present - covered),
                "unknown_ready": sum(rows[c]["ready_ns"][arm] is None for c in covered),
                "native": len(covered),
                "native_ranking": order(rows, covered, arm, board)[1],
                "with_D": len(covered & native["D"]),
            }
    return native, coverage


def ranking(rows, pool, arm, quotes, *, scope=("00", "30")):
    audit = {}
    chosen = []
    boards = {}
    for board in scope:
        codes, stats = order(rows, pool, arm, board)
        n, head, all_slots = stats["pool"], stats["head"], stats["slots"]
        boards[board] = stats
        for i, c in enumerate(codes, 1):
            tier = "head" if i <= head else "tail" if i <= all_slots else "outside"
            audit[c] = {
                "side": "buy",
                "tier": tier,
                "pool": n,
                "rank": i,
                "score": rows[c]["scores"][arm],
                "ready_ns": rows[c]["ready_ns"][arm],
                "book_reason": quotes[c]["book_reason"],
                "reject": "not_selected" if tier == "outside" else "",
            }
            if i <= all_slots:
                chosen.append((tier, Fraction(i, n), c))
    return audit, [c for _, _, c in sorted(chosen)], boards
