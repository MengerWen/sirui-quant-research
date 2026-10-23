"""归约收尾证据与存储回读凭据；不保留完整因子向量。"""
from __future__ import annotations

import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import run_sse_adapter_closure as c

a,np,pd,ROOT=c.a,c.np,c.pd,c.ROOT
HOT=Path('/tmp/wenjie-sse-adapter-closure-20261023')
PROBE=ROOT/'write-probe.bin'
PAYLOAD=b'sse-adapter-closure-20261023-readback\n'


def probe():
    with PROBE.open('xb') as stream: stream.write(PAYLOAD)
    if PROBE.read_bytes()!=PAYLOAD: raise ValueError('write probe readback differs')
    a.write(ROOT/'write-probe-prepared.json',dict(path=str(PROBE),bytes=len(PAYLOAD),
        sha256=hashlib.sha256(PAYLOAD).hexdigest(),uid=PROBE.stat().st_uid,
        symlink=PROBE.is_symlink(),readback_equal=True,utc=datetime.now(timezone.utc).isoformat()))


def finalize():
    if PROBE.exists(): raise ValueError('write probe awaits its separate deletion step')
    prepared=json.loads((ROOT/'write-probe-prepared.json').read_text())
    a.write(ROOT/'write-probe-receipt.json',dict(**prepared,absent=True,
        verified_utc=datetime.now(timezone.utc).isoformat()))
    market=a.read_receipt(ROOT/'market.json.gz')
    records=market['records']
    summary=dict(revision=a.revision(),execution_revision=market['revision'])
    environment_receipt=Path(sys.executable).parents[2]/'COMPLETE.json'
    if not environment_receipt.is_file(): raise ValueError('默认环境完成凭据缺失')
    environment=json.loads(environment_receipt.read_text())
    lock=a.REPO/'requirements/server-py314.lock'
    if environment.get('complete') is not True or environment.get('lock_sha256')!=a.sha(lock):
        raise ValueError('默认环境完成凭据与锁文件不符')
    summary['environment']=dict(python=sys.executable,version=sys.version,
        matches_market_python=sys.executable==market['identity']['python'],
        complete_path=str(environment_receipt),complete_sha256=a.sha(environment_receipt),
        lock_sha256=environment['lock_sha256'],packages=market['identity']['packages'])
    summary['C1']={label:{k:d[k] for k in ('revision','records','timing','old_mapping')}
        for label in ('before','after') for d in [json.loads((ROOT/f'regression-{label}.json').read_text())]}
    mapping=pd.read_csv(ROOT/'old-472-mapping.csv',dtype={'code':str})
    definitions_path=a.REPO/'reports/2026-10/2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/szse-definition-identities.csv'
    definitions=pd.read_csv(definitions_path).set_index('column').new_identity
    mapping['new_definition_identity']=mapping.column.map(definitions)
    def decision(identity):
        if isinstance(identity,str) and identity.endswith('@resting-residual-queue-v2'):
            return 'A_queue_residual_442d1322'
        if isinstance(identity,str) and identity.endswith('@v6-economic-order-domain-v2'):
            return 'C_DM_domain_ec7d8c0c'
        return 'outside'
    mapping['decision']=mapping.new_definition_identity.map(decision)
    mapping.to_csv(ROOT/'old-472-decisions.csv',index=False)
    summary['C1_decisions']=dict(items=len(mapping),distinct_columns=mapping.column.nunique(),
        items_by_decision=mapping.decision.value_counts().to_dict(),
        distinct_columns_by_decision=mapping.groupby('decision').column.nunique().to_dict(),
        B_f16_22c9078e_native_items=0,definition_source_sha256=a.sha(definitions_path))
    old=a.read_receipt(a.ROOT/'regression.json.gz')['reference']
    lineage=[]
    for label,path,expected in (('old',Path(old['path']),old['sha256']),
        ('r2',c.R2,json.loads((ROOT/'regression-before.json').read_text())['references']['r2']['sha256']),
        ('v5',c.V5,json.loads((ROOT/'regression-before.json').read_text())['references']['v5']['sha256'])):
        a.checked_path(path,expected)
        header=a.read_receipt(path)
        identity=header.get('identity',{})
        revision=identity.get('code_revision')
        ancestry={}
        for decision_sha in ('442d1322','22c9078e','ec7d8c0c'):
            result=subprocess.run(['git','merge-base','--is-ancestor',decision_sha,str(revision)],capture_output=True)
            ancestry[decision_sha]=True if result.returncode==0 else False if result.returncode==1 else None
        lineage.append(dict(label=label,path=str(path),sha256=expected,code_revision=revision,
            execution_revision=identity.get('execution_revision'),contains_decisions=ancestry,
            parameter_sha256=identity.get('parameter_sha256'),sources=identity.get('sources')))
    a.write(ROOT/'reference-generation.json',dict(references=lineage))
    summary['C2']={}
    for variant in ('px','act'):
        rows=[r for r in records if variant in r.get('v5_changed_columns',{})]
        changed=set().union(*(set(r['v5_changed_columns'][variant]) for r in rows))
        summary['C2'][variant]=dict(stocks=len(rows),changed_columns=len(changed),
            affected_stocks=sum(bool(r['v5_changed_columns'][variant]) for r in rows))
    if (ROOT/'act-v5-full.json.gz').exists():
        act=a.read_receipt(ROOT/'act-v5-full.json.gz')
        rows=[row for row in act['records'] if row['status']=='completed']
        changed=set().union(*(set(row['changed_columns']) for row in rows))
        summary['C2']['act']=dict(stocks=len(rows),changed_columns=len(changed),
            affected_stocks=sum(bool(row['changed_columns']) for row in rows),
            reused_market_stocks=act['reused_market_stocks'],revision=act['revision'],
            timing=act['timing'],failures=[row for row in act['records'] if row['status']!='completed'][:30])
    summary['C2']['automatic_cancels']=dict(
        zero_visible=sum(r.get('zero_visible_automatic_cancels',0) for r in records),
        affected_stocks=sum(r.get('zero_visible_automatic_cancels',0)>0 for r in records),
        remaining_by_table={name:sum(r.get('automatic_cancel_rows_by_table',{}).get(name,0) for r in records)
            for name in ('events','event_prestate','poststate')})
    whitelist=json.loads((ROOT/'whitelist.json').read_text())
    summary['C3']=dict(revision=whitelist['revision'],allowed=whitelist['allowed'],sample=whitelist['sample'],
        checks=sum(len(r.get('tests',[])) for r in whitelist['records']),
        failed=sum(not t['passed'] for r in whitelist['records'] for t in r.get('tests',[])))
    summary['C4']=dict(expected_stocks=market['expected_stocks'],completed_stocks=market['completed_stocks'],
        input_tables={name:dict(compared=sum(name in r.get('comparison',{}) for r in records),
            different=sum(not r['comparison'][name]['equal'] for r in records if name in r.get('comparison',{})),
            rows_S=sum(r['comparison'][name]['rows'][0] for r in records if name in r.get('comparison',{})),
            rows_H=sum(r['comparison'][name]['rows'][1] for r in records if name in r.get('comparison',{})))
            for name in ('events','lifecycle','event_prestate','poststate')},
        engines={variant:dict(stocks=sum(variant in r.get('engine_comparison',{}) for r in records),
            different_stocks=sum(bool(r['engine_comparison'][variant]['changed_columns'])
                for r in records if variant in r.get('engine_comparison',{})),
            differing_stock_columns=sum(len(r['engine_comparison'][variant]['changed_columns'])
                for r in records if variant in r.get('engine_comparison',{}))) for variant in ('px','act')},
        failures=[r for r in records if r['status']!='completed'][:30],
        heavy=json.loads((ROOT/'heavy-000725.json').read_text()),
        timing={k:market[k] for k in ('publication_timing','clock_timing','timing','heavy_seconds')})
    q=pd.read_csv(ROOT/'q-equity-errors.csv')
    labels=['≤1e-4','1e-4–1e-3','1e-3–1e-2','1e-2–1e-1','>1e-1']
    finite=q.scaled_p99.notna()
    buckets=np.digitize(q.loc[finite,'scaled_p99'],[1e-4,1e-3,1e-2,1e-1],right=True)
    rho=q.spearman.dropna().to_numpy(float)
    summary['C5']=dict(columns=len(q),changed_columns=int(q.changed.gt(0).sum()),
        bins={label:int((buckets==i).sum()) for i,label in enumerate(labels)},
        zero_scale_columns=q.loc[q.zero_scale,'column'].tolist(),
        undefined_scaled_error_columns=q.loc[~finite & ~q.zero_scale,'column'].tolist(),
        spearman=dict(defined=len(rho),undefined=int(q.spearman.isna().sum()),
            quantiles={key:float(np.quantile(rho,level)) for key,level in
                (('min',0),('p01',.01),('p25',.25),('median',.5),('p75',.75),('p99',.99),('max',1))}) if len(rho) else {})
    q.sort_values(['scaled_p99','scaled_max'],ascending=False,kind='stable').head(20).to_csv(ROOT/'q-equity-worst20.csv',index=False)
    summary['resources']=[]
    for pointer in sorted(ROOT.glob('*guard-pointer.txt')):
        manifest=Path(pointer.read_text().strip())
        record=json.loads(manifest.read_text())
        summary['resources'].append(dict(pointer=pointer.name,path=str(manifest),sha256=a.sha(manifest),
            exit_code=record['exit_code'],usage=record.get('resource_usage'),
            active_wall_seconds=record.get('trading_window',{}).get('active_wall_seconds',
                record['resource_usage']['wall_seconds']),trading_window=record.get('trading_window')))
    summary['guard_seconds_before_closeout']=sum(r['active_wall_seconds'] for r in summary['resources'])
    a.write(ROOT/'summary.json',summary)
    if HOT.exists() or HOT.is_symlink(): raise ValueError('hot staging requires inventory: '+str(HOT))
    a.write(ROOT/'hot-cleanup-receipt.json',dict(path=str(HOT),absent=True,generated_files=0,
        deleted_logical_bytes=0,reason='认证缓存直接只读，向量与时钟只驻内存，没有生成热副本',
        ability_retained='可由认证深市缓存、冻结参数和源码版本重建',
        full_factor_vectors_persisted=False,utc=datetime.now(timezone.utc).isoformat()))
    excluded={'evidence-manifest.json','closeout.log','closeout-guard-pointer.txt'}
    inventory=[dict(path=p.name,bytes=p.stat().st_size,sha256=a.sha(p))
        for p in sorted(ROOT.iterdir()) if p.is_file() and p.name not in excluded]
    if sum(r['bytes'] for r in inventory)>64*1024**2: raise ValueError('retained evidence exceeds 64 MiB')
    a.write(ROOT/'evidence-manifest.json',dict(revision=a.revision(),files=inventory,
        bytes=sum(r['bytes'] for r in inventory),excluded_active_files=sorted(excluded)))
    print(json.dumps({k:summary[k] for k in ('C2','C3','C5')},ensure_ascii=False),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('probe','finalize'),required=True)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie': p.error('只能在 wenjie 执行')
    globals()[args.mode]()


if __name__=='__main__':main()
