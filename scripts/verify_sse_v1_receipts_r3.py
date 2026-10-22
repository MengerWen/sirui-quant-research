"""Replay one v1 day in the retained r2 comparison namespace, including hashes."""
from concurrent.futures import ProcessPoolExecutor,as_completed
import hashlib
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess
import sys

os.environ['PYTHONDONTWRITEBYTECODE']='1'
for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','ARROW_NUM_THREADS'):
    os.environ[name]='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import sha,write
from audit_sse_native_certification_inputs import A_PREFIXES,CacheIntegrityError
import certify_sse_native_replay_r2 as r2
from certify_sse_native_replay_r3 import R2,old_receipts
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO


def main():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('v1 verification requires wenjie')
    day='2026-06-01'
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('input admission identity differs')
    audit=json.loads(audit_path.read_text())
    prior=old_receipts(day)
    r2.IDENTITY=json.loads((R2/'identity.json').read_text())['identity_sha256']
    HOT.mkdir(exist_ok=True)
    paths=r2.stage_day(day,audit,HOT)
    r2.load_day(day,paths,R2)
    codes=set(r2.SNAPSHOTS)|set().union(*(set(x) for x in r2.INDICES.values()))
    codes=sorted((c for c in codes if c[:3] in A_PREFIXES),key=lambda c:(-prior.get(c,{}).get('wall_seconds',0),c))
    rows=[]
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        for future in as_completed([pool.submit(r2.certify_stock,c) for c in codes]):
            row=future.result()
            row['historical_snapshot_only_identity']=prior[row['code']]['historical_snapshot_only_identity']
            rows.append(row)
    r2.save_day(ROOT/'v1'/f'{day}.jsonl.gz',rows)
    with gzip.open(ROOT/'v1'/f'{day}.jsonl.gz','rt') as stream:
        rows=[json.loads(line) for line in stream]
    differences=[]
    scientific=[]
    for row in sorted(rows,key=lambda r:r['code']):
        old=prior[row['code']].copy()
        new=row.copy()
        for record in (old,new):
            record.pop('wall_seconds',None)
            record.pop('cpu_seconds',None)
        scientific.append(new)
        if old!=new:
            differences.append(dict(code=row['code'],fields=[k for k in set(old)|set(new) if old.get(k)!=new.get(k)]))
    expected=[]
    for row in sorted(prior.values(),key=lambda r:r['code']):
        row=row.copy();row.pop('wall_seconds',None);row.pop('cpu_seconds',None)
        expected.append(row)
    digest=lambda r:hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest()
    receipt=dict(date=day,stock_days=len(rows),scientific_records_exact_equal=not differences,
        differences=differences,prior_scientific_sha256=digest(expected),current_scientific_sha256=digest(scientific),
        comparison_namespace=r2.IDENTITY,
        comparison_namespace_meaning='retained r2 certificate/input provenance; execution identity recorded separately',
        excluded_fields=['wall_seconds','cpu_seconds'],
        execution_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        execution_source_hashes={name:sha(REPO/name) for name in ('scripts/certify_sse_native_replay_r2.py',
            'lv2_snapshot_workspace/src/snapshot/replay/options.py','lv2_snapshot_workspace/src/snapshot/sse_orderbook.py',
            '因子/algobench/src/algobench/sse_reconstruction.py','因子/algobench/src/algobench/event_prestate.py',
            '因子/algobench/src/algobench/event_prestate_accel.py','lv2_snapshot_workspace/src/snapshot/events.py')})
    write(ROOT/'v1/verification.json',receipt)
    r2.remove_day(HOT/day,paths,ROOT/'v1')
    print(json.dumps({k:v for k,v in receipt.items() if k!='differences'}),flush=True)


def compare_only():
    day='2026-06-01'
    path=ROOT/'v1/verification.json'
    receipt=json.loads(path.read_text())
    prior=old_receipts(day)
    with gzip.open(ROOT/'v1'/f'{day}.jsonl.gz','rt') as stream:
        rows=[json.loads(line) for line in stream]
    clean=lambda r:{k:v for k,v in r.items() if k not in ('wall_seconds','cpu_seconds')}
    current={r['code']:clean(r) for r in rows}
    expected={k:clean(v) for k,v in prior.items()}
    differences=[dict(code=c,fields=[k for k in set(current[c])|set(expected[c]) if current[c].get(k)!=expected[c].get(k)])
        for c in sorted(current) if current[c]!=expected[c]]
    if set(current)!=set(expected):raise ValueError('v1 persisted comparison coverage differs')
    digest=lambda v:hashlib.sha256(json.dumps([v[c] for c in sorted(v)],sort_keys=True).encode()).hexdigest()
    receipt.update(scientific_records_exact_equal=not differences,differences=differences,
        prior_scientific_sha256=digest(expected),current_scientific_sha256=digest(current),
        comparison_representation='persisted canonical JSON; exact fields and serialized identity hashes',
        current_receipt_sha256=sha(ROOT/'v1'/f'{day}.jsonl.gz'),
        comparison_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    write(path,receipt)
    print(json.dumps(dict(scientific_records_exact_equal=not differences,differences=len(differences),
        scientific_sha256=receipt['current_scientific_sha256'])),flush=True)


if __name__=='__main__':
    compare_only() if '--compare-only' in sys.argv else main()
