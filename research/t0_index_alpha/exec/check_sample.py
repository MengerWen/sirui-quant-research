"""Independently settle the synthetic C++ --sample output at project rates."""
import csv
from decimal import Decimal
import json
from pathlib import Path
import sys


def verify(path):
    with path.open(encoding="ascii", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 and {x["event_id"] for x in rows} == {"a", "b"}
    orders = set()
    prints = 0
    for row in rows:
        assert None not in row and None not in row.values()
        for arm in ("active", "passive"):
            pending = 0
            for leg in ("open", "close"):
                prefix = f"{arm}_{leg}_"
                orders.add(row[prefix+"id"])
                side = int(row["side"]) ^ (leg == "close")
                rate = Decimal("0.00059" if side else "0.00009")
                qty = cash = fees = 0
                parts = row[prefix+"fills"].split("|")[:-1]
                assert len(parts) == int(row[prefix+"prints"])
                for item in parts:
                    event, received, ack, n, cents, fee = map(int, item.split(":"))
                    assert event < received and received + 50_000_000 == ack
                    assert Decimal(n*cents)/100 * rate == Decimal(fee)/10_000_000
                    qty += n
                    cash += n*cents
                    fees += fee
                    prints += 1
                assert (qty, cash, fees) == tuple(int(row[prefix+k]) for k in
                                                 ("shares", "cash_cents", "fee_1e7"))
                pending += qty if leg == "open" else -qty
            assert pending == int(row[arm+"_pending"])
            assert int(row[arm+"_signed_mark_cents"]) == pending * int(row["mark_cents"])
    assert len(orders) == 8
    return {"synthetic_intents": len(rows), "children": len(orders), "fills": prints,
            "fee_and_quantity_check": "passed"}


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1]))))
