"""Local checks on signed Dev summaries and an in-memory premarket evidence contract."""

import json
import math
import re
import sys
from calendar import monthrange
from datetime import date
from pathlib import Path

from capacity import usable_codes
from capacity.day_source import _unique
from capacity.roster import codes_digest

from . import prior_roster as prior
from .gate import publish
from .ledger import require, sha
from .morning import OPEN, evidence

PINS = {
    "base-w9-verified": "b3cef910a51fc437b610d109aa6c0e2eac348c8a97ad58b7b59be5bba3451ee1",
    "base-w10-verified": "e16a4995020080f7aac8f0cbb41dc7195be0e5b7ba783a04dca3ffb1a3d7b19b",
    "base-w13-verified": "104f1069b4c71e84e32edb60a655346434af1b54cf72f38397075b0f38199c48",
    "base-w14-verified": "02ccedb70082a1f051f7b312089e4866a08abec440651872304f7268dc11866b",
    "model-close-sources-verified": "9f8679446528b6bed644be992971f9254bd4be6eaf2c0d4f1a0c86888b299738",
}
SOURCES = {
    "master": "security_master",
    "halt": "suspension_notice",
    "st": "st_notice",
    "sigma": "prior_closes",
    "industry": "sws_level1",
}


def iso(day):
    require(type(day) is str and date.fromisoformat(day).isoformat() == day, "ISO date")
    return day


def stamp(v):
    d, ns = v
    require(type(ns) is int and 0 < ns < 86400 * 10**9, "clock units")
    return iso(d), ns


def usable(doc, kind, day, previous):
    if not doc:
        return False
    require(
        doc["date"] == day
        and doc["kind"] == kind
        and doc["timezone"] == "Asia/Shanghai",
        "source identity",
    )
    if not evidence(doc, [SOURCES[kind]]) or doc.get("covered") is not True:
        return False
    times = [doc.get(k) for k in ("published", "received", "available")]
    if any(v is None for v in times):
        return False
    pub, received, available = map(stamp, times)
    if not pub <= received <= available < (day, OPEN):
        return False
    asof = iso(doc["asof"])
    if kind == "master" and doc.get("full_universe") is not True:
        return False
    if kind == "industry":
        d = date.fromisoformat(asof)
        return (
            asof <= previous
            and d.day == monthrange(d.year, d.month)[1]
            and doc.get("classification_date") == asof
            and doc.get("mode") == "historical"
            and doc.get("latest_eligible_snapshot") == asof
            and pub[0] >= asof
        )
    if kind == "sigma":
        return (
            asof == previous
            and doc.get("last_input_date") == previous
            and doc.get("last_input_received") is not None
            and (previous, 15 * 3600 * 10**9)
            <= stamp(doc["last_input_received"])
            <= pub
            and doc.get("history_complete") is True
            and doc.get("method") == "prior_closes"
        )
    return asof == day


def check_day(day, parent_codes, binding, packets, pins):
    """Check one independently pinned day in memory. Never grant trading eligibility."""
    return day_sets(day, parent_codes, binding, packets, pins)[0]


def day_sets(day, parent_codes, binding, packets, pins):
    """Return the public counts and day-local sets from one verified pass."""
    previous = prior.previous(day)
    d = date.fromisoformat(day)
    parent_pin = binding.get("parent_sha256")
    require(
        isinstance(parent_pin, str)
        and re.fullmatch("[0-9a-f]{64}", parent_pin)
        and tuple(parent_codes) == usable_codes(d, parent_codes)
        and codes_digest(parent_codes) == binding.get("codes_sha256")
        and codes_digest([prior.SCHEMA, day, previous, parent_pin, parent_codes])
        == binding.get("dated_sha256"),
        "prior keys",
    )
    require(set(packets) == set(pins) and pins.keys() <= SOURCES.keys(), "pin coverage")
    tables = {}
    for kind, raw in packets.items():
        require(isinstance(raw, bytes) and sha(raw) == pins[kind], "source digest")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if not usable(doc, kind, day, previous):
            continue
        rows = doc["rows"]
        require(
            type(rows) is dict and tuple(rows) == usable_codes(d, list(rows)),
            "raw keys",
        )
        tables[kind] = rows
    master = tables.get("master", {})
    if master:
        require(
            all(prior.ref.members(master, k) for k in prior.ref.BOARD),
            "incomplete boards",
        )
    valid = set()
    for code, listing in master.items():
        start = iso(listing["listed_date"])
        end = listing["de_listed_date"]
        require(end is None or iso(end) >= start, "listing interval")
        if start <= day and (end is None or day <= end):
            valid.add(code)
    for rows in tables.values():
        require(rows.keys() <= master.keys() or not master, "unlinked source key")
    suspended = {c for c in valid if tables.get("halt", {}).get(c) is True}
    known = {c for c in valid if tables.get("halt", {}).get(c) is False}
    st = {c for c in valid if type(tables.get("st", {}).get(c)) is bool}
    vol = set()
    for c, row in tables.get("sigma", {}).items():
        if c not in valid or row is None:
            continue
        value = row["sigma_bp"]
        n = row["observations"]
        if (
            type(n) is int
            and n > 0
            and type(value) in (int, float)
            and math.isfinite(value)
            and value > 0
        ):
            vol.add(c)
    industry = {
        c
        for c, v in tables.get("industry", {}).items()
        if c in valid and isinstance(v, str) and v.strip()
    }
    core = known & st & vol
    summary = {
        "date": day,
        "prior_date": previous,
        "prior_count": len(parent_codes),
        "verified_sources": sorted(tables),
        "master_rows": len(master),
        "listed": len(valid),
        "added_vs_prior": len(valid.difference(parent_codes)) if master else None,
        "absent_vs_prior": len(set(parent_codes) - valid) if master else None,
        "suspended": len(suspended),
        "unknown_halt": len(valid - known - suspended),
        "st_known": len(st),
        "sigma": len(vol),
        "industry": len(industry),
        "core": len(core),
        "with_industry": len(core & industry),
        "trading_eligible": False,
    }

    return summary, {
        "listed": valid if master else None,
        "suspended": suspended if "halt" in tables and master else None,
        "core": core,
        "with_industry": core & industry,
    }


