"""Registered single-day Q1 and hot-only Q2 external snapshot projections."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import runpy
import subprocess

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import Budget, sha, write
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
from audit_sse_native_certification_inputs import DATES, A_PREFIXES, ROOT as OLD
from fetch_sse_certification_r2_snapshots import external_gateway
from scan_sse_matching_timestamps_r3 import ROOT, HOT, KNOWN

Q1 = ('code', 'mdtime', 'tradingphasecode', 'exchangedate', 'exchangetime', 'receivedatetime', 'maxpx', 'minpx')
Q2 = ('code', 'mdtime', 'buyorderqueue', 'sellorderqueue', 'buynumordersqueue', 'sellnumordersqueue')
QUEUE_DAYS = ('2024-01-02', '2025-07-01', '2026-06-30')


def members(day):
    coverage = json.loads((OLD / 'snapshot-coverage.json').read_text())
    entry = next(r for r in coverage['days'] if r['date'] == day)
    output = set()
    for item in entry['pages']:
        if sha(item['path']) != item['sha256']:
            raise ValueError('registered snapshot identity differs: ' + item['path'])
        values = pd.read_parquet(item['path'], columns=['nescsecurityid']).nescsecurityid
        output.update(str(c).split('.')[0] for c in values.unique() if str(c)[:3] in A_PREFIXES)
    return sorted(output)


def fetch(args):
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('external inputs require wenjie')
    columns = Q1 if args.kind == 'q1' else Q2
    begin = '09:25:00' if args.kind == 'q1' else '09:30:00'
    storage = args.root / 'q1' if args.kind == 'q1' else HOT / 'q2'
    maximum = (512 << 20) if args.kind == 'q1' else (3 << 30)
    catalog_path = args.root / args.kind / 'catalog.json'
    catalog = json.loads(catalog_path.read_text()) if catalog_path.exists() else dict(
        source='l2.official_snapshot_history_raw', columns=columns, physical_columns=['nescsecurityid', *columns[1:]],
        interval=[begin, '09:35:00'], raw_three_table_persisted=False,
        hot_only=args.kind == 'q2', pages=[])
    if args.kind == 'q2':
        for item in catalog['pages']:
            if item['date'] not in QUEUE_DAYS and item['code_range'][0] != item['code_range'][1]:
                item['use'] = 'diagnostic_only'
    budget = Budget(args.root / args.kind / 'query-budget')
    budget.install('sse-r3-' + args.kind)
    for day in args.dates:
        codes = members(day) if args.kind == 'q1' or day in QUEUE_DAYS else sorted(c for d, c in KNOWN if d == day)
        if not codes:
            continue
        with external_gateway(day, columns, history=True, date_column='trade_date', physical={'code': 'nescsecurityid'}):
            plan = QueryPlan.for_research(day, codes, tables=('snapshot',),
                columns_by_table={'snapshot': columns}, data_time_intervals_by_table={'snapshot': (
                    DataTimeInterval(day+' '+begin, day+' 09:35:00'),)})
            for block in plan.code_range_blocks():
                single_code = args.kind == 'q2' and day not in QUEUE_DAYS
                offset, width = 0, 1 if single_code else 80
                while offset < len(block):
                    selected = block[offset:offset+width]
                    offset += len(selected)
                    spec = plan.code_range_spec('snapshot', selected)
                    target = storage / day / f'{selected[0]}-{selected[-1]}.parquet'
                    prior = next((r for r in catalog['pages'] if r['path'] == str(target)), None)
                    if prior:
                        if not target.exists() or sha(target) != prior['sha256']:
                            raise ValueError('external projection identity differs: ' + str(target))
                        metrics = prior['metrics']
                    else:
                        measured = StreamMetrics()
                        frames = load_table_code_range(spec, arrow_threads=4, metrics=measured)
                        frame = pd.concat(frames.values(), ignore_index=True) if frames else pd.DataFrame(columns=columns)
                        payload = frame.to_parquet(index=False, compression='zstd')
                        if sum(r['bytes'] for r in catalog['pages']) + len(payload) > maximum:
                            raise ValueError('registered external input budget exceeded')
                        if target.exists():
                            raise ValueError('unregistered external input file: ' + str(target))
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(payload)
                        metrics = asdict(measured)
                        item = dict(date=day, source=catalog['source'], columns=catalog['physical_columns'],
                            interval=catalog['interval'], path=str(target), bytes=len(payload), rows=len(frame),
                            sha256=sha(target), code_range=spec.code_range, metrics=metrics)
                        catalog['pages'].append(item)
                        write(catalog_path, catalog)
                        print(json.dumps(dict(event='external_page', kind=args.kind, date=day,
                            code_range=spec.code_range, rows=len(frame), bytes=len(payload))), flush=True)
                    limits = [1 if single_code else 512]
                    if metrics['bytes_read']:
                        limits.append(int((48 << 20) * len(selected) / metrics['bytes_read']))
                    if metrics['read_rows']:
                        limits.append(int(800000 * len(selected) / metrics['read_rows']))
                    width = max(1, min(limits))
    write(args.root / args.kind / 'complete.json', dict(source=catalog['source'],
        catalog_sha256=sha(catalog_path), rows=sum(r['rows'] for r in catalog['pages']),
        bytes=sum(r['bytes'] for r in catalog['pages']), pages=len(catalog['pages']),
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--kind', choices=('q1', 'q2'), required=True)
    parser.add_argument('--dates', nargs='+', choices=DATES, default=DATES)
    fetch(parser.parse_args())
