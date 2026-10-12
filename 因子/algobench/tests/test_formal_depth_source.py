from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from algobench import formal_depth_source as source
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match
from algobench.depth_match_registry import depth_match_columns
from snapshot.query_plan import RawCodeFrames
from snapshot.scheduler import TaskRecord, DateRecord, SchedulerRun, SchedulerSettings, ResourceQuota
from test_depth_match_event_contract import DAY, event, book

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))


def raw_input():
    rows = pd.DataFrame(book() + [event(4, "09:30:00", order_id=4, side="B", ord_type="L", price_tick=101, qty=200),
                                  event(5, "09:30:00.010", "trade", bid_id=4, ask_id=2, price_tick=101, qty=200)])
    rows["seq"] += 2**53
    for c in ("order_id", "bid_id", "ask_id"):
        rows.loc[rows[c].ne(0), c] += 2**53
    frames = {}
    for table, columns in source.QUERY_COLUMNS.items():
        frame = rows.loc[rows.etype.eq(table)].rename(columns={"ts": "data_time"}).copy()
        frame["price"] = frame.price_tick / 10000.
        frames[table] = frame[list(columns)]
    return rows, RawCodeFrames(DAY, "000001", **frames)


def test_research_input_preserves_depth_values_and_audit():
    expected, raw = raw_input()
    plan = source.research_plan(DAY, (raw.code,))
    assert plan.code_range_page_size == 80 and plan.adaptive_page_size and plan.table_parallelism == 1
    assert not plan.order_by_code_only and not plan.data_time_intervals_by_table
    panel, audit, _ = source.DepthConsumer()(raw).payload
    values, diagnostics = aggregate_depth_match(project_depth_match_events(expected))
    np.testing.assert_array_equal([panel[c] for c in depth_match_columns()], list(values.values()))
    assert {k: v for k, v in audit.items() if k not in {"date", "code"}} == diagnostics


def test_selected_day_and_empty_facts_are_accepted(tmp_path):
    import run_open5m_depth_match_panel as runner
    _, raw = raw_input()
    class Scheduler:
        def __init__(self, settings, **kwargs): self.settings = settings
        def register(self, name, handler): self.handler = handler
        def run(self, plans, **kwargs):
            assert plans[0].date == DAY
            result = self.handler(raw).payload
            tasks = (TaskRecord("depth24", DAY, raw.code, "done", raw.input_rows, .1, 0, (), payload=result),
                     TaskRecord("depth24", DAY, "000002", "skipped_no_data", 0, 0., 0, ()))
            return SchedulerRun(self.settings, (DateRecord(DAY, "done", 2, .1),), tasks)
    settings = SchedulerSettings(ResourceQuota(16, 100), extract_workers=1, compute_workers=12, compute_queue_depth=24)
    panel, audit, acceptance, metrics = runner.compute_factor_only_day(DAY, ("000001", "000002"), settings, tmp_path,
                                                                       scheduler_factory=Scheduler)
    assert list(panel.columns) == ["date", "code", *depth_match_columns()]
    assert panel.iloc[1][list(depth_match_columns())].isna().all()
    assert audit.iloc[1].N == 0 and acceptance["no_l2_facts"] == 1


def test_historical_full_history_still_requires_its_approval(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import run_open5m_depth_match_panel as runner
    monkeypatch.setattr(runner, "exact_checkout", lambda revision: None)
    monkeypatch.setattr(runner, "load_depth_match_config", lambda path: {})
    args = SimpleNamespace(expected_revision="a" * 40, config=tmp_path / "config.yaml", full_history=True,
                           gate=None, approval_record=None)
    with pytest.raises(ValueError, match="explicit human approval"):
        runner.run(args)
