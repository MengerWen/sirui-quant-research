"""Estimate one calendar month of announcement metadata before the approved full download."""
from __future__ import annotations

import argparse
from datetime import date
import json
import math
from pathlib import Path
import sys

import download_factor_candidates_batch3b as shared
from algobench.anchors.rqdata_fetch import _reset_index
from algobench.read_cache import release_read_cache

SAMPLE_START = '2026-04-01'
SAMPLE_END = '2026-04-30'
FULL_START = '2022-01-01'
FULL_END = '2026-10-30'
BATCH_CODES = 64
REQUIRED = {'order_book_id', 'info_date', 'title', 'category', 'info_type', 'create_tm'}


def source_schema(ledger):
    rows = [r for r in ledger.value['results'] if r['category'] == 'announcement_probe']
    if len(rows) != 5 or any(r['status'] != 'sampled' for r in rows):
        raise ValueError('five completed announcement probes are required')
    nonempty = [r['summary'] for r in rows if r['summary']['rows']]
    if not nonempty:
        raise ValueError('announcement probes have no schema witness')
    columns = []
    for summary in nonempty:
        available = set(summary['columns']) | set(summary.get('index_names', []))
        if not REQUIRED <= available:
            raise ValueError('announcement response lacks required fields: '+str(sorted(REQUIRED-available)))
        timing = summary['fields'].get('create_tm', summary.get('index_fields', {}).get('create_tm', {}))
        if timing.get('numeric_time_unit_unverified'):
            raise ValueError('create_tm numeric unit has not been verified')
        columns.extend(c for c in [*summary.get('index_names', []), *summary['columns']]
                       if c is not None and c not in columns)
    return columns


def normalize_response(value, codes, start, end, schema):
    import pandas as pd
    if value is None:
        return pd.DataFrame(columns=schema)
    frame = _reset_index(value).reset_index(drop=True)
    if frame.empty:
        return frame
    if not REQUIRED <= set(frame):
        raise ValueError('announcement response schema changed after the small probes')
    if not frame.order_book_id.astype(str).isin(codes).all():
        raise ValueError('announcement response exceeds requested companies')
    stamps = pd.to_datetime(frame.info_date.astype('string'), format='mixed', errors='coerce')
    if (stamps.isna().any() or not stamps.dt.strftime('%Y-%m-%d').between(start, end).all()
            or not stamps.eq(stamps.dt.normalize()).all()):
        raise ValueError('announcement publication dates exceed requested calendar dates or date precision')
    return frame


def sample_projection(*, rows, file_bytes, quota_bytes, network_bytes):
    if rows <= 0 or any(v < 0 for v in (file_bytes, quota_bytes, network_bytes)):
        raise ValueError('sample month is empty or byte counters are invalid')
    sample_days = (date.fromisoformat(SAMPLE_END)-date.fromisoformat(SAMPLE_START)).days+1
    full_days = (date.fromisoformat(FULL_END)-date.fromisoformat(FULL_START)).days+1
    factor = full_days/sample_days
    by_basis = {k: math.ceil(v*factor) for k, v in dict(
        file=file_bytes, quota=quota_bytes, network=network_bytes).items()}
    projected = max(by_basis.values())
    return dict(sample_start=SAMPLE_START, sample_end=SAMPLE_END, sample_calendar_days=sample_days,
        full_start=FULL_START, full_end=FULL_END, full_calendar_days=full_days,
        factor=factor, sample_rows=rows, sample_file_bytes=file_bytes, sample_quota_bytes=quota_bytes,
        sample_network_bytes=network_bytes, projected_rows=math.ceil(rows*factor),
        projected_bytes_by_basis=by_basis, projected_bytes=projected, limit_bytes=2 << 30,
        full_download_allowed=projected <= 2 << 30,
        limitation='one peak reporting month extrapolation; not a statistical upper confidence bound')


def request_month(requests, downloads, codes, start, end, schema, admit, *, batch_codes=BATCH_CODES):
    for offset in range(0, len(codes), batch_codes):
        chunk = codes[offset:offset+batch_codes]
        parameters = dict(codes=chunk, start=start, end=end, fields='all_returned', market='cn')
        downloads.request(requests, 'get_announcement', parameters,
            lambda: requests.client.get_announcement(chunk, start_date=start, end_date=end),
            lambda value: normalize_response(value, chunk, start, end, schema), 'announcements',
            max(1000, len(chunk)*31*10), admit)


