from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_TASK = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen_server_task.sh"
RUNNER = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("new_factor_prescreen_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_server_task_is_fixed_to_p0_guarded_business_contract() -> None:
    text = SERVER_TASK.read_text(encoding="utf-8")

    assert "2026-04-01" in text
    assert "2024-01-01" in text and "2026-06-30" in text
    assert "research_gate" in text
    assert "--resume" in text and "is forbidden" in text
    assert "run_open5m_new_factor_prescreen.py" in text
    assert "EXPECTED_REVISION" in text
    assert "git status --porcelain" in text
    assert "forward_return" not in text.casefold()
    assert "rank_ic" not in text.casefold()


def test_full_history_gate_precedes_any_output_or_launcher_creation() -> None:
    text = SERVER_TASK.read_text(encoding="utf-8")
    approval_gate = text.index("full_history requires explicit human approval")
    first_creation = min(text.index("mkdir -p"), text.index("launcher.sh"))
    assert approval_gate < first_creation


def test_runner_records_all_eight_stages_with_monotonic_clock() -> None:
    text = RUNNER.read_text(encoding="utf-8")
    for stage in (
        "l2_query_extract",
        "parse_normalize",
        "shared_lifecycle_prestate",
        "c1_order_fingerprint",
        "c3_cross_stock_scan",
        "c7_execution_geometry",
        "research_nulls",
        "write_render_validate_hash",
    ):
        assert stage in text
    assert "time.monotonic" in text
    assert "cpu_seconds" in text
    assert "peak_rss_bytes" in text
    assert "read_bytes" in text and "write_bytes" in text
    assert "l2_queries_per_table" in text


def test_runner_query_plan_is_frozen_to_szse_universe_and_minimal_columns() -> None:
    runner = _load_runner()

    plan = runner.build_prescreen_query_plan(
        day="2026-04-01",
        codes=("000001", "300001"),
        table_parallelism=3,
    )

    assert plan.codes == ("000001", "300001")
    assert plan.table_parallelism == 3
    assert plan.data_time_upper_bound == "2026-04-01 09:35:00"
    assert plan.columns_by_table == {
        "order": (
            "seq", "channel_no", "code", "qty", "price", "data_time",
            "side", "order_id", "ord_type",
        ),
        "trade": (
            "seq", "channel_no", "code", "qty", "price", "data_time",
            "bid_id", "ask_id",
        ),
        "cancel": (
            "seq", "channel_no", "code", "qty", "data_time", "order_id",
        ),
    }


def test_shared_artifact_builder_rejects_nonpositive_worker_count() -> None:
    runner = _load_runner()

    with pytest.raises(ValueError, match="workers must be positive"):
        runner._build_shared_artifacts({}, window_spec=object(), workers=0)
