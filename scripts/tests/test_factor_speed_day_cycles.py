from copy import deepcopy
import json
from pathlib import Path
import sys

import numpy as np
import pytest

EVIDENCE = Path(__file__).resolve().parents[2] / 'reports/2026-10/2026-10-27-szse-speed-gate-evidence'
sys.path.insert(0, str(EVIDENCE))
from project_day_cycles import day_cycles
from project_overlap_wall_clock import project_overlap


def test_three_inflight_cycles_exclude_initial_fill_and_include_handoffs():
    dates = list('abcdef')
    samples = [dict(clock=i * 10., cpu_seconds=cpu, active_dates=dates[max(0, i-2):i+1])
        for i, cpu in enumerate([0., 20., 50., 100., 240., 300.])]
    cycles = day_cycles({'samples': samples}, dates, overlap_days=3)
    assert [(row['date'], row['next_date']) for row in cycles] == [('c', 'd'), ('d', 'e'), ('e', 'f')]
    assert sum(row['cpu_seconds'] for row in cycles) == 250.
    assert sum(row['wall_seconds'] for row in cycles) == 30.
    assert [row['effective_cores'] for row in cycles] == [5., 14., 6.]
    with pytest.raises(ValueError, match='日期不足'):
        day_cycles({'samples': samples[:3]}, dates[:3], overlap_days=3)


def records():
    source = EVIDENCE / 'speed-arrays-sparse-r01-readback.json'
    measured = json.loads(source.read_text(encoding='utf-8'))
    meta = json.loads((EVIDENCE / 'baseline-metadata.json').read_text(encoding='utf-8'))
    historical = EVIDENCE.parent / '2026-10-26-production-pair-sharding-evidence'
    history = json.loads((historical / 'r05-longtail.json').read_text(encoding='utf-8'))
    workload = json.loads((historical / 'full601-workload.json').read_text(encoding='utf-8'))
    return measured, meta, history, workload


def test_three_date_archived_projection_preserves_the_published_measurement():
    data, meta, history, workload = records()
    expected = json.loads((EVIDENCE / 'speed-arrays-sparse-r01-r4-projection.json').read_text(encoding='utf-8'))
    actual = project_overlap(data, meta, history, workload, attempt='speed-arrays-sparse-r01', evidence=EVIDENCE,
        cycle_windows=day_cycles(data['result'], data['definition']['dates']))
    for name in ('forecast_hours', 'forecast_upper_hours', 'compute_floor_hours'):
        assert actual[name] == expected[name]
    assert actual['components'] == expected['components']


def test_warmup_consumer_cpu_is_attributed_before_selecting_representatives():
    data, meta, history, workload = records()
    representatives = data['definition']['dates']
    warmup = ['2024-03-19', '2026-03-18', '2026-06-12']
    queue = sorted(representatives + warmup)
    data['definition'].update(dates=queue, comparison_dates=representatives, warmup_dates=warmup, overlap_days=3)
    added = 0.
    for warm, representative in zip(warmup, representatives, strict=True):
        row = deepcopy(next(item for item in data['days'] if item['date'] == representative))
        row['date'] = row['worker_cpu']['date'] = warm
        added += row['worker_cpu']['process_cpu_seconds']
        data['days'].append(row)
        finalization = deepcopy(data['result']['finalizations'][representative])
        finalization.update(comparison_seconds=0., comparison_thread_cpu_seconds=0.)
        data['result']['finalizations'][warm] = finalization
    data['result']['cpu_seconds'] += added
    data['result']['completed'] = [dict(date=day, clock=data['result']['started'] + (i+1)*100.)
        for i, day in enumerate(queue)]
    cycles = [dict(date=queue[i], next_date=queue[i+1], wall_seconds=100., cpu_seconds=1400.) for i in range(2, 5)]
    actual = project_overlap(data, meta, history, workload, attempt='speed-arrays-sparse-r01',
        evidence=EVIDENCE, cycle_windows=cycles)
    account = actual['cpu_accounting']
    assert account['attributed_consumer_cpu_seconds'] == 2 * account['representative_consumer_cpu_seconds']
    assert account['residual_scope_cpu_seconds'] == pytest.approx(
        data['result']['cpu_seconds'] - 2 * account['representative_consumer_cpu_seconds'])
    weights = np.array([row['weight'] for row in actual['days']])
    cpu = np.array([row['worker_cpu_seconds'] for row in actual['days']])
    expected = float(np.dot(weights, cpu)) + account['remaining_residual_cpu_seconds'] * float(
        np.dot(weights, cpu / account['attributed_consumer_cpu_seconds']))
    assert actual['components']['ordinary_cpu_seconds'] == expected
    assert [row['date'] for row in actual['days']] == representatives
