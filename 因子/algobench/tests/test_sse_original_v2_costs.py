import importlib.util
from pathlib import Path


def module():
    path = Path(__file__).resolve().parents[3] / 'scripts/sse_original_v2_evidence.py'
    spec = importlib.util.spec_from_file_location('sse_cost_evidence', path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_complete_execution_costs_preserve_each_date_and_worker_configuration():
    records = [
        dict(date='2026-01-05', stocks=2294, seconds=1392.349609453231, compute_workers=15),
        dict(date='2026-06-30', stocks=2297, computed_stocks=2297, reused_stocks=0,
             seconds=196.8305812785402, compute_workers=16),
    ]
    result = module().measured_stage_costs(records)
    assert result['schema'] == 'sse-complete-execution-costs-v1'
    assert [r['workers'] for r in result['measurements']] == [15, 16]
    for source, measured in zip(records, result['measurements'], strict=True):
        assert measured['complete_execution']
        assert measured['stock_day_seconds'] == source['seconds'] / source['stocks']
        assert measured['extrapolated_601_phase_seconds'] == source['seconds'] * 601


def test_resume_receipts_record_work_and_require_complete_execution_for_projection():
    records = [
        dict(date='2026-04-01', stocks=2301, seconds=38.3831702452153,
             reused_stocks=1534, computed_stocks=767, compute_workers=16),
        dict(date='2026-04-01', market='XSHE', source_stock_days=2881,
             seconds=153.1682739444077, page_timings=[dict(reused=True), dict(reused=False, workers=15)]),
    ]
    result = module().measured_stage_costs(records)['measurements']
    assert result[0]['reused_stocks'] == 1534
    assert result[0]['computed_stocks'] == 767
    assert result[1]['reused_pages'] == 1
    assert result[1]['page_workers'] == [15]
    for record in result:
        assert not record['complete_execution']
        assert record['stock_day_seconds'] is None
        assert record['extrapolated_601_phase_seconds'] is None
        assert record['extrapolated_601_day_seconds_per_stock'] is None
