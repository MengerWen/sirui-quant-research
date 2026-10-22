"""Verify parallel equivalence and publish bounded certification evidence."""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
from datetime import datetime,timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import sha,write
from fetch_sse_certification_r2_snapshots import ROOT
from report_sse_native_certification_r2 import report


def guard(root,name):
    pointer=root/(name+'-guard.pointer')
    value=json.loads(Path(pointer.read_text().strip()).read_text())
    if value['exit_code'] or value['killed_by_guard']:
        raise ValueError('guard did not finish successfully: '+name)
    return value


def pilot_records(root,workers):
    records=[]
    for day in ('2024-10-08','2026-06-01'):
        with gzip.open(root/'receipts'/f'{day}-pilot-{workers}.jsonl.gz','rt') as stream:
            records.extend(json.loads(line) for line in stream)
    for row in records:
        row.pop('wall_seconds',None)
        row.pop('cpu_seconds',None)
    return sorted(records,key=lambda r:(r['date'],r['code']))


def check_pilots(root):
    baseline=pilot_records(root,4)
    digest=hashlib.sha256(json.dumps(baseline,sort_keys=True).encode()).hexdigest()
    checks=[]
    for workers,name in ((4,'pilot4-final'),(8,'pilot8-final'),(16,'pilot16-r04')):
        actual=pilot_records(root,workers)
        if actual!=baseline:
            for before,after in zip(baseline,actual):
                if before!=after:
                    fields=[k for k in set(before)|set(after) if before.get(k)!=after.get(k)]
                    raise ValueError(f'parallel scientific fields differ: {before["date"]}/{before["code"]}: {fields}')
            raise ValueError('parallel stock identity sets differ')
        measured=guard(root,name)
        checks.append(dict(workers=workers,stock_days=len(actual),exact_equal=True,
            canonical_events=sum(r['canonical_events'] for r in actual),
            guard_revision=measured['git_revision'],resources=measured['resource_usage'],
            scientific_sha256=digest))
    serial=pilot_records(root,1)
    indexed={(r['date'],r['code']):r for r in baseline}
    if any(r!=indexed[(r['date'],r['code'])] for r in serial):
        raise ValueError('serial baseline differs from the parallel stock-day results')
    measured=guard(root,'pilot1-baseline')
    checks.append(dict(workers=1,stock_days=len(serial),exact_equal=True,
        canonical_events=sum(r['canonical_events'] for r in serial),
        guard_revision=measured['git_revision'],resources=measured['resource_usage'],
        scientific_sha256=hashlib.sha256(json.dumps(serial,sort_keys=True).encode()).hexdigest(),
        scope='serial subset of the same heavy and known-case stock-days'))
    value=dict(comparisons=checks,exact_equal=True,scope='same 40 heavy and known-case stock-days; no speed gate')
    write(root/'parallel-check.json',value)
    print(json.dumps(value),flush=True)
    return value


