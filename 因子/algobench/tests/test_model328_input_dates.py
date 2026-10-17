from types import SimpleNamespace

import pandas as pd
import pytest

import probe_model328_input_dates as probe


@pytest.mark.parametrize("stamp", ["2026-01-15 09:30:00", None])
def test_probe_reproduces_the_real_phase_date_rejection_before_computation(monkeypatch, stamp):
    import algobench.cancel_phase_panel as phase
    monkeypatch.setattr(phase, "canonicalize_phase_events", lambda *a, **k: pytest.fail("不应进入因子计算"))
    frames = {table:pd.DataFrame(dict(code=["002400"], data_time=[stamp])) for table in probe.TABLES}
    result = probe.summarize_dates(SimpleNamespace(date="2026-01-16", code="002400", **frames))
    assert result["phase_date_rejection_reproduced"]
    assert result["invalid_or_other_date_rows"] == 3
    assert all(row["rows"] == 1 for row in result["tables"].values())


def test_probe_accepts_same_day_preopen_context_without_running_factors(monkeypatch):
    monkeypatch.setattr(probe, "compute_cancel_phase_directions_stock_day", lambda *a, **k: pytest.fail("不应计算因子"))
    frames = {table:pd.DataFrame(dict(code=["002400"], data_time=["2026-01-16 09:15:00"])) for table in probe.TABLES}
    result = probe.summarize_dates(SimpleNamespace(date="2026-01-16", code="002400", **frames))
    assert not result["phase_date_rejection_reproduced"]
    assert result["invalid_or_other_date_rows"] == 0
    assert all(row["dates"] == {"2026-01-16": 1} for row in result["tables"].values())


@pytest.mark.parametrize("stamp,expected", [("2026-01-16 09:15:00", True), ("2026-01-15 09:15:00", False)])
def test_full_phase_guard_replay_stops_before_factor_computation_and_restores_hook(stamp, expected):
    from algobench import cancel_phase_panel as phase
    original = phase.canonicalize_phase_events
    events = pd.DataFrame(dict(code=["002400"], ts=pd.to_datetime([stamp])))
    assert probe.phase_scope_check(events, day="2026-01-16", code="002400") is expected
    assert phase.canonicalize_phase_events is original
