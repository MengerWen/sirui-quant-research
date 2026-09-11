"""只读汇总公司已完成两日的计时与调度记录，不加载 L2 或因子明细。"""

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess


BASE = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank')
REPO = Path('/home/wenjie/src/sirui-quant-research')


def read_json(path, sources):
    payload = path.read_bytes()
    sources.append(dict(path=str(path), bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest()))
    return json.loads(payload)


def collect(day):
    token = day.replace('-', '')
    root = BASE / f'full-6482b8a2-{token}-e8c16q24p1-m80k30-pub16-direct-gzip-r01'
    sources = []
    acceptance = read_json(root / 'FACTOR_BANK_RESULT.json', sources)
    phases = read_json(root / 'performance_phase_breakdown.json', sources)
    config = read_json(root / 'effective_config.json', sources)
    result = read_json(root / 'result.json', sources)
    scheduler_path = root / f'formal_multiwindow/formal_multiwindow_runner_v2/scheduler/scheduler_{day}_{day}.jsonl'
    payload = scheduler_path.read_bytes()
    sources.append(dict(path=str(scheduler_path), bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest()))
    rows = [json.loads(line) for line in payload.splitlines() if line]
    tasks = [row for row in rows if row.get('worker_started_at')]
    run = next(row for row in rows if row.get('record_type') == 'run')
    start = min(row['worker_started_at'] for row in tasks)
    stop = max(row['worker_finished_at'] for row in tasks)
    changes = []
    for row in tasks:
        changes.extend([(row['worker_started_at'], 1), (row['worker_finished_at'], -1)])
    active, previous = 0, start
    busy = defaultdict(float)
    for timestamp, delta in sorted(changes):
        busy[active] += timestamp - previous
        active += delta
        previous = timestamp
    assert active == 0
    assert abs(sum(busy.values()) - (stop - start)) < 1e-4
    interval_seconds = sum(row['worker_finished_at'] - row['worker_started_at'] for row in tasks)
    assert abs(sum(count * seconds for count, seconds in busy.items()) - interval_seconds) < 1e-3
    query_path = root / 'performance/query_telemetry.jsonl'
    payload = query_path.read_bytes()
    sources.append(dict(path=str(query_path), bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest()))
    queries = [json.loads(line) for line in payload.splitlines() if line]
    top = sorted(tasks, key=lambda row: row['worker_execution'], reverse=True)[:10]
    resource = acceptance['guard_resource_evidence']['resource_usage']
    cpu = resource['cpu_usage_seconds']
    columns = ['code', 'input_rows', 'worker_execution', 'queue_wait', 'parent_receive', 'parent_prepare_and_submit']
    return dict(
        date=day, root=str(root), business_revision=acceptance['business_revision'],
        passed=acceptance['business_correctness_passed'], performance_passed=acceptance['performance_passed'],
        business_wall_seconds=acceptance['business_wall_seconds'], resources=resource,
        fixed_work_cpu_lower_bound_seconds=cpu / 16,
        minimum_cpu_reduction_fraction_for_300s=max(0, 1 - 4800 / cpu),
        registered_columns=dict(formal=acceptance['formal_column_count'], diagnostic=acceptance['diagnostic_column_count']),
        scheduler_settings=config['scheduler_settings'],
        scheduler_run={key: run.get(key) for key in ['day_callback_seconds', 'raw_day_parent_retained_bytes_peak',
            'scheduler_initial_queue_fill_seconds', 'streaming_priority_lookahead', 'max_busy_workers_observed',
            'max_compute_tasks_in_flight_observed']},
        worker_span_seconds=stop-start, worker_interval_sum_seconds=interval_seconds,
        worker_busy_wall_seconds=dict(sorted(busy.items())),
        worker_slots_unused_seconds=sum((16-count)*seconds for count, seconds in busy.items()),
        worker_busy_at_most_7_seconds=sum(seconds for count, seconds in busy.items() if count <= 7),
        top_worker_tasks=[dict(**{key: row.get(key) for key in columns},
            start_offset_seconds=row['worker_started_at']-start,
            finish_offset_seconds=row['worker_finished_at']-start,
            reservation_gib=row['input_rows']*30000/1024**3) for row in top],
        runner_phase_seconds=result['runner_phase_seconds'],
        phase_breakdown={key: phases[key] for key in ['scope', 'stock_phase_sums', 'f40_phases',
            'audit_phases', 'scorer_phases', 'publication_component_seconds', 'day_seconds']},
        queries=queries, sources=sources,
    )


days = [collect(day) for day in ('2026-04-22', '2026-01-13')]
snapshot = dict(
    schema_version='old-factor-code-performance-readonly-v1',
    collected_at_utc=datetime.now(timezone.utc).isoformat(),
    server_head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
    server_tracked_dirty_paths=subprocess.check_output(['git', 'diff', '--name-only', 'HEAD'], cwd=REPO, text=True).splitlines(),
    source_kind='Existing completed-run JSON and scheduler records only; no business computation',
    worker_interval_scope='Time inside the worker, including any waits; not CPU utilization',
    days=days,
)
print(json.dumps(snapshot, ensure_ascii=False, indent=2))
