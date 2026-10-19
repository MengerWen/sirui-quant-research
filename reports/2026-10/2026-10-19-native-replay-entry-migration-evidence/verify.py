"""从已导出的不可逆认证摘要复核覆盖、通过条件与源码身份。"""
import hashlib
import json
from pathlib import Path
import subprocess

EVIDENCE = Path(__file__).resolve().parent
ROOT = EVIDENCE.parents[2]


def read(name):
    return json.loads((EVIDENCE/name).read_text(encoding='utf-8'))


full,first,consumer = map(read,('final-certificate.json','real-full-day-certificate.json','consumer-certificate.json'))
rows = full['full_day']['records']
passed = [row for row in rows if row['status'] == 'invariants_passed']
fixed = [row for row in rows if row['role'] == 'fixed-sample']
assert len(rows) == 14 and len(passed) == 13 and len(fixed) == 12
assert all(row['status'] == 'invariants_passed' for row in fixed)
assert all(row['source']['canonical_sha256'] == old['source']['canonical_sha256']
    for row,old in zip(rows,first['full_day']['records']))
assert all(not row['strict_invariants']['counts'] and not row['strict_invariants']['conservation_violations']
    and not row['independent_ledger_state_differences'] and not row['public_full_day']['different_full_books']
    and row['terminal_trade_statistics']['equal'] for row in passed)
assert all(row['external_ten_levels']['heldout_equal'] == row['external_ten_levels']['heldout_compared']
    and row['external_ten_levels']['interval_compatible'] == row['external_ten_levels']['interval_compared'] for row in passed)
assert all(row['numeric_open5m']['status'] == 'exact' for row in fixed)
assert rows[-1]['status'] == 'rejected' and rows[-1]['raw_ledger']['unknown_references'] == 806
assert len([row for row in consumer['records'] if row['status'] == 'exact']) == 4 and consumer['new_queries'] == 0
assert '170 passed' in (EVIDENCE/'consumer-server.log').read_text(encoding='utf-8')
for name in ('final-guard.json','consumer-guard.json','real-full-day-guard.json'):
    guard = read(name)
    assert guard['exit_code'] == 0 and guard['killed_by_guard'] is False
receipt = read('cleanup-receipt.json')
assert receipt['remaining_exists'] is False and receipt['active_references'] == []
assert all('ActiveState=inactive' in state for state in receipt['scope_states'].values())

core = ['lv2_snapshot_workspace/src/snapshot/'+name for name in
    ('snapshot.py','auction.py','sessions.py','events.py','sse_orderbook.py')]
core += ['因子/algobench/src/algobench/'+name for name in
    ('szse_replay.py','replay_options.py','visible_order_flow.py','event_prestate.py','event_prestate_accel.py')]
hashes = {}
for name in core:
    original = subprocess.check_output(['git','show',full['source_commit']+':'+name],cwd=ROOT)
    deployed = subprocess.check_output(['git','show',consumer['source_commit']+':'+name],cwd=ROOT)
    assert original == deployed
    hashes[name] = hashlib.sha256(deployed).hexdigest()


def stable(benchmark):
    return [{key:value for key,value in row.items() if key not in
        ('wall_seconds','cpu_seconds','peak_rss_bytes')} for row in benchmark['records']]


assert stable(full['benchmarks'][0]) == stable(full['benchmarks'][1]) == stable(full['benchmarks'][2])
result = dict(passed=True,full_day_code_sha=full['source_commit'],consumer_code_sha=consumer['source_commit'],
    unchanged_core_git_blobs=hashes,source_identity_repeated=True,
    full_day_input_events=sum(sum(row['source']['rows'].values()) for row in rows),
    accepted_input_events=sum(sum(row['source']['rows'].values()) for row in passed),
    fixed_numeric_rows=sum(row['numeric_open5m']['rows'] for row in fixed),
    heldout_ten_level_samples=sum(row['external_ten_levels']['heldout_compared'] for row in passed),
    continuous_compatible_samples=sum(row['external_ten_levels']['interval_compared'] for row in passed),
    consumer_checked_event_states=sum(row.get('checked_event_states',0) for row in consumer['records']),
    consumer_checked_bars=sum(row.get('checked_bars',0) for row in consumer['records']),
    benchmark_summaries_identical=True,factor_recomputation=False,source_rows_exported=False)
result['files'] = {path.name:dict(bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    for path in EVIDENCE.iterdir() if path.is_file() and path.name != 'verification.json'}
(EVIDENCE/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps({key:value for key,value in result.items() if key not in ('files','unchanged_core_git_blobs')},ensure_ascii=True))
