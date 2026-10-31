import importlib.util
from pathlib import Path

import pytest

spec=importlib.util.spec_from_file_location('sse_batch',Path(__file__).parents[1]/'run_sse_factor_batch.py')
entry=importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_exclusive_f40_admission_uses_the_stock_graph_instead_of_worker_high_water():
    assert not entry.f40_exclusive_required(dict(f40_maximum_side_edges=100,
        calibration_f40_peak_rss_bytes=100*1024**3))
    assert entry.f40_exclusive_required(dict(f40_maximum_side_edges=2523898249))


def test_batch_schedule_keeps_all_dates_and_the_cached_extreme_day():
    from datetime import date,timedelta
    days=[(date(2024,1,2)+timedelta(days=n)).isoformat() for n in range(601)]
    value=dict(a_dates=days,b_dates=[],stocks=[])
    value['content_sha256']=entry.content_hash(value)
    assert entry.validate_schedule(value)==value
    value['b_dates']=[days[0]]
    value['content_sha256']=entry.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError):entry.validate_schedule(value)


def test_f40_input_capture_cannot_publish_bbo_checkpoints(tmp_path):
    from types import SimpleNamespace
    batch=object.__new__(entry.Batch)
    batch.args=SimpleNamespace(expected_revision='a'*40,control=tmp_path,hot=tmp_path/'hot',
        output=Path('/persistent'),attempt='r01',native_build=tmp_path/'BUILD.json')
    batch.cache_roots=[];batch.result_roots=[]
    facts=batch.common('facts',['2025-07-16'],checkpoints=False)
    full=batch.common('stock',['2025-07-16'])
    assert '--bbo-checkpoint-root' not in facts and '--bbo-side-checkpoints' not in facts
    assert '--bbo-checkpoint-root' in full and '--bbo-side-checkpoints' in full