def full_request_memory(downloads, codes):
    """Use signed peak-month responses to admit at most four contiguous small chunks."""
    import pandas as pd
    chunks = [codes[i:i+BATCH_CODES] for i in range(0, len(codes), BATCH_CODES)]
    sample = [p for p in downloads.value['parts'] if p['stage'] == 'announcements'
              and p['parameters']['start'] == SAMPLE_START and p['parameters']['end'] == SAMPLE_END]
    by_codes = {tuple(p['parameters']['codes']):p for p in sample}
    if len(by_codes) != len(sample) or set(by_codes) != {tuple(c) for c in chunks}:
        raise ValueError('signed estimate month does not cover exactly the approved company chunks')
    memory = []
    for chunk in chunks:
        part = by_codes[tuple(chunk)]
        downloads.existing(part['request_key'])
        path = downloads.root/part['path']
        frame = pd.read_parquet(path)
        memory.append(int(frame.memory_usage(index=True, deep=True).sum()))
        del frame
        release_read_cache(path)
    base = 512 << 20
    for multiplier in (4, 1):
        peak = max(sum(memory[i:i+multiplier]) for i in range(0, len(memory), multiplier))*8+base
        if peak <= 6 << 30:
            return dict(batch_codes=BATCH_CODES*multiplier, estimated_response_peak_bytes=peak,
                memory_high_bytes=6 << 30, memory_max_bytes=8 << 30,
                basis='signed peak-month deep dataframe bytes; eight live images plus 512MiB baseline',
                sample_reused=True, sample_parts=len(sample))
    raise ValueError('announcement request memory admission failed')


def estimate(root, downloads, ledger, current_network):
    parts = [p for p in downloads.value['parts'] if p['stage'] == 'announcements'
             and p['parameters']['start'] == SAMPLE_START and p['parameters']['end'] == SAMPLE_END]
    events = []
    path = root/'requests/requests.jsonl'
    for line in path.read_text(encoding='utf-8').splitlines():
        event = json.loads(line)
        parameters = event.get('parameters', {})
        if (event['status'] == 'complete' and event['method'] == 'get_announcement'
                and parameters.get('start') == SAMPLE_START and parameters.get('end') == SAMPLE_END):
            events.append(event)
    release_read_cache(path)
    if len(events) != len(parts):
        raise ValueError('sample API and signed part coverage differ')
    if any(e['quota_bytes_delta'] < 0 for e in events):
        raise ValueError('sample quota counter reset inside a request; byte estimate is unverified')
    previous = [s['network']['received_payload_bytes'] for s in ledger.value.get('network_sessions', [])
                if s['stage'] == 'announcement_sample']
    return sample_projection(rows=sum(p['rows'] for p in parts),
        file_bytes=sum(p['bytes'] for p in parts), quota_bytes=sum(e['quota_bytes_delta'] for e in events),
        network_bytes=sum(previous)+current_network['received_payload_bytes'])


def run(args):
    def collect(requests, ledger, budget):
        import pandas as pd
        metadata = shared.read_metadata(args.metadata)
        schema = source_schema(ledger)
        downloads = shared.Downloads(args.root, args.revision)
        codes = metadata['announcement_codes']
        admit = lambda: shared.probe.prior.admit(args.account, args.revision)
        if args.stage == 'announcement_sample':
            existing = downloads.value['stages'].get('announcement_sample', {})
            if existing.get('complete'):
                print(json.dumps(existing))
                return
            request_month(requests, downloads, codes, SAMPLE_START, SAMPLE_END, schema, admit)
            projection = estimate(args.root, downloads, ledger, budget.snapshot())
            projection['complete'] = True
            downloads.value['stages']['announcement_sample'] = projection
            downloads.save()
            print(json.dumps(projection))
            return
        projection = downloads.value['stages'].get('announcement_sample', {})
        if not projection.get('complete') or not projection['full_download_allowed']:
            raise ValueError('full announcement download has not passed the one-month 2GiB gate')
        memory = full_request_memory(downloads, codes)
        downloads.value['stages']['announcement_full_admission'] = memory
        downloads.save()
        for month in pd.period_range(FULL_START[:7], FULL_END[:7], freq='M'):
            start = max(FULL_START, month.start_time.date().isoformat())
            end = min(FULL_END, month.end_time.date().isoformat())
            if (start, end) == (SAMPLE_START, SAMPLE_END):
                continue
            request_month(requests, downloads, codes, start, end, schema, admit,
                          batch_codes=memory['batch_codes'])
        downloads.value['stages']['announcements'] = dict(complete=True, first=FULL_START, last=FULL_END,
            codes=len(codes), schema=schema, accepted_asof_limitation=True, request_memory=memory)
        downloads.save()
    shared.probe.with_client(args, collect)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['announcement_sample', 'announcements'])
    p.add_argument('--account', choices=['wenjie', 'wangly'], required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--confirmed-at', required=True)
    p.add_argument('--server-clock-lead-seconds', type=float, required=True)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--metadata', type=Path, required=True)
    try:
        run(p.parse_args())
    except shared.probe.QuotaWait:
        print(json.dumps(dict(status='waiting_daily_quota')))
        sys.exit(75)
