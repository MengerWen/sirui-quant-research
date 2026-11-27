import json
import os
import struct
import subprocess

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.formal_sse_depth import score_public_depth
from algobench.sse_reconstruction import reconstruct_sse_orders
from test_sse_reconstruction import event


def exact_l1(side="B"):
    rows = [
        event(1, "order", "09:29:58", order_id=1, side="S", qty=25, price_tick=100000),
        event(2, "cancel", "09:29:59.500", order_id=1, side="S", qty=25),
    ]
    for i, (add, trade, qty) in enumerate([
        ("09:29:59.600", "09:30:00.200", 100),
        ("09:30:00.300", "09:30:00.400", 200),
        ("09:30:00.600", "09:31:02.000", 300),
    ], start=2):
        rows.extend([
            event(2*i-1, "order", add, order_id=i, side="S", qty=qty, price_tick=100000),
            event(2*i, "trade", trade, bid_id=i+10, ask_id=i, side="B", qty=qty, price_tick=100000),
        ])
    if side == "S":
        for row in rows:
            row["side"] = {"B": "S", "S": "B"}[row["side"]]
            row["bid_id"], row["ask_id"] = row["ask_id"], row["bid_id"]
    return pd.DataFrame(rows)


def two_levels():
    return pd.DataFrame([
        event(1, "order", "09:29:58", order_id=1, side="S", qty=100, price_tick=100000),
        event(2, "order", "09:29:58", order_id=2, side="S", qty=200, price_tick=100100),
        event(3, "trade", bid_id=10, ask_id=1, side="B", qty=100, price_tick=100000),
        event(4, "trade", bid_id=10, ask_id=2, side="B", qty=200, price_tick=100100),
        event(5, "order", "09:30:01", order_id=3, side="S", qty=100, price_tick=100100),
        event(6, "trade", "09:30:02", bid_id=11, ask_id=3, side="B", qty=20, price_tick=100100),
    ])


def test_public_quantity_counts_two_levels_and_non_exhausted_pure_orders():
    replay = reconstruct_sse_orders(two_levels(), window_spec=WINDOW, accelerated=False)
    values, audit = score_public_depth(replay, depth_mode="public_qv")
    assert values["dm09_two_level_buy"] == 1 / 3
    assert audit["pure_t_exhausted_orders"] == 1
    assert audit["pure_t_exhausted_rate"] == 0.5


@pytest.mark.parametrize("side,direction", [("B", "buy"), ("S", "sell")])
def test_exact_l1_public_quantity(side, direction):
    replay = reconstruct_sse_orders(exact_l1(side), window_spec=WINDOW, accelerated=False)
    strict, _ = score_public_depth(replay)
    assert all(np.isnan(value) for name, value in strict.items() if name.endswith(f"_{direction}"))
    values, audit = score_public_depth(replay, depth_mode="public_qv")
    for name in ("dm01_exact", "dm02_confirmed", "dm07_fresh_match", "dm08_adaptive_repeat",
                 "dm11_recent", "dm12_persistent"):
        assert values[f"{name}_{direction}"] > 0, name
    assert np.isnan(values[f"dm03_price_room_{direction}"])
    assert np.isnan(values[f"dm04_price_cap_{direction}"])
    assert audit["pure_t_exhausted_orders"] == 3
    assert audit["pure_t_exhausted_rate"] == 1


@pytest.mark.parametrize("side", ["B", "S"])
def test_compact_ledger_and_materialized_python_are_bitwise_equal(side):
    from algobench.formal_sse_order_ledger_native import order_ledger_build

    if order_ledger_build() is None:
        pytest.skip("requires the native SSE order ledger build")
    source = exact_l1(side)
    scalar = reconstruct_sse_orders(source, window_spec=WINDOW, accelerated=False)
    compact = reconstruct_sse_orders(source, window_spec=WINDOW, compact_public_depth=True)
    assert compact.orders is None
    for mode in ("strict", "public_qv"):
        expected, reference_audit = score_public_depth(scalar, depth_mode=mode)
        actual, audit = score_public_depth(compact, depth_mode=mode)
        for name in expected:
            assert np.float64(expected[name]).view("uint64") == np.float64(actual[name]).view("uint64")
        pd.testing.assert_series_equal(pd.Series(audit), pd.Series(reference_audit), check_exact=True)


