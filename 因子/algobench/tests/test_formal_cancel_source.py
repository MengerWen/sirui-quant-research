from dataclasses import asdict
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from algobench import formal_cancel_source as source
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from algobench.cancel_phase_registry import cancel_phase_columns
from snapshot.query_plan import RawCodeFrames
from snapshot.scheduler import CodeDayInput, DateRecord, SchedulerRun, TaskRecord, ResourceQuota, SchedulerSettings
from test_cancel_phase_directions import mixed_events, DAY

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))


def raw_input(*, duplicates=False):
    events = mixed_events()
    events["order_id"] += 2**53
    events["seq"] += 2**53
    # Duplicate facts, sequence ties and preopen context survive paging.
    events.loc[0, "ts"] -= pd.Timedelta(minutes=5)
    if duplicates:
        events = pd.concat([events, events.iloc[[0]]], ignore_index=True)
    events = events.sort_values(["channel_no", "seq", "etype"], kind="stable").reset_index(drop=True)
    frames = {}
    for table, columns in source.QUERY_COLUMNS.items():
        frame = events.loc[events.etype.eq(table)].rename(columns={"ts": "data_time"}).copy()
        frame["price"] = frame["price_tick"] / 10000.
        frames[table] = frame[list(columns)]
    return events, RawCodeFrames(date=DAY, code="000001", **frames)


def test_research_pages_preserve_event_identity_and_all_48_values():
    expected, raw = raw_input()
    actual = source.phase_events(raw)
    pd.testing.assert_frame_equal(actual, expected[list(source.EVENT_COLUMNS)])
    assert actual.order_id.max() > 2**53
    plan = source.research_plan(DAY, ("000001", "000002"))
    assert plan.code_range_page_size == 80 and plan.adaptive_page_size
    assert plan.table_parallelism == 1 and not plan.order_by_code_only
    assert not plan.data_time_intervals_by_table and plan.data_time_upper_bound == DAY + " 09:35:00"
    result = source.CancellationConsumer()(raw).payload["results"]
    reference = compute_cancel_phase_directions_stock_day(expected, day=DAY, code=raw.code)
    assert set(result) == {"buy", "sell"}
    for side in result:
        np.testing.assert_array_equal([result[side][0][c] for c in cancel_phase_columns()],
                                      [reference[side][0][c] for c in cancel_phase_columns()])
        assert result[side][1] == reference[side][1]


def test_duplicate_native_sequences_are_preserved_and_rejected_equally():
    expected, raw = raw_input(duplicates=True)
    pd.testing.assert_frame_equal(source.phase_events(raw), expected[list(source.EVENT_COLUMNS)])
    for events in (expected, source.phase_events(raw)):
        with pytest.raises(ValueError, match="unique seq"):
            compute_cancel_phase_directions_stock_day(events, day=DAY, code=raw.code)


def test_legacy_iterator_uses_research_pages_and_preserves_arrow_transport(monkeypatch):
    import run_open5m_cancel_phase_panel as runner
    import snapshot.query_plan as query
    expected, raw = raw_input()
    plans = []
    def stream(plan, **kwargs):
        plans.append(plan)
        yield raw
    monkeypatch.setattr(query, "iter_raw_day_by_code", stream)
    monkeypatch.setattr(runner, "build_source_sql", lambda *a: pytest.fail("legacy IN SQL must not execute"))
    for arrow in (False, True):
        summary = {}
        rows = list(runner.iter_source(DAY, ("000001",), summary, arrow_transport=arrow))
        frame = rows[0][1].to_pandas() if arrow else rows[0][1]
        pd.testing.assert_frame_equal(frame, expected[list(source.EVENT_COLUMNS)])
        assert summary["input_identity"]["policy"] == "QueryPlan.for_research"
        assert summary["input_identity"]["rows"] == len(expected)
    assert all(plan.adaptive_page_size for plan in plans)


def test_factor_only_day_keeps_empty_stocks_and_never_calls_analysis(tmp_path, monkeypatch):
    import run_open5m_cancel_phase_directions as runner
    _, raw = raw_input()
    class Scheduler:
        def __init__(self, settings, **kwargs): self.settings = settings
        def register(self, name, handler): self.handler = handler
        def run(self, plans, **kwargs):
            assert plans[0].codes == ("000001", "000002")
            payload = self.handler(raw).payload
            tasks = (TaskRecord("cancel_directions", DAY, raw.code, "done", raw.input_rows, .1, 0, (), payload=payload),
                     TaskRecord("cancel_directions", DAY, "000002", "skipped_no_data", 0, 0., 0, ()))
            return SchedulerRun(self.settings, (DateRecord(DAY, "done", 2, .1),), tasks)
    monkeypatch.setattr(runner, "run", lambda **kwargs: pytest.fail("historical evaluation path must not run"))
    settings = SchedulerSettings(ResourceQuota(16, 100), extract_workers=1, compute_workers=12, compute_queue_depth=24)
    panels, audits, acceptance, metrics = runner.compute_factor_only_day(DAY, ("000002", "000001"), settings, tmp_path,
                                                                        scheduler_factory=Scheduler)
    assert set(panels) == {"buy", "sell"}
    for side in panels:
        assert panels[side].code.tolist() == ["000001", "000002"]
        assert panels[side].iloc[1][list(cancel_phase_columns())].isna().all()
        assert audits[side].iloc[1].eligible_orders == 0 and acceptance[side]["rows"] == 2


@pytest.mark.parametrize("directions", [("total",), (), ("buy", "buy")])
def test_factor_only_rejects_other_direction_contracts(directions):
    with pytest.raises(ValueError, match="factor-only"):
        source.CancellationConsumer(directions)
