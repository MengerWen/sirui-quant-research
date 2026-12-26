"""Paired opening targets for an explicitly delayed decision, in requested-notional bp."""

import itertools
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

from . import comparison as cmp
from . import prior_limits, sealed_import
from .shards import DECISION, NS, require

TRIAL = Path(__file__).with_name("delay_trial.json")
PIN = "ea110099e19dee6620926f60398e6ce44886aceb5d241f527c8a19c3d6351904"
OPEN = DECISION + NS
EXIT = 40800 * NS
N = 100
NAMES = ("gross_top_bp", "net_depth_bp")
EVENT = "xshe_open_093506"
CLOCKS = (
    "source_received_ns",
    "feature_available_ns",
    "prediction_completed_ns",
    "rank_ns",
)


def registration():
    raw = TRIAL.read_bytes().replace(b"\r\n", b"\n")
    require(sha256(raw).hexdigest() == PIN, "registration")
    doc = json.loads(raw)
    days = doc["calendar"]
    require(
        len(days) == 425
        and sha256(("\n".join(days) + "\n").encode()).hexdigest() == doc["calendar_sha"]
        and [list(x) for x in cmp.folds(days)] == doc["windows"],
        "calendar",
    )
    return doc


def timing(row):
    times = [row.get(k) for k in CLOCKS]
    if any(pd.isna(t) for t in times):
        return "unknown"
    require(
        all(
            isinstance(t, (int, np.integer)) and not isinstance(t, bool) for t in times
        ),
        "ns",
    )
    received, available, predicted, ranked = times
    if not (
        0 < received <= available
        and DECISION <= available <= predicted <= ranked <= OPEN
    ):
        return "out_of_order_or_late"
    return "same_tick" if predicted == available else "ordered"


def _leg(rp, day, code, receipt, buying):
    d = OPEN if buying else EXIT
    if not receipt:
        return None, "missing_page"
    require(
        receipt["date"] == day
        and receipt["code"] == code
        and receipt["decision_ns"] == d
        and receipt["side"] == ("buy" if buying else "sell"),
        "execution identity",
    )
    if (
        receipt.get("complete") is not True
        or receipt.get("independent_receive") is not True
    ):
        return None, "unknown_clock_or_page"
    limit = receipt.get("limit_fen")
    ready = receipt.get("limit_ready_ns")
    if (
        type(limit) is not int
        or limit <= 0
        or type(ready) is not int
        or not 0 < ready <= d
    ):
        return None, "missing_or_late_limit"
    eligible = []
    for book in receipt["frames"]:
        e, r = book["e"], book["r"]
        require(
            type(e) is int
            and type(r) is int
            and d <= e < d + 6 * NS
            and e < r < 86400 * NS,
            "narrow page or clocks",
        )
        if e > d and d + 3 * NS <= r <= d + 6 * NS:
            eligible.append(book)
    if not eligible:
        return None, "no_frame"
    first = min(x["r"] for x in eligible)
    batch = [x for x in eligible if x["r"] == first]
    if any(x != batch[0] for x in batch):
        return None, "conflict"
    book = batch[0]
    if book["reason"] != "ok":
        return None, "invalid_frame"
    levels = book["ask" if buying else "bid"]
    if len(levels) != 10 or not all(
        type(p) is int and type(q) is int and p >= 0 and q >= 0 and (p == 0) == (q == 0)
        for p, q in levels
    ):
        return None, "missing_depth"
    if not levels[0][0]:
        return None, "empty_side"
    for (p, _), (z, _) in itertools.pairwise(levels):
        require(not z or (p and (z > p if buying else z < p)), "ladder order")
    order = {
        "date": day,
        "code": code,
        "exchange": "XSHE",
        "board": 3 if code.startswith("30") else 2,
        "event_id": EVENT,
        "side": receipt["side"],
        "decision_ns": d,
        "limit_fen": limit,
        "qty_if_priced": N,
        "order_id": receipt["side"],
        "leg_id": receipt["side"],
        "arm": "paired",
        "tag": "conditional",
    }
    hit = prior_limits.leg(rp, book, buying, limit, N)
    return sealed_import.response(order, book, hit), "ok"


def target(rp, day, code, doc, calendar):
    """No outcome at inference. Preserve unresolved exposure and explicit zero attempts."""
    require(day in calendar and day <= "2025-09-30", "date")
    audit = {
        "opened": None,
        "pending": None,
        "gross_top_bp": None,
        "net_depth_bp": None,
    }

    def fail(reason):
        return dict(audit, reason=reason)

    if not doc:
        return fail("missing_label")
    entry, why = _leg(rp, day, code, doc.get("entry"), True)
    if entry is None:
        return fail("entry_" + why)
    n = entry["filled"]
    audit.update(opened=n, pending=n, entry=entry)
    if 0 < n < N:
        return fail("partial_entry_odd_lot")
    end = entry
    top = impact = fees = net = 0
    if n:
        end, why = _leg(rp, day, code, doc.get("exit"), False)
        if end is None:
            return fail("exit_" + why)
        audit.update(pending=n - end["filled"], exit=end)
        if audit["pending"]:
            return fail("partial_exit" if end["filled"] else "no_exit_fill")
        top = n * (end["first_fen"] - entry["first_fen"])
        impact = entry["impact_fen"] + end["impact_fen"]
        fees = entry["fee_1e7"] + end["fee_1e7"]
        net = (end["gross_fen"] - entry["gross_fen"]) * 100000 - fees
        require(net == (top - impact) * 100000 - fees, "impact charged once")
    maturity, stamp = doc.get("mature_date"), doc.get("mature_ns")
    if maturity is None or stamp is None:
        return fail("unknown_maturity")
    require(
        maturity in calendar
        and day <= maturity <= "2025-09-30"
        and type(stamp) is int
        and 0 < stamp < 86400 * NS
        and (maturity > day or stamp >= end["ack_ns"]),
        "maturity",
    )
    scale = 10000 / (N * doc["entry"]["limit_fen"])
    return dict(
        audit,
        reason="closed" if n else "zero_fill",
        mature_date=maturity,
        mature_ns=stamp,
        label_start_ns=entry["received_ns"],
        label_end_ns=end["received_ns"],
        impact_fen=impact,
        fee_1e7=fees,
    ) | {"gross_top_bp": top * scale, "net_depth_bp": net * scale / 100000}


