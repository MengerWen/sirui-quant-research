"""Windows runner checks for the offline native CLI built on WSL ext4."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import subprocess

import pytest


@pytest.fixture(scope="module")
def native_cli():
    build = os.environ.get("SSE_STAGE2_WSL_BUILD")
    fixtures = os.environ.get("SSE_STAGE2_WINDOWS_FIXTURES")
    distro = os.environ.get("SSE_STAGE2_WSL_DISTRO")
    if os.name != "nt" or not (build and fixtures and distro):
        pytest.skip("requires the Windows runner and local Stage 2 WSL build and fixtures")
    arrow = pytest.importorskip("pyarrow")
    command = [
        "wsl.exe", "-d", distro, "--exec", "/usr/bin/env", "PATH=", "OPENBLAS_NUM_THREADS=1",
        f"{build}/sse340_page_probe",
    ]

    def call(mode, *args, input_bytes=b"", success=True):
        result = subprocess.run(
            [*command, mode, *args], input=input_bytes, capture_output=True,
            timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert (result.returncode == 0) == success, result.stderr.decode(errors="replace")
        return result.stdout if success else result.stderr

    def unpack(payload):
        return {
            row["section"]: arrow.ipc.open_stream(row["ipc"]).read_all()
            for row in arrow.ipc.open_stream(payload).read_all().to_pylist()
        }

    return call, unpack, Path(fixtures)


def test_native_probe_dry_run(native_cli):
    call, _, _ = native_cli
    assert b"sse-stage2-native-probes-v1" in call("opening-native-probes-v1", "--dry-run")


def test_native_probe_arrow_stock_and_atoms(native_cli):
    call, unpack, fixtures = native_cli
    stock = (fixtures / "600520.shpages").read_bytes()
    packet = unpack(call("opening-native-probes-v1", "1000", input_bytes=stock))
    meta, = packet["stage2_native_meta_v1"].to_pylist()
    assert (meta["version"], meta["code"], meta["rule"], meta["continuous_phase_proven"]) == (
        "sse-stage2-native-probes-v1", "600520", "2023", 1,
    )
    atoms = packet["stage2_p3a_atoms_v1"].to_pylist()
    assert (atoms[0]["order_id"], atoms[0]["visible_quantity"], atoms[0]["has_visible_add"]) == (20, 100, 0)
    pools = {(row["pool"], row["side"]): row["orders"] for row in packet["stage2_p3a_stock_v1"].to_pylist()}
    assert 0 < pools["pure_t", "buy"] < pools["all_active", "buy"]
    for row in packet["stage2_cancel_follow_v1"].to_pylist():
        assert row["risk_count"] == row["mature_count"] + row["right_censored_count"]
    assert packet["stage2_cage_stock_v1"].num_rows == 30


def test_native_probe_clock_and_close_contract(native_cli):
    call, unpack, fixtures = native_cli
    stock = (fixtures / "600000.shpages").read_bytes()
    assert b"previous close must be an integer" in call(
        "opening-native-probes-v1", "10.25", input_bytes=stock, success=False,
    )
    end = 22
    for _ in range(3):
        end += 8 + struct.unpack_from("<q", stock, end)[0]
    unclocked = stock[:end]
    assert call("opening-native-probes-v1", input_bytes=unclocked, success=False)
    fixture_packet = unpack(call("contract-native-probes-v1", input_bytes=unclocked))
    assert fixture_packet["stage2_p3a_atoms_v1"].num_rows > 0
    assert fixture_packet["stage2_cage_stock_v1"].num_rows == 0


@pytest.mark.parametrize(("code", "rule"), [("688001", "2023"), ("688002", "2026-07-06")])
def test_native_probe_star_rule_change(native_cli, code, rule):
    call, unpack, fixtures = native_cli
    stock = (fixtures / f"{code}.shpages").read_bytes()
    packet = unpack(call("opening-native-probes-v1", input_bytes=stock))
    assert packet["stage2_native_meta_v1"]["rule"][0].as_py() == rule
    cage = packet["stage2_cage_stock_v1"].to_pylist()
    percent_buy_at_bound = next(
        row for row in cage
        if (row["side"], row["binding_term"], row["k_ticks"]) == ("buy", "percent", 0)
    )
    assert percent_buy_at_bound["near"] == percent_buy_at_bound["eligible"] == 1
