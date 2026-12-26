"""Synthetic, single-day archive, attribution and separation checks."""
from hashlib import sha256

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_index_alpha.exec import frame_coverage as f
from research.t0_index_alpha.exec.test_close_audit import sample
from research.t0_index_alpha.exec.test_gate import Source
from research.t0_track_b import panel_v4_schema as schema


def test_order_identity_and_price_proxy():
    day, acct, pre, post, carry = sample()
    _, tickets = f.prev.account(day, acct, pre, post, carry)
    orders = {k: tickets for k in f.prev.NAMES}
    signed = dict(order_sha=f.fingerprint(orders), union=f.prev.merge(orders))
    body = dict(accounts={k: acct for k in f.prev.NAMES})
    scenario = f.terms(day, body, signed)
    book = post[f.D, "000001"]
    book["asks"] = [[1003, 100]]
    priced = f.proxy(scenario["board_T"], {"000001": book})
    assert priced["priced_shares"] == 400 and priced["cancelled"] == 100
    assert priced["ask_gap_fen"] == priced["spread_fen"]+priced["sweep_fen"] == 600
    assert priced["gap_less_fee_1e7"] == 600*99941
    book["asks"] = [[0, 0]]
    assert f.proxy(scenario["venue_T"], {"000001": book})["unpriced"] == 1
    acct["orders"][-1]["qty"] += 100
    with pytest.raises(ValueError, match="terms"):
        f.terms(day, body, signed)


def test_archive_clock_is_not_a_second_book(tmp_path):
    day, code = f.prev.DAYS[0], "000001"
    source, rows = Source([day]), {}
    for family, dtype, make in [
        (f.SNAP, schema.PANEL_V4_ROW_DTYPE, schema.binary_to_panel_v4_table),
        (f.L2, schema.L2_V3_ROW_DTYPE, schema.binary_to_l2_v3_table),
    ]:
        rc = dict(identity="a", input_sha256="b", binary_sha256="c", market="XSHE", date=day)
        arr = np.zeros(1, dtype=dtype)
        arr["decision_at_ns"] = f.D
        arr[f.CLOCK[family]] = f.D-1
        if family == f.SNAP:
            arr[f.AVAIL] = f.A+1
            arr[f.ASK], arr[f.BID], arr[f.AD], arr[f.BD] = 10.03, 10.02, 10.03, 30.06
        table = make(day, [code], arr.tobytes(), metadata={"t0fp_"+k: v for k, v in rc.items()})
        buf = pa.BufferOutputStream()
        pq.write_table(table, buf)
        raw = source.objects[family] = buf.getvalue().to_pybytes()
        rc.update(parquet_sha256=sha256(raw).hexdigest(), parquet_bytes=len(raw),
                  panel_rows=1, cutoff_l2_rows=1)
        key = f.key_for(day, "XSHE", family)
        rows[family], _, _ = f.extract(source, day, family, [code], key, rc)
        with pytest.raises(ValueError, match="producer"):
            f.extract(source, day, family, [code], key, dict(rc, identity="foreign"))
    x, y = rows[f.SNAP], rows[f.L2]
    books = {code: dict(asks=[[1003, 1]], bids=[[1002, 3]], received_ns=f.A+1)}
    stats = f.classify(x, y, books)
    assert stats["same_max_as_receipt"] == stats["best_with_amount"] == stats["same_best"] == 1
    assert stats["strict_unresolved"] == stats["passive_unresolved"] == 1
    assert stats["same_max_best_and_d10_f32"] == 1
    x[0][f.AVAIL] += 1
    other = f.classify(x, y, books)
    assert other["other_max_in_window"] == 1 and other["new_ladders"] == 0
    assert f.classify([], [], books)["missing_decision"] == 1
    with pytest.raises(ValueError, match="duplicate"):
        f.classify(x+x, y, books)
    with pytest.raises(ValueError, match="alignment"):
        f.classify(x, [], books)
    pin = f.prev.publish(tmp_path, stats)
    assert f.prev.publish(tmp_path, stats, pin) == pin
    with pytest.raises(ValueError, match="reentry"):
        f.prev.publish(tmp_path, other, pin)


def test_foreign_day_rejected_before_payload():
    with pytest.raises(ValueError, match="partition"):
        f.load_receipt("2024-09-24", f.L2)
    s = Source(f.prev.DAYS[:2])
    with pytest.raises(ValueError, match="mixed day"):
        f.extract(s, f.prev.DAYS[0], f.L2, ["000001"], f.key_for(f.prev.DAYS[0], "XSHE", f.L2), {})
    assert all(start > 0 for start, end in s.reads)
