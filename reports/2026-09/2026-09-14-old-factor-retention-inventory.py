"""Read named production objects and print a retention inventory; no remote writes."""
import concurrent.futures
import datetime
import json
import pathlib
import subprocess
import time

import boto3
from botocore.config import Config

BASE = pathlib.Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260913')
RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
PREFIX = 'outputs/sirui/old-factor-bank/' + RUN
connection = json.loads((pathlib.Path.home() / '.mc/config.json').read_text())['aliases']['quota']
client = boto3.client('s3', endpoint_url=connection['url'],
    aws_access_key_id=connection['accessKey'], aws_secret_access_key=connection['secretKey'],
    config=Config(signature_version='s3v4', connect_timeout=5, read_timeout=20,
                  retries={'max_attempts': 1}, max_pool_connections=4))


def head(key):
    return client.head_object(Bucket='wenjie', Key=key)['ContentLength']


def day_row(original):
    day = original['date']
    panel = PREFIX + '/panel_win0930_0935'
    row = {'date': day}
    try:
        for name, suffix in {
            'panel_bytes': f'/shards/date={day}.parquet',
            'telemetry_gzip_bytes': f'/shards/date={day}.telemetry.json.gz',
            'availability_bytes': f'/l2_availability/date={day}/availability.parquet',
            'availability_manifest_bytes': f'/l2_availability/date={day}/availability.manifest.json',
        }.items():
            row[name] = head(panel + suffix)
        response = client.get_object(Bucket='wenjie', Key=panel + f'/factor_blocks/date={day}/manifest.json')
        with response['Body'] as stream:
            body = stream.read()
        manifest = json.loads(body)
        row.update(block_manifest_bytes=len(body), block_count=len(manifest['components']),
            block_payload_manifest_bytes=sum(part['byte_size'] for part in manifest['components']),
            rows=manifest['components'][0]['row_count'])
    except Exception as error:
        row['error'] = type(error).__name__ + ': ' + str(error)
    return row


original = [json.loads(line) for line in (BASE / 'committed-day-storage.jsonl').read_text().splitlines()]
retired = {json.loads(path.read_text())['date'] for path in (BASE / 'audit-retention-outbox').glob('*/retention.json')}
started = time.monotonic()
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    rows = list(pool.map(day_row, original))
totals = {key: sum(row.get(key, 0) for row in rows) for key in (
    'panel_bytes', 'telemetry_gzip_bytes', 'availability_bytes', 'availability_manifest_bytes',
    'block_manifest_bytes', 'block_payload_manifest_bytes', 'block_count', 'rows')}
outbox = {}
for path in (BASE / 'audit-retention-outbox').rglob('*'):
    if path.is_file():
        record = outbox.setdefault(path.name, {'count': 0, 'bytes': 0})
        record['count'] += 1
        record['bytes'] += path.stat().st_size
released = {key: sum(row[key] for row in original if row['date'] in retired)
            for key in ('component_bytes', 'manifest_bytes')}
remaining = {key: sum(row[key] for row in original if row['date'] not in retired)
             for key in ('component_bytes', 'manifest_bytes')}
guard = json.loads(pathlib.Path((BASE / 'production-retention-r03/retention_guard.path').read_text().strip()).read_text())
cache_inventory = {}
for category in ('f40_matches/', 'f40_references/'):
    count = size = 0
    token = None
    truncated = False
    for _ in range(5):
        args = dict(Bucket='wenjie', Prefix=PREFIX + '/' + category, MaxKeys=1000)
        if token:
            args['ContinuationToken'] = token
        response = client.list_objects_v2(**args)
        objects = response.get('Contents', [])
        count += len(objects)
        size += sum(item['Size'] for item in objects)
        truncated = response.get('IsTruncated', False)
        if not truncated:
            break
        token = response['NextContinuationToken']
    cache_inventory[category] = dict(objects=count, bytes=size, partial=truncated)
processes = [line for line in subprocess.check_output(['ps', '-eo', 'pid,ppid,etimes,args'], text=True).splitlines()
    if any(name in line for name in ('scripts/run_open5m_raw_bank.py', 'scripts/retire_open5m_raw_bank_audits.py',
        'scripts/resume_open5m_raw_bank.py', 'continue_after_retention.py')) and 'bash -c' not in line]
revisions = {path: dict(
    revision=subprocess.check_output(['git', '-C', path, 'rev-parse', 'HEAD'], text=True).strip(),
    status=subprocess.check_output(['git', '-C', path, 'status', '--short'], text=True))
    for path in ('/home/wenjie/src/sirui-quant-research', '/home/wenjie/src/sirui-raw-bank-production-2c5cc452')}
print(json.dumps(dict(
    observed_at=datetime.datetime.now().astimezone().isoformat(), run_name=RUN,
    inventory_method='S3 HEAD on four named per-day files; GET compact factor-block manifest; original audit inventory minus locally committed retirement dates',
    inventory_seconds=time.monotonic() - started, day_count=len(rows), totals=totals, dates=rows,
    errors=[row for row in rows if 'error' in row], retired_count=len(retired),
    retired_first=min(retired), retired_last=max(retired), released_original_inventory_bytes=released,
    remaining_original_inventory_bytes=remaining, outbox_files=outbox,
    cache_inventory=cache_inventory, matched_processes=processes, remote_checkouts=revisions,
    retention_guard={key: guard.get(key) for key in ('start_ts', 'end_ts', 'exit_code',
        'killed_by_guard', 'termination_reason', 'resource_usage', 'scope')},
    continuation_status=json.loads((BASE / 'continuation-r04/status.json').read_text()),
), ensure_ascii=False, indent=2))
