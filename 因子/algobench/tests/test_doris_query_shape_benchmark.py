"""Doris 取数写法对比脚本中不连数据库的部分：两种写法的 SQL、时间窗、数据核对和查询读取。"""
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from benchmark_doris_query_shapes import (BEIJING, QueryPlan, RowDigest, count_differences, legacy_plan,
                                          require_outside_quiet_window, run_query, tag_comment, variant_queries)
from snapshot.io import DataTimeInterval


def paged_plan(codes, page_size=2):
    window = DataTimeInterval("2025-04-02 09:30:00", "2025-04-02 09:35:00")
    return QueryPlan.create("2025-04-02", codes, data_time_intervals_by_table={t: (window,) for t in ("order", "trade", "cancel")},
                            columns_by_table={"order": ("seq", "channel_no", "code", "qty"), "trade": ("seq", "code"),
                                              "cancel": ("seq", "code")},
                            code_range_page_size=page_size)


def test_legacy_variant_reproduces_the_sharded_in_list_queries():
    queries = variant_queries("legacy", paged_plan(["000001", "000002", "000003", "300001"]), "run1")
    assert [(table, label, codes) for table, label, codes, _ in queries] == [
        ("order", "shard0", ("000001", "000003")), ("order", "shard1", ("000002", "300001")),
        ("trade", "shard0", ("000001", "000003")), ("trade", "shard1", ("000002", "300001")),
        ("cancel", "shard0", ("000001", "000002", "000003", "300001"))]
    first = queries[0][3]
    assert first.startswith("/* sirui-doris-shape-bench run1 2025-04-02 order legacy shard0 */ SELECT")
    assert "code IN ('000001', '000003')" in first and first.endswith("ORDER BY code;")


def test_code_range_variant_uses_the_production_pages_in_issue_order():
    queries = variant_queries("code_range", paged_plan(["000001", "000002", "000003", "300001"]), "run1")
    assert [(table, label, codes) for table, label, codes, _ in queries] == [
        ("order", "page0", ("000001", "000002")), ("trade", "page0", ("000001", "000002")),
        ("cancel", "page0", ("000001", "000002")), ("order", "page1", ("000003",)),
        ("trade", "page1", ("000003",)), ("cancel", "page1", ("000003",)),
        ("order", "page2", ("300001",)), ("trade", "page2", ("300001",)), ("cancel", "page2", ("300001",))]
    for _, _, codes, sql in queries:
        assert sql.count("date = '2025-04-02'") == 1
        assert f"code >= '{codes[0]}' AND code <= '{codes[-1]}'" in sql
        assert " IN (" not in sql and "ORDER BY" not in sql


def test_legacy_plan_keeps_the_day_window_and_columns():
    plan = paged_plan(["000001", "000002"])
    legacy = legacy_plan(plan)
    assert legacy.code_range_page_size is None and legacy.table_parallelism == 3
    assert dict(legacy.data_time_intervals_by_table) == dict(plan.data_time_intervals_by_table)
    assert dict(legacy.columns_by_table) == dict(plan.columns_by_table)


def test_unknown_variant_is_rejected():
    with pytest.raises(ValueError):
        variant_queries("current", paged_plan(["000001"]), "run1")


def test_tag_rejects_comment_terminator():
    with pytest.raises(ValueError):
        tag_comment("run", "*/ DROP")


@pytest.mark.parametrize("hour,minute,blocked", [(8, 49, False), (8, 50, True), (9, 0, True),
                                                 (9, 34, True), (9, 35, False), (14, 0, False)])
def test_quiet_window_in_beijing_time(hour, minute, blocked):
    moment = datetime(2026, 10, 9, hour, minute, tzinfo=BEIJING)
    if blocked:
        with pytest.raises(RuntimeError):
            require_outside_quiet_window(moment)
    else:
        require_outside_quiet_window(moment)


def test_quiet_window_converts_other_time_zones():
    with pytest.raises(RuntimeError):
        require_outside_quiet_window(datetime(2026, 10, 9, 1, 0, tzinfo=timezone.utc))


def test_digest_filters_to_universe_and_ignores_row_order_and_paging():
    rows = [b"1\t7\t000001\t100", b"2\t7\t000002\t200", b"3\t7\t000003\t300", b"4\t7\t000001\t400"]
    whole = RowDigest({"000001", "000002"}, code_index=2)
    assert whole.add(b"\n".join(rows) + b"\n") == (4, 3)
    paged = RowDigest({"000001", "000002"}, code_index=2)
    paged.add(rows[3] + b"\n" + rows[2] + b"\n")
    paged.add(rows[1] + b"\n" + rows[0] + b"\n")
    paged.add(b"")
    (left, left_counts), (right, right_counts) = whole.finish(), paged.finish()
    assert left == right == {"rows": 3, "discarded_rows": 1, "sha256": left["sha256"]}
    assert left_counts == right_counts == {"000001": 2, "000002": 1}


def test_digest_detects_a_changed_row_and_reports_per_code_counts():
    first = RowDigest({"000001"}, code_index=2)
    first.add(b"1\t7\t000001\t100\n")
    second = RowDigest({"000001"}, code_index=2)
    second.add(b"1\t7\t000001\t101\n1\t8\t000001\t100\n")
    (a, a_counts), (b, b_counts) = first.finish(), second.finish()
    assert a["sha256"] != b["sha256"]
    assert count_differences(a_counts, b_counts) == [{"code": "000001", "legacy": 1, "code_range": 2}]


def test_run_query_reads_all_output_and_exit_code():
    script = ("import sys; sql = sys.stdin.read(); sys.stdout.buffer.write(b'a\\tb\\n' * 3); "
              "sys.stderr.write('warn'); sys.exit(0 if sql.startswith('SELECT') else 3)")
    result = run_query([sys.executable, "-c", script], "SELECT 1;", timeout_seconds=60)
    assert (result.returncode, result.data, result.stderr) == (0, b"a\tb\n" * 3, "warn")
    assert result.first_byte_seconds is not None and result.elapsed_seconds >= result.first_byte_seconds
    failed = run_query([sys.executable, "-c", script], "SHOW TABLES;", timeout_seconds=60)
    assert failed.returncode == 3 and failed.data == b"a\tb\n" * 3


def test_run_query_stops_a_hung_client():
    with pytest.raises(TimeoutError):
        run_query([sys.executable, "-c", "import time; time.sleep(30)"], "SELECT 1;", timeout_seconds=1)
