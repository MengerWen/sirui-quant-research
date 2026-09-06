from pathlib import Path
from types import SimpleNamespace
import sys
import json
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import build_open5m_intraday_labels as module
from run_open5m_cancel_phase_panel import atomic_json
from algobench.paths import intraday_label_shard_path


def trades(day):
    return pd.DataFrame({
        "channel_no": [1]*6, "seq": list(range(6)), "qty": [1, 1, 1, 3, 1, 0],
        "price": [10, 1000, 11, 13, 1000, 90],
        "data_time": pd.to_datetime([f"{day} {s}" for s in [
            "09:34:59.999", "09:35:00", "09:44:00", "09:44:30", "09:45:00", "09:34:59.999"]], format="mixed"),
    })


class Scheduler:
    fail_second = True
    plans = []
    def __init__(self, settings, **kwargs):
        pass
    def register(self, name, consumer):
        self.name, self.consumer = name, consumer
    def run(self, plans, *, manifest_path, progress_hot_path, progress_checkpoint_interval_seconds, on_day_complete):
        assert not Path(progress_hot_path).is_relative_to(Path(manifest_path).parent)
        assert progress_checkpoint_interval_seconds >= 60
        type(self).plans = list(plans)
        records = []
        for i, plan in enumerate(plans):
            if i == 1 and type(self).fail_second:
                raise RuntimeError("injected extraction failure")
            assert plan.tables == ("trade",)
            intervals = plan.data_time_intervals_by_table["trade"]
            assert str(intervals[0].end_exclusive).endswith("09:35:00")
            assert str(intervals[1].start_inclusive).endswith("09:44:00")
            payload = self.consumer(SimpleNamespace(date=plan.date, code="000001", trade=trades(plan.date))).payload
            task = SimpleNamespace(consumer=self.name, code="000001", status="done", payload=payload)
            record = SimpleNamespace(date=plan.date, status="done", elapsed_seconds=0.1, compute_seconds=0.1)
            empty = SimpleNamespace(consumer=self.name, code="000002", status="skipped_no_data", payload=None)
            on_day_complete(record, (task, empty))
            records.append(record)
        return SimpleNamespace(dates=records)


def test_daily_commit_survives_later_failure_and_resume_skips_verified_day(tmp_path, monkeypatch):
    panel, output = tmp_path/"panel", tmp_path/"output"
    days = ("2024-01-02", "2024-01-03")
    atomic_json(panel/"run_manifest.json", dict(dates=list(days), status="complete",
        benchmark=False, dates_hash="d"*64, revision="a"*40))
    for day in days:
        atomic_json(panel/"days"/day/"manifest.json", {"identity":{"codes":["000001", "000002"]}})
    monkeypatch.setattr(module, "validate_dates", lambda dates, **kwargs: tuple(dates))
    spec = module.load_spec()
    with pytest.raises(RuntimeError, match="injected"):
        module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
    first = intraday_label_shard_path(output, spec.family_id, days[0])
    assert first.with_suffix(".complete.json").exists()
    frame, _ = module.validate_label(first, day=days[0], codes=("000001", "000002"), spec=spec)
    assert frame[module.LABEL].iloc[0] == pytest.approx(0.25)
    assert np.isnan(frame[module.LABEL].iloc[1])
    first_hash = module.file_hash(first)
    Scheduler.fail_second = False
    try:
        result = module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
        assert [plan.date for plan in Scheduler.plans] == [days[1]]
        assert result["reused_days"] == 1 and result["processed_days"] == 1
        assert module.file_hash(first) == first_hash
        first.write_bytes(b"damaged")
        with pytest.raises(ValueError, match="hash"):
            module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
    finally:
        Scheduler.fail_second = True


def test_full_history_periods_include_every_month_and_calibration_week():
    import evaluate_open5m_cancel_phase_2026h1 as evaluation
    periods = evaluation.evaluation_periods(("2024-01-02", "2026-06-30"))
    names = {p.period_id for p in periods}
    assert {"2024-2026Q2", "2024", "2025", "2026H1", "2026Q1", "2026Q2"} <= names
    assert len([n for n in names if len(n) == 7 and n[4] == "-"]) == 30