def finish(root):
    summary=json.loads((root/'summary.json').read_text())
    measured=guard(root,'full')
    if measured['git_revision']!=summary['revision']:
        raise ValueError('run manifest and actual certification revision differ')
    if summary['stock_days']!=29665 or len(summary['snapshot_only_identities'])!=43:
        raise ValueError('certification stock-day coverage differs')
    if not all(r['historical_identity'] for r in summary['snapshot_only_identities']):
        raise ValueError('snapshot-only identities differ from the historical evidence')
    if summary['protected_end']!=summary['identity']['protected']:
        raise ValueError('protected replay blobs changed during certification')
    checks=check_pilots(root)
    from inspect_sse_certification_r2_samples import enrich_samples
    summary=enrich_samples(root,summary)
    destination=root/'delivery'
    destination.mkdir(exist_ok=True)
    for name in ('summary.json','identity.json','parallel-check.json'):
        shutil.copyfile(root/name,destination/name)
    write(destination/'summary.json',summary)
    write(destination/'closure-witnesses.json',summary['closure_witnesses'])
    write(destination/'sequence-gap-witnesses.json',summary['residual_sequence_gap_samples'])
    write(destination/'opening-time-boundary.json',summary['opening_time_boundary'])
    write(destination/'known-case-source-checks.json',summary['known_case_source_checks'])
    shutil.copyfile(root/'source-check/query-budget/queries.jsonl',destination/'known-case-source-queries.jsonl')
    write(destination/'known-cases.json',summary['known_cases'])
    write(destination/'snapshot-only-identities.json',summary['snapshot_only_identities'])
    catalog=json.loads((root/'supplement/catalog.json').read_text())
    budget=json.loads((root/'supplement/query-budget/budget.json').read_text())['XSHG']
    source=dict(source_table=catalog['source'],last_price_column='lastpx',query_count=budget['query_count'],
        continuous_columns=['nescsecurityid','mdtime','numtrades','totalvolumetrade','lastpx'],
        auction_columns=['nescsecurityid','mdtime','numtrades','totalvolumetrade','lastpx','buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue'],
        query_returned_rows=budget['read_rows'],transport_bytes=budget['bytes_read'],
        snapshot_rows=sum(r['rows'] for r in catalog['pages']),
        snapshot_bytes=sum(r['bytes'] for r in catalog['pages']),pages=len(catalog['pages']),
        schema_sha256=sha(root/'supplement/schema.json'),catalog_sha256=sha(root/'supplement/catalog.json'),
        intervals='13 dates; [09:25,09:30) full depth plus lastpx; [09:30,09:35) cumulative values plus lastpx',
        retention='until certification acceptance; review by 2026-10-29',
        aligned_cached_rows=summary['external_alignment'].get('aligned_rows',0),
        cached_rows=summary['external_alignment'].get('cached_rows',0),
        mismatching_or_ambiguous_rows=summary['external_alignment'].get('cumulative_mismatch_or_ambiguous',0),
        missing_keys=summary['external_alignment'].get('missing_key',0))
    write(destination/'supplement-summary.json',source)
    shutil.copyfile(root/'supplement/catalog.json',destination/'supplement-catalog.json')
    shutil.copyfile(root/'supplement/schema.json',destination/'supplement-schema.json')
    shutil.copyfile(root/'supplement/query-budget/queries.jsonl',destination/'queries.jsonl')
    for name in ('schema','supplement','tests-r04','tests-final','pilot1-baseline','pilot4-final','pilot8-final','pilot16-r04','full'):
        write(destination/(name+'-guard.json'),guard(root,name))
    shutil.copyfile(root/'tests-r04.log',destination/'tests.txt')
    shutil.copyfile(root/'tests-final.log',destination/'tests-final.txt')
    days=[json.loads(p.read_text()) for p in sorted((root/'days').glob('????-??-??.json'))]
    resources=dict(measured['resource_usage'])
    resources['business_active_wall_seconds']=measured['business_command_timing']['active_wall_seconds']
    resources['canonical_events_per_second']=summary['canonical_events']/resources['business_active_wall_seconds']
    resources['stock_days_per_second']=29665/resources['business_active_wall_seconds']
    resources['last_5m_cpu']=days[-1]['last_5m_cpu']
    resources['last_5m_boundary']='last sampled stock computation window; includes final stock tail, excludes subsequent receipt publication and cleanup'
    resources['confirmed_trading_freeze_seconds']=measured['trading_window'].get('frozen_seconds',measured['trading_window'].get('confirmed_frozen_seconds',0))
    resources['hot_root_absent']=not Path('/tmp/wenjie-sse-native-certification-r2-20261022').exists()
    resources['sample_hot_root_absent']=not Path('/tmp/wenjie-sse-cert-r2-samples-20261022').exists()
    files=[p for p in root.rglob('*') if p.is_file()]
    resources['task_retained_logical_bytes']=sum(p.stat().st_size for p in files)
    resources['supplement_input_bytes']=source['snapshot_bytes']
    resources['certification_derived_bytes_excluding_delivery']=sum(p.stat().st_size for p in files if 'supplement' not in p.relative_to(root).parts and 'delivery' not in p.relative_to(root).parts)
    cleanup=[json.loads(p.read_text()) for p in (root/'cleanup').glob('????-??-??.json')]
    resources['removed_hot_files']=sum(r['removed_files'] for r in cleanup)
    resources['removed_hot_logical_bytes']=sum(r['logical_bytes'] for r in cleanup)
    resources['daily_hot_input_peak_bytes']=max(r['logical_bytes'] for r in cleanup)
    write(destination/'resources.json',resources)
    cleanup_destination=destination/'cleanup'
    cleanup_destination.mkdir(exist_ok=True)
    for path in (root/'cleanup').glob('*.json'):
        shutil.copyfile(path,cleanup_destination/path.name)
    for path in (root/'sample-evidence/cleanup').glob('*.json'):
        shutil.copyfile(path,cleanup_destination/('witness-'+path.name))
    write(destination/'days.json',days)
    timestamp=datetime.now(timezone.utc).isoformat()
    current=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    subprocess.run(['git','fetch','origin','main'],check=True)
    remote=subprocess.check_output(['git','ls-remote','origin','refs/heads/main'],text=True).split()[0]
    subprocess.run(['git','merge-base','--is-ancestor',summary['revision'],remote],check=True)
    state=dict(local_commit=f"执行源码提交 {summary['revision']}；本地 main 经 GitHub 分发",
        github_push=f"现场 origin/main {remote}，已确认包含执行提交 {summary['revision']}",
        wenjie_sync=f"{timestamp}，实际 main HEAD {current}；业务执行提交 {summary['revision']}",
        business_run=f"W1–W7 完成，执行 SHA {summary['revision']}，guard exit_code=0；有界闭合证据执行 SHA {current}；schema/supplement 独立 guard 见证据")
    write(destination/'publication-state.json',state)
    write(destination/'protected-source-blobs-end.json',summary['protected_end'])
    report(destination,root/'2026-10-22-sse-native-replay-certification-r2.md')
    manifest=[dict(path=str(p.relative_to(destination)),bytes=p.stat().st_size,sha256=sha(p)) for p in destination.rglob('*') if p.is_file()]
    write(destination/'manifest.json',dict(files=sorted(manifest,key=lambda r:r['path']),report_sha256=sha(root/'2026-10-22-sse-native-replay-certification-r2.md')))
    print(json.dumps(dict(report=str(root/'2026-10-22-sse-native-replay-certification-r2.md'),
        delivery=str(destination),files=len(manifest),resources=resources)),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--check-pilots',action='store_true')
    a=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('certification finalization requires wenjie')
    check_pilots(a.root) if a.check_pilots else finish(a.root)
