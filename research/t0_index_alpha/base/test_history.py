"""Counterexamples and a pinned historical vertical check, without any trading engine."""

import os

import pytest

from . import history as h


@pytest.fixture(scope="module")
def tables():
    if not os.environ.get("T0IA_DAILY"):
        pytest.skip("requires the accepted anonymous Dev exports")
    assert h.Path(os.environ["T0IA_DAILY"]) == h.ROOT
    return h.load()


def test_prior_nav_and_fixed_capital():
    # Both earn 1% on their own opening wealth. The larger path earns more yuan.
    first = h.rates(2 * h.CAP, 2.02 * h.CAP, 75, 3)
    second = h.rates(h.CAP, 1.01 * h.CAP, 75, 3)
    assert first["rel_net"] == second["rel_net"] == 25
    assert first["rel_ex"] == second["rel_ex"] == 22
    assert first["fixed_net"] - second["fixed_net"] == 100
    assert first["fixed_ex"] - second["fixed_ex"] == 97
    assert h.drawdown([-100, 200]) == pytest.approx(-100)


def test_calendar_and_pin(tables, tmp_path, monkeypatch):
    days = [row["date"] for row in tables["cashbridge"]]
    for bad in (
        days[1:],
        days[:-1] + ["2025-10-01"],
        days[:2] + days[1:-1],
        days[::-1],
    ):
        with pytest.raises(ValueError, match="calendar"):
            h.calendar(bad)
    monkeypatch.setattr(h, "ROOT", tmp_path)
    first = next(iter(h.FILES))
    (tmp_path / first).mkdir()
    (tmp_path / first / (first + "-daily.csv")).write_bytes(b"x" * h.SIZES[first])
    with pytest.raises(ValueError, match="fingerprint"):
        h.load()


def test_report_identities(tables):
    result = h.reconcile(tables)
    assert result["account_days"] == 4928
    arms = result["accounts"]
    assert arms["c3_on"]["no_entry_days"] == 2
    assert arms["base_c3"]["no_entry_days"] == 308
    assert arms["p5_c5"]["rel_ex"] == pytest.approx(-0.0762, abs=5e-5)
    pairs = result["pairs"]
    c = pairs["c3_on-c3_off"]
    assert c["zero_ex_days"] == 2
    assert sum(c[k] for k in h.PARTS[:-1]) == pytest.approx(c["rel_ex"])
    assert c["rel_ex"] == pytest.approx(0.6830, abs=5e-5)
    assert c["hac5_95"]["rel_ex"] == pytest.approx([0.4248, 0.9412], abs=5e-5)
    assert c["fixed_net"] == pytest.approx(
        (arms["c3_on"]["final_nav"] - arms["c3_off"]["final_nav"]) / 308 / 10000
    )
    assert len(c["monthly_ex"]) == 15 and min(c["monthly_ex"].values()) > 0
    assert c["rel_ex"] * 308 / 306 != pytest.approx(c["rel_ex"], abs=5e-5)
    for pair, raw, stress in [("E-eq2", 0.0936, 0.0686), ("F-E", 0.0782, -0.0079)]:
        assert pairs[pair]["rel_ex"] == pytest.approx(raw, abs=5e-5)
        assert pairs[pair]["stress_ex"] == pytest.approx(stress, abs=5e-5)


@pytest.mark.parametrize(
    "src,key",
    [
        ("cashbridge", "c3_off_prev_nav"),
        ("cashbridge", "c3_on_minus_off_cash_bp"),
        ("cashfive", "p5_c5_cost_yuan"),
        ("cashfive", "index2000_bp"),
        ("headfirst", "FE_ex1_0t_bp"),
        ("cashbridge", "c2_off_remaining_names"),
    ],
)
def test_corruption(tables, src, key):
    rows = list(tables[src])
    rows[117] = {**rows[117], key: float(rows[117][key]) + 1}
    with pytest.raises(ValueError, match="mismatch"):
        h.reconcile({**tables, src: rows})


def test_crash_and_repeat(tmp_path, monkeypatch):
    path = tmp_path / "evidence.json"

    def interrupt(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as m:
        m.setattr(os, "link", interrupt)
        with pytest.raises(OSError):
            h.emit({"days": 308}, path)
    assert not path.exists()
    digest = h.emit({"days": 308}, path)
    assert h.emit({"days": 308}, path) == digest
    with pytest.raises(ValueError, match="mismatch"):
        h.emit({"days": 306}, path)
    assert h.sha(path.read_bytes()) == digest
