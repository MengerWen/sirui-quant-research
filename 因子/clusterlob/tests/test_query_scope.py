from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import inspect

import pandas as pd

from clusterlob.events import add_snapshot_engine_path
from clusterlob.run import _iter_day_inputs
import clusterlob.run as run_module


def test_train_inputs_query_each_date_table_once(monkeypatch) -> None:
    repository = Path(__file__).resolve().parents[3]
    snapshot_root = repository / "lv2_snapshot_workspace"
    add_snapshot_engine_path(snapshot_root)
    import snapshot.query_plan as query_plan

    calls: list[tuple[str, str, tuple[str, ...] | None]] = []

    def fake_iter(spec, **kwargs):
        calls.append((spec.date, spec.table, spec.codes))
        for code in spec.codes or ():
            kwargs["metrics"].rows += 1
            yield code, pd.DataFrame({"code": [code]})

    monkeypatch.setattr(query_plan, "iter_table_by_code", fake_iter)
    monkeypatch.setattr(
        "clusterlob.run.build_event_stream",
        lambda _root, *_frames, **_kwargs: pd.DataFrame({"evtype": []}),
    )
    cfg = SimpleNamespace(
        snapshot_engine_root=snapshot_root,
        universe=["000001", "000002"],
        price_scale=10000,
    )

    items = list(_iter_day_inputs(cfg, ["2024-01-02", "2024-01-03"]))

    assert [(date, code) for date, code, _order, _events in items] == [
        (day, code)
        for day in ("2024-01-02", "2024-01-03")
        for code in ("000001", "000002")
    ]
    assert calls == [
        (day, table, ("000001", "000002"))
        for day in ("2024-01-02", "2024-01-03")
        for table in ("order", "trade", "cancel")
    ]


def test_train_test_uses_shared_daily_scheduler() -> None:
    source = inspect.getsource(run_module.run_train_test)

    assert "DailyScheduler" in source
    assert "scheduler.register" in source
    assert "QueryPlan.create(date, cfg.universe)" in source
    assert "load_raw_day_slice" not in source
