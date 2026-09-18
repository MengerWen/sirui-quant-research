"""Read old-factor run metadata, plus local cache sizes; never modify artifacts."""
import collections
import concurrent.futures
import datetime
import json
import os
import pathlib
import time

import boto3
from botocore.config import Config

PREFIX = 'outputs/sirui/old-factor-bank/'
CURRENT = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
cfg = json.loads((pathlib.Path.home() / '.mc/config.json').read_text())['aliases']['quota']
s3 = boto3.client('s3', endpoint_url=cfg['url'], aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'], config=Config(connect_timeout=5,
        read_timeout=10, retries={'max_attempts': 0}, max_pool_connections=4))

def category(key):
    name = key.rsplit('/', 1)[-1]
    if '/derived_day_buckets/' in key:
        if name == 'manifest.json': return 'audit_manifests'
        if name.endswith('.parquet'): return 'audit_' + key.split('/')[-2]
        return 'audit_other'
    for value in ('factor_blocks', 'f40_matches', 'f40_references', 'l2_availability'):
        if '/' + value + '/' in key: return value
    if 'telemetry' in name: return 'telemetry'
    if '/shards/' in key and name.endswith('.parquet'): return 'panel_shards'
    if name == 'result.json': return 'result_json'
    if '/archives/' in key: return 'diagnostic_archives'
    if name.endswith(('.jsonl','.log','.stdout','.stderr','.txt')): return 'logs'
    return 'other'

def inventory(prefix):
    started = time.monotonic()
    result = dict(root=prefix[len(PREFIX):].rstrip('/'), complete=False, objects=0, bytes=0, categories={})
    token = None
    candidates = []
    for _ in range(80):
        args = dict(Bucket='wenjie', Prefix=prefix, MaxKeys=1000)
        if token: args['ContinuationToken'] = token
        try:
            page = s3.list_objects_v2(**args)
        except Exception as err:
            result['error_type'] = type(err).__name__
            break
        for obj in page.get('Contents', []):
            result['objects'] += 1
            result['bytes'] += obj['Size']
            cat = category(obj['Key'])
            row = result['categories'].setdefault(cat, dict(objects=0, bytes=0))
            row['objects'] += 1
            row['bytes'] += obj['Size']
            if obj['Size'] > 100_000 and cat in ('panel_shards','f40_matches','factor_blocks'):
                candidates.append(dict(key=obj['Key'],size=obj['Size'],etag=obj.get('ETag')))
        if not page.get('IsTruncated'):
            result['complete'] = True
            break
        token = page['NextContinuationToken']
        if time.monotonic() - started > 30:
            result['error_type'] = 'time_budget'
            break
    result['seconds'] = time.monotonic() - started
    return result, candidates

began = datetime.datetime.now().astimezone().isoformat()
top = s3.list_objects_v2(Bucket='wenjie',Prefix=PREFIX,Delimiter='/',MaxKeys=1000)
roots = [p['Prefix'] for p in top.get('CommonPrefixes',[]) if p['Prefix'] != PREFIX+CURRENT+'/']
rows, candidates = [], []
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    for result, payloads in pool.map(inventory, roots):
        rows.append(result)
        candidates.extend(payloads)

fingerprints = collections.defaultdict(list)
for o in candidates:
    fingerprints[(o['size'],o['etag'])].append(o['key'])
duplicates = [dict(size=size, etag=etag, paths=paths, redundant_bytes=size*(len(paths)-1))
    for (size,etag),paths in fingerprints.items() if len(paths)>1]
cache = pathlib.Path('/home/wenjie/.cache/sirui-f40')
local = []
for child in sorted(cache.iterdir()):
    if not child.is_dir() or child.is_symlink(): continue
    count = size = 0
    for directory, _, files in os.walk(child, followlinks=False):
        for name in files:
            path = pathlib.Path(directory)/name
            if not path.is_symlink():
                try: size += path.stat().st_size; count += 1
                except FileNotFoundError: pass
    local.append(dict(path=str(child),files=count,bytes=size))
print(json.dumps(dict(observed_at=began,finished_at=datetime.datetime.now().astimezone().isoformat(),
    root_listing_complete=not top.get('IsTruncated'), root_count=len(roots), excluded_current_run=CURRENT,
    complete=all(r['complete'] for r in rows), runs=rows,
    total_bytes=sum(r['bytes'] for r in rows), object_count=sum(r['objects'] for r in rows),
    duplicate_basis='size and ETag candidates only; not SHA256 verification or deletion authorization',
    duplicate_candidate_groups=len(duplicates),
    duplicate_candidate_redundant_bytes=sum(x['redundant_bytes'] for x in duplicates),
    largest_duplicate_candidates=sorted(duplicates,key=lambda x:x['redundant_bytes'],reverse=True)[:15],
    local_ext4_cache=sorted(local,key=lambda x:x['bytes'],reverse=True)),ensure_ascii=True,indent=2))
