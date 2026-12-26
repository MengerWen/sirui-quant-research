from datetime import date, datetime
from decimal import Decimal

import pytest

from . import lineage as li


def demo():
    tables = {p: {} for p in li.AXIS.values()}
    tables[li.SEED]["seed"] = {"file": "seed"}
    tables["2025-06-16"] = {
        "range": {"file": "old"},
        "dictionary": {"blob": "event"},
        "sdk": {"location": "cache"},
    }
    model = {"fields": [*li.STATES, "n"], "daily": {}, "sources": {}}
    for d, p in li.AXIS.items():
        source = next(iter(tables[p]), "no_day")
        if tables[p]:
            model["sources"][p] = {"source": source}
        model["daily"][d] = {
            "prior": p,
            "source": source,
            "cells": {
                "head": [[1, 2, 3, 4, 0, 10]] if tables[p] else [[0, 0, 0, 0, 10, 10]]
            },
        }
    return tables, {li.SEED: "2024-07-01", "2024-09-30": "2024-10-08"}, model, {}


def test_event_carry_is_not_stock():
    days = li.daily_rows(*demo())
    assert len(days) == 308
    assert days["2024-07-01"]["event_step"] == "initialize_candidate"
    holiday = li.select(days, date(2024, 10, 8), "range")
    assert holiday["event_step"] == "rebalance_candidate"
    assert holiday["prior"] == "2024-09-30" and holiday["status"] == "no_day"
    day = li.select(days, date(2024, 10, 9), "seed")
    assert day["event_step"] == "carry_requires_settlement"
    assert day["locator"] is None and day["sellable"] is None and not day["strict"]
    assert days["2024-07-01"]["model_occurrences"]["head"] == dict(
        zip(li.STATES, [1, 2, 3, 4, 0], strict=True)
    )


def test_join_shape_preserves_states_and_versions():
    days = li.daily_rows(*demo())
    d = date(2025, 6, 17)
    a, b, c = ("XSHE", "000001"), ("XSHG", "600001"), ("BJSE", "920001")
    archive = {
        "range": {li.CONFLICT: {a: Decimal("0.004"), b: Decimal(0), c: None}},
        "sdk": {li.CONFLICT: {a: Decimal("0.007")}},
        "seed": {},
    }
    assert li.select(days, d, "range")["conflict"]
    assert li.lookup(days, d, "range", archive, a) == ("positive", Decimal("0.004"))
    assert li.lookup(days, d, "sdk", archive, a) == ("positive", Decimal("0.007"))
    assert li.lookup(days, d, "range", archive, b) == ("zero", Decimal(0))
    assert li.lookup(days, d, "range", archive, c) == ("null", None)
    assert li.lookup(days, d, "sdk", archive, b) == ("no_row", None)
    assert li.lookup(days, d, "seed", archive, a) == ("no_day", None)
    with pytest.raises(ValueError, match="missing signed"):
        li.lookup(days, d, "dictionary", {"dictionary": {}}, a)
    with pytest.raises(ValueError, match="unregistered"):
        li.lookup(days, d, "seed", {"seed": archive["sdk"]}, a)
    with pytest.raises(ValueError):
        li.lookup(days, d, "sdk", archive, ("XSHE", "300114"))
    archive["sdk"][li.CONFLICT][a] = Decimal("NaN")
    with pytest.raises(ValueError):
        li.lookup(days, d, "sdk", archive, a)


def test_future_and_cutoff():
    batch = demo()
    day = date(2024, 7, 1)
    days = li.daily_rows(*batch)
    prior = li.select(days, day, "seed")
    batch[0][li.CONFLICT]["range"] = {"file": "poison"}
    assert prior == li.select(li.daily_rows(*batch), day, "seed")
    for d in [date(2025, 10, 1), datetime(2024, 7, 1), date(2024, 10, 1)]:
        with pytest.raises(ValueError):
            li.select({}, d, "sdk")
    with pytest.raises(ValueError):
        li.select(days, day, "auto")
    days[str(day)]["prior"] = "2024-07-01"
    with pytest.raises(ValueError):
        li.select(days, day, "seed")


