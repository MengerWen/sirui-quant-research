"""No data access. Tests use invented issuer events and a synthetic day calendar overlay."""

import json

import pytest

from . import preopen_evidence as a

DAY = "2024-08-01"
PREV = "2024-07-31"
CODES = ["000001", "300114", "600000", "688001"]


def packet(kind):
    field = a.SOURCES[kind]
    doc = {
        "kind": kind,
        "date": DAY,
        "asof": DAY,
        "timezone": "Asia/Shanghai",
        "published": [DAY, a.OPEN - 3],
        "received": [DAY, a.OPEN - 2],
        "available": [DAY, a.OPEN - 1],
        "covered": True,
        "independent_received_clock": True,
        "sources": {field: a.sha(field.encode())},
    }
    if kind == "master":
        doc["full_universe"] = True
        value = {"listed_date": "2024-01-02", "de_listed_date": None}
    elif kind == "industry":
        doc.update(
            asof=PREV,
            classification_date=PREV,
            mode="historical",
            latest_eligible_snapshot=PREV,
        )
        value = "example"
    elif kind == "sigma":
        doc.update(
            asof=PREV,
            last_input_date=PREV,
            last_input_received=[PREV, 16 * 3600 * 10**9],
            method="prior_closes",
            history_complete=True,
        )
        value = {"sigma_bp": 20, "observations": 20}
    else:
        value = False
    doc["rows"] = dict.fromkeys(CODES, value)
    return doc


def sample():
    return {k: packet(k) for k in a.SOURCES}


def binding():
    parent = a.sha(b"parent")
    return {
        "parent_sha256": parent,
        "codes_sha256": a.codes_digest(CODES),
        "dated_sha256": a.codes_digest([a.prior.SCHEMA, DAY, PREV, parent, CODES]),
    }


def args(docs):
    raw = {k: json.dumps(doc, sort_keys=True).encode() for k, doc in docs.items()}
    return DAY, CODES, binding(), raw, {k: a.sha(v) for k, v in raw.items()}


def trial(docs):
    return a.check_day(*args(docs))


def test_prior_and_independent_master():
    docs = sample()
    result = trial(docs)
    assert (
        result["core"] == result["with_industry"] == 4
        and not result["trading_eligible"]
    )
    listings = docs["master"]["rows"]
    for code, start, end in [
        ("000001", "2024-08-02", None),
        ("600000", "2024-01-02", PREV),
        ("688001", "2024-01-02", DAY),
        ("000002", DAY, None),
    ]:
        listings[code] = {"listed_date": start, "de_listed_date": end}
    result = trial(docs)
    assert (
        result["listed"] == 3
        and result["absent_vs_prior"] == 2
        and result["added_vs_prior"] == 1
    )
    assert result["unknown_halt"] == 1 and result["core"] == 2
    listings["000002"]["de_listed_date"] = PREV
    with pytest.raises(ValueError, match="listing interval"):
        trial(docs)


@pytest.mark.parametrize(
    "kind,field,value",
    [
        ("sigma", "last_input_date", DAY),
        ("sigma", "asof", DAY),
        ("sigma", "last_input_received", [PREV, 1]),
        ("sigma", "history_complete", False),
        ("sigma", "received", [DAY, a.OPEN + 1]),
        ("sigma", "available", [DAY, a.OPEN]),
        ("sigma", "independent_received_clock", False),
        ("sigma", "published", None),
        ("sigma", "available", ["2025-10-01", 1]),
        ("halt", "covered", False),
        ("st", "received", [PREV, 1]),
        ("master", "full_universe", False),
    ],
)
def test_noncausal_input(kind, field, value):
    docs = sample()
    docs[kind][field] = value
    result = trial(docs)
    assert result["core"] == 0 and kind not in result["verified_sources"]


