"""List only the old-factor result prefix and verify local retention receipts."""
import collections
import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import subprocess
import time

import boto3
from botocore.config import Config

PREFIX = 'outputs/sirui/old-factor-bank/'
RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
BASE = pathlib.Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260913')
cfg = json.loads((pathlib.Path.home() / '.mc/config.json').read_text())['aliases']['quota']
s3 = boto3.client('s3', endpoint_url=cfg['url'], aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'], config=Config(signature_version='s3v4',
        connect_timeout=5, read_timeout=15, retries={'max_attempts': 0}))
started = time.monotonic()
observed = datetime.datetime.now().astimezone().isoformat()
objects = []
listing_errors = []
list_prefix = PREFIX + RUN + '/'
pages = 0
def append_objects(items):
    objects.extend(dict(key=x['Key'][len(PREFIX):], size=x['Size'],
        etag=x.get('ETag', '').strip('"'), modified=x['LastModified'].isoformat())
        for x in items)
leaves = []
pending_prefixes = [list_prefix]
while pending_prefixes:
    prefix = pending_prefixes.pop()
    page = s3.list_objects_v2(Bucket='wenjie', Prefix=prefix, Delimiter='/', MaxKeys=1000)
    pages += 1
    if page.get('IsTruncated'):
        raise ValueError('partition listing needs pagination')
    append_objects(page.get('Contents', []))
    for child in page.get('CommonPrefixes', []):
        key = child['Prefix']
        if '/derived_day_buckets/' in key and '/date=' not in key:
            pending_prefixes.append(key)
        else:
            leaves.append(key)

def list_leaf(prefix):
    token, items, count = None, [], 0
    for _ in range(80):
        args = dict(Bucket='wenjie', Prefix=prefix, MaxKeys=1000)
        if token: args['ContinuationToken'] = token
        try:
            page = s3.list_objects_v2(**args)
        except Exception as err:
            return items, count, dict(prefix=prefix, error_type=type(err).__name__)
        count += 1
        items.extend(page.get('Contents', []))
        if not page.get('IsTruncated'): return items, count, None
        token = page['NextContinuationToken']
    return items, count, dict(prefix=prefix,error_type='page_budget')
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    for items, count, error in pool.map(list_leaf, leaves):
        append_objects(items)
        pages += count
        if error: listing_errors.append(error)
complete = not listing_errors

def category(key):
    name = key.rsplit('/', 1)[-1]
    if '/derived_day_buckets/' in key:
        if name == 'manifest.json': return 'audit_manifests'
        if name.endswith('.parquet'):
            return 'audit_' + key.split('/')[-2]
        return 'audit_other'
    if '/factor_blocks/' in key: return 'factor_blocks'
    if '/f40_matches/' in key: return 'f40_matches'
    if '/f40_references/' in key: return 'f40_references'
    if '/l2_availability/' in key: return 'l2_availability'
    if 'telemetry' in name: return 'telemetry'
    if '/shards/' in key and name.endswith('.parquet'): return 'panel_shards'
    if name == 'result.json': return 'result_json'
    if name.endswith('.jsonl'): return 'jsonl_logs'
    if name.endswith(('.log', '.stdout', '.stderr', '.txt')): return 'text_logs'
    if name.endswith(('.pstats', '.prof')): return 'profiles'
    return 'other'

runs = {}
for obj in objects:
    name = obj['key'].split('/')[0]
    row = runs.setdefault(name, dict(objects=0, bytes=0, categories={}))
    row['objects'] += 1
    row['bytes'] += obj['size']
    cat = category(obj['key'])
    c = row['categories'].setdefault(cat, dict(objects=0, bytes=0))
    c['objects'] += 1
    c['bytes'] += obj['size']

outbox = {}
receipt_checks = []
retired = set()
current_objects = {o['key'][len(RUN) + 1:]: o for o in objects if o['key'].startswith(RUN + '/')}
for path in (BASE / 'audit-retention-outbox').rglob('*'):
    if path.is_file():
        row = outbox.setdefault(path.name, dict(count=0, bytes=0))
        row['count'] += 1
        row['bytes'] += path.stat().st_size
