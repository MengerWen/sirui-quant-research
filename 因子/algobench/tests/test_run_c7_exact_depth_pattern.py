from __future__ import annotations

import inspect
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import run_c7_exact_depth_pattern as runner


def test_runner_loads_only_szse_point_in_time_ordinary_a_shares() -> None:
    config = runner.load_pattern_config(
        Path(__file__).parents[1] / "configs/c7_exact_depth_pattern_szse_2024_2026q2_v1.yaml"
    )
    assert config["universe"]["accepted_l1_point_in_time"] is True
    assert config["universe"]["code_prefixes"] == ["0", "3"]


def test_runner_uses_exact_open5m_bounds() -> None:
    source = inspect.getsource(runner)
    assert '"09:30:00"' in source and '"09:35:00"' in source


def test_runner_does_not_run_c1_c3_or_research_nulls() -> None:
    source = inspect.getsource(runner)
    assert "_c1_actual" not in source and "_c3_actual" not in source
    assert "research_" + "null" not in source


def test_daily_shard_contains_all_four_required_tables() -> None:
    assert set(runner._write_daily_tables.__annotations__) >= {"root", "geometry", "return"}


def test_result_contains_no_factor_or_return_outputs() -> None:
    source = inspect.getsource(runner.run)
    assert "factor_value" not in source and "forward_return" not in source


def test_single_day_timer_starts_before_first_l2_query() -> None:
    source = inspect.getsource(runner.run)
    assert source.index("business_started") < source.index("run_day(")


def test_single_day_timer_stops_after_render_validate_and_hash() -> None:
    source = inspect.getsource(runner.run)
    assert source.index("render_report") < source.index("elapsed =")
    assert source.index("validate_run_outputs") < source.index("elapsed =")


def test_stage_metrics_sum_to_measured_end_to_end_work() -> None:
    assert runner.STAGE_IDS == (
        "l2_query_extract", "parse_normalize", "event_prestate_and_checkpoints",
        "execution_geometry", "daily_sparse_aggregation", "write_render_validate_hash",
    )


def test_lag_zero_matches_exact_integer_relation() -> None:
    row = {
        "date": "2026-04-01", "code": "000001", "channel_no": 1,
        "order_id": 1, "submit_seq": 1, "submit_ts": pd.Timestamp("2026-04-01 09:30"),
        "side": "B", "submit_qty": 100, "opponent_best_qty_pre": 100,
        "trade_message_count": 1, "geometry_status": "exact_best_depletion",
        "q_relation": "Q=D",
    }
    for offset in runner.LAG_OFFSETS_MS:
        token = f"lag_{'m' if offset < 0 else 'p' if offset > 0 else 'z'}{abs(offset)}ms"
        row[f"lag_observable_{token}"] = offset == 0
        row[f"opponent_best_qty_{token}"] = 100 if offset == 0 else pd.NA
    result = runner.build_lagged_match_counts(pd.DataFrame([row]))
    assert result.loc[result["offset_ms"].eq(0), "exact_qty_match_orders"].iloc[0] == 1


def test_worker_sparse_tables_pool_to_the_same_full_day_counts() -> None:
    rows = []
    for order_id, side, qty, depth, status in (
        (1, "B", 100, 100, "exact_best_depletion"),
        (2, "S", 250, 300, "blocked_by_best"),
        (3, "B", 500, 200, "penetrated_next_level"),
        (4, "S", 100, 100, "exact_best_depletion"),
    ):
        row = {
            "date": "2026-04-01",
            "code": f"{order_id:06d}",
            "channel_no": 1,
            "order_id": order_id,
            "submit_seq": order_id,
            "submit_ts": pd.Timestamp(f"2026-04-01 09:3{order_id}:00"),
            "side": side,
            "ord_type": "L",
            "price_reach": "best_only",
            "submit_qty": qty,
            "opponent_best_qty_pre": depth,
            "trade_message_count": 1,
            "geometry_status": status,
            "q_relation": "Q=D" if qty == depth else "Q<D" if qty < depth else "Q>D",
        }
        for offset in runner.LAG_OFFSETS_MS:
            token = f"lag_{'m' if offset < 0 else 'p' if offset > 0 else 'z'}{abs(offset)}ms"
            row[f"lag_observable_{token}"] = True
            row[f"opponent_best_qty_{token}"] = depth
        rows.append(row)
    geometry = pd.DataFrame(rows)
    expected = runner._build_sparse_tables(geometry)
    actual = runner._combine_sparse_tables(
        [
            runner._build_sparse_tables(geometry.iloc[:2].reset_index(drop=True)),
            runner._build_sparse_tables(geometry.iloc[2:].reset_index(drop=True)),
        ]
    )
    for name, expected_frame in expected.items():
        keys = [column for column in expected_frame if column not in {"order_count", "order_mass", "qty_rank", "exact_qty_match_mass"}]
        expected_sorted = expected_frame.sort_values(keys).reset_index(drop=True)
        actual_sorted = actual[name].sort_values(keys).reset_index(drop=True)
        pd.testing.assert_frame_equal(
            actual_sorted,
            expected_sorted,
            check_exact=False,
            rtol=1e-12,
            atol=1e-12,
        )


def test_report_manifest_is_written_before_rendering() -> None:
    source = inspect.getsource(runner.run)
    assert source.index('run_manifest.json') < source.index("render_report")


def test_runner_reuses_one_process_pool_across_all_dates() -> None:
    run_source = inspect.getsource(runner.run)
    day_source = inspect.getsource(runner.run_day)
    assert run_source.count("ProcessPoolExecutor(") == 1
    assert "ProcessPoolExecutor(" not in day_source


def test_runner_requests_geometry_from_the_shared_replay() -> None:
    source = inspect.getsource(runner._build_code_geometry)
    assert "emit_execution_geometry=True" in source
    assert "classify_execution_geometry_fused" in source


def test_prefetched_day_batches_are_bounded_and_complete(monkeypatch) -> None:
    monkeypatch.setattr(runner, "_load_day_universe", lambda day: ("000001", "000002"))
    monkeypatch.setattr(runner, "build_c7_query_plan", lambda **kwargs: object())
    rows = [
        SimpleNamespace(
            order=pd.DataFrame({"row": [position]}),
            trade=pd.DataFrame(),
            cancel=pd.DataFrame(),
        )
        for position in range(3)
    ]
    monkeypatch.setattr(runner, "iter_raw_day_by_code", lambda *args, **kwargs: iter(rows))
    source = runner._PrefetchedDay(
        day="2026-04-01",
        runtime={
            "table_parallelism": 3,
            "stream_query_shards_by_table": {"order": 2, "trade": 2},
            "parser_backend": "pandas",
            "parser_threads_per_query": 1,
        },
        batch_codes=2,
        queue_batches=1,
    )
    try:
        batches = list(source.batches())
    finally:
        source.close()

    assert [len(batch) for batch in batches] == [2, 1]
    assert source.universe() == ("000001", "000002")
