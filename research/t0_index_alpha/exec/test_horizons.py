from hashlib import sha256

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_index_alpha.exec import horizon_check as check
from research.t0_index_alpha.exec import horizons as hz
from research.t0_index_alpha.exec.source import read_day
from research.t0_index_alpha.exec.test_gate import Source
from research.t0_track_b import panel_v4_schema as schema

DAY = "2024-09-25"
D = hz.GRID[2]


def fixture(monkeypatch, venue="XSHE", side="sell", lag=3, poison=False, lock=False):
    monkeypatch.setattr(hz, "CALENDAR", sha256((DAY + "\n").encode()).hexdigest())
    code, board = ("000001", 2) if venue == "XSHE" else ("688001", 1)
    src = Source([DAY])
    rc = {"identity": "x", "input_sha256": "y", "binary_sha256": "z", "market": venue, "date": DAY}
    rec = np.zeros(2, dtype=schema.PANEL_V4_ROW_DTYPE)
    rec["decision_at_ns"] = [D, D + 15 * hz.M]
    rec["max_feature_available_at_ns"] = rec["decision_at_ns"] - 1
    rec["entry_next_snap_avail_ns"] = rec["decision_at_ns"] + lag * hz.S
    rec["market_board"], rec["slot_id"] = board, [2, 4]
    rec["state_flags"] = 1
    rec["pre_bid1"], rec["pre_ask1"] = 99, 101
    rec["snap_flow_signed_15s"], rec["pre_d10_ask_rmb"] = [0.8, 0.2], [50, 100]
    rec["entry_next_snap_bid1"], rec["entry_next_snap_ask1"] = 98, 102
    rec["entry_next_d10_bid_rmb"], rec["entry_next_d10_ask_rmb"] = 60000, 120000
    rec["entry_sell_sweep_extra_bp"], rec["entry_buy_sweep_extra_bp"] = 2, 3
    rec["exit_bid1"], rec["exit_ask1"] = 97, 99
    rec["exit_next_bid1"], rec["exit_next_ask1"] = 96, 100
    rec["exit_next_buy_sweep_extra_bp"], rec["exit_next_sell_sweep_extra_bp"] = 4, 5
    if poison:
        rec["exit_next_bid1"][:, 1] = np.nan
        rec["exit_ask1"][:, 1] = 999
    if lock:
        rec["exit_lock_flags"] = hz.schema.exit_next_buy_bit(0)
        rec["exit_next_ask1"][:, 0] = 0
    panel = schema.binary_to_panel_v4_table(
        DAY, [code], rec.tobytes(), metadata={"t0fp_" + k: v for k, v in rc.items()}
    )
    buf = pa.BufferOutputStream()
    pq.write_table(panel, buf, row_group_size=1)
    raw = src.objects["snap-v4"] = buf.getvalue().to_pybytes()
    rc.update(parquet_sha256=sha256(raw).hexdigest(), parquet_bytes=len(raw), panel_rows=2)
    manifest = {
        "day": DAY,
        "market": venue,
        "producer": hz.PRODUCER,
        "five_reference": None,
        "panel": rc,
        "intents": [
            {"id": "a", "code": code, "side": side, "decision_at_ns": D, "shock": True},
            {"id": "b", "code": code, "side": side, "decision_at_ns": hz.GRID[-1], "shock": True},
        ],
    }
    return manifest, src


def run(m, s, pin=None):
    return hz.reduce_day(
        DAY, m["market"], m, pin or hz.fingerprint(m), lambda k, d: read_day(s, k, d), calendar=[DAY]
    )


@pytest.mark.parametrize("market,side", [("XSHE", "sell"), ("XSHG", "buy")])
def test_whole_curve_one_read_and_cost_identity(monkeypatch, tmp_path, market, side):
    m, src = fixture(monkeypatch, market, side)
    result = run(m, src)
    assert sum(start == 0 for start, _ in src.reads) == 1
    assert sum(end - start + 1 for start, end in src.reads) == len(src.objects["snap-v4"])
    assert len(result["groups"]) == 10
    for key, c in result["groups"].items():
        assert key.split("/")[-1] != "5m"
        if "missing" in key:
            assert c["missing_key"] == 1 and "proxy_net_bp" not in c
            continue
        assert "possible/decay_rise" in key
        expected = (
            98 * 0.9998 * 0.99941 - 100 * 1.0004 * 1.00009
            if side == "sell"
            else 96 * 0.9995 * 0.99941 - 102 * 1.0003 * 1.00009
        )
        assert c["proxy_net_bp"] == pytest.approx(expected * 100)
        assert c["next_mid_bp"] - sum(
            c[leg + "_" + name + "_bp"]
            for leg in ("entry", "exit")
            for name in ("impact", "spread", "fee")
        ) == pytest.approx(c["proxy_net_bp"])
        assert c["thin_entry"] == int(side == "sell")
    assert result["actual_unclosed"] is result["account_net"] is None
    pin = check.publish(tmp_path, result)
    assert check.publish(tmp_path, run(m, src), pin) == pin
    with pytest.raises(ValueError):
        check.publish(tmp_path, dict(result, intents=0), pin)


