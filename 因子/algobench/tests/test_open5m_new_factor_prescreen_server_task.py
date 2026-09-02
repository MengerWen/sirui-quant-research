from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_TASK = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen_server_task.sh"
RUNNER = REPO_ROOT / "scripts/run_open5m_new_factor_prescreen.py"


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
