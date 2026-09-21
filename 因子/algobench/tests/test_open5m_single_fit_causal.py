"""Time-of-decision and fixed-budget accounting for the single fit."""

from pathlib import Path
import importlib.util
import sys

import numpy as np
import pandas as pd
import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/run_open5m_single_fit_causal.py"
spec = importlib.util.spec_from_file_location("run_open5m_single_fit_causal", SCRIPT)
assert spec and spec.loader
benchmark = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = benchmark
spec.loader.exec_module(benchmark)


def test_exit_trade_absence_keeps_budget_and_marks_open_position():
    scores = np.array([0.9, 0.8, 0.7, 0.6])
    entered = np.ones(4, dtype=bool)
    blocked = np.zeros(4, dtype=bool)
    realized = np.array([0.1, np.nan, 0.2, 0.3])
    marks = np.array([np.nan, -0.02, np.nan, np.nan])

    value, chosen, filled, open_count = benchmark.portfolio_leg(
        scores, realized, entered, blocked, marks, 0.5, highest=True,
    )
    assert (chosen, filled, open_count) == (2, 2, 1)
    assert value == pytest.approx(0.04)

    marks[1] = np.nan
    with pytest.raises(RuntimeError, match="valuation mark"):
        benchmark.portfolio_leg(scores, realized, entered, blocked, marks, 0.5, highest=True)


def test_entry_minute_changes_fills_without_replacing_0935_candidates():
    scores = np.array([0.9, 0.8, 0.7, 0.6])
    picked = benchmark.selected_mask(scores, 0.5, highest=True)
    entered = np.array([False, True, True, True])
    realized = np.array([np.nan, 0.1, 0.9, 0.9])
    value, chosen, filled, open_count = benchmark.portfolio_leg(
        scores, realized, entered, np.zeros(4, dtype=bool),
        np.full(4, np.nan), 0.5, highest=True,
    )
    assert picked.tolist() == [True, True, False, False]
    assert (chosen, filled, open_count) == (2, 1, 0)
    assert value == pytest.approx(0.05)


def test_last_mark_query_uses_pre_exit_trade_without_inferring_a_fill():
    class Source:
        def run_l1_query(self, sql, **kwargs):
            assert "data_time < '2026-06-30 09:46:00'" in sql
            assert "ORDER BY code, data_time DESC" in sql
            return pd.DataFrame({
                "code": ["000001", "000001", "000002"],
                "mark_time": ["2026-06-30 09:44:59", "2026-06-30 09:35:20", "2026-06-30 09:45:30"],
                "mark_price": [9.8, 10.0, 12.0],
            })

    marks = benchmark.fetch_last_marks("2026-06-30", ["000001", "000002"], l1_io=Source())
    assert marks.set_index("code").loc["000001", "mark_price"] == 9.8
    assert marks.set_index("code").loc["000001", "mark_time"] == "2026-06-30 09:44:59"


def test_feature_mapping_removes_both_f97_sides(tmp_path):
    old = [f"f{number}__side_{side}__den_all_orders__win_0930_0935"
           for number in range(1, 145) for side in ("buy", "sell")
           if not (number in {22, 23, 24, 25} and side == "sell")]
    old.extend(f"f{number}__side_buy__den_all_orders__win_0930_0935"
               for number in range(145, 149))
    assert len(old) == 288
    sources = {"old": old, "cancel_buy": [f"cb{i}" for i in range(24)],
               "cancel_sell": [f"cs{i}" for i in range(24)],
               "depth": [f"dm{i}" for i in range(24)]}
    paths = {}
    for source, columns in sources.items():
        path = tmp_path / f"{source}.parquet"
        pd.DataFrame([{**{"date": "2026-06-30", "code": "000001"},
                       **{column: 0.0 for column in columns}}]).to_parquet(path, index=False)
        paths[source] = path

    feature_names, mapping = benchmark.exact_feature_mapping(paths)
    excluded = next(row["excluded_old_columns"] for row in mapping
                    if "excluded_old_columns" in row)
    assert len(feature_names) == 328
    assert len(excluded) == 32
    assert sum(name.startswith("f97__") for name in excluded) == 2
    assert not any(name.startswith("old__f97__") for name in feature_names)


def test_guard_bounds_active_task_memory_below_user_slice_limit(monkeypatch, tmp_path):
    gib = 1024**3
    task = tmp_path / "task"
    parent = tmp_path / "parent"
    snapshots = {
        task: {"memory_max": 100 * gib, "memory_high": 32 * gib, "memory_current": gib},
        parent: {"memory_max": 128 * gib, "memory_high": 120 * gib, "memory_current": 49 * gib},
    }
    monkeypatch.setattr(benchmark, "cgroup_snapshot", snapshots.__getitem__)
    result = benchmark.validate_cgroup_budget(task, parent)
    assert result["task"]["memory_max"] == 100 * gib
    assert result["other_parent_bytes"] == 48 * gib
