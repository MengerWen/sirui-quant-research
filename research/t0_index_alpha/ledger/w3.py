"""Decode one exec open child. The CLI accepts only the pinned synthetic fixture."""

import csv
import hashlib
import io
import json
import sys
from pathlib import Path

from .account import Day, Seed, initial, relay
from .events import LAG, Intent, Print, SettlementQueue, Tape, priority, window

SAMPLE = "10f90ba8db4f2ca2c07c3ac0d4f11caacae1252546f6edc4b5ee9deb0e82beab"


def open_tape(i, row, *, queue_proof=""):
    """Bind the frozen request to its own path, without interpreting any exit fields."""
    path = "passive" if i.passive else "active"
    prefix = path + "_open_"
    parent = int(row["order_id"])
    expected = f"{i.date}-{i.exchange}-{i.code}-{parent}{path[0].upper()}O"
    if (
        i.kind != "open"
        or i.order_id != expected
        or row[prefix + "id"] != expected
        or parent <= 0
        or parent != i.sequence
        or row["side"] != {"buy": "0", "sell": "1"}[i.side]
        or any(getattr(i, k) != row[k] for k in ("date", "code", "exchange", "model_id", "event_id"))
        or any(
            getattr(i, k) != int(row[k])
            for k in ("decision_ns", "source_received_ns", "feature_available_ns")
        )
        or int(row[prefix + "requested"]) != i.qty
    ):
        raise ValueError("exec request mismatch")

    def number(key):
        return int(row[prefix + key])

    raw = row[prefix + "fills"]
    fills = (
        tuple(Print(*map(int, item.split(":"))) for item in raw.removesuffix("|").split("|"))
        if raw
        else ()
    )
    if (
        len(fills) != number("prints")
        or sum(p.qty for p in fills) != number("shares")
        or sum(p.qty * p.cents for p in fills) != number("cash_cents")
        or sum(p.fee_1e7 for p in fills) != number("fee_1e7")
    ):
        raise ValueError("exec print totals")
    reason = row[prefix + "reason"]
    arrival = number("arrival_ns")
    terminal = number("terminal_ack_ns")
    e, r = number("event_ns"), number("received_ns")
    end = window(i.decision_ns)
    if arrival != i.decision_ns + LAG or not arrival < end:
        raise ValueError("exec arrival or unavailable path")
    expiry = min(arrival + LAG, end)
    if reason == "no_fresh_book":
        if e or r or fills:
            raise ValueError("unexpected book")
    else:
        if not i.decision_ns < e < r < end or not arrival <= r <= expiry:
            raise ValueError("exec book clock")
        expiry = r
        if i.passive and reason != "no_quote":
            if i.exchange != "XSHE" or not queue_proof.strip() or number("ahead") < 0:
                raise ValueError("missing passive queue evidence")
            expiry = min(r + LAG, end)
            if any(
                not r < p.event_ns < p.received_ns <= expiry or p.cents != number("price_cents")
                for p in fills
            ):
                raise ValueError("exec passive queue")
        elif any((p.event_ns, p.received_ns) != (e, r) for p in fills):
            raise ValueError("exec sweep clock")
    if fills:
        if reason != ("filled" if number("shares") == i.qty else "partial"):
            raise ValueError("exec fill status")
        if reason == "filled":
            expiry = max(p.received_ns for p in fills)
    elif reason not in (
        "no_quote",
        "no_fresh_book",
        "queue_unfilled" if i.passive else "depth_exhausted",
    ):
        raise ValueError("exec empty status")
    delay = relay.DEFAULT_ACK_LAG_NS
    if terminal != expiry + delay or any(p.ack_ns != p.received_ns + delay for p in fills):
        raise ValueError("exec release clock")
    return Tape(i.date, i.code, i.side, i.order_id, arrival, fills, terminal, reason, queue_proof)


def sample(csv_path):
    fixture = Path(csv_path).resolve(strict=True)
    if fixture.name != "sample.csv" or fixture.stat().st_size != 3881:
        raise ValueError("synthetic fixture expected")
    raw = fixture.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SAMPLE:
        raise ValueError("synthetic fixture digest")
    rows = list(csv.DictReader(io.StringIO(raw.decode("ascii"))))
    seed = Seed(3_000_000, {"000001": 10_000, "600002": 96_900_000}, {"000001": 10, "600002": 1})
    day = Day("2024-10-08", {"000001": 11}, {"000001": 9}, seed.marks)
    report = {"fixture_sha256": SAMPLE, "synthetic": True}
    for path, qty, cents, fees in (("active", 450, 450250, 4052250), ("passive", 350, 349650, 3146850)):
        q = SettlementQueue(initial(seed), day, parallel_legs=True)
        requests = []
        for row in rows:
            child = row[path + "_open_id"]
            i = Intent(
                day.date,
                "XSHE",
                "000001",
                int(row["decision_ns"]),
                row["event_id"],
                "m",
                "buy",
                child,
                child,
                "open",
                300,
                11,
                10,
                int(row["source_received_ns"]),
                int(row["feature_available_ns"]),
                "synthetic",
                "2024-09-30",
                SAMPLE,
                int(row["order_id"]),
                path == "passive",
            )
            requests.append((i, row))
        for i, row in sorted(requests, key=lambda pair: priority(pair[0])):
            q.send(i, lambda intent, row=row: open_tape(intent, row, queue_proof=SAMPLE))
        updates = q.advance(relay.DAY)
        state, m, audit = q.finish()
        actual = (
            sum(leg["remaining_shares"] for leg in state["legs"].values()),
            round(sum(a["gross"] for a in audit) * 100),
            round(m["stock_fees"] * 10_000_000),
        )
        if actual != (qty, cents, fees) or state["shares"]["000001"] != 10_000 + qty:
            raise ValueError("fixture settlement mismatch")
        report[path] = {
            "open_shares": qty,
            "cash_cents": cents,
            "fee_1e7": fees,
            "cancelled": sum(a["cancelled"] for a in audit),
            "max_error": m["max_error"],
            "receipts": updates,
        }
    return report


if __name__ == "__main__":
    print(json.dumps(sample(sys.argv[1]), allow_nan=False))