for path in sorted((BASE / 'audit-retention-outbox').glob('*/retention.json')):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    retired.add(receipt['date'])
    retained_ok = all(hashlib.sha256((path.parent / name).read_bytes()).hexdigest() == sha
        for name, sha in receipt['retained_files'].items())
    commit = json.loads((path.parent / 'local_commit.json').read_text())
    root_key = receipt['root'].split('/' + RUN + '/', 1)[1]
    still_listed = sum(root_key + '/' + x['relative_path'] in current_objects for x in receipt['components'])
    receipt_checks.append(dict(date=receipt['date'], full_order_validation=receipt['full_order_validation'],
        retained_hashes_ok=retained_ok, local_commit_ok=commit['receipt_sha256'] == hashlib.sha256(raw).hexdigest(),
        original_components=len(receipt['components']), components_still_listed=still_listed if complete else None,
        archived_manifest_bytes=(path.parent / 'manifest.json.gz').stat().st_size,
        original_manifest_still_listed=(root_key + '/manifest.json' in current_objects) if complete else None))

markers = {}
for suffix in ('result.json', 'FACTOR_BANK_RESULT.json', 'run_identity.json', 'effective_config.json',
               'production_status.json', 'production_retention_status.json'):
    try:
        response = s3.get_object(Bucket='wenjie', Key=PREFIX + RUN + '/' + suffix)
        if response['ContentLength'] > 3_000_000:
            markers[suffix] = dict(size=response['ContentLength'], omitted=True)
            response['Body'].close()
        else:
            with response['Body'] as stream:
                value = json.loads(stream.read())
            keys = ('passed', 'phase', 'status', 'business_revision', 'labels_built', 'build_labels',
                'audit_retention', 'f40_reuse_roots', 'runtime_parameters', 'base_config', 'dates')
            markers[suffix] = {k: (dict(count=len(value[k]), first=value[k][0], last=value[k][-1])
                if k == 'dates' else value[k]) for k in keys if k in value}
    except s3.exceptions.ClientError as err:
        markers[suffix] = dict(error_code=err.response['Error']['Code'])
    except Exception as err:
        markers[suffix] = dict(error_type=type(err).__name__)

duplicate_candidates = collections.defaultdict(list)
for obj in objects:
    if obj['size'] > 100_000 and category(obj['key']) in ('f40_matches', 'panel_shards', 'factor_blocks'):
        duplicate_candidates[(obj['size'], obj['etag'])].append(obj['key'])
duplicates = [dict(size=size, etag=etag, paths=paths, redundant_bytes=size * (len(paths)-1))
    for (size, etag), paths in duplicate_candidates.items() if etag and len(paths) > 1]

guard_path = pathlib.Path((BASE / 'production-retention-r03/retention_guard.path').read_text().strip())
guard = json.loads(guard_path.read_text())
processes = [line for line in subprocess.check_output(['ps','-eo','pid,ppid,etimes,args'], text=True).splitlines()
    if any(name in line for name in ('scripts/run_open5m_raw_bank.py','scripts/retire_open5m_raw_bank_audits.py',
        'scripts/resume_open5m_raw_bank.py','continue_after_retention.py')) and 'bash -c' not in line]
print(json.dumps(dict(observed_at=observed, finished_at=datetime.datetime.now().astimezone().isoformat(),
    prefix=list_prefix, inventory_complete=complete, listing_errors=listing_errors,
    pages=pages, seconds=time.monotonic()-started,
    object_count=len(objects), bytes=sum(x['size'] for x in objects), runs=runs,
    current_run=RUN, current_markers=markers, outbox=outbox, receipt_checks=receipt_checks,
    largest_objects=sorted(objects, key=lambda x:x['size'], reverse=True)[:35],
    duplicate_candidate_basis='equal listed size and ETag only; not a content SHA256 or deletion authorization',
    duplicate_candidate_group_count=len(duplicates),
    duplicate_candidate_redundant_bytes=sum(x['redundant_bytes'] for x in duplicates),
    duplicate_candidate_largest=sorted(duplicates,key=lambda x:x['redundant_bytes'],reverse=True)[:20],
    matched_processes=processes,
    guard={k:guard.get(k) for k in ('start_ts','end_ts','exit_code','killed_by_guard','termination_reason')},
    continuation_status=json.loads((BASE/'continuation-r04/status.json').read_text()),
    current_audit_objects=[x for x in objects if x['key'].startswith(RUN + '/') and '/derived_day_buckets/' in x['key']],
    current_top_level_keys=[x for x in objects if x['key'].startswith(RUN + '/') and '/' not in x['key'][len(RUN)+1:]],
), ensure_ascii=True, indent=2))
