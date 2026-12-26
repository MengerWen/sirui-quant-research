from collections import Counter
from hashlib import sha256
from io import BytesIO

import numpy as np
import pyarrow.parquet as pq
import pytest
from research.t0_index_alpha.join.reconcile import read

from research.t0_track_b import panel_v4_schema as schema

from . import grid_horizons as job
from . import horizon_cells as x

hz = x.hz
DAY = "2025-09-30"


def sample(monkeypatch, market, side, variant=False, poison=False, unfunded=False):
    monkeypatch.setattr(hz, "CALENDAR", sha256((DAY + "\n").encode()).hexdigest())
    t = next(t for t in x.rule.TIMES if t + 15 * hz.M in hz.GRID)
    code = (
        (("301" if variant else "300") + "099") if market == "XSHE" else "600" + "099"
    )
    board = x.rule.cap._board((market, code))
    q = 0 if unfunded else 100
    p = {
        "market": market,
        "side": side,
        "code": code,
        "row": 0,
        "ns": t,
        "bid": 1000,
        "ask": 1001,
        "board": board,
        "available": t - 1,
        "q": q,
        "requested": 100,
        "demand": 100,
        "unpriced": False,
        "resid": 220 if side == "sell" else -220,
        "upper": 1100,
    }
    p.update(x.rule.cash(p, q))
    rc = {
        "identity": "fixture",
        "date": DAY,
        "market": market,
        "binary_sha256": "binary",
        "input_sha256": "input",
    }
    rec = np.zeros(2, dtype=schema.PANEL_V4_ROW_DTYPE)
    rec["market_board"] = x.BOARDS[market, board]
    rec["decision_at_ns"] = [t, t + 15 * hz.M]
    rec["max_feature_available_at_ns"] = rec["decision_at_ns"] - 1
    rec["slot_id"] = [hz.GRID.index(d) for d in rec["decision_at_ns"]]
    rec["snap_flow_signed_15s"] = [3, 4 if poison else 2]
    rec["pre_d10_ask_rmb"] = [1000, 1100]
    rec["entry_next_snap_avail_ns"] = rec["decision_at_ns"] + 3 * hz.S
    for prefix in ("pre_", "entry_next_snap_", "exit_", "exit_next_"):
        rec[prefix + "bid1"] = 10
        rec[prefix + "ask1"] = 10.01
    rec["entry_sell_sweep_extra_bp"] = 1
    rec["entry_buy_sweep_extra_bp"] = 1
    if poison:
        rec["exit_next_bid1"][:, 0] = 0
        rec["exit_bid1"][:, 1] = 0
        rec["exit_next_ask1"][:, 1] = 0
    table = schema.binary_to_panel_v4_table(
        DAY, [code], rec.tobytes(), metadata={"t0fp_" + k: v for k, v in rc.items()}
    )
    buf = BytesIO()
    pq.write_table(table, buf)
    raw = buf.getvalue()
    rc.update(
        parquet_bytes=len(raw), parquet_sha256=sha256(raw).hexdigest(), panel_rows=2
    )
    return p, rc, raw


def resolve(p, rc, raw):
    calls = []

    def fetch():
        calls.append(1)
        return raw

    result, rows = x.inspect_market(
        DAY, p["market"], [p], rc, "a" * 64, "b" * 64, fetch, [DAY]
    )
    assert len(calls) == 1
    return result, rows[0]


@pytest.mark.parametrize(
    "m,variant", [("XSHE", False), ("XSHE", True), ("XSHG", False)]
)
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_projection_money_and_reference(monkeypatch, m, variant, side):
    p, rc, raw = sample(monkeypatch, m, side, variant)
    x.verify_plans(DAY, {"plans": [p], "free_fen": x.rule.BUDGET - p["cash_need_fen"]})
    report, row = resolve(p, rc, raw)
    assert report["intents"] == int(not variant)
    assert row["limit"] == "sweep_out"
    c = row["metrics"]["3m"]
    bid, ask = 10, float(np.float32(10.01))
    buy, sell = (ask * 1.0001, bid) if side == "buy" else (ask, bid * 0.9999)
    net = 100 * (sell * (1 - 0.00059) - buy * (1 + 0.00009))
    assert c["proxy_net_yuan"] == pytest.approx(net, abs=1e-7)
    assert c["reserve_fen"] == p["sell_cover_fen"]
    assert c["proxy_pairs"] == 1
    key = "/".join([m, side, "am", p["board"]])
    outcomes = {
        key: {
            "first": 1,
            "entry_missing": 0,
            "proxy_n": 1,
            "entry_ok_no_exit": 0,
            "exit_missing": 0,
        }
    }
    sums = x.group([row], outcomes)
    assert sums[("all",), "3m"]["five_common_min"] == 1
    assert x.summarize(sums, {DAY: Counter(c)})["zero_days"] == 0
    with pytest.raises(ValueError):
        resolve(p, rc, raw + b"x")
    p["cash_need_fen"] += 1
    with pytest.raises(ValueError):
        x.verify_plans(
            DAY, {"plans": [p], "free_fen": x.rule.BUDGET - p["cash_need_fen"]}
        )


