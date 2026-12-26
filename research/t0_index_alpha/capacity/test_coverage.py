import json
from datetime import date
from hashlib import sha256

import pytest

from .coverage import audit_coverage
from .test_identity import AFTER, BEFORE, NEW, T, batch

AT = (AFTER, T)
KEY = ("I", AT)
PAYLOAD = {
    "index": "I",
    "date": BEFORE.isoformat(),
    "members": ["300114.XSHE", "600001.XSHG"],
    "data": [
        {"order_book_id": "300114.XSHE", "weight": "0.3333333334"},
        {"order_book_id": "600001.XSHG", "weight": "0.6666666666"},
    ],
}


def manifest(payload=PAYLOAD):
    raw = json.dumps(payload).encode()
    return {
        "machine": "fixture",
        "path": "/fixture/day",
        "index": "I",
        "snapshot": BEFORE,
        "published": (BEFORE, T),
        "received": (BEFORE, T + 1),
        "effective": (BEFORE, T + 2),
        "valid_through": AFTER,
        "code_space": "exchange",
        "weight_unit": "fraction",
        "expected_count": 2,
        "sha256": sha256(raw).hexdigest(),
        "read": lambda: raw,
    }


def check(meta):
    return next(audit_coverage([KEY], lambda index, at: meta))


def test_coverage_includes_missing_and_handoff():
    rows = list(
        audit_coverage(
            [KEY, ("J", AT)], lambda index, at: manifest() if index == "I" else None
        )
    )
    (ok, release), (missing, empty) = rows
    assert ok["status"] == "covered" and ok["matched"] == 2
    assert (
        missing["status"] == "missing"
        and missing["missing"] == ["batch"]
        and empty is None
    )
    assert batch(AFTER, NEW, release=release)["I"]["rows"][0]["weight_ppb"] == 333333333
    json.dumps([ok, missing])


@pytest.mark.parametrize("field", list(manifest()))
def test_each_missing_proof_is_identified(field):
    meta = manifest()
    del meta[field]
    report, release = check(meta)
    assert (
        report["status"] == "missing"
        and report["missing"] == [field]
        and release is None
    )


def test_clock_and_range_checks_before_payload_access():
    def forbidden(*args):
        raise AssertionError("禁止读取")

    for changes in (
        {"received": (AFTER, T + 1)},
        {"effective": (AFTER, T + 1)},
        {"valid_through": BEFORE},
        {"snapshot": date(2025, 10, 1)},
    ):
        report, release = check({**manifest(), **changes, "read": forbidden})
        assert release is None and report["status"] != "covered"
    with pytest.raises(ValueError):
        list(audit_coverage([("I", (date(2025, 10, 1), T))], forbidden))


def test_corrupt_or_partial_data_never_admitted():
    for changes in (
        {"date": "2025-09-01"},
        {"index": "J"},
        {"members": ["300114.XSHE"]},
        {"data": PAYLOAD["data"][:1]},
        {"data": PAYLOAD["data"][:1] * 2},
        {"data": [PAYLOAD["data"][0], {**PAYLOAD["data"][1], "weight": "0.66"}]},
    ):
        report, release = check(manifest({**PAYLOAD, **changes}))
        assert report["status"] != "covered" and release is None
    assert check({**manifest(), "sha256": "0" * 64})[0]["reason"] == "digest_mismatch"


def test_missing_clock_component_and_null_weight_are_named():
    report, release = check({**manifest(), "received": (BEFORE, None)})
    assert release is None and report["missing"] == ["received"]
    payload = {
        **PAYLOAD,
        "data": [{**PAYLOAD["data"][0], "weight": None}, PAYLOAD["data"][1]],
    }
    report, release = check(manifest(payload))
    assert release is None and report["missing"] == ["weight"]


def test_percent_normalized_history_and_duplicate_alias():
    p = {
        **PAYLOAD,
        "members": ["302132.XSHE", "600001.XSHG"],
        "data": [
            {"order_book_id": "302132.XSHE", "weight": 25},
            {"order_book_id": "600001.XSHG", "weight": 75},
        ],
    }
    meta = {**manifest(p), "code_space": "rq_normalized", "weight_unit": "percent"}
    report, release = check(meta)
    assert report["status"] == "covered"
    assert batch(AFTER, NEW, release=release)["I"]["rows"][0]["weight_ppb"] == 250000000
    p["members"][1] = "300114.XSHE"
    p["data"][1]["order_book_id"] = "300114.XSHE"
    report, release = check(
        {**manifest(p), "code_space": "rq_normalized", "weight_unit": "percent"}
    )
    assert release is None and report["status"] == "invalid"
