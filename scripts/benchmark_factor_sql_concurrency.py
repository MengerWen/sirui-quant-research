"""One bounded SQL concurrency grade, verified against all nine H1 content SHAs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.durable_control import durable_json
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import sha
from snapshot.account_sql import account_sql_limit, configure_account_sql
import verify_factor_computation_sse_inputs as verify


def comparison_summary(reference, records):
    rows = []
    for day in verify.DATES:
        baseline = reference['days'][day]['record']
        current = records[day]
        if not baseline['passed'] or not current['passed']:
            raise ValueError('H1 or current input comparison was not accepted')
        for table in verify.TABLES:
            left = next(row for row in baseline['comparisons'] if row['table'] == table)
            right = next(row for row in current['comparisons'] if row['table'] == table)
            if (left['current_sha256'] != right['current_sha256'] or
                    left['current_rows'] != right['current_rows'] or not right['equal']):
                raise ValueError(f'H1 content SHA differs: {day}/{table}')
            rows.append(dict(date=day, table=table, rows=right['current_rows'],
                             sha256=right['current_sha256'], equal=True))
    wall = sum(row['query_scope_wall_seconds'] for row in records.values())
    cpu = sum(row['query_scope_cpu_seconds'] for row in records.values())
    return dict(comparisons=rows, query_wall_seconds=wall, query_cpu_seconds=cpu,
        query_effective_cores=cpu/wall, rows_per_second=sum(row['rows'] for row in rows)/wall,
        query_bytes=sum(t['bytes_read'] for r in records.values() for t in r['telemetry']['tables']),
        memory_peak_bytes=max(c['memory_peak_bytes'] for r in records.values() for c in r['comparisons']))


def run(args):
    if os.name != 'posix' or os.getuid() != 1005:
        raise ValueError('the H1 SQL benchmark requires wenjie')
    run_id = args.run_id
    if not run_id or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in run_id):
        raise ValueError('run id must be lowercase alphanumeric with hyphens')
    control = Path('/home/wenjie/.local/state/sirui/factor-speed-20261026')/run_id
    output = Path('/home/wenjie/hdd-store/outputs/sirui/factor-speed-20261026')/run_id
    hot = Path('/tmp/wenjie-factor-speed-20261026')/run_id
    if control.exists() or hot.exists():
        raise ValueError('SQL grade requires fresh control and reference roots')
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    if publication.read_json(output/'grade.json', optional=True) is not None:
        raise ValueError('SQL grade already has a retained result')
    reference_path = verify.REPO/'reports/2026-10/2026-10-26-factor-computation-evidence/h1-inputs-complete.json'
    reference = json.loads(reference_path.read_text())
    live = publication.read_json(verify.OUTPUT/'complete.json', with_sha256=True)
    if live[1] != reference['complete_sha256'] or not live[0]['passed']:
        raise ValueError('persistent H1 completion differs')
    # Reuse the certified reference restoration, exact comparison and per-SQL budget.
    verify.CONTROL, verify.OUTPUT, verify.HOT = control, output, hot
    previous = account_sql_limit()
    changed = configure_account_sql(args.limit)
    try:
        verify.run(args.expected_revision)
        records = {day:publication.read_json(output/(day+'.json')) for day in verify.DATES}
        result = dict(limit=args.limit, configuration=changed, previous_limit=previous,
            revision=args.expected_revision, h1_evidence_sha256=sha(reference_path),
            **comparison_summary(reference, records))
        queries = [json.loads(line) for line in (control/'query-budget/queries.jsonl').read_text().splitlines()]
        result['sql_return_seconds'] = [row['drain_seconds'] for row in queries]
        result['query_count'] = len(queries)
        result['sql_timing_boundary'] = 'mysql process creation through drain and client exit; excludes slot wait and parsing'
        result['sql_first_byte_seconds'] = [row['sql_first_byte_seconds'] for row in queries]
        result['sql_lock_wait_seconds'] = sum(row['sql_lock_wait_seconds'] for row in queries)
        result['passed'] = True
        durable_json(control/'grade.json', result)
        publication.upload(control/'grade.json', output/'grade.json')
        if publication.readback_sha256(output/'grade.json') != sha(control/'grade.json'):
            raise ValueError('SQL grade receipt readback differs')
        print(json.dumps(result), flush=True)
    finally:
        configure_account_sql(previous)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--limit', type=int, required=True, choices=range(1,17))
    parser.add_argument('--run-id', required=True)
    run(parser.parse_args())
