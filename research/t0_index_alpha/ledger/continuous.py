"""Daily, single-account adapter for pinned capacity projections and the full T+1 ledger."""

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

from research.t0_index_alpha.capacity import projection, stream

from . import account, run
from .events import SettlementQueue


def _flat(state):
    return not (state["legs"] or state["futures"] or state["margin"] or state["variation"])


def _opening_snapshot(state):
    # Only an exactly representable, fully settled spot account has a Carry equivalent.
    fen = round(state["free"] * 100)
    if not _flat(state) or abs(fen / 100 - state["free"]) > account.EPS:
        return None
    return {
        "cash": fen,
        "shares": [
            [["XSHG" if c.startswith("6") else "XSHE", c], q] for c, q in state["shares"].items()
        ],
    }


def _reconcile(day, ledger, prior):
    state = prior["state"]
    if state["date"] != str(stream.PREV[day]):
        raise ValueError("account date gap")
    if ledger is None:
        return
    snapshot = prior["spot_open"]
    if snapshot is None or not _flat(state):
        raise ValueError("spot changes cannot certify an unsettled account")
    original = stream.Carry(
        stream.PREV[day], snapshot["cash"], {tuple(k): q for k, q in snapshot["shares"]}
    )
    check = stream._settle(day, ledger, original)
    if {k[1]: q for k, q in check.held.items()} != state["shares"] or abs(
        check.cash / 100 - state["free"]
    ) > account.EPS:
        raise ValueError("spot reconciliation mismatch")


def _open(day, ns, packet, project, ownership, prior):
    stream.bind(day, packet)
    at = stream._stamp((day, ns))
    stream._session_end(ns)
    received = stream._time(packet["received"])
    if received[0] != day or not 0 < received[1] <= ns:
        raise ValueError("missing or late opening")
    proofs = packet["proofs"]
    missing = [k for k in stream.PROOFS if not stream._digest(proofs.get(k))]
    if missing:
        raise ValueError(f"missing opening proof {missing}")
    release = stream._release(packet.get("release"), at, proofs)
    if release is None or release.received > received:
        raise ValueError("weight evidence")
    if day == stream.DAYS[0]:
        if proofs["settlement"].lower() == proofs["sellable"].lower():
            raise ValueError("sellable is not an ownership statement")
        if (
            prior is not None
            or ownership["previous"] != packet["previous"]
            or (ownership["source_sha256"] != proofs["settlement"])
        ):
            raise ValueError("initial ownership identity")
        seed = stream._settle(day, packet["ledger"], None)
        settled = stream._settle(day, ownership["settled"], None)
        if seed != settled:
            raise ValueError("opening differs from verified settled ownership")
        shares = {k[1]: q for k, q in seed.held.items()}
        needed = set(shares)
    else:
        if prior is None:
            raise ValueError("missing prior account")
        _reconcile(day, packet.get("ledger"), prior)
        state = prior["state"]
        shares = state["shares"]
        # A fully sold holding may still have an outstanding repurchase obligation.
        needed = shares.keys() | {leg["code"] for leg in state["legs"].values()}
    needed.update(k[1] for k in release.members)
    seen = set()
    issues = Counter()
    up, down, marks, sellable = {}, {}, {}, {}
    suspended = set()
    for row in packet["rows"]:
        stock = stream._stock(row["stock"], day)
        code = stock[1]
        if code in seen or row.keys() - stream.ROW:
            raise ValueError("duplicate stock or non-opening field")
        seen.add(code)
        if code not in needed:
            continue
        px, (hi, lo) = stream._check(row, day, stock, project, shares.get(code, 0), issues)
        if (
            day != stream.DAYS[0]
            and code in state["marks"]
            and stream._tick(stream._number(state["marks"][code])) != px
        ):
            issues["action_or_prior_mark"] += 1
        marks[code] = px
        up[code], down[code] = hi, lo
        sellable[code] = row.get("sellable")
        if row.get("halted") is True:
            suspended.add(code)
    if needed - seen:
        issues["missing_rows"] += len(needed - seen)
    if issues:
        raise ValueError(f"account opening blocked {dict(issues)}")
    if day == stream.DAYS[0]:
        if seed.cash + sum(q * marks[c] for c, q in shares.items()) != stream.NAV:
            raise ValueError("initial capital mismatch")
        state = account.initial(
            account.Seed(seed.cash / 100, shares, {c: p / 100 for c, p in marks.items()})
        )
    market = account.Day(
        str(day), {c: p / 100 for c, p in up.items()}, {c: p / 100 for c, p in down.items()}, {}
    )
    return state, market, release, sellable, suspended


