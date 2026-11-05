"""核对已发布面板的原始字节，并以独立标量前缀完成签收。"""
import argparse
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

import run_factor_candidates_batch3a_round15 as run
import verify_factor_candidates_batch3a_round15 as oracle

TARGET='VAR-LIQUIDITY-COMMON-001-03'


def compatible_science(old,current,previous_verifier):
    if old.get('verifier_sha256')!=previous_verifier:
        raise ValueError('原速度门的复算器身份不同')
    a={k:v for k,v in old.items() if k!='verifier_sha256'}
    b={k:v for k,v in current.items() if k!='verifier_sha256'}
    if a!=b:raise ValueError('生产公式、来源或速度门身份改变')


def reference(args):
    root=args.root/'runs'/args.reference_attempt
    path=root/'acceptance.json'
    value=json.loads(path.read_text())
    failed=[r for r in value['manual'] if not r['passed']]
    if (value['failed']!=[TARGET] or len(failed)!=1 or failed[0]['variant']!=TARGET
            or not all(r['passed'] for r in value['future'])):
        raise ValueError('签收入口只处理已记录的单列分位数边界复算')
    return root,value,failed[0],dict(path=str(path),sha256=run.base._sha256_file(path),bytes=path.stat().st_size)


def receipts(args,previous):
    out=[];ledger=[]
    for item in previous['source_receipts']:
        opening=next(r for r in item['files'] if r['kind']=='opening')
        payload=Path(opening['path'])
        path=payload.with_name(payload.stem.removesuffix('-opening')+'.json')
        value=json.loads(path.read_text())
        if any(value[k]!=item[k] for k in ['science','days','files']):
            raise ValueError('原生日量来源与已发布验收记录不同')
        run.batch2.native_readback(args.root,value['files']+[dict(path=str(path),sha256=run.base._sha256_file(path))])
        ledger.append(dict(path=str(path),sha256=run.base._sha256_file(path)))
        out.append(value)
    return out,ledger


def audit_quantile(joined,calendar,case):
    day=case['date'];i=calendar.index(day)
    dates=calendar[max(0,i-20):i]
    history={code:g.set_index('date').reindex(dates).spread.tolist()
             for code,g in joined.loc[joined.date.isin(dates)].groupby('code',sort=False)}
    f=joined.loc[joined.date.eq(day)].copy()
    active=f.is_suspended.notna() & ~f.is_suspended.fillna(True).astype(bool)
    locked=(f.upper_touch.eq(1)&f.upper_unlocked.eq(0))|(f.lower_touch.eq(1)&f.lower_unlocked.eq(0))
    old_values=[];new_values=[];changes=[]
    for row in f.loc[active&~locked&f.spread_threshold.notna()].itertuples():
        previous=sorted(float(v) for v in history[row.code] if oracle.valid(v) and v>0)
        if len(previous)<15:raise ValueError('历史有效日数量不一致')
        position=(len(previous)-1)*.9;a=math.floor(position);b=math.ceil(position);w=position-a
        old=previous[a]*(1-w)+previous[b]*w
        stable=oracle.linear_quantile(previous,.9)
        if not oracle.valid(row.spread) or row.spread<=0:continue
        before=bool(row.spread>old);after=bool(row.spread>stable)
        old_values.append(before);new_values.append(after)
        if before!=after:
            item=dict(code=row.code,date=day,current=row.spread,previous_count=len(previous),
                left_endpoint=previous[a],right_endpoint=previous[b],weight=w,weighted_quantile=old,
                stable_quantile=stable,production_quantile=row.spread_threshold,
                before_abnormal=before,after_abnormal=after,
                exact_tie=row.spread==stable==row.spread_threshold)
            if not item['exact_tie'] or not before or after:
                raise ValueError('差异不能由严格大于阈值的精确相等边界解释')
            changes.append(item)
    old_mean=float(np.mean(old_values));new_mean=float(np.mean(new_values))
    if (not changes or not run.common.equal(old_mean,case['expected'])
            or not run.common.equal(new_mean,case['actual'])):
        raise ValueError('逐股边界审计未解释原失败聚合值')
    return dict(verified=True,date=day,eligible_observed=len(old_values),weighted_mean=old_mean,
        stable_mean=new_mean,changes=changes,strict_greater_unchanged=True,tolerance_unchanged=True)


