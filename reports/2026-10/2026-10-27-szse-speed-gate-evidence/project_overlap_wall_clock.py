"""Project a bounded overlapping run using attributed CPU and explicit residual bounds."""
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path

import numpy as np


def project_overlap(d, meta, history, workload, *, attempt, evidence, cycle_windows=None,
        reference_evidence=None):
    reference_evidence = evidence if reference_evidence is None else reference_evidence
    measured = d['result']
    queue = d['definition']['dates']
    chosen = d['definition'].get('comparison_dates', queue)
    records_by_date = {row['date']: row for row in d['days']}
    all_worker_cpu = []
    for day in queue:
        cpu = records_by_date[day]['worker_cpu']
        if cpu['schema_version'] != 'factor-source-worker-cpu-v1' or cpu['date'] != day:
            raise ValueError('per-date CPU evidence differs')
        all_worker_cpu.append(cpu['process_cpu_seconds'])
    by_date = {row['date']: row for row in workload['rows']}
    stratum = lambda size: int(np.searchsorted([18*1024**2, 24*1024**2], size, side='right'))
    extreme_day = '2024-12-30'
    extreme = next(row for row in history['days'] if row['date'] == extreme_day)
    weights, full_weights, dates = [], [], []
    for day in chosen:
        slot = stratum(by_date[day]['bytes'])
        ordinary = [row for row in workload['rows'] if row['date'] != extreme_day and stratum(row['bytes']) == slot]
        total = sum(row['bytes'] for row in ordinary)
        weight = total/by_date[day]['bytes']
        weights.append(weight)
        full_weights.append(sum(row['bytes'] for row in workload['rows'] if stratum(row['bytes']) == slot)/by_date[day]['bytes'])
        record = records_by_date[day]
        cpu = record['worker_cpu']
        if cpu['schema_version'] != 'factor-source-worker-cpu-v1' or cpu['date'] != day:
            raise ValueError('per-date CPU evidence differs')
        dates.append(dict(date=day, stratum=slot, proxy_bytes=by_date[day]['bytes'],
            ordinary_dates=len(ordinary), ordinary_bytes=total, weight=weight,
            worker_cpu_seconds=cpu['process_cpu_seconds'], worker_cpu_by_consumer=cpu['by_consumer'],
            workers_used=cpu['workers_used'], new_worker_starts=cpu['new_worker_starts'],
            allocator_reclaim_attempts=cpu['allocator_reclaim_attempts'], allocator_reclaims=cpu['allocator_reclaims']))
    worker_cpu = np.array([row['worker_cpu_seconds'] for row in dates])
    attributed_cpu = float(np.asarray(all_worker_cpu).sum())
    residual = measured['cpu_seconds']-attributed_cpu
    comparison_cpu = sum(row.get('comparison_thread_cpu_seconds', 0.) for row in measured['finalizations'].values())
    if residual < -1. or comparison_cpu > residual+1.:
        raise ValueError('CPU accounting is inconsistent with the guarded scope')
    residual = max(0., residual)
    production_residual = max(0., residual-comparison_cpu)
    weighted_workers = float(np.dot(weights, worker_cpu))
    # The point model allocates otherwise unassigned CPU in proportion to observed
    # consumer work. The upper model puts all of it in the largest proxy weight.
    share = worker_cpu/attributed_cpu
    ordinary_cpu = weighted_workers + production_residual*float(np.dot(weights, share))
    ordinary_upper = weighted_workers + production_residual*max(weights)
    ordinary_lower = weighted_workers + production_residual*min(weights)
    steady_cpu = steady_wall = 0.
    slots = d['definition']['overlap_days']
    for left, right in zip(measured['samples'], measured['samples'][1:]):
        if len(left['active_dates']) >= slots and len(right['active_dates']) >= slots:
            steady_cpu += right['cpu_seconds']-left['cpu_seconds']
            steady_wall += right['clock']-left['clock']
    if cycle_windows is not None:
        steady_cpu = sum(row['cpu_seconds'] for row in cycle_windows)
        steady_wall = sum(row['wall_seconds'] for row in cycle_windows)
    if not steady_wall or steady_cpu <= 0:
        raise ValueError('no full-inflight interval was measured')
    cores = steady_cpu/steady_wall
    tail_cost, tails = 0., []
    for slot in range(3):
        records = [row for row in history['days'] if row['date'] != extreme_day and stratum(by_date[row['date']]['bytes']) == slot]
        excess = sum(max(0., row['slowest_seconds']-row['cpu_seconds']/cores) for row in records)
        multiplier = sum(row['bytes'] for row in workload['rows'] if row['date'] != extreme_day and stratum(row['bytes']) == slot)/sum(by_date[row['date']]['bytes'] for row in records)
        tail_cost += excess*multiplier
        tails.append(dict(stratum=slot, observed_days=len(records), idle_excess_seconds=excess, workload_multiplier=multiplier))
    cold_path = reference_evidence/'speed-baseline-r02-readback.json'
    cold_days = {row['date']:row for row in json.loads(cold_path.read_text(encoding='utf-8'))['days']}
    observed_query_cost = [sum(row['elapsed_seconds'] for row in records_by_date[day]['query_numeric']) for day in chosen]
    cold_query_cost = [sum(row['elapsed_seconds'] for row in cold_days[day]['query_numeric']) for day in chosen]
    query_cost = list(np.maximum(observed_query_cost, cold_query_cost))
    query_cost[chosen.index('2026-03-19')] = max(query_cost[chosen.index('2026-03-19')],
        sum(row['elapsed_seconds'] for row in meta['first_p75_extraction']['query']))
    query_seconds = float(np.dot(full_weights, query_cost))
    serial_seconds = float(np.dot(full_weights, [records_by_date[day]['timing_seconds']['day_callback']
        + measured['finalizations'][day].get('release_seconds', 0.) for day in chosen]))
    # Canonical completion intervals include source waits, merge/readback and QA.
    # Their weighted wall is a conservative serial-service bound, not date CPU.
    previous, completion_intervals = measured['started'], []
    for day, row in zip(queue, measured['completed'], strict=True):
        if row['date'] != day or row['clock'] < previous:
            raise ValueError('canonical completion clocks differ')
        if day in chosen:
            completion_intervals.append(row['clock']-previous)
        previous = row['clock']
    serial_upper = float(np.dot(full_weights, completion_intervals))
    pipeline = max(ordinary_cpu/cores, query_seconds/2, serial_seconds)
    pipeline_upper = max(ordinary_upper/cores, query_seconds/2, serial_seconds, serial_upper)
    initial_inventory = 601*max(row['inventory_seconds'] for row in measured['finalizations'].values())
    reconciliation = d['inventory_probe']['reconciliation_seconds']
    checks = [*range(50, 601, 50), 601]
    periodic = sum(checks)*reconciliation
    global_probe = d['inventory_probe']['global_inventory']
    full_months = len({row['date'][:7] for row in workload['rows']})
    full_global_objects = full_months + 6
    global_inventory = 601*global_probe['wall_seconds']*math.ceil(full_global_objects/global_probe['objects'])
    clock = lambda row: row.get('business_command_timing', {}).get('active_wall_seconds',
        (datetime.fromisoformat(row['end_ts'].replace('Z','+00:00'))-datetime.fromisoformat(row['start_ts'].replace('Z','+00:00'))).total_seconds())
    preparation = meta['full601_preparation']
    startup = max(0., clock(d['guard'])-measured['wall_seconds']) + clock(d['preparation_guard'])
    startup += (datetime.fromisoformat(preparation['end_ts'].replace('Z','+00:00'))-
        datetime.fromisoformat(preparation['start_ts'].replace('Z','+00:00'))).total_seconds()
    common = extreme['wall_seconds']+tail_cost+initial_inventory+periodic+global_inventory+startup
    forecast, upper = pipeline+common, pipeline_upper+common
    floor = (ordinary_cpu+extreme['cpu_seconds'])/16
    source_paths = [evidence/(attempt+'-readback.json'), reference_evidence/'baseline-metadata.json', cold_path,
        evidence.parent/'2026-10-26-production-pair-sharding-evidence/r05-longtail.json',
        evidence.parent/'2026-10-26-production-pair-sharding-evidence/full601-workload.json', Path(__file__)]
    result = dict(schema_version='szse-full601-overlap-speed-forecast-v2', attempt=attempt,
        revision=d['definition']['revision'], target_hours=32., status='accepted' if upper <= 32*3600 else 'over_target',
        forecast_hours=forecast/3600, forecast_upper_hours=upper/3600,
        compute_floor_hours=floor/3600, gap_from_compute_floor_hours=(forecast-floor)/3600,
        gap_upper_from_compute_floor_hours=(upper-floor)/3600,
        days=dates, measured=dict(wall_seconds=measured['wall_seconds'], cpu_seconds=measured['cpu_seconds'],
            effective_cores=measured['effective_cores'], full_inflight_steady_seconds=steady_wall,
            full_inflight_steady_cores=cores, scope_peak_bytes=d['guard']['scope_memory_peak_bytes']),
        cpu_accounting=dict(attributed_consumer_cpu_seconds=attributed_cpu,
            representative_consumer_cpu_seconds=float(worker_cpu.sum()), residual_scope_cpu_seconds=residual,
            comparison_thread_cpu_seconds=comparison_cpu, comparison_cpu_is_lower_bound=True,
            remaining_residual_cpu_seconds=production_residual, ordinary_cpu_interval_seconds=[ordinary_lower, ordinary_upper],
            allocation='point proportional to consumer CPU; upper assigns all unassigned CPU to the largest stratum weight',
            floor_boundary='CPU/16 of the projected sample policy; includes sample-only detail persistence and other unassigned QA CPU, so it is a diagnostic model floor, not a measured physical minimum for summary-only dates'),
        components=dict(ordinary_cpu_seconds=ordinary_cpu, ordinary_cpu_upper_seconds=ordinary_upper,
            extreme_historical_cpu_seconds=extreme['cpu_seconds'], ordinary_pipeline_hours=pipeline/3600,
            ordinary_pipeline_upper_hours=pipeline_upper/3600, sql_service_hours=query_seconds/3600,
            sql_two_slot_lower_hours=query_seconds/7200, serial_callback_and_release_hours=serial_seconds/3600,
            observed_canonical_interval_upper_hours=serial_upper/3600,
            extreme_historical_day_hours=extreme['wall_seconds']/3600, ordinary_historical_tail_idle_hours=tail_cost/3600,
            initial_inventory_hours=initial_inventory/3600, periodic_full_reconciliation_hours=periodic/3600,
            global_inventory_upper_hours=global_inventory/3600, startup_closing_seconds=startup),
        comparison_wall_seconds=sum(row['comparison_seconds'] for row in measured['finalizations'].values()),
        comparison_work_included=True, sample_policy_upper_bound=True,
        cold_query_accounting=[dict(date=day, observed_service_seconds=observed_query_cost[i],
            first_baseline_service_seconds=cold_query_cost[i], used_service_seconds=float(query_cost[i]))
            for i,day in enumerate(chosen)],
        full_reconciliation=dict(checkpoints=checks, date_checks=sum(checks), per_date_seconds=reconciliation),
        tail_extrapolation=tails, boundaries=[], equivalence=d['comparisons'],
        uncertainty=dict(proxy_cpu_pearson=.9453990129140845,
            historical_cpu_resampling_p95_absolute_error_percent=9.285351508429336,
            extreme_day_not_recomputed=True, old_serial_tail_retained_without_claiming_overlap_savings=True,
            summary_only_dates='598 dates retain summaries; observed sample-day detail cost is conservatively transferred to all strata'),
        sources=[dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()) for path in source_paths])
    if queue != chosen:
        result.update(measurement_dates=queue, representative_dates=chosen,
            warmup_dates=d['definition']['warmup_dates'])
        result['cpu_accounting']['allocation'] = (
            'scope residual excludes all measured dates; point allocation uses all-date consumer CPU shares '
            'and extrapolates representative shares only; upper assigns all residual to the largest representative weight')
    if cycle_windows is not None:
        result['schema_version'] = 'szse-full601-day-cycle-speed-forecast-v3'
        result['measured'].pop('full_inflight_steady_seconds')
        result['measured'].pop('full_inflight_steady_cores')
        result['measured'].update(day_cycle_seconds=steady_wall,
            day_cycle_effective_cores=cores, day_cycles=cycle_windows,
            cycle_boundary='相邻来源日首次准入采样；排除首日填充与末日排空，包含周期内全部交接等待',
            cycle_boundary_uncertainty='采用相同采样定义；边界分辨率受归档采样实际间隔限制')
        if slots > 2:
            result['measured']['cycle_boundary'] = (
                f'相邻来源日首次准入采样；排除前{slots-1}个准入周期的填充与末期排空，包含全部交接等待')
    return result