def coverage(history, batch, close):
    calendar = prior.projection.CALENDAR
    forecasts = history["aggregate"]
    expected = {
        ch + "-" + arm + ".parquet"
        for ch in ("morning", "close")
        for arm in ("b0", "d4b-d-aware")
    }
    require(
        set(forecasts) == expected
        and all(
            x["calendar_sha256"] == calendar and x["days"] == 308
            for x in forecasts.values()
        )
        and history["verified_historical_calendar_missing"] == 0,
        "prediction calendar",
    )
    require(
        batch["calendar"] == calendar
        and batch["handoff"] == prior.HANDOFF
        and set(batch["days"]) == set(prior.GATE)
        and set(close["days"]) == set(prior.ref.PRIOR),
        "roster calendar",
    )
    days = {}
    for tick in prior.projection.DAYS:
        day = str(tick)
        pred = prior.previous(day)
        x = batch["days"].get(day)
        if x is not None:
            require(
                x["date"] == day
                and x["prior_date"] == pred
                and x["scope"] == prior.ref.SCOPE
                and x["capacity"] == prior.CAPACITY
                and x["count"]
                == sum(x["markets"].values())
                == sum(x["retained_boards"].values())
                == x["total"] - x["excluded_wrong_period"] - x["expired_after_prior"]
                and x["available_ns"] is x["st"] is x["suspension"] is None
                and x["sigma_covered"] == x["eligible_count"] == 0
                and not x["preopen_verified"]
                and not x["trading_eligible"],
                "reference scope",
            )
        days[day] = {
            "prior": pred,
            "reference_count": x["count"] if x else None,
            "reference_receipt_sha256": x["receipt_sha256"] if x else None,
            "prior_xshe_close_sha256": close["days"].get(pred, {}).get("sha256"),
            "historical_prediction_calendar": True,
            "preopen_proven_rows": 0,
            "actual_ready_rows": None,
            "proven_sources": [],
        }
    require(len(days) == 308, "day count")
    return {
        "calendar_sha256": calendar,
        "days": days,
        "historical_files": sorted(forecasts),
        "historical_calendar_days": len(days),
        "reference_days": len(batch["days"]),
        "reference_absent_days": len(days) - len(batch["days"]),
        "reference_rows": sum(x["count"] for x in batch["days"].values()),
        "prior_xshe_close_reference_days": sum(
            x["prior_xshe_close_sha256"] is not None for x in days.values()
        ),
        "preopen_proven_days": 0,
        "formal_days": 0,
        "actual_ready_days": None,
        "evidence_scope": "local signed metadata only",
        "trading_eligible": False,
    }


def audit(task):
    refs = {k: prior.read(task / (k + ".json"), v)[0] for k, v in PINS.items()}

    def local(wave, key):
        ref = refs[f"base-w{wave}-verified"]
        return prior.read(Path(ref["source"]), ref[key])[0]

    history = local(13, "sha256")
    batch = local(14, "digest")
    old = refs["base-w9-verified"]
    single = refs["base-w10-verified"]
    close = refs["model-close-sources-verified"]
    manifest = prior.read(task / close["file"], close["receipt_sha256"])[0]
    require(
        all(
            r["sha256"] == manifest["reference"]["days"][day]["sha256"]
            for day, r in close["days"].items()
        ),
        "close source",
    )
    require(
        history == refs["base-w13-verified"]["verified"]
        and history["confirmed_ready_days"] == 0
        and batch["revision"] == refs["base-w14-verified"]["revision"]
        and old["feature_proven"]
        == old["strict_proven_common"]
        == single["strict_proven_common"]
        == 0
        and single["day"] == "2024-09-30",
        "historical proof",
    )
    report = coverage(history, batch, close)
    require(report["reference_rows"] == 35761, "roster total")
    return dict(
        report,
        external_pins=PINS,
        producer_sha256=sha(Path(__file__).read_bytes()),
        production_revision=history["d4b_commit"],
        publication=history["release_prefix"],
        forecast_pins=history["pins"],
        source_day_pin=refs["base-w14-verified"]["digest"],
    )


def main(task, out):
    result = audit(Path(task))
    publish(prior.checked(Path(out)), result)
    print(
        json.dumps(
            {
                "sha256": prior.ref.digest(Path(out)),
                "reference_rows": result["reference_rows"],
                "reference_days": result["reference_days"],
                "proven_days": result["preopen_proven_days"],
            }
        )
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