def test_reference_isolation_and_clock(monkeypatch):
    x = run(*fixture(monkeypatch))
    y = run(*fixture(monkeypatch, poison=True))
    assert x["groups"] == y["groups"] and x["liquidity"] == y["liquidity"]
    for lag, cls in [(2, "early"), (6, "possible"), (7, "late"), (0, "invalid")]:
        z = run(*fixture(monkeypatch, lag=lag, lock=True))
        (row,) = [c for k, c in z["groups"].items() if cls in k and k.endswith("/3m")]
        assert row["exit_lock_or_invalid"] and row["missing_exit_bbo"] and "proxy_net_bp" not in row
        assert z["intents"] == 2 and not z["eligible"]


def test_frozen_keys_and_missing(monkeypatch):
    m, s = fixture(monkeypatch)
    pin = hz.fingerprint(m)
    m["intents"][0]["side"] = "buy"
    with pytest.raises(ValueError):
        run(m, s, pin)
    with pytest.raises(ValueError):
        run(dict(m, intents=m["intents"] * 2), s)
    with pytest.raises(ValueError):
        run(dict(m, day="2025-10-01"), s)
    assert all(c["missing_key"] == 1 for c in run(dict(m, panel=None), s)["groups"].values())
    assert not s.reads
    with pytest.raises(ValueError, match="producer"):
        run(dict(m, panel=dict(m["panel"], identity="other")), s)
    with pytest.raises(ValueError, match="mixed"):
        run(m, Source([DAY, "2024-09-26"]))


def test_schedule_and_aliases():
    g = check.schedule()
    assert [g["counts"][h]["shortened"] for h in hz.H] == [0, 0, 2, 3, 4, 0]
    assert g["slots"]["11:20"]["15m"]["exit_ns"] == 785 * hz.M
    assert g["slots"]["14:50"]["60m"]["trading_minutes"] == 6
    assert len(g["recovery_pairs"]) == 7
    assert len(g["slots"]["14:50"]["session_end"]["aliases"]) == 3


def test_amount_is_not_replenishment():
    # Equal end depth in two histories: repricing alone vs actual added shares.
    assert 101 * 100 == 100 * (100 + 1)
    # Same start and finish and traded quantity; different gross additions and cancellations.
    assert 100 - 50 + 60 - 10 == 100 - 50 + 50 == 100
    # The producer holds only max(E,R) on entry. Same stored value, opposite clock verdicts.
    good, bad = (D + 3 * hz.S, D + 4 * hz.S), (D + 4 * hz.S, D + 3 * hz.S)
    assert max(good) == max(bad) and good[0] < good[1] and bad[0] > bad[1]


def test_liquidity_cells():
    i = {"code": "000001", "decision_at_ns": D, "shock": True}
    start = {"snap_flow_signed_15s": 0.4, "pre_d10_ask_rmb": 100}
    for flow, prefix in ((0.2, "decay"), (0.5, "sustain")):
        for depth, suffix in ((101, "rise"), (99, "flat_or_down")):
            later = {"snap_flow_signed_15s": flow, "pre_d10_ask_rmb": depth}
            assert hz._liquidity(i, start, {("000001", D + 15 * hz.M): later}) == prefix + "_" + suffix
    assert hz._liquidity(dict(i, shock=None), start, {}) == "unmarked"
    assert hz._liquidity(i, start, {}) == "missing"


def test_three_day_grid(monkeypatch):
    dates = ["2024-07-09", "2024-08-30", DAY]
    monkeypatch.setattr(hz, "CALENDAR", sha256(("\n".join(dates) + "\n").encode()).hexdigest())
    missing = dict.fromkeys(dates, 0)
    for day in dates:
        for venue, codes in (("XSHE", ["000001", "300001"]), ("XSHG", ["600000", "688001"])):
            src = Source([day])
            rc = {
                "identity": "x",
                "input_sha256": "y",
                "binary_sha256": "z",
                "market": venue,
                "date": day,
            }
            data = np.zeros(len(hz.GRID) * 2, dtype=schema.PANEL_V4_ROW_DTYPE)
            intents = []
            for n, row in enumerate(data):
                k, j = divmod(n, 2)
                d = hz.GRID[k]
                row["decision_at_ns"], row["slot_id"], row["code_idx"] = d, k, j
                row["max_feature_available_at_ns"] = d - 1
                row["market_board"] = hz.board(codes[j], venue)
                row["entry_next_snap_avail_ns"] = d + 4 * hz.S
                intents.append(
                    {
                        "id": str(n),
                        "code": codes[j],
                        "decision_at_ns": d,
                        "shock": True,
                        "side": "sell" if k % 2 else "buy",
                    }
                )
            t = schema.binary_to_panel_v4_table(
                day, codes, data.tobytes(), metadata={"t0fp_" + k: v for k, v in rc.items()}
            )
            buf = pa.BufferOutputStream()
            pq.write_table(t, buf)
            raw = src.objects["snap-v4"] = buf.getvalue().to_pybytes()
            rc.update(parquet_sha256=sha256(raw).hexdigest(), parquet_bytes=len(raw), panel_rows=len(t))
            m = {
                "day": day,
                "market": venue,
                "producer": hz.PRODUCER,
                "panel": rc,
                "intents": intents,
                "five_reference": None,
            }
            res = hz.reduce_day(
                day,
                venue,
                m,
                hz.fingerprint(m),
                lambda k, d, src=src: read_day(src, k, d),
                calendar=dates,
            )
            assert len(res["groups"]) == 180 and sum(start == 0 for start, _ in src.reads) == 1
            missing[day] += sum(g["missing_entry_bbo"] for g in res["groups"].values())
    assert list(missing.values()) == [360] * 3
