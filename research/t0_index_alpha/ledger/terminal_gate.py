"""Local, pinned aggregate reconciliation. No market reader or execution simulation."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from . import run
from .reference import _difference, agree
from .terminal import compare_accounts, mark_day

DATES = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
SYNTHETIC = ("2024-07-01", "2024-07-02", "2024-07-03")
SIGNATURE = "b1cfb876b21820a677fc6d470fe69825111ed68596dac4da962fab9da6175bce"
PINS = {
    "ledger-w7": "52785c5cc7866c8eca83f7a8557bd54c5c418d1da3b350acc3f6774c8ca8e776",
    "model-w26": "76cc2e13b84c596753eca24e26c53bb581588add0059a3cf5cb70050e14cafdb",
    "join-w14": "83462b49687669bb4e37c33ba33685ac05c36138ae76d1df452bd2c385abaa8e",
}


def require(ok):
    if not ok:
        raise ValueError("receipt identity or accounting mismatch")


def signed(path, pin):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == pin)
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if (
        args.output.exists()
        or args.output.resolve().parent != Path(__file__).resolve().parent / "outputs"
    ):
        raise ValueError("use a fresh file in ledger/outputs")
    job = json.loads((args.task / "successor21.json").read_bytes())
    left = next(x for x in job["shift_left"] if x["key"] == "ledger" and x["revision"] == "w8")
    fields = {k: left["contract"][k] for k in ("inputs", "deps", "sample", "method", "access")}
    require(
        sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        == SIGNATURE
        == left["signature"]
    )
    require(fields["inputs"] | fields["deps"] == PINS)
    refs = {k: signed(args.task / (k + "-verified.json"), v) for k, v in PINS.items()}
    docs = {k: signed(Path(v["source"]), v["digest"]) for k, v in refs.items()}
    model, join, ledger = docs["model-w26"], docs["join-w14"], docs["ledger-w7"]
    require(join["pins"] == ledger["pins"] and ledger["remote"] == join["pins"]["ledger"])
    require(ledger["crossing"]["carry"]["repaired"]["old"] == 900)
    receipt = {
        "schema": "ledger.w8.v1",
        "signature": SIGNATURE,
        "verified": PINS,
        "sources": {k: v["digest"] for k, v in refs.items()},
        "pins": join["pins"],
        "code_sha256": {
            f: sha256(Path(__file__).with_name(f).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for f in ("terminal.py", "terminal_gate.py")
        },
        "model_revision": refs["model-w26"]["revision"],
        "join_revision": refs["join-w14"]["revision"],
        "diagnostic_only": True,
        "formal_days": 0,
        "conditional": conditional(model["summary"], refs["model-w26"]),
        "synthetic": competition(join, refs["join-w14"]),
    }
    run.publish(args.output, receipt)
    print(run.digest(receipt))


def split(doc):
    t = doc["totals"]
    require(doc["account_net"] is None and t["keys"] == t["covered_keys"] + t["outside_keys"])
    if not t["covered_keys"]:
        require(not t["opened"])
        return None
    n, q = t["entry_filled"], t["exit_filled"]
    a = t["entry_gross_fen"]
    b = t["exit_gross_fen"] if q else t.get("exit_gross_fen", 0)
    buy, sell = t["entry_fee_1e7"], t["exit_fee_1e7"]
    require(buy == 9 * a and sell == 59 * b and 0 <= q <= n and n - q == t["pending_shares"])
    require(t["submitted_shares"] == n + t["entry_limit_loss"] + t["entry_depth_loss"])
    require(n == q + t["exit_limit_loss"] + t["exit_depth_loss"])
    cost = t["pending_cost_yuan"] if n > q else 0
    debit = (a * 100000 + buy) / 1e7
    credit = (b * 100000 - sell) / 1e7
    require(0 <= cost <= debit and (cost > 0) == (n > q))
    if not q:
        agree(cost, debit)
    realized = credit - (debit - cost)
    closed = t["closed_net_1e7"] / 1e7 if t["closed"] else 0
    if not t.get("exit_partial"):
        agree(realized, closed)
        realized = closed
    return {
        "covered": t["covered_keys"],
        "submitted": t["submitted_shares"],
        "entered": n,
        "sold": q,
        "pending": n - q,
        "buy_fee": buy / 1e7,
        "sell_fee": sell / 1e7,
        "fee": (buy + sell) / 1e7,
        "entry_cost": debit,
        "net_sales": credit,
        "pending_cost": cost,
        "matched_cost": debit - cost,
        "fully_closed_yuan": closed,
        "partial_net": realized - closed,
        "realized_yuan": realized,
        "cash_delta": credit - debit,
        "account_net": None,
        "terminal_mv": None,
    }


def conditional(summary, ref):
    require(tuple(sorted(summary["daily"])) == DATES and summary["fixed_keys"] == 8)
    require(summary["formal_days"] == 0 and ref["coverage"]["union"] == 209)
    require(set(summary["strata"]) == {"T", "D", "B", "TD", "TB", "DB", "TDB"})
    arms = {k: split(summary["arms"][k]) for k in "TDB"}
    result = {
        "arms": arms,
        "coverage": ref["coverage"],
        "account_net": None,
        "new_minus_off": None,
        "new_minus_D4b": None,
        "new_minus_B0": None,
        "relative_index": None,
        "formal_days": 0,
        "missing": ["security_marks", "settled_inventory", "complete_execution", "account_path"],
    }
    for axis in ("daily", "strata"):
        table = {k: {arm: split(doc[arm]) for arm in arms} for k, doc in summary[axis].items()}
        result[axis] = table
        for arm, total in arms.items():
            for key, value in total.items():
                if value is not None:
                    agree(value, sum(row[arm][key] for row in table.values() if row[arm]))
                    if key in ref["amounts"][arm]:
                        agree(value, ref["amounts"][arm][key])
    # The shared stratum contains just one closed order and no partial exit.
    # Isolate its cash flows within Dec 20 without assuming equal arm sizes.
    day = result["daily"]["2024-12-20"]["T"]
    shared = result["strata"]["TDB"]["T"]
    st = summary["strata"]["TDB"]["T"]["totals"]
    require(
        st["closed"] == 1
        and not st["exit_partial"]
        and summary["daily"]["2024-12-20"]["T"]["totals"]["exit_partial"] == 1
    )
    agree(day["fully_closed_yuan"], shared["fully_closed_yuan"])
    qty = day["entered"] - shared["sold"]
    sold = day["sold"] - shared["sold"]
    require(0 < sold < qty and qty - sold == day["pending"])
    debit = day["entry_cost"] - shared["matched_cost"]
    sales = day["net_sales"] - shared["net_sales"]
    agree(debit * (qty - sold) / qty, day["pending_cost"])
    agree(sales - debit * sold / qty, day["partial_net"])
    result["partial"] = {
        "date": "2024-12-20",
        "entered": qty,
        "sold": sold,
        "buy_fee": debit * 9 / 100009,
        "sell_fee": sales * 59 / 99941,
        "matched_cost": debit * sold / qty,
        "pending_cost": debit * (qty - sold) / qty,
        "pending": qty - sold,
        "net": sales - debit * sold / qty,
    }
    return result


def competition(join, ref):
    require(join["synthetic"] and not join["formal_admission"] and not join["blockers"])
    root = Path(ref["source"]).parent
    report = {}
    for arm, doc in join["competition"].items():
        rows = []
        prev = None
        for day, record, pin in zip(SYNTHETIC, doc["days"], ref["hashes"][arm], strict=True):
            require(record["date"] == day and record["sha256"] == pin)
            signed_day = json.loads((root / arm / "check" / (day + ".json")).read_bytes())
            require(run.digest(signed_day["body"]) == signed_day["sha256"] == pin)
            packet = signed(
                root / arm / "opening" / (day + ".json"), signed_day["body"]["opening_sha256"]
            )
            require(str(packet["day"]) == day)
            codes = {r["stock"][1]: r for r in packet["rows"]}
            evidence = {
                "date": day,
                "arm": {"off": "C", "new": "T", "baseline": "baseline"}[arm],
                "scope": "join-w14-synthetic",
                "predecessor": [prev["date"], prev["pin"]] if prev else None,
                "actions": {c: r["action"] for c, r in codes.items()},
                "limit_up": {c: r["limit_up"] for c, r in codes.items()},
                "close": dict.fromkeys(codes, 10),
            }
            prev = mark_day(day, signed_day, pin, evidence, previous=prev)
            require(prev is not None)
            agree(prev["stock_fees"], record["fee_1e7"] / 1e7)
            agree(prev["free"], record["free"])
            agree(prev["locked"], record["reserve"])
            rows.append(prev)
        agree(rows[-1]["close_nav"], ref["accounts"][arm]["terminal_nav"])
        agree(sum(r["stock_fees"] for r in rows), ref["accounts"][arm]["fees"])
        report[arm] = rows
    return {
        "accounts": report,
        "baseline_is_synthetic": True,
        "daily": [
            compare_accounts(day, {"T": report["new"][i], "C": report["off"][i]})
            | {"new_minus_synthetic_baseline": _difference(report["new"][i], report["baseline"][i])}
            for i, day in enumerate(SYNTHETIC)
        ],
    }


if __name__ == "__main__":
    main()