@pytest.mark.parametrize("field", ["event", "date", "cells", "link"])
def test_inconsistent_evidence(field):
    batch = demo()
    first = batch[2]["daily"]["2024-07-01"]
    if field == "event":
        batch[1]["2024-09-30"] = "2024-10-09"
    elif field == "date":
        first["prior"] = "2024-07-01"
    elif field == "cells":
        first["cells"]["head"][0][-1] = 9
    else:
        batch[3]["2024-07-01"] = {"previous": "2024-07-01"}
    with pytest.raises(ValueError):
        li.daily_rows(*batch)


def test_signed_reentry_and_interruption(tmp_path, monkeypatch):
    output = tmp_path / "proof"
    li.publish(tmp_path, output, True)
    content = {
        "plan": li.plan(),
        "days": li.daily_rows(*demo()),
        "coverage": {"counts": {}},
        "bridge": {"squeeze_sdk_only": {}},
    }
    monkeypatch.setattr(li, "build", lambda _: content)
    with monkeypatch.context() as mp:
        real = li.commit_bytes

        def crash(path, raw):
            if path.name == "lineage.json":
                raise InterruptedError
            real(path, raw)

        mp.setattr(li, "commit_bytes", crash)
        with pytest.raises(InterruptedError):
            li.publish(tmp_path, output)
    assert not (output / "lineage.json").exists()
    receipt = li.publish(tmp_path, output)
    assert receipt == li.publish(tmp_path, output)
    pin = receipt["sha256"]
    path = output / "lineage.json"
    days = li.load_for_join(path, pin)
    assert li.select(days, li.DAYS[0], "seed")["status"] == "diagnostic_only"
    monkeypatch.setattr(li, "build", lambda _: pytest.fail("read parent again"))
    assert li.publish(tmp_path, output, reuse=pin) == receipt
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        li.publish(tmp_path, output, reuse=pin)
    with pytest.raises(ValueError):
        li.load_for_join(path, pin)


def test_invalid_parent_rejected_before_locator(tmp_path):
    (tmp_path / "successor21.json").write_bytes(
        li.encode(
            {
                "shift_left": [
                    {
                        "key": "capacity",
                        "revision": "w17",
                        "signature": li.SIGNATURE,
                        "contract": {},
                    }
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="assignment"):
        li.parents(tmp_path)


def test_join_and_model_contract():
    weights = pytest.importorskip("research.t0_index_alpha.join.relay_days.weights")
    exposure = pytest.importorskip("research.t0_index_alpha.model.exposure")
    d = date(2025, 6, 17)
    days = li.daily_rows(*demo())
    old = {
        "000001.XSHE": Decimal("0.0001"),
        "000002.XSHE": Decimal(0),
        "000003.XSHE": None,
    }
    table = weights.table(
        li.CONFLICT,
        [{"order_book_id": k, "weight": v} for k, v in old.items()],
        len(old),
    )
    archive = {"range": {li.CONFLICT: table}, "seed": {}}
    for source in ("range", "seed"):
        for code in ("000001", "000002", "000003", "000004"):
            state, raw = li.lookup(days, d, source, archive, ("XSHE", code))
            assert (state, str(raw) if raw is not None else None) == exposure.state(
                code, old if source == "range" else None
            )


def test_bridge_requests_disjoint():
    rows = li.daily_rows(*demo())
    unknown = sorted(d for d, x in rows.items() if not x["versions"])
    out = li.bridge(rows, {"sets": {"unknown": unknown}, "counts": {"sdk_only": {}}})
    days = [
        d for group in out["missing_by_conditional_increment"] for d in group["dates"]
    ]
    assert sorted(days) == unknown
    assert sum(out["event_span_days_if_all_prior_steps_verified"].values()) == 308
    assert out["terminal_value"] is None and out["strict_days"] == 0
    view = li._checked_days({"plan": li.plan(), "days": rows})
    assert all(
        "model_occurrences" not in row and "price_reference" not in row
        for row in view.values()
    )
