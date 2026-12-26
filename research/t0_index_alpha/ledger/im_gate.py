"""Offline IM daily validation. Market data must come from the signed Dev slice."""

import argparse
import itertools
import json
from pathlib import Path

from research.t0_eval_fixture.dev_catalog import (
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    validate_iso_date,
)

from .account import Day, Seed, check_day
from .im import CUT, FEE, MARGIN, MULTIPLIER, ROLL_BP, Bar, Session, contract, price
from .run import digest, paired, publish

MANIFEST = "d2d954d70e258e8b4fb5f16e308b1993a8022a416cb4000ffb4e800c15d684bd"
SLICE = "7b4381638081b0d91f011b0ec21f9f809f28cf43f797e19def944dffdb8a3fdd"
DEFAULT = ("2024-09-30", "2024-10-08", "2024-10-09", "2024-10-10")


def missing(rec):
    raise FileNotFoundError("local sealed IM slice required")


def panel(manifest, dates):
    for d in dates:
        check_day(d)
    if not dates or list(dates) != sorted(set(dates)):
        raise ValueError("expected ordered trading days")
    if file_sha256(manifest) != MANIFEST:
        raise ValueError("unexpected sealed manifest SHA")
    catalog = DevSealedCatalog(manifest_path=manifest, byte_reader=missing)
    rec = catalog.slices["futures_daily"]
    if rec.sha256 != SLICE or not rec.path.replace(chr(92), "/").endswith("/futures/daily.parquet"):
        raise ValueError("unexpected sealed IM slice")
    table = catalog.read_sealed_slice(
        "futures_daily", columns=["date", "rq_code", "close", "settlement", "open_interest"]
    )
    if table.num_rows != rec.rows:
        raise ValueError("IM row count")
    days = {}
    for row in table.to_pylist():
        d = validate_iso_date(str(row["date"])[:10])
        bars = days.setdefault(d, {})
        c = row["rq_code"]
        if not c.startswith("IM"):
            continue
        if not contract(c) or c in bars:
            raise ValueError("invalid or duplicate IM contract")
        bars[c] = Bar(row["settlement"], row["close"], row["open_interest"])
    calendar = sorted(days)
    prior = dict(zip(calendar[1:], calendar, strict=False))
    result = {}
    for i, d in enumerate(dates):
        prev = prior.get(d)
        if not prev or (i and prev != dates[i - 1]):
            raise ValueError("IM session gap")
        for key in (prev, d):
            if not days[key] or any(
                not price(b.settlement) or (b.open_interest != 0 and not price(b.open_interest))
                for b in days[key].values()
            ):
                raise ValueError("missing or invalid IM row")
        result[d] = Session(d, prev, days[prev], days[d])
    return result


def offline(manifest, dates, root, revision):
    sessions = panel(manifest, dates)
    # A constant synthetic spot sleeve isolates the hedge budget from stock returns.
    seed = Seed(3_000_000, {"spot_fixture": 97_000_000}, {"spot_fixture": 1.0})

    def load(d):
        day = Day(d, {}, {}, seed.marks, im=sessions[d])
        return day, [], lambda: None

    params = {
        "multiplier": MULTIPLIER,
        "margin": MARGIN,
        "side_fee": FEE,
        "roll_bp": ROLL_BP,
        "cut_ns": CUT,
        "cash_fraction": 0.03,
    }
    identity = digest([MANIFEST, SLICE, params, "diagnostic-im-v1"])

    def replay():
        return paired(
            seed, dates, load, root=root, revision=revision, source_hashes=dict.fromkeys(dates, identity)
        )

    rows = replay()
    if rows != replay() or any(
        r[k]["im"]["fills"] or r[k]["daily_total_net_bp"] != 0 for r in rows for k in ("X", "C")
    ):
        raise ValueError("IM reentry or diagnostic trade")
    plans = [r["C"]["im"]["plan"] for r in rows]
    # Post-close diagnostics for the frozen selection. No assignment to a
    # portfolio and no substitution of a close for an execution.
    marks = []
    for p in plans:
        current = sessions[p["date"]].today.get(p["selected"])
        if current is None:
            continue
        marks.append(
            (
                current.settlement - p["reference"],
                current.close - current.settlement if price(current.close) else None,
            )
        )
    receipt = {
        "schema": "ledger.im.w2",
        "scope": "prior_oi_diagnostic",
        "executable": False,
        "reason": "no signed expiry schedule, executable fills or CSI1000 returns",
        "revision": revision,
        "params": params,
        "manifest_sha256": MANIFEST,
        "daily_sha256": SLICE,
        "dates": list(dates),
        "prior_dates": [p["prior_date"] for p in plans],
        "im_counts": [len(sessions[d].today) for d in dates],
        "selected_missing_today": sum(p["selected"] not in sessions[p["date"]].today for p in plans),
        "selection_changes": sum(a["selected"] != b["selected"] for a, b in itertools.pairwise(plans)),
        "plan_digest": digest(plans),
        "selected_mark_pairs": len(marks),
        "missing_closes": sum(gap is None for _, gap in marks),
        "close_differs_from_settlement": sum(gap is not None and gap != 0 for _, gap in marks),
        "settlement_changes": sum(change != 0 for change, _ in marks),
        "marks_digest": digest(marks),
        "reentry": True,
        "filled": 0,
        "synthetic_spot": True,
    }
    assert_zero_security_codes(receipt)
    publish(root / "im-receipt.json", receipt)
    return receipt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--dates", nargs=4, default=DEFAULT)
    ap.add_argument("--root", required=True, type=Path)
    ap.add_argument("--revision", required=True)
    args = ap.parse_args()
    print(json.dumps(offline(args.manifest, args.dates, args.root, args.revision), sort_keys=True))


if __name__ == "__main__":
    main()