def feature_names(collection):
    reg = registration()
    require(sha256(collection).hexdigest() == reg["collection"], "W19 collection")
    doc = json.loads(collection)
    require(
        doc["dates"] == reg["calendar"]
        and doc["exchange"] == "XSHE"
        and doc["unlock_clock_ns"] == DECISION,
        "collection header",
    )
    return ["x_" + s for s in doc["columns"]]


def fit_pair(
    rp,
    fold,
    stop,
    features,
    read_inputs,
    read_labels,
    source_sha256,
    *,
    collection=None,
):
    """Callers supply signed, physically daily readers. Test labels are never requested."""
    reg = registration()
    require(type(fold) is int and 0 <= fold < 14, "fold")
    a, _, c, d = reg["windows"][fold]
    require(
        c < stop <= d
        and len(features) == len(set(features)) == 344
        and all(x.startswith("x_") for x in features)
        and features
        == (
            [f"x_fixture_{i}" for i in range(344)]
            if collection is None
            else feature_names(collection)
        ),
        "columns or bounds",
    )
    days = reg["calendar"]
    calendar = set(days)
    parts = []
    counts = {}
    clock_counts = {}
    for pos in range(a, stop):
        day = days[pos]
        raw = read_inputs(day)
        cols = ["date", "code", "board", "sigma_bp", *CLOCKS, *features]
        require(
            raw.columns.is_unique
            and raw.date.eq(day).fillna(False).all()
            and raw.code.notna().all()
            and not raw.code.duplicated().any(),
            "input day",
        )
        # Only the two feature clocks gate the estimation domain. Historical
        # completion records cannot supply completion for a new fitted model.
        x = raw.reindex(columns=cols).copy().reset_index(drop=True)
        require(
            {"date", "code", "board", "sigma_bp", *features} <= set(raw.columns),
            "feature schema",
        )
        x["exchange"] = "XSHE"
        x["event_id"] = EVENT
        x["decision_ns"] = OPEN
        x["side"] = "buy"
        x["input_clock_status"] = [
            timing(row) for row in x[list(CLOCKS)].to_dict("records")
        ]
        clock_counts[day] = dict(Counter(x["input_clock_status"]))
        for name in cmp.CLOCK:
            x[name] = x[name].astype("Int64")
        require(not x.feature_available_ns.lt(DECISION).any(), "before unlock")
        labels = {} if pos >= c else read_labels(day)
        require(set(labels) <= set(x.code), "off-roster label")
        stats = Counter()
        records = []
        for code in x.code:
            label = (
                target(rp, day, code, labels.get(code), calendar)
                if pos < c
                else {"reason": "held_out"}
            )
            stats[label["reason"]] += 1
            records.append(
                [
                    label.get(z)
                    for z in (
                        *NAMES,
                        "mature_date",
                        "mature_ns",
                        "label_start_ns",
                        "label_end_ns",
                    )
                ]
            )
        counts[day] = dict(stats)
        # The two original estimator slots are internal only. Align the two
        # targets on the same key mask and give each a separate public name.
        for j, col in enumerate(
            (*cmp.TARGETS, "mature_date", "mature_ns", "label_start_ns", "label_end_ns")
        ):
            x[col] = pd.Series(
                [r[j] for r in records],
                dtype="float64" if j < 2 else "string" if j == 2 else "Int64",
            )
        parts.append(x)
    panel = pd.concat(parts, ignore_index=True)
    held = {t: int((panel.date == t).sum()) for t in days[c:stop]}
    if not sum(held.values()):
        return pd.DataFrame(
            columns=[*cmp.KEY, "model_id", "diagnostic_score_bp", "score_bp", "usable"]
        ), {
            "counts": counts,
            "clock_counts": clock_counts,
            "boards": [],
            "held_out": held,
            "status": "empty_roster",
        }
    pred, audit = cmp.compare_fold(
        days, fold, panel, features, source_sha256=source_sha256, threads=16
    )
    pred = pred.merge(
        panel[cmp.KEY + ["input_clock_status", "sigma_bp"]],
        on=cmp.KEY,
        how="left",
        validate="m:1",
    )
    require(len(pred) == 6 * sum(len(p) for p in parts[c - a :]), "all intents")
    pred["model_id"] = pred.model_id.map(
        {
            f"{arm}_{old}": f"{arm}_{new}"
            for arm in ("R", "T", "TR")
            for old, new in zip(cmp.TARGETS, NAMES)
        }
    )
    pred["diagnostic_score_bp"] = pred.score_bp
    pred["score_bp"] = np.nan
    pred["prediction_completed_ns"] = pd.Series(pd.NA, index=pred.index, dtype="Int64")
    pred["rank_ns"] = pd.Series(pd.NA, index=pred.index, dtype="Int64")
    pred["usable"] = False
    pred.loc[pred.status.eq("ok"), "status"] = "diagnostic"
    return pred, {
        "counts": counts,
        "clock_counts": clock_counts,
        "boards": audit,
        "targets": dict(zip(cmp.TARGETS, NAMES)),
        "held_out": held,
    }
