"""Exercise the native W1 quote-window ledger through its command-line interface."""
import csv
import os
from pathlib import Path
import shutil
import struct
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "因子" / "algobench" / "native" / "intraday_ml" / "scale_ledger.cpp"
CODES = ("000001", "000002", "600001", "000003")
DATES = ("2026-06-29", "2026-06-30", "2026-07-01")


def linux_path(path):
    path = Path(path).resolve()
    return f"/mnt/{path.drive[0].lower()}/{path.as_posix()[3:]}"


@pytest.fixture(scope="session")
def native(tmp_path_factory):
    executable = os.environ.get("SIRUI_W1_LEDGER")
    distro = os.environ.get("SIRUI_W1_WSL_DISTRO")
    if distro:
        if os.name != "nt" or not executable:
            pytest.fail("WSL regression requires a Windows path to SIRUI_W1_LEDGER")
        return (["wsl.exe", "-d", distro, "--exec", linux_path(executable)], linux_path)
    if not executable:
        compiler = shutil.which("c++")
        if compiler is None:
            pytest.skip("Provide SIRUI_W1_LEDGER or a C++20 compiler on PATH")
        target = tmp_path_factory.mktemp("scale-native") / ("ledger.exe" if os.name == "nt" else "ledger")
        subprocess.run(
            [compiler, "-std=c++20", "-O2", "-pthread", str(SOURCE), "-o", str(target)],
            check=True, timeout=60,
        )
        executable = str(target)
    return ([executable], str)


def projection(day, activity, settlement):
    stocks = []
    for index in range(len(CODES)):
        member = (1. / 3.) if index != 3 else 0.
        market_high = float(index != 1)
        score = (11., 400., -22., 500.)[index]
        quote = [9.99, 10.01, 10., 0., 0., 0., 0., 0.]
        stock = [1., 10., 10., 10., 11., 9., 50_000_000., 0.,
                 1., member, member * market_high, market_high, 1., 12., 1.,
                 100_000_000., score, score]
        stock += quote * 3
        stock += [1.e9, 2., 2., 2., 9.8, 10.2, 9.8, 10.2, 9.8, 10.2]
        stocks.extend(stock)
    return (struct.pack("<10sII7d", day.encode(), len(CODES), 52,
                        settlement, 0., 200., .15, 0., 0., activity)
            + struct.pack("<4I", *range(len(CODES))) + struct.pack("<208d", *stocks))


def simulate(native, tmp_path, dates=DATES, *, amount=1.e9, closing=None,
             activity=None, settles=None, strict=True, input_error=None, bounds=(661, 690, 868, 897)):
    tmp_path.mkdir(parents=True, exist_ok=True)
    command, path = native
    projections = tmp_path / "projections"
    aligned = tmp_path / "aligned"
    projections.mkdir()
    aligned.mkdir()
    roster = tmp_path / "codes.txt"
    roster.write_text("\n".join(CODES))
    calendar = tmp_path / "calendar.txt"
    calendar.write_text("\n".join(dates))
    config = tmp_path / "config.txt"
    lines = []
    for label, hedge, reserve in (("spot", 0, 0.), ("im15", 1, .15), ("im25", 1, .25)):
        for channel in (0, 1):
            for arm, gate, passive in (("ungated", 0, 0), ("base", 0, 1), ("gated", 1, 0)):
                line = f"{label}_{channel}_{arm} 0 {channel} 0 {gate} {passive} .5 {hedge} 1 .1 0 0 0 0"
                lines.append(f"{line} {reserve}" if strict else line)
    config.write_text("\n".join(lines))
    for index, day in enumerate(dates):
        if day > "2026-10-30":
            continue
        settle = 5000. if settles is None else settles[index]
        turnover = 1.e9 if activity is None else activity[index]
        (projections / f"{day}.bin").write_bytes(projection(day, turnover, settle))
        aligned_close = amount if closing is None else closing
        (aligned / f"{day}.bin").write_bytes(
            struct.pack("<10sI4H4I16d", day.encode(), len(CODES), *bounds, *range(len(CODES)),
                        *((amount, 10.2, aligned_close, 10.2) * len(CODES)))
        )
    daily, periods = tmp_path / "daily.csv", tmp_path / "periods.csv"
    args = [*command, path(projections), path(calendar), path(config), path(daily), str(len(CODES)), "1"]
    if strict:
        args += ["--w1", path(roster), path(aligned), path(periods)]
    result = subprocess.run(args, timeout=30, text=True, capture_output=True)
    if input_error:
        assert result.returncode == 1
        assert input_error in result.stderr
        assert not daily.exists()
        return None
    assert result.returncode == 0, result.stderr
    with daily.open(newline="") as f:
        trades = {(row["account"], row["date"]): row for row in csv.DictReader(f)}
    if not strict:
        return trades, {}
    with periods.open(newline="") as f:
        stats = {(row["account"], row["period"]): row for row in csv.DictReader(f)}
    return trades, stats


