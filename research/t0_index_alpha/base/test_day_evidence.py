"""Synthetic signed packets. No historical records or remote clients."""

import json
from datetime import date

import pandas as pd
import pytest
from research.t0_index_alpha.model import frozen_rank

from . import day_evidence as a
from . import day_keys as k
from .test_preopen_evidence import CODES, DAY, args, binding, sample


def packet(kind, rows):
    return {
        "schema": a.VERSION,
        "kind": kind,
        "markets": ["XSHE"],
        "date": DAY,
        "dated_sha256": binding()["dated_sha256"],
        "historical": True,
        "precision_certified": True,
        "independent_received_clock": True,
        "timezone": "Asia/Shanghai",
        "decision_ns": a.D,
        "sources": {s: a.sha(s.encode()) for s in k.DEPENDENCIES.get(kind, ())},
        "rows": rows,
    }


def project(docs, extra):
    packets = {
        name: json.dumps(doc, sort_keys=True).encode() for name, doc in extra.items()
    }
    return k.project(
        *args(docs),
        supplements=packets,
        expected={n: a.sha(v) for n, v in packets.items()},
    )


def clock():
    return {
        "covered": True,
        "feature_ns": a.D - 2,
        "preprocessed_ns": a.D - 1,
        "inference_ns": a.D,
        "streams": {
            name: {
                "ordered_complete": True,
                "event_ns": a.CUT - 1,
                "received_ns": a.CUT + 1,
            }
            for name in k.GROUPS["old"]
        },
    }


def test_preopen_volume_and_future_halt():
    docs = sample()
    past = project(docs, {})
    for volume in (0, 100):
        docs["master"]["rows"][CODES[0]].update(
            daily_volume=volume, future_halt=bool(volume)
        )
        assert past == project(docs, {})
    docs["halt"]["rows"][CODES[0]] = True
    real = project(docs, {})["XSHE"]["preopen"]
    assert real["listed"] == CODES[:2] and real["core"] == CODES[1:2]
    docs["halt"]["available"] = [DAY, a.D + 1]
    denied = project(docs, {})["XSHE"]["preopen"]
    assert denied["suspended"] is None and denied["core"] == []
    assert denied["listed"] == real["listed"]


def test_join_signals_and_frames_independent():
    sig = packet("signals", {CODES[0]: clock()})
    docs = sample()
    extra = {"signals": sig, "requests": packet("requests", [])}
    base = project(docs, extra)["XSHE"]
    assert base["preopen_and_timed"] == [CODES[0]] and base["requested"] == []
    assert base["post_frame"] is None and not base["trading_eligible"]
    frame = {
        "covered": True,
        "ordered_unique_first": True,
        "event_ns": a.D + 1,
        "received_ns": a.D + 3 * k.NS,
    }
    extra["frames"] = packet("frames", {CODES[0]: frame})
    assert project(docs, extra)["XSHE"] == dict(base, post_frame=[CODES[0]])
    for field, value in [
        ("event_ns", a.D),
        ("received_ns", a.D + 6 * k.NS + 1),
        ("ordered_unique_first", False),
    ]:
        extra["frames"]["rows"][CODES[0]] = {**frame, field: value}
        assert project(docs, extra)["XSHE"] == dict(base, post_frame=[])
    assert project(docs, extra)["XSHG"]["requested"] is None
    with pytest.raises(ValueError):
        project(docs, {"requests": packet("requests", [CODES[-1]])})


@pytest.mark.parametrize(
    "field",
    [
        "event_ns",
        "received_ns",
        "inference_ns",
        "historical",
        "precision_certified",
        "independent_received_clock",
        "incomplete",
    ],
)
def test_ready_requires_separate_evidence(field):
    t = clock()
    sig = packet("signals", {CODES[0]: t})
    if field in sig:
        sig[field] = False
    elif field == "inference_ns":
        t[field] = a.D + 1
    elif field == "incomplete":
        del t["streams"]["cancel"]
    else:
        t["streams"]["trade"][field] = a.CUT if field == "event_ns" else a.D
    r = project(sample(), {"signals": sig})["XSHE"]
    assert not r["preopen_and_timed"] and r["preopen"]["core"] == CODES[:2]


def test_native_and_common_match_model_masks():
    frame = pd.DataFrame({m: [1.0, 2.0] for m in k.ARMS}, index=CODES[:2])
    frame.loc[CODES[0], ["B", "D"]] = float("nan")
    plan = frozen_rank.freeze(frame)
    pools = {m: frame[m].dropna().index.tolist() for m in k.ARMS}
    r = project(sample(), {"pools": packet("pools", pools)})["XSHE"]
    for arm, keys in pools.items():
        for field, expected in (("native", keys), ("common", r["common"])):
            assert expected == sorted(
                c for bd in plan.values() for c in bd[field][arm]["pool"]
            )
    assert r["common"] == [CODES[1]] and r["preopen"]["listed"] == CODES[:2]
    assert r["native"]["R_absolute_bp"] == CODES[:2]


def test_day_identity():
    for key, value in [
        ("date", "2024-08-02"),
        ("dated_sha256", "a" * 64),
        ("rows", ["302132"]),
    ]:
        with pytest.raises(ValueError):
            project(sample(), {"requests": {**packet("requests", []), key: value}})
    with pytest.raises(ValueError):
        k.project(
            *args(sample()),
            supplements={"requests": b"{}"},
            expected={"requests": "a" * 64},
        )
    assert a.prior.previous("2025-02-17") == "2025-02-14"
    for d, expected in [("2025-02-14", "300114"), ("2025-02-17", "302132")]:
        assert k.usable_codes(date.fromisoformat(d), ["300114", "302132"]) == (
            expected,
        )


def test_pinned_consumer_reentry(tmp_path):
    path = tmp_path / "receipt.json"
    days = {
        d: {
            m: {
                "market": m,
                "date": d,
                "prior_date": a.prior.previous(d),
                "trading_eligible": False,
            }
            for m in a.BOARDS
        }
        for d in a.DAYS
    }
    doc = {
        "schema": a.VERSION,
        "days": days,
        "trading_eligible": False,
        "left_signature": a.LEFT,
    }
    a.publish(path, doc)
    pin = a.sha(path.read_bytes())
    a.publish(path, doc)
    assert a.consume(path, pin) == days
    days[a.DAYS[0]]["XSHE"]["date"] = a.DAYS[1]
    with pytest.raises(ValueError):
        a.publish(path, doc)
    with pytest.raises(ValueError):
        a.consume(path, None)
    with pytest.raises(ValueError):
        a.consume(path, "0" * 64)
    other = tmp_path / "other.json"
    a.publish(other, doc)
    with pytest.raises(ValueError):
        a.consume(other, a.sha(other.read_bytes()))
    assert a.consume(path, pin)[a.DAYS[0]]["XSHE"]["date"] == a.DAYS[0]


def test_common_mask_conservation():
    cell = {
        "raw": 6,
        "selected": 5,
        "old_rows": 5,
        "B_finite": 4,
        "D_finite": 4,
        "new_finite": 5,
        "B_null": 1,
        "D_null": 1,
        "D_new_only": 2,
        "D_old_only": 1,
        "old_mask_difference": 0,
        "feature_missing": 1,
    }
    assert a.population(cell)["common"] == 3
    for field in ("D_new_only", "old_mask_difference", "old_rows"):
        with pytest.raises(ValueError):
            a.population({**cell, field: cell[field] + 1})
