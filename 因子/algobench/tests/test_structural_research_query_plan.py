import importlib.util
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[3]


def test_structural_query_uses_bounded_serial_range_pages():
    sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
    spec = importlib.util.spec_from_file_location("structural_research_runner", ROOT / "scripts/run_open5m_real_data_calibration.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    codes = tuple(f"{index:06d}" for index in range(1, 162))
    columns = {table: ("code", "data_time") for table in ("order", "trade", "cancel")}
    plan = runner.structural_query_plan("2026-04-22", codes, columns)
    assert plan.table_parallelism == 1
    assert plan.adaptive_page_size and plan.prestart_compute_pool
    assert not plan.order_by_code_only
    assert [len(page) for page in plan.code_range_pages()] == [80, 80, 1]
    for table in plan.tables:
        query = plan.code_range_spec(table, plan.code_range_pages()[0])
        assert query.code_range == ("000001", "000080")
        assert query.data_time_upper_bound == "2026-04-22 09:35:00"