def test_public_quantity_preserves_lag_and_origin_gates():
    source = exact_l1().loc[lambda frame: frame.seq.isin([3, 4])].copy()
    source.loc[source.seq == 3, "ts"] = pd.Timestamp("2026-06-30 09:30:00.000")
    replay = reconstruct_sse_orders(source, window_spec=WINDOW, accelerated=False)
    values, _ = score_public_depth(replay, depth_mode="public_qv")
    assert values["dm01_exact_buy"] > 0
    assert np.isnan(values["dm07_fresh_match_buy"])

    delayed_add = event(5, "order", "09:30:00.201", order_id=12, side="B", qty=50, price_tick=100000)
    source = pd.concat([source, pd.DataFrame([delayed_add])], ignore_index=True)
    replay = reconstruct_sse_orders(source, window_spec=WINDOW, accelerated=False)
    values, audit = score_public_depth(replay, depth_mode="public_qv")
    assert not audit["population_observable"]
    assert all(np.isnan(value) for value in values.values())


def make_shpages(source, pa):
    """Build a synthetic SHPAGES1 stock packet with the certified fixture schema."""
    first = source.iloc[0]
    packet = bytearray(struct.pack("<8s6sq", b"SHPAGES1", first.code.encode(), first.ts.normalize().value))
    for kind in ("order", "trade", "cancel"):
        part = source.loc[source.etype == kind]
        columns = {
            "seq": pa.array(part.seq, type=pa.int64()),
            "channel_no": pa.array(part.channel_no, type=pa.int32()),
            "code": pa.array(part.code, type=pa.string()),
            "qty": pa.array(part.qty, type=pa.int64()),
            "data_time": pa.array(part.ts, type=pa.timestamp("ns")),
            "side": pa.array(part.side, type=pa.string()),
        }
        for name in (("bid_id", "ask_id") if kind == "trade" else ("order_id",)):
            columns[name] = pa.array(part[name], type=pa.int64())
        if kind != "cancel":
            columns["price"] = pa.array(part.price_tick / 10000, type=pa.float64())
        if kind == "order":
            columns["ord_type"] = pa.array(part.ord_type, type=pa.string())
        table = pa.table(columns)
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        ipc = sink.getvalue().to_pybytes()
        packet.extend(struct.pack("<q", len(ipc)))
        packet.extend(ipc)
    return packet


@pytest.mark.parametrize("fixture", ["exact_buy", "exact_sell", "two_levels"])
@pytest.mark.parametrize("depth_mode", ["strict", "public_qv"])
def test_wave14_page_matches_python_bits(fixture, depth_mode):
    probe = os.environ.get("SIRUI_SSE340_DEPTH_TEST_PROBE")
    if not probe:
        pytest.skip("set SIRUI_SSE340_DEPTH_TEST_PROBE to the probe argv as a JSON list")
    pa = pytest.importorskip("pyarrow")
    source = two_levels() if fixture == "two_levels" else exact_l1("B" if fixture == "exact_buy" else "S")
    replay = reconstruct_sse_orders(source, window_spec=WINDOW, accelerated=False)
    expected, audit = score_public_depth(replay, depth_mode=depth_mode)
    cpp_mode = "contract-public-qv" if depth_mode == "public_qv" else "contract"
    result = subprocess.run([*json.loads(probe), cpp_mode], input=make_shpages(source, pa),
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    packet = pa.ipc.open_stream(result.stdout).read_all().to_pydict()
    sections = {name: pa.ipc.open_stream(ipc).read_all()
                for name, ipc in zip(packet["section"], packet["ipc"])}
    table = sections["depth"]
    columns = [name for name in expected if not name.startswith(("dm03_", "dm04_"))]
    assert set(columns) == set(table.column_names)
    actual = np.array([table[name][0].as_py() for name in columns], dtype=np.float64)
    reference = np.array([expected[name] for name in columns])
    np.testing.assert_array_equal(actual.view(np.uint64), reference.view(np.uint64))
    if depth_mode == "public_qv":
        for key in ("pure_t_orders", "pure_t_exhausted_orders", "pure_t_exhausted_rate"):
            assert sections["audits"][key][0].as_py() == audit[key]
        fields = sections["audits"]
        side = "sell" if fixture == "exact_sell" else "buy"
        assert fields[f"public_aggressiveness_orders_{side}"][0].as_py() == audit["pure_t_orders"]
        if fixture == "two_levels":
            assert fields["public_aggressiveness_sweep_levels_ge2_orders_buy"][0].as_py() == 1
            assert fields["public_aggressiveness_trade_legs_sum_buy"][0].as_py() == 3
            assert fields["public_aggressiveness_depth_consumption_l1_l2_sum_buy"][0].as_py() == 1
