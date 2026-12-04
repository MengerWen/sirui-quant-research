"""Exercise the opt-in C++ probe on WSL from the isolated Windows test runner."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import os
import struct
import subprocess

import pyarrow as pa
import pytest


SECOND = 10**9
OPEN = 9 * 3600 + 30 * 60
CUT = OPEN + 300
IDENTITY = [("seq", pa.int64()), ("channel_no", pa.int32()), ("qty", pa.int64())]
TIMESTAMP = ("data_time", pa.timestamp("ns"))
SCHEMAS = [
    pa.schema(IDENTITY + [("price", pa.float64()), TIMESTAMP, ("side", pa.string()),
                          ("order_id", pa.int64()), ("ord_type", pa.string())]),
    pa.schema(IDENTITY + [("price", pa.float64()), TIMESTAMP, ("bid_id", pa.int64()), ("ask_id", pa.int64())]),
    pa.schema(IDENTITY + [TIMESTAMP, ("order_id", pa.int64())]),
]


@pytest.fixture(scope="module")
def run_probe():
    probe = os.environ.get("SZSE344_STAGE2B_PROBE")
    if not probe:
        pytest.skip("set SZSE344_STAGE2B_PROBE to the compiled WSL page probe")
    distro = os.environ.get("SZSE344_STAGE2B_DISTRO", "SiruiGuardA3Systemd")

    def run(payload, *, check=True):
        result = subprocess.run(
            ["wsl.exe", "-d", distro, "--", "/usr/bin/env", "-i", "PATH=/nonexistent",
             probe, "native-rule-probes", str(CUT), "1000", "300"],
            input=payload, capture_output=True, timeout=90,
        )
        if check:
            assert result.returncode == 0, result.stderr.decode(errors="replace")
        return result

    return run


def envelope(trade_date, code, *, right_edge=True, unknown=False):
    day = (trade_date - date(1970, 1, 1)).days * 24 * 3600 * SECOND

    def row(seq, offset, qty, **columns):
        return dict(seq=seq, channel_no=201, qty=qty, data_time=day + offset * SECOND, **columns)

    def order(seq, offset, side, cents, qty=100, kind="L"):
        return row(seq, offset, qty, price=cents / 100, order_id=seq, side=side, ord_type=kind)

    orders = [
        order(1, OPEN - 60, "B", 990), order(2, OPEN - 60, "S", 1000),
        order(3, OPEN - 60, "S", 1003), order(4, OPEN - 60, "S", 1025),
        order(5, OPEN + 2, "B", 1020, 200),
        order(8, OPEN + 3, "B", 1015, kind="?" if unknown else "L"),
    ]
    if right_edge:
        orders.append(order(9, CUT, "B", 1026))
    trades = [
        row(6, OPEN + 2, 100, price=10.00, bid_id=5, ask_id=2),
        row(7, OPEN + 2, 100, price=10.03, bid_id=5, ask_id=3),
    ]
    payload = bytearray(b"SZPAGES3" + code.encode("ascii") + struct.pack("<q", day))
    for schema, rows in zip(SCHEMAS, (orders, trades, ()), strict=True):
        buffer = pa.BufferOutputStream()
        with pa.ipc.new_stream(buffer, schema) as writer:
            writer.write_table(pa.Table.from_pylist(list(rows), schema=schema))
        table = buffer.getvalue().to_pybytes()
        payload.extend(struct.pack("<q", len(table)))
        payload.extend(table)
    return payload


@pytest.mark.parametrize(("trade_date", "code", "edition", "board"), [
    (date(2026, 7, 3), "000001", b"2023", b"main"),
    (date(2026, 7, 6), "300001", b"2026", b"chinext"),
])
def test_arrow_entry_point_and_rules_edition(run_probe, trade_date, code, edition, board):
    resp = run_probe(envelope(trade_date, code)).stdout
    table = pa.ipc.open_stream(resp).read_all()
    assert table.schema.metadata[b"rules_edition"] == edition
    assert table.schema.metadata[b"board"] == board
    assert table.schema.metadata[b"schema_version"] == b"szse-native-rule-probes-v1"
    rows = {(row["side"], row["cage_binding"]): row for row in table.to_pylist()}
    assert len(rows) == 8
    buy = rows["buy", "all"]
    assert buy["original_limit_orders"] == buy["sweep_eligible_orders"] == 2
    assert buy["sweep_exposed_orders"] == buy["sweep_zero_fill_orders"] == 1
    assert buy["sweep_exposed_share"] == 0.5
    assert buy["sweep_amount_weighted_ticks"] == pytest.approx((2040 * 20 - 1015 * 10) / 3055)
    assert buy["sweep_mean_visible_levels"] == buy["sweep_mean_actual_levels"] == 1.0
    assert buy["sweep_mean_gap_levels"] == 0.0
    assert buy["cage_visible_time_coverage"] == 1.0
    assert buy["cage_outside_visible_share"] == pytest.approx((2 / 300) / 3)
    assert buy["cage_reference_blocked_share"] == pytest.approx((2 / 300) / 3)
    assert rows["buy", "proportion"]["cage_cluster_share_0_to_0"] == 0.5
    assert rows["buy", "ten_ticks"]["cage_cluster_share_0_to_0"] is None
    assert rows["sell", "all"]["sweep_exposed_share"] is None


def test_cut_is_exclusive_and_concurrency_is_byte_identical(run_probe):
    day = date(2026, 7, 6)
    without_edge = run_probe(envelope(day, "300001", right_edge=False)).stdout
    with ThreadPoolExecutor(max_workers=4) as workers:
        responses = workers.map(run_probe, [envelope(day, "300001")] * 4)
    assert all(response.stdout == without_edge for response in responses)


def test_uncertified_raw_type_cannot_enter_the_probe(run_probe):
    result = run_probe(envelope(date(2026, 7, 6), "300001", unknown=True), check=False)
    assert result.returncode == 1
    assert b"unknown SZSE order type" in result.stderr
    assert result.stdout == b""
