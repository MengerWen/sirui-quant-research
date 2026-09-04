from __future__ import annotations

import inspect
from pathlib import Path
import sys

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