class Continuous:
    """Consume the signed calendar in order. Use a separate instance and output root per arm."""

    def __init__(
        self, root, pin, *, ownership, ownership_pin, output, revision, enabled=True, parallel_legs=False
    ):
        if (
            not revision
            or run.digest(ownership) != ownership_pin
            or set(ownership) != {"previous", "source_sha256", "settled"}
            or not stream._digest(ownership["source_sha256"])
        ):
            raise ValueError("revision and verified settlement required")
        self._root = Path(root)
        self._records, self._codes = projection.sources(self._root, pin)
        self._output = Path(output)
        self._output.mkdir(parents=True, exist_ok=True)
        self._ownership = json.loads(run.encode(ownership))
        self._options = {"enabled": enabled, "parallel_legs": parallel_legs}
        self._prior = None
        self._next = 0
        self._checkpoints = {p.name for p in self._output.glob("????-??-??.json")}
        if self._checkpoints != {f"{d}.json" for d in stream.DAYS[: len(self._checkpoints)]}:
            raise ValueError("checkpoint gap")
        self._chain = run.digest(["continuous.v1", revision, pin, ownership, self._options])

    def run_day(self, day, ns, source_sha256, drive, *, im=None, im_execute=None):
        """drive(queue, release) sends intents in clock order and returns the closing marks."""
        if (
            self._next >= len(stream.DAYS)
            or day != stream.DAYS[self._next]
            or not stream._digest(source_sha256)
        ):
            raise ValueError("expected next signed development day")
        record = self._records[str(day)]
        if not record or not stream._digest(record.get("opening_sha256")):
            raise ValueError("missing daily evidence")
        identity = run.digest([self._chain, str(day), ns, source_sha256, record])
        path = self._output / f"{day}.json"
        reused = path.exists()
        if path.name in self._checkpoints and not reused:
            raise ValueError("missing checkpoint")
        if not reused:
            packet = projection.document(self._root / "opening" / path.name, record["opening_sha256"])
            project = projection.projected(self._root, day, record, self._codes)
            state, market, release, sellable, suspended = _open(
                day, ns, packet, project, self._ownership, self._prior
            )
            if im is not None:
                market = replace(market, im=im)
            queue = SettlementQueue(
                state,
                market,
                **self._options,
                im_execute=im_execute,
                sellable=sellable,
                suspended=suspended,
            )
            queue.advance(ns)
            market.close.update(drive(queue, release))
            closing, metrics, orders = queue.finish()
            body = {
                "identity": identity,
                "date": str(day),
                "state": closing,
                "metrics": metrics,
                "spot_open": _opening_snapshot(state),
                "orders": orders,
                "opening_sha256": record["opening_sha256"],
                "suspended": len(suspended),
            }
            run.publish(path, body)
        signed = json.loads(path.read_bytes())
        body = signed["body"]
        if (
            signed["sha256"] != run.digest(body)
            or body["identity"] != identity
            or body["date"] != str(day)
            or body["state"]["date"] != str(day)
        ):
            raise ValueError("invalid checkpoint or changed input")
        self._chain = signed["sha256"]
        self._prior = {"state": body["state"], "spot_open": body["spot_open"]}
        self._next += 1
        return {"date": str(day), "sha256": self._chain, "reused": reused, "metrics": body["metrics"]}