def test_trading_volume_is_not_a_suspension_notice():
    docs = sample()
    docs["halt"]["sources"] = {"daily_bar": a.sha(b"day")}
    assert trial(docs)["unknown_halt"] == 4
    docs = sample()
    docs["halt"]["rows"].update({"300114": True, "600000": None})
    docs["sigma"]["rows"]["688001"] = None
    out = trial(docs)
    assert out["suspended"] == out["unknown_halt"] == out["core"] == 1
    assert out["listed"] == 4


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", "latest"),
        ("asof", DAY),
        ("classification_date", DAY),
        ("latest_eligible_snapshot", "2024-06-30"),
        ("received", [DAY, a.OPEN + 7]),
    ],
)
def test_industry_blocks_only_dependent_path(field, value):
    docs = sample()
    docs["industry"][field] = value
    result = trial(docs)
    assert result["core"] == 4 and result["with_industry"] == 0


def test_external_pins_and_keys():
    docs = sample()
    dd, codes, pin, raw, pins = args(docs)
    raw["st"] += b" "
    with pytest.raises(ValueError, match="digest"):
        a.check_day(dd, codes, pin, raw, pins)
    with pytest.raises(ValueError, match="prior"):
        a.check_day(dd, codes, dict(pin, parent_sha256="f" * 64), raw, pins)
    docs["master"]["date"] = PREV
    with pytest.raises(ValueError, match="source identity"):
        trial(docs)
    docs = sample()
    docs["st"]["rows"]["000002"] = True
    with pytest.raises(ValueError, match="unlinked"):
        trial(docs)
    docs = sample()
    docs["st"]["rows"]["302132"] = True
    with pytest.raises(ValueError, match="raw keys"):
        trial(docs)


def test_full_calendar_and_reentry(tmp_path):
    history = {
        "verified_historical_calendar_missing": 0,
        "aggregate": {
            c + "-" + m + ".parquet": {
                "calendar_sha256": a.prior.projection.CALENDAR,
                "days": 308,
            }
            for c in ("morning", "close")
            for m in ("b0", "d4b-d-aware")
        },
    }
    batch = {
        "calendar": a.prior.projection.CALENDAR,
        "handoff": a.prior.HANDOFF,
        "days": {
            d: {
                "date": d,
                "prior_date": p,
                "scope": a.prior.ref.SCOPE,
                "capacity": a.prior.CAPACITY,
                "count": 4,
                "markets": {"XSHG": 2, "XSHE": 2},
                "retained_boards": dict.fromkeys(a.prior.ref.BOARD, 1),
                "total": 4,
                "excluded_wrong_period": 0,
                "expired_after_prior": 0,
                "available_ns": None,
                "st": None,
                "suspension": None,
                "sigma_covered": 0,
                "eligible_count": 0,
                "preopen_verified": False,
                "trading_eligible": False,
                "receipt_sha256": a.sha(d.encode()),
            }
            for d, p in a.prior.GATE.items()
        },
    }
    close = {"days": {d: {"sha256": a.sha(d.encode())} for d in a.prior.ref.PRIOR}}
    report = a.coverage(history, batch, close)
    assert len(report["days"]) == 308 and report["reference_absent_days"] == 301
    assert (
        report["days"]["2024-10-08"]["prior_xshe_close_sha256"]
        == close["days"]["2024-09-30"]["sha256"]
    )
    target = tmp_path / "receipt.json"
    (tmp_path / "partial").write_bytes(b"{")
    a.publish(target, report)
    a.publish(target, a.coverage(history, batch, close))
    with pytest.raises(ValueError):
        a.publish(target, dict(report, formal_days=1))
    batch["days"]["2024-09-30"]["prior_date"] = "2024-09-29"
    with pytest.raises(ValueError):
        a.coverage(history, batch, close)


def test_equal_arrays_cannot_move_between_sessions():
    with pytest.raises(ValueError, match="prior keys"):
        a.check_day("2024-08-02", CODES, binding(), {}, {})


def test_identical_morning_information_different_end_of_day_flag():
    import pandas as pd
    from algobench.anchors.l1_fetch import build_adjusted_daily

    bars = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE"],
            "date": [DAY],
            "open": [0],
            "close": [10],
            "volume": [0],
        }
    )
    factors = bars[["order_book_id", "date"]].assign(ex_cum_factor=1.0)

    def flag(volume):
        return bool(
            build_adjusted_daily(
                bars.assign(volume=volume), factors, anchor_date=DAY
            ).is_suspended.iloc[0]
        )

    assert flag(0) and flag(None) and not flag(100)
    docs = sample()
    del docs["halt"]
    assert trial(docs)["core"] == 0