def published_exact(manifest,stock,market,industry):
    checked=[]
    for row in manifest['files']:
        path=Path(row['path']);name,year=path.stem.rsplit('-',1)
        scope='stock' if name in ('sse','szse') else name
        table={'stock':stock,'market':market,'industry':industry}[scope]
        table=table.loc[table.date.str.startswith(year)]
        if scope=='stock':table=table.loc[table.market.eq(name)]
        records=[r for r in manifest['records'] if r['scope']==scope]
        keys=['date']+(['code'] if scope=='stock' else ['industry'] if scope=='industry' else [])
        mapping={r['variant_id']:(r['market_columns'][name] if scope=='stock' else r['shared_market_column']) for r in records}
        expected=table[keys+list(mapping)].sort_values(keys).reset_index(drop=True).rename(columns=mapping)
        actual=run.base.read_checked(row)
        pd.testing.assert_frame_equal(actual,expected,check_exact=True)
        for c in mapping.values():
            mask=actual[c].notna().to_numpy()
            if not np.array_equal(actual[c].to_numpy()[mask].view('uint64'),expected[c].to_numpy()[mask].view('uint64')):
                raise ValueError('已发布有效浮点位发生变化 '+c)
        checked.append(dict(path=str(path),sha256=row['sha256'],rows=len(actual),exact=True))
    run.batch2.native_readback(Path(manifest['files'][0]['path']).parent,manifest['files'])
    return checked


def compact(item):
    value=run.compact_receipt(item)
    minute=value.pop('minute_sources',[])
    value['minute_sources_identity_sha256']=hashlib.sha256(json.dumps(minute,sort_keys=True).encode()).hexdigest()
    value['minute_sources_count']=len(minute)
    for summary in value['page_summary'].values():
        for page in summary['source_pages']:
            identity=page.pop('identity')
            page['identity_sha256']=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    return value


def certify(args):
    run.support.require(args,'batch3a-round15-certify')
    wall=time.perf_counter();start=datetime.now(run.BEIJING).isoformat()
    origin,previous,case,identity=reference(args)
    raw,calendar,pool,suspension,selection=run.setup(args)
    gate=json.loads((args.root/'gate.json').read_text())
    code=subprocess.check_output(['git','show',previous['revision']+':scripts/verify_factor_candidates_batch3a_round15.py'],cwd=run.base.REPO)
    compatible_science(gate['science'],run.science(args,selection),hashlib.sha256(code).hexdigest())
    source,ledger=receipts(args,previous)
    stock,market,industry,timing,joined=run.compute(raw,calendar,pool,source)
    audit=audit_quantile(joined,calendar,case)
    manifest=previous['manifest']
    parity=published_exact(manifest,stock,market,industry)
    checked=oracle.verify(args,run.old.frozen_registry(),stock,market,industry,joined,calendar,pool,source)
    checked.update(revision=args.revision,start=start,end=datetime.now(run.BEIJING).isoformat(),
        wall_seconds=time.perf_counter()-wall,manifest=manifest,timing=timing,suspension=suspension,
        account='wangly',reference_attempt=args.reference_attempt,reference_acceptance=identity,
        quantile_boundary_audit=audit,published_parity=parity,source_receipts=[compact(r) for r in source],
        source_receipt_identities=ledger,gate_production_identity_unchanged=True,
        verifier_sha256=run.base._sha256_file(Path(oracle.__file__)),
        acquisition_control_sha256=run.base._sha256_file(Path(run.old.__file__)),runtime_authorization=None)
    target=args.root/'runs'/args.attempt
    run.support.immutable_json(target/'acceptance.json',run.common.clean(checked))
    if checked['status']=='verified':
        run.support.immutable_json(target/'COMPLETE.json',dict(status='verified',accepted=checked['accepted'],
            preregister_sha256=run.base._sha256_file(run.old.PRE),files=manifest['files']+[
                dict(path=str(origin/'values/manifest.json'),sha256=run.base._sha256_file(origin/'values/manifest.json')),
                dict(path=str(target/'acceptance.json'),sha256=run.base._sha256_file(target/'acceptance.json'))]))
    print(json.dumps(dict(stage='certification',status=checked['status'],accepted=len(checked['accepted']),
        failures=checked['failed'],quantile_audit=audit)),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','certify']);p.add_argument('--root',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True);p.add_argument('--revision',required=True)
    p.add_argument('--attempt',required=True);p.add_argument('--reference-attempt',default='full-r15-r02')
    p.add_argument('--clock-name',default='clock-map-r15.json')
    a=p.parse_args()
    if any(Path(x).name!=x for x in [a.attempt,a.reference_attempt]):raise ValueError('attempt须为单个目录名')
    if a.stage=='preflight':
        _,previous,case,identity=reference(a)
        _,_,_,_,selection=run.setup(a)
        gate=json.loads((a.root/'gate.json').read_text())
        code=subprocess.check_output(['git','show',previous['revision']+':scripts/verify_factor_candidates_batch3a_round15.py'],cwd=run.base.REPO)
        compatible_science(gate['science'],run.science(a,selection),hashlib.sha256(code).hexdigest())
        run.support.preflight(a,'batch3a-round15-certify',evidence=dict(reference=identity,
            production_unchanged=True,new_queries=0,published_values_unchanged_required=True,failed_case=case))
    else:certify(a)


if __name__=='__main__':main()
