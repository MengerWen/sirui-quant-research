"""Local development receipts. No data pages, order creation or trading decisions."""

import json
import sys
from collections import Counter
from pathlib import Path

from . import prior_roster as prior
from .gate import publish
from .ledger import require, sha
from .morning import CUT, D
from .preopen_evidence import PINS as PRIOR_PINS

VERSION = "base.day-evidence.v1"
LEFT = "8be9dec51ab854758fe5c62bd0b9c1f702a5146ca227b4470b0344bb9800935e"
DISPATCH = "75f94d93bdce84306e8ddeea281af63e38ad5c92c37a4e48186eda61a8631bef"
PINS = {
    "base-w15": "b3548fbc227eae225324ae9e43f1897b4c3519b4099ce50c04e8510780bd3ab4",
    "base-w14": PRIOR_PINS["base-w14-verified"],
    "model-w20": "dfeb53f7577ca845223c02bbad3c0c744d46869c2512c2009597246a364cc0a8",
    "exec-w18": "376d66168053c58cc596f7e5e050d59f1556764e1ab2d38c933164f89bbce002",
}
ROOT = Path(__file__).resolve().parent
DAYS = tuple(map(str, prior.projection.DAYS))
BOARDS = {"XSHE": ("sz_main", "growth"), "XSHG": ("sh_main", "star")}
SQUEEZE = tuple(d for d in DAYS if "2024-09-24" <= d <= "2024-10-15")
PROBES = {"2024-07-09", "2024-08-30", "2024-09-25"}
STAGES = {
    "listing": "prior_date_reference_only_when_present",
    "halt": "independent_notice_required",
    "feature": "archive_value_not_timed",
    "input_receipt": "per_source_capture_required",
    "inference": "not_recorded_in_prediction_schema",
    "post_frame": "first_fresh_sequence_required",
}


def freeze(task):
    dispatch, _ = prior.read(task / "successor21.json", DISPATCH)
    (job,) = [
        j
        for j in dispatch["shift_left"]
        if j["key"] == "base" and j["revision"] == "w16"
    ]
    contract = job["contract"]
    ident = {k: contract[k] for k in ("inputs", "deps", "sample", "method", "access")}
    require(
        sha(json.dumps(ident, sort_keys=True, ensure_ascii=False).encode())
        == job["signature"]
        == LEFT
        and contract["inputs"] | contract["deps"] == PINS
        and contract["access"] == "local",
        "dispatch",
    )
    inputs = {}
    for name, pin in PINS.items():
        ref, _ = prior.read(task / (name + "-verified.json"), pin)
        require(ref["formal_days"] == 0, "scope")
        if name == "model-w20":
            ref_model = ref
        inputs[name] = {k: ref[k] for k in ("revision", "source", "digest")}
    require(
        len(DAYS) == 308 and DAYS[-1] == "2025-09-30" and len(SQUEEZE) == 11, "calendar"
    )
    return {
        "schema": VERSION,
        "dispatch": DISPATCH,
        "left_signature": LEFT,
        "completed_on_build": contract["slices"],
        "pins": PINS,
        "inputs": inputs,
        "calendar": prior.projection.CALENDAR,
        "days": {d: prior.previous(d) for d in DAYS},
        "squeeze": list(SQUEEZE),
        "venues": list(BOARDS),
        "event_before_ns": CUT,
        "decision_ns": D,
        "control_totals": {
            k: v
            for k, v in ref_model["observed_counts"].items()
            if k in ("old_rows", "raw", "new_finite", "D_finite", "B_finite")
        }
        | {"common": ref_model["common_pool"]["n"]},
        "code": {
            p: sha((ROOT / p).read_bytes())
            for p in (
                "day_evidence.py",
                "day_keys.py",
                "preopen_evidence.py",
                "morning.py",
                "prior_roster.py",
                "gate.py",
                "ledger.py",
                "DAY_EVIDENCE.md",
            )
        },
    }


def population(x):
    """W20 six joint finite masks and two identical legacy finite masks."""
    keys = (
        "raw",
        "old_rows",
        "B_finite",
        "D_finite",
        "new_finite",
        "B_null",
        "D_null",
        "D_new_only",
        "D_old_only",
        "old_mask_difference",
        "feature_missing",
        "selected",
    )
    out = {k: x[k] for k in keys}
    n = out["new_finite"] - out["D_new_only"]
    require(
        all(type(v) is int and 0 <= v <= x["raw"] for v in out.values())
        and x["old_mask_difference"] == 0
        and x["old_rows"] == x["B_finite"] + x["B_null"] == x["D_finite"] + x["D_null"]
        and x["B_finite"] == x["D_finite"]
        and x["raw"] == x["feature_missing"] + x["new_finite"]
        and 0 <= n == x["D_finite"] - x["D_old_only"],
        "mask conservation",
    )
    return dict(out, common=n)


def reference(row, day, old, venue, revision):
    if row is None:
        require(
            old["reference_count"] is old["reference_receipt_sha256"] is None,
            "missing day",
        )
        return None
    boards = {b: row["retained_boards"][b] for b in BOARDS[venue]}
    require(
        row["date"] == day
        and row["prior_date"] == old["prior"]
        and row["producer"] == revision
        and row["scope"] == "prior_session_reference"
        and row["available_ns"] is None
        and row["receipt_sha256"] == old["reference_receipt_sha256"]
        and row["count"] == old["reference_count"] == sum(row["markets"].values())
        and sum(boards.values()) == row["markets"][venue],
        "prior binding",
    )
    fields = (
        "parent_sha256",
        "codes_sha256",
        "dated_sha256",
        "dated_file_sha256",
        "receipt_sha256",
        "source_revision",
        "source_sha256",
    )
    return {
        "count": sum(boards.values()),
        "boards": boards,
        "whole_day": {k: row[k] for k in fields},
    }


