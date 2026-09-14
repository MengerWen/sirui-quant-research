"""Aggregate a read-only historical object inventory, preserving scope and byte counts."""
import collections
import gzip
import json
import pathlib
import sys

source = pathlib.Path(sys.argv[1])
rows = []
metadata = []
opener = gzip.open if source.suffix == '.gz' else open
for line in opener(source, 'rt', encoding='utf-8-sig'):
    try:
        row = json.loads(line)
    except json.JSONDecodeError:
        continue
    if row.get('record') == 'object':
        rows.append(row)
    elif row.get('record'):
        metadata.append(row)
groups = collections.defaultdict(lambda: [0, 0])
runs = collections.defaultdict(lambda: [0, 0])
categories = collections.defaultdict(lambda: [0, 0])
duplicates = collections.defaultdict(list)
for row in rows:
    key, size = row['key'], row['size']
    group = '/'.join(key.split('/')[:3])
    run = '/'.join(key.split('/')[:4])
    for mapping, name in ((groups, group), (runs, run)):
        mapping[name][0] += 1
        mapping[name][1] += size
    if key.endswith('.telemetry.json'): category = 'day_telemetry_json'
    elif '/scheduler/' in key: category = 'scheduler'
    elif key.endswith('.tar.gz'): category = 'tar_gz'
    elif '/factor_blocks/' in key: category = 'factor_blocks'
    elif '/shards/' in key and key.endswith('.parquet'): category = 'shards_parquet'
    elif '/.performance_cache/' in key: category = 'performance_cache'
    elif key.endswith('.log'): category = 'log'
    else: category = 'other'
    categories[group + '|' + category][0] += 1
    categories[group + '|' + category][1] += size
    if size > 1000000 and row.get('etag'):
        duplicates[(size, row['etag'])].append(key)
result = dict(source=str(source), metadata=metadata, objects=len(rows), bytes=sum(r['size'] for r in rows),
    groups=dict(sorted(groups.items(), key=lambda x: -x[1][1])),
    runs=dict(sorted(runs.items(), key=lambda x: -x[1][1])), categories=dict(categories),
    largest=sorted(rows,key=lambda x:-x['size'])[:80],
    duplicate_etag_candidates=sorted([dict(size=size, etag=etag, keys=keys,
        excess_bytes=size*(len(keys)-1)) for (size,etag),keys in duplicates.items() if len(keys)>1],
        key=lambda x:-x['excess_bytes']))
stem=source.name.removesuffix('.gz').removesuffix('.jsonl')
target=source.with_name(stem+'-summary.json')
target.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(dict(summary=str(target), objects=result['objects'],bytes=result['bytes'],
    completion=[m for m in metadata if m['record']=='completion'],groups=result['groups']),ensure_ascii=True,indent=2))
