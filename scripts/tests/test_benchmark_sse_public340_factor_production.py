import importlib.util
from pathlib import Path

import numpy as np
import pytest

PATH = Path(__file__).resolve().parents[1]/'benchmark_sse_public340_factor_production.py'
spec = importlib.util.spec_from_file_location('sse_production_benchmark_test',PATH)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_stratification_spans_boards_and_keeps_heaviest_securities():
    stocks = [dict(code=f'{prefix}{n:03}',events=n,status='computed')
        for prefix in ('600','688') for n in range(1,41)]
    selected,heavy = entry.select_samples(stocks)
    assert len(selected)==24 and sum(code.startswith('688') for code in selected)==12
    assert {'600040','600039','688040','688039'}<=set(selected)
    assert len(heavy)==7 and {'600040','688040'}<=set(heavy)
    assert entry.exact_values([1.,np.nan,-0.],[1.,np.nan,-0.])
    assert not entry.exact_values([0.],[-0.])


def test_cpu_projection_uses_whole_dispatch_cycle_and_scope_overhead_once():
    workload = [dict(date=f'd{n}',proxy=n+1) for n in range(601)]
    accepted = [dict(date=f'd{n}',reused=False,
        dispatch=dict(clock=100*n,cpu_seconds=800*n),
        worker=dict(input_rows=n+1,worker_cpu_seconds=80*(n+1))) for n in range(3)]
    preflight = dict(workload=dict(days=workload,proxy='trades'))
    complete = dict(accepted=accepted,
        measurement=dict(cpu_seconds=600.,wall_seconds=75.,effective_cores=8.))
    result = entry.project(preflight,complete)
    expected_cpu = 100*sum(range(1,602))
    assert result['full_cpu_seconds']==pytest.approx(expected_cpu)
    assert result['point_hours']==pytest.approx(expected_cpu/8/3600)
    assert result['coordinator_cpu_seconds']==120.
    assert result['correlation']==pytest.approx(1.)
    assert np.allclose(result['leave_one_out_relative_errors'],0)
    complete['accepted'][1]['reused']=True
    with pytest.raises(ValueError,match='全新'):
        entry.project(preflight,complete)


def test_postcheck_compatibility_preserves_frozen_compute_dependencies():
    assert entry.postcheck_changes_compatible(['reports/performance.json',
        'research/factor-candidates/families/FAM-NEW.yaml','PLAN/research-review.md',
        'scripts/benchmark_sse_public340_factor_production.py'])
    for path in ('PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml',
            '因子/algobench/src/algobench/formal_engine.py',
            '因子/algobench/src/algobench/artifact_io.py',
            'scripts/run_sse_public340_factor_production.py','requirements/server-py314.lock',
            'research/factor-candidates/scorer.py'):
        assert not entry.postcheck_changes_compatible([path])