def compile_days(inputs, batch_pin):
    history, prior_batch, model, execution = (inputs[n] for n in PINS)
    m = model["summary"]
    probes = execution["summary"]["days"]
    require(
        history["calendar_sha256"]
        == prior_batch["calendar"]
        == prior.projection.CALENDAR
        and history["source_day_pin"] == batch_pin
        and tuple(history["days"])
        == tuple(m["identity"]["calendar"])
        == tuple(m["daily"])
        == tuple(m["ranking"])
        == DAYS
        and set(prior_batch["days"]) == set(prior.GATE)
        and set(probes) == PROBES
        and model["clock_proven"] is False
        and all(v["trading_eligible"] is False for v in inputs.values()),
        "calendar/scope",
    )
    days = {}
    totals = Counter()
    for day in DAYS:
        old = history["days"][day]
        require(
            old["prior"] == prior.previous(day)
            and old["historical_prediction_calendar"] is True
            and old["actual_ready_rows"] is None
            and not old["proven_sources"]
            and set(m["daily"][day]) == {"00", "30"},
            "day alignment",
        )
        pools = {b: population(x) for b, x in m["daily"][day].items()}
        for pool in pools.values():
            totals.update(pool)
        views = {}
        for venue in BOARDS:
            sz = venue == "XSHE"
            probe = probes.get(day) if sz else None
            views[venue] = {
                "date": day,
                "prior_date": old["prior"],
                "market": venue,
                "reference": reference(
                    prior_batch["days"].get(day),
                    day,
                    old,
                    venue,
                    prior_batch["revision"],
                ),
                "prior_close_pin": old["prior_xshe_close_sha256"] if sz else None,
                "historical_pools": pools if sz else None,
                "ranking_pin": m["ranking"][day] if sz else None,
                "predecision_probe": None
                if probe is None
                else {
                    "sample": 2,
                    "paired": probe["paired"],
                    "strict": probe["strict_eligible"],
                    "anchors_ns": [r["anchor_ns"] for r in probe["anchors"]],
                },
                "historical_ns": dict.fromkeys(STAGES),
                "actual_ready_count": None,
                "proven_ready_count": 0,
                "request_count": None,
                "trading_eligible": False,
            }
        days[day] = views
    return days, dict(totals)


def coverage(days, dates):
    result = {}
    for venue in BOARDS:
        rows = [days[d][venue] for d in dates]
        refs = [r["reference"] for r in rows if r["reference"] is not None]
        result[venue] = {
            "days": len(rows),
            "reference_days": len(refs),
            "reference_rows": sum(x["count"] for x in refs),
            "pool_days": sum(r["historical_pools"] is not None for r in rows),
            "predecision_probe_days": sum(
                r["predecision_probe"] is not None for r in rows
            ),
            "proven_ready_days": 0,
        }
    return result


def build(task, out, phase):
    require(phase in ("plan", "build"), "phase")
    plan = freeze(task)
    if phase == "plan":
        publish(out / "plan.json", plan)
        return {"plan": sha((out / "plan.json").read_bytes())}
    saved, pin = prior.read(out / "plan.json")
    require(saved == plan, "preflight drift")
    inputs = {}
    for name, link in plan["inputs"].items():
        r, _ = prior.read(Path(link["source"]), link["digest"])
        require(
            r.get("revision", r.get("git")) == link["revision"]
            or (
                name == "base-w15"
                and r["producer_sha256"]
                == "ddff318b9b911e09849d54f54162c9eb8c31c3742ba4e6f292453bbf012a018c"
            ),
            "revision",
        )
        inputs[name] = r
    days, totals = compile_days(inputs, plan["inputs"]["base-w14"]["digest"])
    require(
        all(totals[k] == v for k, v in plan["control_totals"].items()),
        "model control totals",
    )
    summary = {
        "all": coverage(days, DAYS),
        "squeeze": coverage(days, SQUEEZE),
        "xshe": totals,
        "formal_days": 0,
    }
    receipt = {
        "schema": VERSION,
        "plan_sha256": pin,
        "left_signature": LEFT,
        "completed_slices": plan["completed_on_build"],
        "summary": summary,
        "days": days,
        "stages": STAGES,
        "missing_probe_fields": inputs["exec-w18"]["summary"]["uncovered"],
        "trading_eligible": False,
    }
    path = out / "receipt.json"
    publish(path, receipt)
    return dict(sha256=sha(path.read_bytes()), **summary)


def consume(path, pin):
    """Verify once. Read rows by exact ISO day and market without per-key reconstruction."""
    require(isinstance(pin, str) and len(pin) == 64, "external digest required")
    r, _ = prior.read(path, pin)
    require(
        r["schema"] == VERSION
        and r["left_signature"] == LEFT
        and tuple(r["days"]) == DAYS
        and r["trading_eligible"] is False,
        "contract",
    )
    for d, views in r["days"].items():
        require(
            views.keys() == BOARDS.keys()
            and all(
                row["date"] == d
                and row["prior_date"] == prior.previous(d)
                and row["market"] == v
                and row["trading_eligible"] is False
                for v, row in views.items()
            ),
            "partition",
        )
    return r["days"]


if __name__ == "__main__":
    phase, task = sys.argv[1:]
    out = prior.checked(ROOT / ".pytest_cache" / "w16" / "daily-v1")
    out.mkdir(parents=True, exist_ok=True)
    print(json.dumps(build(Path(task), out, phase)))
