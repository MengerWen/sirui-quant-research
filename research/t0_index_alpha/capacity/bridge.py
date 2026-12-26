"""Offline evidence for event decisions and continuous ownership. No fetch path."""

import argparse
import json
import lzma
from datetime import date
from pathlib import Path

from . import day_source as ds
from . import lineage as li
from .lineage import require
from .projection import bounded, document, sha, signed
from .quality import _identity

SIGNATURE = "dc5d94ec63a59523b27f2b9f9ea74b2a6ba881648ad0131fdbfd19efc57e7c19"
PINS = {
    "capacity-w17": "dcfc0c0882484b39f701cd4be97c1685be7e9f1aec577f386694fc0352111350",
    "base-w16": "fa7cd9caeea48ea108049afbaba61d66f9e6d4468323840983a3e830db852e05",
    "join-w18": "8f7ab6ae452d53062c7b755624e83927c77e657b9e6887ffc96f3839b89e1a3d",
    "ledger-w8": "bfa13ab06bf9c28bc8744d6a766d0020cb6252624cb6913303a1280e7c62dbc0",
    "capacity-w16": li.PINS["capacity-w16"],
}
FOCUS = {
    "2024-10-08": ["2024-08-30", "2024-09-11", "2024-09-18"],
    "2025-04-01": ["2024-12-31", "2025-03-17"],
}
WINDOWS = {
    "2024-08-30": ["2024-08-06", "2024-09-03"],
    "2024-12-31": ["2024-12-13", "2025-01-03"],
}
SCHEMA = "capacity.bridge.v1"


def plan(root):
    data = json.loads(
        bounded(root / "successor24.json", 1 << 20).read_bytes(),
        object_pairs_hook=ds._unique,
    )
    (job,) = [
        x
        for x in data["shift_left"]
        if x["key"] == "capacity" and x["revision"] == "w18"
    ]
    contract = job["contract"]
    require(
        job["signature"] == SIGNATURE
        and sha(ds.encode(contract))
        == "fa5777a096eb6b2156d9a7419ad029529131cbc3fda20350a1ec2afa4c2c736c"
        and contract["inputs"] | contract["deps"] == PINS,
        "assignment",
    )
    seals = {n: document(root / f"{n}-verified.json", pin) for n, pin in PINS.items()}
    dates = seals["capacity-w16"]["event_proxy"]["candidates"]
    require(
        len(dates) == 9 and all(li.AXIS[d] == p for p, d in dates.items()), "events"
    )
    return {
        "schema": SCHEMA,
        "signature": SIGNATURE,
        "pins": PINS,
        "parents": {
            n: {k: x[k] for k in ("revision", "digest")} for n, x in seals.items()
        },
        "scripts": {
            n: sha(Path(__file__).with_name(n).read_bytes().replace(b"\r\n", b"\n"))
            for n in (
                "bridge.py",
                "continuity.py",
                "lineage.py",
                "stream.py",
                "inventory.py",
            )
        },
        "index": ds.INDEX,
        "calendar": li.CALENDAR,
        "axis": li.AXIS,
        "events": dates,
        "focus": FOCUS,
        "windows": WINDOWS,
        "requests": 0,
        "event_blobs": {
            d: ds._EVENT_BLOBS[d] for seq in FOCUS.values() for d in seq[1:]
        },
    }, seals


