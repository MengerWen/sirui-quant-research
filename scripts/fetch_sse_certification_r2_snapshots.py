"""Bounded external snapshot inputs for the SSE correctness certificate."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
from unittest.mock import patch

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import Budget, bounded_snapshot_sql, sha, write
from audit_sse_native_certification_inputs import DATES, A_PREFIXES, ROOT as OLD
from snapshot import io as gateway
from snapshot.query_plan import QueryPlan

ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r2-20261022')
QUEUES = ('buypricequeue', 'buyorderqtyqueue', 'sellpricequeue', 'sellorderqtyqueue')
PRICE_NAMES = ('lastpx', 'lastprice', 'last_price', 'latestprice', 'latest_price', 'tradeprice', 'trade_price', 'newprice')


def describe(table, budget):
    frame = bounded_snapshot_sql('DESCRIBE l2.' + table,
        ('Field', 'Type', 'Null', 'Key', 'Default', 'Extra'), budget,
        stage='sse-r2-schema-' + table)
    return frame.to_dict('records')


def schema(root):
    target = root / 'supplement/schema.json'
    if target.exists():
        value = json.loads(target.read_text())
        names = {row['Field'].lower(): row['Field'] for row in value['history']}
        value['history_last_price'] = next((names[p] for p in PRICE_NAMES if p in names), None)
        write(target, value)
        return value
    budget = Budget(root / 'supplement/query-budget')
    history = describe('official_snapshot_history_raw', budget)
    names = {row['Field'].lower(): row['Field'] for row in history}
    price = next((names[p] for p in PRICE_NAMES if p in names), None)
    value = dict(history=history, history_last_price=price)
    if price is None:
        value['snapshot'] = describe('snapshot', budget)
    write(target, value)
    return value


@contextmanager
def external_gateway(day, columns, *, history, date_column, physical):
    from snapshot import page_processing
    original_group = page_processing.group_code_page
    def grouped(frame, codes):
        if history and not frame.empty:
            frame = frame.copy()
            frame['code'] = frame['code'].astype('string').str.split('.').str[0]
        return original_group(frame, codes)
    def sql(spec):
        if spec.table != 'snapshot' or spec.date != day or spec.code_range is None:
            raise ValueError('external snapshot requires the authorized single-day range')
        lo, hi = spec.code_range
        projection = ','.join('`' + physical.get(c, c) + '`' for c in spec.columns)
        if history:
            start = spec.data_time_intervals[0].start_inclusive
            end = spec.data_time_intervals[0].end_exclusive
            def clock(value):
                return int(str(value)[11:19].replace(':', '')) * 1000
            return (f'SELECT {projection} FROM l2.official_snapshot_history_raw '
                f"WHERE `{date_column}` = '{day}' AND nescsecurityid >= '{lo}.SH' "
                f"AND nescsecurityid <= '{hi}.SH' AND mdtime >= {clock(start)} AND mdtime < {clock(end)}")
        original = original_builder(spec)
        return re.sub(r'\bdata_time\b', 'source_event_time', original)
    original_builder = gateway.build_select_sql
    with patch.dict(gateway.TABLE_COLUMNS, {'snapshot': tuple(columns)}), \
         patch.object(gateway, '_STRING_COLUMNS', gateway._STRING_COLUMNS | set(columns)), \
         patch.object(gateway, 'build_select_sql', sql), \
         patch.object(page_processing, 'group_code_page', grouped):
        yield


def fetch(root, *, dates=DATES, schema_only=False):
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('SSE certificate inputs require wenjie')
    value = schema(root)
    if schema_only:
        print(json.dumps(value), flush=True)
        return
    import pandas as pd
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    history = value['history_last_price'] is not None
    mapping = {'code': 'nescsecurityid'}
    history_names = {row['Field'].lower() for row in value['history']}
    date_column = 'date' if 'date' in history_names else 'trade_date'
    if history:
        base = ('code', 'mdtime', 'numtrades', 'totalvolumetrade', value['history_last_price'])
        source = 'l2.official_snapshot_history_raw'
    else:
        names = {row['Field'].lower() for row in value.get('snapshot', [])}
        base = ('code', 'source_event_time', 'num_trades', 'total_volume', 'last_price')
        depth = tuple(f'{s}_{f}_{i}' for s in ('bid', 'ask') for f in ('price', 'qty') for i in range(1, 11))
        if not set(base + depth) <= names:
            write(root / 'supplement/blocker.json', dict(reason='snapshot_schema_missing_fields',
                required=base + depth, missing=sorted(set(base + depth) - names)))
            return
        source = 'l2.snapshot'
    catalog_path = root / 'supplement/catalog.json'
    catalog = json.loads(catalog_path.read_text()) if catalog_path.exists() else dict(source=source, pages=[])
    budget = Budget(root / 'supplement/query-budget')
    budget.install('sse-r2-supplement')
    registered = json.loads((OLD / 'snapshot-coverage.json').read_text())
    for day in dates:
        entry = next(r for r in registered['days'] if r['date'] == day)
        # The registered universe includes the 43 snapshot-only stock-days.
        members = set()
        for item in entry['pages']:
            if sha(item['path']) != item['sha256']:
                raise ValueError('registered snapshot hash differs: ' + item['path'])
            frame = pd.read_parquet(item['path'], columns=['nescsecurityid'])
            members.update(str(c).split('.')[0] for c in frame.nescsecurityid.unique() if str(c)[:3] in A_PREFIXES)
        for label, begin, end in (('continuous', '09:30:00', '09:35:00'), ('auction', '09:25:00', '09:30:00')):
            columns = base + (QUEUES if history and label == 'auction' else ()) if history else base + depth
            with external_gateway(day, columns, history=history, date_column=date_column, physical=mapping):
                plan = QueryPlan.for_research(day, sorted(members), tables=('snapshot',),
                    columns_by_table={'snapshot': columns},
                    data_time_intervals_by_table={'snapshot': (DataTimeInterval(day+' '+begin, day+' '+end),)})
                for block in plan.code_range_blocks():
                    offset, width = 0, 80
                    while offset < len(block):
                        codes = block[offset:offset+width]
                        offset += len(codes)
                        spec = plan.code_range_spec('snapshot', codes)
                        target = root / 'supplement' / day / f'{label}-{codes[0]}-{codes[-1]}.parquet'
                        prior = next((r for r in catalog['pages'] if r['path'] == str(target)), None)
                        if prior:
                            if sha(target) != prior['sha256']:
                                raise ValueError('supplement hash differs: ' + str(target))
                            metrics = prior['metrics']
                        else:
                            measured = StreamMetrics()
                            frames = load_table_code_range(spec, arrow_threads=4, metrics=measured)
                            frame = pd.concat(frames.values(), ignore_index=True) if frames else pd.DataFrame(columns=columns)
                            data = frame.to_parquet(index=False, compression='zstd')
                            current = sum(r['bytes'] for r in catalog['pages'])
                            if current + len(data) > 1024**3:
                                raise ValueError('supplement exceeds the 1 GiB registered input budget')
                            target.parent.mkdir(parents=True, exist_ok=True)
                            if target.exists():
                                raise ValueError('unregistered supplement file: ' + str(target))
                            target.write_bytes(data)
                            metrics = asdict(measured)
                            item = dict(path=str(target), bytes=len(data), sha256=sha(target), rows=len(frame),
                                date=day, source=source, label=label, columns=columns,
                                interval=[begin, end], code_range=spec.code_range, metrics=metrics)
                            catalog['pages'].append(item)
                            write(catalog_path, catalog)
                            print(json.dumps(dict(event='snapshot_page', date=day, label=label,
                                rows=len(frame), bytes=len(data), codes=spec.code_range)), flush=True)
                        limits = [512]
                        if metrics['bytes_read']:
                            limits.append(int((48 << 20)*len(codes)/metrics['bytes_read']))
                        if metrics['read_rows']:
                            limits.append(int(800000*len(codes)/metrics['read_rows']))
                        width = max(1, min(limits))
    write(root / 'supplement/complete.json', dict(source=source, catalog_sha256=sha(catalog_path),
        rows=sum(r['rows'] for r in catalog['pages']), bytes=sum(r['bytes'] for r in catalog['pages']),
        pages=len(catalog['pages']), revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--dates', nargs='+', default=DATES, choices=DATES)
    parser.add_argument('--schema-only', action='store_true')
    args = parser.parse_args()
    fetch(args.root, dates=args.dates, schema_only=args.schema_only)