def test_isolation_and_partial_identification(monkeypatch):
    a, r = resolve(*sample(monkeypatch, "XSHE", "sell"))
    b, s = resolve(*sample(monkeypatch, "XSHE", "sell", poison=True))
    assert a["manifest"] != b["manifest"]
    assert (
        r["id"] == s["id"] and r["cell"] == "decay_rise" and s["cell"] == "sustain_rise"
    )
    assert s["metrics"]["3m"]["entry_no_exit_qty"] == 100
    assert "proxy_net_yuan" not in s["metrics"]["3m"]
    assert r["metrics"]["15m"] == s["metrics"]["15m"]
    assert "5m" not in s["metrics"]
    _, empty = resolve(*sample(monkeypatch, "XSHE", "sell", unfunded=True))
    assert (
        empty["metrics"]["3m"]["no_budget"] == 1
        and "proxy_net_yuan" not in empty["metrics"]["3m"]
    )
    assert x.bounds(100, 80, 40) == (20, 40)
    assert x.bounds(10, 0, 8) == (0, 0)
    assert sum(d + 15 * hz.M in hz.GRID for d in hz.GRID) == 7
    assert x.time_flags(680 * hz.M, "30m")["lunch"]
    assert x.time_flags(890 * hz.M, "30m")["shortened"]
    assert x.time_flags(890 * hz.M, "session_end")["alias"]


def test_checkpoint_integrity(tmp_path):
    path = tmp_path / "day.json"
    pins = {"day": DAY}
    path.with_suffix(".tmp").write_bytes(b"incomplete")
    body, pin = job.checkpoint(path, pins, read, None, lambda: {"details": []})

    def forbidden():
        pytest.fail("unexpected reload")

    assert job.checkpoint(path, pins, read, pin, forbidden) == (body, pin)
    with pytest.raises(ValueError):
        job.checkpoint(path, {"day": "2025-09-29"}, read, pin, forbidden)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        job.checkpoint(path, pins, read, pin, forbidden)


def test_limit_and_clock_partitions(monkeypatch):
    p, _, raw = sample(monkeypatch, "XSHE", "sell")
    r = x.project(raw, [p])[p["code"], p["ns"]]
    r["entry_next_snap_bid1"] = 0
    assert x.entry(p, r) == ("no_quote", False)
    r["entry_next_snap_bid1"] = np.float32(9.99)
    assert x.entry(p, r) == ("outside", True)
    r["entry_next_snap_bid1"] = 10
    r["entry_sell_sweep_extra_bp"] = float("nan")
    assert x.entry(p, r) == ("no_sweep", False)
    r["entry_sell_sweep_extra_bp"] = 0
    assert x.entry(p, r) == ("within", True)
    r["entry_next_snap_avail_ns"] = p["ns"]
    assert x.entry(p, r) == ("within", False)
    assert set(hz.TARGETS) == set(hz.H) - {"5m"}
    assert all(not f.startswith("exit_5m_") for f in hz.FIELDS)
    assert len(x.COUNT_FIELDS) == len(set(x.COUNT_FIELDS))
    assert len(x.MEASURES) == len(set(x.MEASURES))


def test_anonymous_quote_intersections(monkeypatch):
    from . import horizon_rollup as margins

    _, row = resolve(*sample(monkeypatch, "XSHE", "sell", poison=True))
    ref = {"XSHE/sell/am/chinext": {"first": 1, "proxy_n": 1, "entry_missing": 0}}
    groups, cells = margins.split([row], ref)
    c = groups[tuple(row["dims"]), "3m"]
    assert c["missing_union"] == c["exit_only_gap"] == 1
    assert c["common"] == c["common_inside_max5"] == 0
    assert len(margins.pack(c, margins.FIELDS)) == len(margins.FIELDS) + 2 * len(
        margins.MONEY
    )
    assert cells[row["cell"], "15m"]["nominal_pairs"] == 1
    row["metrics"]["3m"]["missing_entry_bbo"] = 1
    groups, _ = margins.split([row], ref)
    c = groups[tuple(row["dims"]), "3m"]
    assert c["missing_union"] == c["missing_both"] == 1
    assert not c["exit_only_gap"]
    row["cell"] = "unrecognized"
    with pytest.raises(ValueError):
        margins.split([row], ref)
