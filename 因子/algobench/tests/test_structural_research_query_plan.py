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


def test_structural_collection_overlaps_queries_and_preserves_complete_channel_proof(monkeypatch):
    from test_run_open5m_real_data_calibration import _load
    sys.path.insert(0, str(ROOT / "scripts/tests"))
    from test_channel_closed_calibration_inputs import source_items
    from snapshot.query_plan import QueryPlan
    from snapshot.replay.inputs import iter_channel_closed_inputs, closure_evidence_identity
    import snapshot.query_plan as gateway
    runner = _load()
    source = source_items()[::-1]
    trace = []

    def read(*args, **kwargs):
        for item in source:
            trace.append(item.code)
            yield item

    monkeypatch.setattr(gateway, "iter_raw_day_by_code", read)
    plan = QueryPlan.for_research("2026-06-30", ["000001", "000002"],
        tables=("order", "trade", "cancel"), data_time_upper_bound="2026-06-30 09:35:00")
    expected = {item.code: item for item in iter_channel_closed_inputs(plan)}
    trace.clear()
    stream = runner.structural_streaming_loader(plan, arrow_threads=4)
    first = next(stream)
    assert first.code == "000002" and trace == ["000002"]
    for item in (first, *stream):
        assert closure_evidence_identity(item.channel_closure_evidence) == closure_evidence_identity(
            expected[item.code].channel_closure_evidence)


def test_source_handoff_follows_complete_channel_evidence(monkeypatch):
    sys.path.insert(0,str(ROOT/'scripts/tests'))
    from test_channel_closed_calibration_inputs import source_items
    from snapshot.query_plan import QueryPlan
    from snapshot.replay.inputs import iter_channel_closed_inputs
    import snapshot.query_plan as gateway
    trace=[]
    def read(*a,**kw):
        for item in source_items():
            trace.append(item.code)
            yield item
    monkeypatch.setattr(gateway,'iter_raw_day_by_code',read)
    plan=QueryPlan.for_research('2026-06-30',['000001','000002'],tables=('order','trade','cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    source=list(iter_channel_closed_inputs(plan,on_source_complete=lambda day:trace.append('ready:'+day)))
    assert trace == ['000001','000002','ready:2026-06-30']
    assert len(source)==2 and all(item.channel_closure_evidence is not None for item in source)
