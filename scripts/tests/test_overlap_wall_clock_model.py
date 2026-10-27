"""Synthetic CPU attribution checks over the frozen speed-gate workload inventory."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT/'reports/2026-10/2026-10-27-szse-speed-gate-evidence'
spec = importlib.util.spec_from_file_location('overlap_wall_clock_model', EVIDENCE/'project_overlap_wall_clock.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture():
    read = lambda p: json.loads(p.read_text(encoding='utf-8'))
    d = read(EVIDENCE/'speed-baseline-r02-readback.json')
    meta = read(EVIDENCE/'baseline-metadata.json')
    history = read(EVIDENCE.parent/'2026-10-26-production-pair-sharding-evidence/r05-longtail.json')
    workload = read(EVIDENCE.parent/'2026-10-26-production-pair-sharding-evidence/full601-workload.json')
    d['definition']['overlap_days'] = 2
    d['guard'] = meta['guards']['speed-baseline-r02']['times']
    d['preparation_guard'] = meta['guards']['speed-baseline-prepare-r02']['times']
    d['inventory_probe'] = dict(reconciliation_seconds=.05, global_inventory=dict(wall_seconds=.01, objects=7))
    d['comparisons'] = []
    d['result']['finalizations'] = {day:dict(inventory_seconds=5., comparison_seconds=0.,
        comparison_thread_cpu_seconds=0.) for day in d['definition']['dates']}
    for sample in d['result']['samples']:
        sample['active_dates'] = d['definition']['dates'][:2]
    for record in d['days']:
        cpu = d['result']['cpu_seconds']/5
        record['worker_cpu'] = dict(schema_version='factor-source-worker-cpu-v1', date=record['date'],
            process_cpu_seconds=cpu, by_consumer={'main':cpu}, workers_used=16, new_worker_starts=0,
            allocator_reclaim_attempts=0, allocator_reclaims=0)
    return d, meta, history, workload


def project(values):
    return module.project_overlap(*values, attempt='speed-baseline-r02', evidence=EVIDENCE)


def test_completion_interval_cpu_does_not_change_overlapping_workload_attribution():
    values = fixture()
    before = project(values)
    for record in values[0]['result']['completed']:
        record['cpu_seconds'] *= 100
    after = project(values)
    assert after['components'] == before['components']
    assert after['forecast_upper_hours'] >= after['forecast_hours']


def test_attributed_cpu_cannot_exceed_the_measured_scope():
    values = fixture()
    for row in values[0]['days']:
        row['worker_cpu']['process_cpu_seconds'] = values[0]['result']['cpu_seconds']
    with pytest.raises(ValueError, match='inconsistent'):
        project(values)


def test_steady_state_requires_the_full_inflight_window():
    values = fixture()
    for sample in values[0]['result']['samples']:
        sample['active_dates'] = ['one-date']
    with pytest.raises(ValueError, match='full-inflight'):
        project(values)


def test_serial_release_wait_is_included_even_when_it_consumes_no_cpu():
    values = fixture()
    before = project(values)
    for row in values[0]['result']['finalizations'].values():
        row['release_seconds'] = 100000.
    after = project(values)
    assert after['components']['serial_callback_and_release_hours'] > before['forecast_upper_hours']
    assert after['forecast_hours'] > before['forecast_hours']
    assert after['forecast_upper_hours'] >= after['forecast_hours']


def test_warm_remeasurements_retain_the_first_cold_query_service_cost():
    values = fixture()
    before = project(values)['components']['sql_service_hours']
    for day in values[0]['days']:
        for query in day['query_numeric']:
            query['elapsed_seconds'] = 0.
    after = project(values)
    assert after['components']['sql_service_hours'] == before
    assert all(row['used_service_seconds'] >= row['first_baseline_service_seconds'] > 0
        for row in after['cold_query_accounting'])
