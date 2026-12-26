"""Synthetic Arrow payloads only. Exercise the production gateway parser and day boundaries."""

import json

import pandas as pd
import pytest
from snapshot.io import build_select_sql
from snapshot.page_processing import process_code_range_payload

from . import flow_gate as g
from .flow import DAYS, DECISION, FIELDS, stock

DAY = DAYS[0]
CODE = "000001"


def material():
    return {
        "order": [
            ["09:20:00", "09:20:00.100", 1, 1, 200, 1, "B", 8, "L"],
            ["09:30:00", "09:30:00.050", 1, 2, 100, 2, "B", 10, "L"],
            ["09:30:01", "09:30:01.100", 1, 3, 100, 3, "S", 11, "L"],
        ],
        "trade": [["09:30:02", "09:30:02.100", 1, 4, 20, 2, 3]],
        "cancel": [
            ["09:34:59", "09:35:05", 1, 5, 50, 1, "N"],
            ["09:34:59", "09:35:03", 1, 6, 10, 3, "S"],
        ],
    }


def payload(spec, rows):
    text = "".join(
        "\t".join(
            [
                CODE,
                *[
                    DAY + " " + x if i < 2 and x != r"\N" else str(x)
                    for i, x in enumerate(row)
                ],
            ]
        )
        + "\n"
        for row in rows
    )
    return process_code_range_payload(text.encode(), spec, arrow_frames=True).frames


def probe(rows):
    q = g.plan(DAY, "main")
    frames = {
        k: payload(q.code_range_spec(k, (CODE,)), v)[CODE] for k, v in rows.items()
    }
    stats = g.counters()
    out = stock(DAY, CODE, frames, stats)
    del out["compute_ns"]
    return out, stats


def test_query_shape():
    for d in DAYS:
        for board in g.BOARDS:
            q = g.plan(d, board)
            for k in FIELDS:
                sql = build_select_sql(q.code_range_spec(k, q.codes[:80]))
                assert f"date = '{d}'" in sql and f"data_time >= '{d} 09:15:00'" in sql
                assert f"data_time < '{d} 09:35:00'" in sql and "received_time" in sql
                assert "code >=" in sql and "code <=" in sql
                assert not any(
                    x in sql for x in (" IN ", "ORDER BY", "OFFSET", "GROUP BY")
                )
    with pytest.raises(ValueError):
        g.plan("2025-10-01", "main")


def test_direction_and_auction():
    out, stats = probe(material())
    assert out["status"] == "ok"
    assert out["cancel_received_ns"] == DECISION
    assert out["cancel_buy_1e4"] == 400 * 10000
    assert stats["quality"]["auction_origin_open_cancel"] == 1
    assert out["order_buy"] == pytest.approx(-100 / 2100)
    assert out["cancel_buy"] == pytest.approx(290 / 510)
    assert out["net_buy"] == pytest.approx(-390 / 2610)
    assert out["net_sell"] == -out["net_buy"]


def test_future_poison():
    ref, _ = probe(material())
    data = material()
    for r in ("09:35:05.000001", "09:34:58", "09:34:59", r"\N"):
        data["order"].append(["09:34:59", r, 1, 2, 10**7, 2, "S", 400, "L"])
    out, s = probe(data)
    assert out == ref
    assert [
        s["order"]["open"][k] for k in ("late", "negative", "equal", "missing")
    ] == [1, 1, 1, 1]
    data["order"][0][0] = "09:35:00"
    with pytest.raises(ValueError, match="event window"):
        probe(data)


@pytest.mark.parametrize(
    "field,value,status",
    [
        (2, 2, "cancel_origin"),
        (3, 4, "conflict"),
        (4, 201, "overdraw"),
        (6, "S", "cancel_origin"),
        (1, "09:34:59", "ok"),
    ],
)
def test_cancel_identity(field, value, status):
    data = material()
    data["cancel"][0][field] = value
    row, _ = probe(data)
    assert row["status"] == status
    if field == 1:
        assert row["cancel_buy_1e4"] == 0
    else:
        assert "net_buy" not in row


def test_copied_clock_stops():
    data = material()
    for row in data["trade"]:
        row[1] = row[0]
    out, s = probe(data)
    assert not g.describe(s)["distinct_timely_all_three"]
    assert out["status"] == "no_timely_stream" and "net_buy" not in out


def test_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "BOARDS", {"main": (0, 90)})
    calls = []

    def fake(spec, metrics, **kw):
        calls.append(spec)
        if spec.codes[0] != "000000":
            return {}
        data = material()[spec.table]
        metrics.read_rows = metrics.retained_rows = len(data)
        return payload(spec, data)

    original = g.publish

    def crash(path, data):
        if path.name == "80.json":
            raise InterruptedError()
        original(path, data)

    def run():
        return g.run_day(DAY, tmp_path, {"day": DAY}, fake, float("inf"))

    with monkeypatch.context() as m:
        m.setattr(g, "publish", crash)
        with pytest.raises(InterruptedError):
            run()
    assert not (tmp_path / "audit.json").exists()
    assert len(calls) == 6
    result = run()
    assert len(calls) == 9
    assert run() == result and len(calls) == 9
    assert CODE not in json.dumps(result)
    panel = tmp_path / "main" / "0.parquet"
    assert pd.read_parquet(panel).iloc[0].net_sell == pytest.approx(390 / 2610)
    panel.write_bytes(b"x")
    with pytest.raises(ValueError, match="damaged panel"):
        run()
