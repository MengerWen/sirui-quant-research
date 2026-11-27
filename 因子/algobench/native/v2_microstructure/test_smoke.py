"""Windows pytest bridge for the already-built native CLI."""

import json
import os
import subprocess

import pytest


@pytest.fixture(scope="module")
def cli():
    binary = os.environ.get("STAGE2C_PROBE")
    if not binary:
        pytest.skip("set STAGE2C_PROBE to a built executable")
    distro = os.environ.get("STAGE2C_WSL_DISTRO")
    command = ["wsl.exe", "-d", distro, "--", binary] if distro else [binary]

    def run(*args, tape=None):
        return subprocess.run(
            [*command, *args], input=tape, text=True, encoding="utf-8",
            capture_output=True, timeout=30, check=False,
        )

    return run


@pytest.mark.parametrize("market,resting", [("sse", "S"), ("szse", "B")])
def test_standardized_tape_matches_demo(cli, market, resting):
    def ranks(prices, shares):
        best, far = prices
        qty, far_qty = shares
        levels = [(best, qty), (far, far_qty)] if qty else [(far, far_qty)]
        active = [f"{price}:{quantity}" for price, quantity in levels if quantity]
        if market == "sse":
            return f"99:200 {','.join(active)}"
        mirrored = [f"{200 - price}:{quantity}" for price, quantity in levels if quantity]
        return f"{','.join(mirrored)} 101:200"

    prices = (101, 103)
    rows = [f"START 34200000 {ranks(prices, (100, 100))}"]
    for kind, time, seq, id_, price, qty, pre_depth, depth in (
        ("T", 1, 1, 10, 101, 100, 100, (0, 100)),
        ("A", 501, 2, 11, 101, 60, 0, (60, 100)),
        ("T", 1501, 3, 11, 101, 60, 60, (0, 100)),
        ("A", 30000, 4, 12, 103, 50, 0, (0, 150)),
        ("T", 59900, 5, 12, 103, 10, 150, (0, 140)),
    ):
        normalized_price = price if market == "sse" else 200 - price
        rows.append(f"{kind} {34200000 + time} {seq} {resting} {id_} {normalized_price} {qty} {pre_depth} {ranks(prices, depth)}")
    rows.append("STOP 34260000")
    replay = cli("--replay", market, "-", tape="\n".join(rows) + "\n")
    summary_only = cli("--replay", market, "-", "--summary-only", tape="\n".join(rows) + "\n")
    demo = cli("--demo", market)
    assert replay.returncode == demo.returncode == summary_only.returncode == 0, (
        replay.stderr, demo.stderr, summary_only.stderr,
    )
    assert replay.stdout == demo.stdout
    data = [json.loads(line) for line in replay.stdout.splitlines()]
    summary = data[-1]
    assert json.loads(summary_only.stdout) == summary
    assert summary["type"] == "summary"
    assert (summary["events"], summary["cohorts"], summary["buckets"], summary["exits"]) == (5, 3, 12, 1)
    exit_ = next(row for row in data if row["type"] == "exit")
    signal = exit_["buy" if resting == "S" else "sell"]
    assert (signal["a_mid2"], signal["b"], signal["interaction"], signal["retention"]) == (-4, 0.4, 1.6, 1.0)
    assert any(row["type"] == "bucket" and row["censor"] == "cutoff" and row["recovery"] is None for row in data)


def test_rejects_bad_causal_order(cli):
    replay = cli("--replay", "sse", "-", tape="""START 34200000 99:10 101:10
Q 34200001 4 - 0 0 0 0 99:10 101:10
Q 34200001 3 - 0 0 0 0 99:10 101:10
STOP 34200002
""")
    assert replay.returncode == 1
    assert "line 3" in replay.stderr and "causal order" in replay.stderr
    assert '"type":"summary"' not in replay.stdout


def test_zero_trades_and_explicit_cutoff(cli):
    replay = cli("--replay", "szse", "-", tape="START 34200000 99:10 -\nSTOP 34260000\n")
    assert replay.returncode == 0, replay.stderr
    exit_, summary = [json.loads(line) for line in replay.stdout.splitlines()]
    assert summary["cohorts"] == summary["buckets"] == summary["events"] == 0
    assert exit_["sell"]["a_mid2"] == 0 and exit_["sell"]["control"] is True
    assert exit_["buy"]["b"] is None and exit_["buy"]["control"] is None