def test_external_reserve_and_mark_to_market_leave_spot_cash_and_fills_invariant(native, tmp_path):
    trades, stats = simulate(native, tmp_path, settles=(5000., 5050., 4800.))
    for day in DATES:
        spot = trades["spot_0_ungated", day]
        for label in ("im15", "im25"):
            hedged = trades[f"{label}_0_ungated", day]
            for field in ("buy", "sell", "cash", "stock_value", "spot_nav"):
                assert float(hedged[field]) == pytest.approx(float(spot[field]))
            assert float(hedged["nav"]) == pytest.approx(float(hedged["spot_nav"]) + float(hedged["external_cash"]))
    for label, initial in (("spot", 0.), ("im15", 15.e6), ("im25", 25.e6)):
        period = stats[f"{label}_0_ungated", "all"]
        assert float(period["initial_spot_yuan"]) == 100.e6
        assert float(period["initial_external_yuan"]) == initial
    assert float(trades["im15_0_ungated", DATES[1]]["future_vm"]) < 0.
    assert float(trades["im15_0_ungated", DATES[1]]["margin"]) > 0.


def test_margin_shortfall_reduces_hedge_without_spot_topup(native, tmp_path):
    trades, stats = simulate(native, tmp_path, settles=(5000., 15000., 14000.))
    day = DATES[1]
    spot = trades["spot_0_ungated", day]
    baseline = trades["im15_0_ungated", day]
    assert float(baseline["external_cash"]) < 0.
    assert float(baseline["margin_shortfall"]) > 0.
    assert float(baseline["margin"]) == 0.
    assert float(baseline["cash"]) == float(spot["cash"])
    assert int(stats["im15_0_ungated", "all"]["margin_shortfall_days"]) > 0


def test_t0_limits_buys_to_old_shares_and_does_not_confuse_execution_residuals(native, tmp_path):
    trades, _ = simulate(native, tmp_path / "strict", amount=1000.)
    legacy, _ = simulate(native, tmp_path / "legacy", strict=False)
    first = trades["spot_0_ungated", DATES[0]]
    second = trades["spot_0_ungated", DATES[1]]
    assert float(first["buy"]) == 0.
    assert float(first["inventory_clipped_shares"]) > 0.
    assert float(legacy["spot_0_ungated", DATES[0]]["locked_block"]) > 0.
    assert 0. < float(second["buy"]) <= 2 * float(first["base_buy"]) / 3 + .01
    assert float(second["locked_block"]) == 0.
    assert float(second["exit_residual_shares"]) > 0.
    assert float(second["active_value"]) > 0.


def test_equal_weight_base_and_intersection_rank_each_venue(native, tmp_path):
    trades, periods = simulate(native, tmp_path)
    first = trades["spot_1_ungated", DATES[0]]
    second = trades["spot_1_ungated", DATES[1]]
    assert int(first["csi2000_members"]) == 3
    assert int(first["sse_members"]) == 1
    assert int(first["szse_candidates"]) == 1
    assert int(first["sse_candidates"]) == 1
    # Neither the illiquid CSI 2000 member nor the highest-score nonmember enters the T0 ranking.
    assert 49.9e6 <= float(first["base_buy"]) <= 50.1e6
    assert 33.2e6 <= float(second["buy"]) <= 33.4e6
    assert float(second["exit_residual_shares"]) == 0.
    assert int(periods["spot_1_ungated", "all"]["sse_score_days"]) == len(DATES)


def test_exit_uses_the_matching_thirty_minute_window_without_looking_ahead_to_buy(native, tmp_path):
    trades, _ = simulate(native, tmp_path, closing=0.)
    morning = trades["spot_0_ungated", DATES[1]]
    close = trades["spot_1_ungated", DATES[1]]
    assert float(morning["buy"]) == float(close["buy"]) > 0.
    assert float(morning["sell"]) > 0.
    assert float(close["sell"]) == 0.
    assert float(close["locked_block"]) == 0.
    assert float(close["exit_residual_shares"]) > 0.


def test_activity_gate_is_lagged_and_period_drawdown_uses_prior_nav(native, tmp_path):
    from datetime import date, timedelta

    dates = tuple((date(2026, 4, 21) + timedelta(days=index)).isoformat() for index in range(73))
    low = [1.e9 - 1.e7 * index for index in range(len(dates))]
    alternate = [*low[:-1], 1.e12]
    trades, periods = simulate(native, tmp_path / "low", dates, activity=low)
    changed, _ = simulate(native, tmp_path / "changed", dates, activity=alternate)
    name = "spot_0_gated"
    last, previous = dates[-1], dates[-2]
    assert float(trades[name, last]["gate_scale"]) == .25
    assert trades[name, last]["gate_scale"] == changed[name, last]["gate_scale"]
    assert float(trades[name, last]["wanted_buy"]) < float(trades["spot_0_ungated", last]["wanted_buy"])
    normal, tail = periods[name, "normal"], periods[name, "tail"]
    assert int(normal["days"]) == 71
    assert int(tail["days"]) == 2
    assert float(tail["first_day_nav_yuan"]) == pytest.approx(float(normal["final_nav_yuan"]))
    expected = min(float(trades[name, previous]["nav"]) / float(normal["final_nav_yuan"]) - 1.,
                   float(trades[name, last]["nav"]) / float(trades[name, previous]["nav"]) - 1.)
    assert float(tail["worst_day_bp"]) == pytest.approx(expected * 10_000.)


def test_rejects_november_calendar_before_reading_its_projection(native, tmp_path):
    simulate(native, tmp_path, ("2026-11-02",), input_error="Date scope: 2026-11-02")


def test_short_or_shifted_capacity_window_is_rejected(native, tmp_path):
    simulate(native, tmp_path, bounds=(661, 663, 896, 898),
             input_error="Aligned-window header differs")


def test_original_ledger_reference(native):
    command, _ = native
    result = subprocess.run([*command, "--self-test"], timeout=20, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert "IM rollover" in result.stdout
