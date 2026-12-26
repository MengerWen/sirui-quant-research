"""Synthetic intent allocation and immutable checkpoint controls."""
from types import SimpleNamespace as NS

import pytest

from research.t0_index_alpha.exec import relay_evidence as e


def test_allocation_before_schedule(tmp_path):
    i = NS(code="000001", exchange="XSHE", side="sell", limit=12.34,
           ns=47000*e.S+321000000, exit_ns=48000*e.S)
    rows = [(i, 1000, 1400)]
    arms = [{i.code: (100, 20000)}, {i.code: (800, 160000)}]
    orders = e.changed(rows, arms)
    assert orders[0]["quantities"] == [100, 800] and orders[0]["limit"] == 1234
    path = tmp_path/"frozen.json"
    pin = e.publish(path, dict(orders=orders))
    trace = {i.code: dict(tag="15m", planned=i.exit_ns+1, checkpoints=1)}
    audit = e.classify(e.checked(path, pin), trace)
    assert audit["entry_subsecond_decision"] == audit["changed_schedule"] == 1
    assert audit["partial_before"] == audit["partial_after"] == audit["XSHE"] == 1
    assert audit["added_sell"] == 700
    trace[i.code]["planned"] = i.exit_ns
    assert e.classify(e.checked(path, pin), trace)["scheduled_whole_second"] == 1
    assert e.digest(path) == pin
    with pytest.raises(FileExistsError):
        e.publish(path, {})
    assert e.checked(path, pin)["orders"] == orders
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="checksum"):
        e.checked(path, pin)
    with pytest.raises(ValueError, match="displacement"):
        e.changed(rows, arms[::-1])
    with pytest.raises(ValueError, match="keys"):
        e.changed(rows+rows, arms)


def test_am_and_auction_boundary():
    assert e.gate_reason(46800*e.S) == "whole_second"
    assert e.gate_reason(46799*e.S) == "session_boundary"
    assert e.gate_reason(53814*e.S) == "session_boundary"
    assert e.gate_reason(53814*e.S-1) == "subsecond_decision"


def test_config_checked_before_decode(tmp_path):
    base = tmp_path/"checkpoints"
    base.mkdir()
    for name in ["wenjie_w4_phase_a_readiness_receipt.json", "real_warmup117d_w4_capital_curves.json"]:
        (tmp_path/name).write_bytes(b"{}")
    path = base/"step4b_xshe_signals_bundle_manifest.json"
    e.publish(path, {"config_sha256": "foreign"})
    source = NS(BASE=base, PINS={"xshe": [e.digest(path)]})
    with pytest.raises(ValueError, match="development bounds"):
        e.verify_source(source)


def test_full_size_depth_and_exit():
    from research.t0_index_alpha.exec.relay_probe import scenario
    d = 47000*e.S
    i = dict(side="buy", ns=d, exit_ns=d+3600*e.S)
    order = dict(idea=i, quantities=[100, 400], funding_fen=[100010, 400040], limit=1000, up=1100)
    books = dict(entry=dict(reason="ok", ask=[[999, 100], [1000, 150], [1001, 500]], r=d+4*e.S),
                 scheduled=dict(reason="ok", bid=[[1002, 170]], r=i["exit_ns"]+6*e.S))
    a, b = [scenario(order, books, 900, lambda n: n//100*100, k) for k in range(2)]
    assert a["opened"] == a["conditional_closed"] == 100
    assert b["opened"]-a["opened"] == 150
    assert b["entry_fee_1e7"] == 249900*9 and b["exit_fee_1e7"] == 170*1002*59
    assert b["open_remaining_known"] == 80 and b["lot_residual"] == 50
    del books["scheduled"]
    assert scenario(order, books, 900, int, 1)["exit_unknown"] == 250
    i["side"] = "sell"
    books["entry"]["bid"] = [[1000, 150]]
    assert scenario(order, books, 900, int, 1)["repurchase_reserve_1e7"] == 150*1100*100009
    assert scenario(order, {}, 900, int, 1)["entry_unknown"] == 400


def test_signed_windows_and_single_dispatch(tmp_path):
    from research.t0_index_alpha.exec.relay_probe import eligible, once
    d = 47000*e.S
    i = dict(side="buy", exchange="XSHG", code="600001", ns=d, exit_ns=d+3600*e.S)
    t = dict(tag="60m", planned=i["exit_ns"])
    assert list(eligible(dict(idea=i), t)) == [("entry", d), ("scheduled", i["exit_ns"])]
    i["exit_ns"] -= e.S
    assert list(eligible(dict(idea=i), t)) == [("entry", d)]
    i["ns"] += 1
    assert not list(eligible(dict(idea=i), t))
    path = tmp_path/"page.raw"
    with pytest.raises(ZeroDivisionError):
        once(path, lambda: 1/0)
    with pytest.raises(FileExistsError):
        once(path, lambda: pytest.fail("repeated fetch"))
    assert not path.exists()
