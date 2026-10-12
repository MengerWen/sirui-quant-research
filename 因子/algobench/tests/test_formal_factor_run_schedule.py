import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from algobench.formal_factor_run_schedule import ordered_dates, apply_plan_priority, load_priority_dates


def test_complete_601_date_inventory_retains_priority_order():
    root = Path(__file__).resolve().parents[1]
    canonical = (root / "configs/open5m_calibration_dates_full_2024_2026q2_v1.txt").read_text(encoding="utf-8").splitlines()
    priority = ["2026-01-13", "2024-12-30"]
    order = ordered_dates(canonical, priority)
    assert order[:2] == tuple(priority)
    assert len(order) == 601 and sorted(order) == canonical
    plans = [SimpleNamespace(date=day) for day in canonical]
    assert [p.date for p in apply_plan_priority(plans, priority, canonical)] == list(order)


@pytest.mark.parametrize("priority", [["2024-01-02", "2024-01-02"], ["2024-01-04"], ["2024-1-2"]])
def test_priority_rejects_duplicates_and_outside_dates(priority):
    with pytest.raises(ValueError):
        ordered_dates(["2024-01-02", "2024-01-03"], priority)


def test_priority_file_preserves_order(tmp_path):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps({"priority_dates": ["2024-01-03", "2024-01-02"]}), encoding="utf-8")
    assert load_priority_dates(path) == ("2024-01-03", "2024-01-02")


def test_actual_window_scheduler_starts_with_priority_date(tmp_path, monkeypatch):
    import algobench.formal_panel as panel
    from test_formal_panel_runner import (_FakeConfig, _MultiWindowEngine, _MultiWindowScheduler,
        _RecordingWindowConsumer, _multiwindow_finalizer, _universe, _settings_factory, DAY1, DAY2)
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    specs = load_formal_evaluation_specs()
    bindings = specs.selected_evaluations(None)
    windows = tuple(specs.factor_windows[name] for name in dict.fromkeys(x.factor_window_id for x in bindings))
    _MultiWindowScheduler.calls = []
    monkeypatch.setattr(panel, "FormalPanelConsumer", _RecordingWindowConsumer)
    monkeypatch.setattr(panel, "_finalize_formal_day", _multiwindow_finalizer([]))
    result = panel.run_formal_windows(_FakeConfig(output_root=tmp_path), evaluation_config=specs,
        start=DAY1, end=DAY2, dates=[DAY1, DAY2], priority_dates=[DAY2], phase="all",
        train_artifact_mode="sufficient", pair_scoring_mode="stream", event_replay_mode="fused",
        output_root=tmp_path, derived_scratch_root=tmp_path / "scratch", codes=["000001"],
        universe_loader=_universe, scheduler_factory=_MultiWindowScheduler, settings_factory=_settings_factory,
        engines={window.window_id: _MultiWindowEngine(window) for window in windows})
    assert result.dates == (DAY1, DAY2)
    assert [plan.date for plan in _MultiWindowScheduler.calls[0]] == [DAY2, DAY1]
