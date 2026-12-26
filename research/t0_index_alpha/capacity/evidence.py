"""只核对本机锁定的匿名签收件。原机路径仅输出，不打开。"""

import argparse
from datetime import date
from pathlib import Path

from .day_source import _EVENT_BLOBS, INDEX, commit_bytes, encode
from .projection import CALENDAR, DAYS, PREV, document, sha

PINS = {
    "review/round-5/controller-check": "5a7ca0552b469565ac3275dc381984fb7a5a221bae81f69061becc4cd28c9955",
    "index-development-events-checked": "f4d6995a278fc3dbb341c0adef042aba571c89aa556ab1f2913bf0a5676e6ef6",
    "capacity-w7-aggregate": "a8f0ba7783f05e3b5d9e34e262c8795fad8642c7187a3abebd8bc155cd9260ec",
    "capacity-w8-aggregate": "a2827632eb1b394c862b2cd09afe508aff9ff0c53c3ad5c19fb95e65a7ce8dd7",
    "capacity-w9-aggregate": "b66ce238c309aac596c5551bf417fe02794abe7c7e432069df891866a356a31b",
    "capacity-w10-verified": "91fd28e7c7db9595b1245ea0ab2d3179e37d22e4272f301acdfaf87370aef619",
    "capacity-w11-verified": "b5324a1b9211970ee1440adcdb57d98d49980663b2edd32102f7a7fcac8e6133",
    "capacity-w12-verified": "305b112b8b9ceaf116b296219f1a619d6e2e7ecf89316043c83df4d2c291d442",
    "base-w14-verified": "02ccedb70082a1f051f7b312089e4866a08abec440651872304f7268dc11866b",
    "ledger-w6-verified": "8616ee052ccff1d8c3ca8cd6bbf7a80287129d21808e1e8c8aab3df0e928d0a8",
}
PREFIX = "wenjie:/tmp/wenjie-t0ia-capacity-w"


def audit(root):
    docs = {k: document(root / (k + ".json"), v) for k, v in PINS.items()}
    review = docs["review/round-5/controller-check"]
    c = review["checks"]
    if (
        review["calendar"] != CALENDAR
        or c["overlap"] + c["fresh_names_days"] != c["after1120_names_days"]
        or c["overlap"] / c["after1120_names_days"] != c["overlap_ratio"]
    ):
        raise ValueError("review overlap")
    events = docs["index-development-events-checked"]
    if {r["day"]: r["blob"] for r in events} != _EVENT_BLOBS:
        raise ValueError("archive pins")
    cache = {}
    for w in (7, 8):
        rec = docs[f"capacity-w{w}-aggregate"]
        for item in rec["compare"]["sources" if w == 7 else "days"]:
            meta = item["weights"] if w == 7 else item
            q = item["daily_check"] if w == 7 else item["quality"]
            day = q["snapshot"]
            if not (
                day
                == meta["request_start"]
                == meta["request_end"]
                == meta["response_date"]
                and meta["api"] == "index_weights_ex"
                and not q["unit_verified"]
                and not meta["received"]
            ):
                raise ValueError("source contract")
            pin = meta["sha256"] if w == 7 else meta["weight_sha256"]
            cache[day] = {
                "quota_change": meta["quota_delta"],
                "location": f"{PREFIX}{w}/cache/{INDEX}/{day}/weights.{pin}.json",
                "sha256": pin,
                **{
                    k: q[k]
                    for k in (
                        "rows",
                        "invalid_codes",
                        "duplicates",
                        "raw_sum",
                        "zero",
                        "unsupported",
                        "weight_unit_basis",
                    )
                },
            }
    evidence = {}
    roster = docs["capacity-w11-verified"]
    references = docs["capacity-w10-verified"]
    prior = docs["capacity-w9-aggregate"]
    for d in prior["compare"]["days"]:
        day = d["date"]
        prev = d["asof"]
        r = roster["days"][day]
        ref = next(v for v in references["days"] if v["date"] == day)
        if (
            str(PREV[date.fromisoformat(day)]) != prev
            or r["prior_date"] != prev
            or d["weight_sha256"] != cache[prev]["sha256"]
            or r["preopen_verified"]
            or d["real_sellable"] is not None
        ):
            raise ValueError("prior linkage")
        evidence[day] = {
            "previous": prev,
            "code_count": r["count"],
            "excluded_aliases": r["excluded_wrong_period"],
            "roster": f"{PREFIX}11/usable/{day}.json",
            "roster_sha256": r["sha256"],
            "price_basis": d["price_basis"],
            "unit": d["unit"],
            "closes": {
                m: f"{PREFIX}9/anchors/raw/reference/{prev}/{m}/close.{s['sha256']}.json"
                for m, s in d["sources"].items()
            },
            "reference": f"{PREFIX}10/valuation/{day}/reference.json",
            "reference_sha256": ref["reference_sha256"],
            "reference_mismatches": ref["reference_mismatches"],
            "action_status": d["corporate_action"],
            "sellable": d["real_sellable"],
        }
    observed = set(cache) | set(_EVENT_BLOBS)
    axis = {str(d) for d in DAYS}
    prior_axis = {str(d) for d in PREV.values()}
    return {
        "index": INDEX,
        "pins": PINS,
        "calendar": CALENDAR,
        "decision_days": len(axis),
        "candidate_dates": len(observed & axis),
        "prior_dates_with_candidate": len(prior_axis & observed),
        "first_prior": str(PREV[DAYS[0]]),
        "sdk_only_missing_prior_dates": len(prior_axis - set(cache)),
        "same_source_quota_estimate": sum(s["quota_change"] for s in cache.values())
        * len(prior_axis - set(cache))
        / len(cache),
        "quota_status": "historical counter differences, including zeros and batched updates, not a bound or authorization",
        "sdk_receipts": {
            str(w): {
                "root": f"{PREFIX}{w}/",
                "summary_sha256": docs[f"capacity-w{w}-aggregate"]["hash"],
                "anonymous_sha256": docs[f"capacity-w{w}-aggregate"]["compare_hash"],
            }
            for w in (7, 8)
        },
        "roster_sha256": roster["receipt"],
        "reference_sha256": references["report"],
        "june16_conflict": docs["capacity-w7-aggregate"]["audit"]["comparison"],
        "prior_dates_without_candidate": sorted(prior_axis - observed),
        "archive": "reports/2026-11/2026-11-12-baseline-base-position-events/rq-event-weights-{day}.json.xz",
        "events": events,
        "sdk": cache,
        "verified_links": evidence,
        "day_pricing_root": PREFIX + "9/inventory/inventory-anonymous.json",
        "pricing_sha256": prior["compare_hash"],
        "initial_recovered_on_wangly": docs["capacity-w12-verified"][
            "initial_recovered"
        ],
        "ledger_revision": docs["ledger-w6-verified"]["revision"],
        "base_roster_only_days": docs["base-w14-verified"]["days"],
        "strict_days_in_receipts": 0,
        "gaps": [
            "independent_members",
            "original_code_history",
            "weight_unit",
            "historical_publication_receipt_effective",
            "corporate_action",
            "suspension",
            "settlement",
            "sellable",
            "full_prior_close",
            "decision_clock_and_exit",
        ],
        "historical_only": {
            "scope": review["scope"],
            "overlap": c["overlap"],
            "total": c["after1120_names_days"],
            "fresh": c["fresh_names_days"],
            "sell_rows": c["after1120_sell_rows"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = encode(audit(args.receipts))
    commit_bytes(args.output, raw)
    print(sha(raw))


if __name__ == "__main__":
    main()