def publish(root, output, plan_only=False):
    spec, seals = plan(root)
    ds.commit_bytes(output / "plan.json", ds.encode(spec))
    if plan_only:
        return sha(ds.encode(spec))
    result = build(spec, seals)
    raw = ds.encode(result)
    ds.commit_bytes(output / "bridge.json", raw)
    return sha(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    print(publish(args.root, args.output, args.plan_only))


def comparator(stamp, locator, legacy):
    """Only two signed, development-only response windows and three exact event blobs."""
    day = date.fromisoformat(stamp)
    if stamp in WINDOWS:
        tag = stamp[:7]
        meta = legacy["dev_windows"][tag]
        name = f"rq-zero-{tag}.json.xz"
        require(
            [meta["lo"], meta["hi"]] == WINDOWS[stamp]
            and meta["file"] == locator["file"] == name
            and meta["payload"] == locator["sha256"],
            "range identity",
        )
        base = ds._ARCHIVE.parent / "2026-11-13-csi2000-membership-weight-audit"
        raw = lzma.decompress(signed(base / name, meta["xz"]))
        require(sha(raw) == meta["payload"], "payload")
        rows = json.loads(raw, object_pairs_hook=ds._unique, parse_float=str)["data"]
        require(
            len(rows) == meta["rows"]
            and all(meta["lo"] <= r["date"][:10] <= meta["hi"] for r in rows),
            "range response",
        )
        rows = [r for r in rows if r["date"][:10] == stamp]
        pin = meta["payload"]
    else:
        require(any(stamp in seq[1:] for seq in FOCUS.values()), "event outside plan")
        item = ds._legacy(day)
        require(item and item["blob"] == locator["blob"], "event identity")
        rows = item["data"]
        pin = item["sha256"]
    symbols = {r["order_book_id"] for r in rows}
    doc = {"date": stamp, "code_space": ds._space(day, symbols)}
    ids = {_identity(s, doc) for s in symbols}
    require(
        None not in ids and len(rows) == len(symbols) == len(ids) > 0, "ambiguous keys"
    )
    return (
        {
            "source_sha256": pin,
            **doc,
            "keys_sha256": sha(ds.encode(sorted(symbols))),
            "rows": len(rows),
            "other_rows": locator["other"]["rows"],
            "positive_hs": locator["shsz"]["positive"],
        },
        symbols,
        ids,
    )


def changes(seq, days, legacy):
    # Weight row keys can contradict a roster. Agreement cannot certify the roster.
    index = {p: d for d, p in li.AXIS.items()}
    evidence = []
    baseline = previous = before = None
    for stamp in seq:
        source = "range" if stamp in WINDOWS else "dictionary"
        locator = li.select(days, date.fromisoformat(index[stamp]), source)["locator"]
        row, raw, issuers = comparator(stamp, locator, legacy)
        row["version"] = source
        hs = {k for k in issuers if k[0] in ("XSHG", "XSHE")}
        if before is not None:
            row["changes_by_market"] = {
                market: {
                    "add": sum(k[0] == market for k in issuers - before),
                    "drop": sum(k[0] == market for k in before - issuers),
                }
                for market in ("XSHG", "XSHE", "BJSE")
            }
        if previous:
            row.update(
                raw_add=len(raw - previous),
                raw_drop=len(previous - raw),
                issuer_add=len(issuers - before),
                issuer_drop=len(before - issuers),
                hs_add_since_anchor=len(hs - baseline),
                hs_drop_since_anchor=len(baseline - hs),
            )
        else:
            baseline = hs
        previous, before = raw, issuers
        evidence.append(row)
    return evidence


def requests_for(priors):
    """Dry-run manifest only. Existing native whitelist must not be extended here."""
    unique = sorted(set(priors))
    require(set(unique) <= {li.AXIS[d] for d in FOCUS}, "scope")
    jobs = []
    for p in unique:
        for window in ("june", "september"):
            try:
                ds._native_day(date.fromisoformat(p), "weights", window)
            except ValueError:
                continue
            raise ValueError("recheck native authorization")
        jobs.append(
            {
                "index": ds.INDEX,
                "start_date": p,
                "end_date": p,
                "enabled": False,
                "reason": "outside native whitelist",
                "budget_bytes": ds.REQUEST_BUDGET,
            }
        )
    return {
        "method": "index_weights_ex",
        "purpose": "PCF diagnostic only",
        "fields": ["date", "order_book_id", "weight"],
        "jobs": jobs,
        "sdk_version": "3.5.3.1",
        "sdk_sha256": ds.SDK_SOURCE,
        "connection_sha256": ds.SDK_CONNECTION,
        "preflight": "signed single-day cache first, then new approval, inspect native paths and quota",
        "max_bytes_per_second": 625000,
        "concurrency": 1,
        "retries": 0,
        "total_reserved_bytes": len(jobs) * ds.REQUEST_BUDGET,
        "requests_made": 0,
    }


def preflight(legacy, events):
    pin = legacy["sdk"]["meta_sha"]
    api = document(ds._ARCHIVE / "rq-sdk-interfaces.json", pin)["source"]
    monthly = api["index_weights"]
    require(
        all(
            x in monthly
            for x in (
                "ensure_order_book_id",
                "get_trading_dates_in_type",
                "bisect_right",
                "pd.Series",
            )
        )
        and "ensure_date_range" in api["index_weights_ex"],
        "SDK version",
    )
    return {
        "api_definition_sha256": pin,
        "producer": legacy["windows_source"]["source"],
        "historical_method": "scripts/audit_csi2000_pit.py:schedule",
        "producer_excluded": "scripts/probe_baseline_base_position.py:pit_monthly uses private mixed-period request",
        "monthly": "blocked: instrument resolution, trading calendar, range forward fill, undated series",
        "membership": "independent signed single-day constituent archive only",
        "common": [
            "932000.INDX",
            "vintage",
            "original_exchange_code",
            "unit",
            "publication",
            "effective",
            "revision",
            "actual_receipt",
            "computed",
            "page_bounds",
            "row_count",
            "sha256",
        ],
        "first_pass": [
            {
                "active_asof": seq[0],
                "changed_on": seq[1:],
                "effective_roster": d,
                "monthly_if_changed": li.AXIS[d],
                "monthly_keys": ["date", "data[].order_book_id", "data[].weight"],
                "compare_members_on": [li.AXIS[d], d],
                "missing_prior_close_markets": [
                    m for m in ("XSHG", "XSHE") if not events[d]["prior_close_pins"][m]
                ],
            }
            for d, seq in FOCUS.items()
        ],
        "dedup": "index + kind + vintage + source date + exchange. Reuse verified prior and close pins.",
        "l1": "Only missing verified fields per prior and exchange via authorized L1 daily_bar gateway. "
        "date, market, code, unadjusted close. Halt at unknown unit, duplicate or incomplete page.",
        "budget": "2 effective roster comparisons, at most 2 monthly payloads conditional on changes, "
        "3 missing prior-close locators in focus. No approved live monthly route.",
    }


def load_for_join(path, pin, spec, lineage_days):
    """Return only date routing and pre-existing locator identities. No inferred execution."""
    data = document(path, pin)
    require(
        data["schema"] == SCHEMA
        and data["plan_sha256"] == sha(ds.encode(spec))
        and spec["pins"] == PINS
        and spec["axis"] == li.AXIS
        and list(data["days"]) == list(li.AXIS),
        "bridge identity",
    )
    result = {}
    for d, p in li.AXIS.items():
        x = data["days"][d]
        y = lineage_days[d]
        require(
            x["prior"] == y["prior"] == p
            and x["step"] == y["event_step"]
            and y["strict"] is False
            and y["sellable"] is None,
            "lineage mismatch",
        )
        result[d] = {
            "previous": p,
            "step": x["step"],
            "prior_close_pins": x["prior_close_pins"],
        }
    return result


def build(spec, seals):
    def read(key):
        x = seals[key]
        return document(Path(x["source"]), x["digest"])

    w = seals["capacity-w17"]
    days = li.load_for_join(Path(w["source"]), w["digest"])
    base = read("base-w16")["days"]
    legacy = read("capacity-w16")
    join = read("join-w18")
    ledger = read("ledger-w8")["body"]
    require(
        join["signed_days"] == len(days)
        and join["account_net"] is None
        and not join["trading_eligible"]
        and ledger["diagnostic_only"]
        and ledger["conditional"]["account_net"] is None,
        "downstream status",
    )
    require(
        {k: v["opened"] for k, v in legacy["snapshot_map"].items()} == spec["events"],
        "mapping",
    )
    events = {}
    daily = {}
    missing_close = set()
    for d, row in days.items():
        p = li.AXIS[d]
        candidate = spec["events"].get(p) == d
        require(
            row["prior"] == p
            and (row["event_step"] != "carry_requires_settlement") == candidate,
            "event binding",
        )
        pins = {}
        for market in ("XSHG", "XSHE"):
            x = base[d][market]
            require(
                (x["date"], x["market"], x["prior_date"]) == (d, market, p),
                "reference binding",
            )
            pins[market] = x["prior_close_pin"]
            if candidate and not pins[market]:
                missing_close.add((p, market))
        daily[d] = {
            "prior": p,
            "step": row["event_step"],
            "prior_close_pins": pins,
            "requires": "daily",
            "ownership": None,
            "sellable": None,
            "account_net": None,
        }
        if candidate:
            events[d] = {
                "prior": p,
                "diagnostic_versions": sorted(row["versions"]),
                "snapshot_status": "seed_without_clock"
                if p == li.SEED
                else "monthly_unverified",
                "roster_check_on": [p, d],
                "prior_close_pins": pins,
                "order_required": None,
                "release_ready": None,
                "requires": "initialize" if p == li.SEED else "candidate",
            }
    focus = {}
    for d, seq in FOCUS.items():
        require(not days[d]["versions"], "reopen with new source")
        focus[d] = {
            "key_audit": changes(seq, days, legacy),
            "historical_changes": seq[1:],
            "prior": li.AXIS[d],
            "monthly_snapshot": None,
            "independent_roster": None,
            "published": None,
            "effective": None,
            "received": None,
            "computed": None,
            "order_required": None,
        }
    return {
        "schema": SCHEMA,
        "plan_sha256": sha(ds.encode(spec)),
        "days": daily,
        "events": events,
        "focus": focus,
        "offline_preflight": preflight(legacy, events),
        "conditional_proxy": requests_for(li.AXIS[d] for d in FOCUS),
        "missing_candidate_close_locators": sorted(missing_close),
        "needs": {
            "initialize": [
                "signed ownership",
                "cash",
                "ledger seed",
                "initial release",
            ],
            "candidate": [
                "as-of membership diff vs active or explicit no-change",
                "same vintage monthly positive weights if changed",
                "published/effective/received/completed",
                "target lots vs outstanding",
            ],
            "daily": [
                "signed event coverage",
                "ledger chain and fills incl costs",
                "actions and original codes",
                "settlement and locks",
                "halt and listing",
                "sellable",
                "lot and bands",
                "terminal marks and open leg reserves",
            ],
        },
        "strict": False,
        "account_net": None,
    }


if __name__ == "__main__":
    main()
