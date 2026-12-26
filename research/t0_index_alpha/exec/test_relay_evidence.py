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
