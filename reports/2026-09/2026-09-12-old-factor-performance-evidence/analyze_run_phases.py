"""分段读取已验收日的阶段遥测，避免展开整个大型 manifest。"""
import collections
import gzip
import hashlib
import json
from pathlib import Path
import sys


def array_rows(path, key):
    marker = '"' + key + '":['
    decoder = json.JSONDecoder()
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        buffer = ''
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                raise ValueError('missing telemetry array: ' + key)
            buffer += chunk
            position = buffer.find(marker)
            if position >= 0:
                buffer = buffer[position + len(marker):]
                break
            buffer = buffer[-len(marker):]
        while True:
            buffer = buffer.lstrip()
            if buffer.startswith(']'):
                return
            if buffer.startswith(','):
                buffer = buffer[1:].lstrip()
            try:
                value, end = decoder.raw_decode(buffer)
            except json.JSONDecodeError:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    raise ValueError('incomplete telemetry array: ' + key)
                buffer += chunk
                continue
            yield value
            buffer = buffer[end:]


root = Path(sys.argv[1])
acceptance = json.loads((root / 'FACTOR_BANK_RESULT.json').read_text())
comparison = json.loads((root / 'factor_exact_comparison.json').read_text())
assert acceptance['passed'] and comparison['passed']
result = json.loads((root / 'result.json').read_text())
reference = result['factor_manifests'][0]['manifest_reference']
path = Path(reference['path'])
with path.open('rb') as handle:
    assert hashlib.file_digest(handle, 'sha256').hexdigest() == reference['sha256']
phases = list(array_rows(path, 'stock_day_phase_rows'))
scorers, audits, f40, bbo = (collections.Counter() for _ in range(4))
stocks = {}
for stock in array_rows(path, 'stock_proxy_bank_telemetry'):
    scorers.update(stock.get('scorer_execution_seconds', {}))
    audits.update(stock.get('audit_phase_seconds', {}))
    for row in stock.get('f40_matching', []):
        f40.update(row.get('phase_seconds', {}))
    for row in stock.get('bbo_matching', []):
        for key in ('response_seconds', 'matching_seconds', 'matching_graph_edges', 'positive_response_candidates'):
            bbo[key] += row.get(key, 0)
    stocks[stock['code']] = {key: stock.get(key) for key in
        ('scorer_execution_seconds', 'audit_phase_seconds', 'bbo_matching', 'f40_matching')}
bins = {}
for lower, upper in [(0, 1000), (1000, 5000), (5000, 25000), (25000, 100000), (100000, 10000000)]:
    selected = [row for row in phases if lower <= row.get('event_rows', 0) < upper]
    bins[f'{lower}-{upper}'] = dict(count=len(selected), phase_sums={key: sum(row.get(key, 0) for row in selected)
        for key in ('worker_total', 'shared_artifact_build_total', 'scorer_total', 'aggregation_total', 'event_rows', 'accepted_pair_count')})
top = sorted(phases, key=lambda row: -row.get('worker_total', 0))[:12]
medium = sorted((row for row in phases if 5000 <= row.get('event_rows', 0) < 25000),
    key=lambda row: row.get('worker_total', 0))
representatives = medium[len(medium)//2:len(medium)//2 + 3]
report = dict(business_revision=acceptance['business_revision'], manifest_reference=reference,
    business_wall_seconds=acceptance['business_wall_seconds'],
    resource_usage=acceptance['guard_resource_evidence']['resource_usage'],
    scope='complete-universe sums of worker wall times; nested phases are not additive',
    phase_sums={key:sum(row.get(key, 0) for row in phases) for key, value in phases[0].items() if isinstance(value,(int,float))},
    scorers=scorers.most_common(), audits=audits.most_common(), f40=dict(f40), bbo=dict(bbo),
    input_size_bins=bins, top_stocks=top, medium_representatives=representatives,
    selected_stock_telemetry={row['code']:stocks.get(row['code']) for row in top + representatives})
destination = root / 'performance_phase_summary.json'
destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({key:report[key] for key in ('business_wall_seconds','phase_sums','input_size_bins','scorers','audits','bbo','medium_representatives')},ensure_ascii=False))
