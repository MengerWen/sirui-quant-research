"""完整回读沪市 A/B 因子面板、四来源收据和逐股科学证据。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import _bootstrap
import numpy as np
from algobench.artifact_io import publish_file
from algobench.durable_control import durable_json
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import source_panel_frame
from algobench.formal_production_audit import read_accepted_day_audit, sum_censoring_counts
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
import run_sse_public340_factor_production as production
from run_sse_factor_batch import validate_schedule


def verify_stock_rows(day,codes,diagnostics,panel,columns,candidates):
    if [row['code'] for row in diagnostics]!=codes:
        raise ValueError('逐股科学证据覆盖不一致：'+day)
    vectors=panel[columns].to_numpy(dtype=np.float64)
    if np.isinf(vectors).any():raise ValueError('因子面板包含无穷值')
    for row,vector in zip(diagnostics,vectors):
        if row['status']!='computed':
            if row['status'] not in ('excluded','no_evidence') or not np.isnan(vector).all():
                raise ValueError('不可用股票的输出或状态不一致')
            continue
        if (row['factor_column_count']!=340 or row['factor_nan_count']!=int(np.isnan(vector).sum())
                or row['factor_values_sha256']!=hashlib.sha256(vector.astype('<f8',copy=False).tobytes()).hexdigest()):
            raise ValueError('340 列、NaN 或因子浮点位回读不一致：'+day+'/'+row['code'])
        audit=row['audit']
        if (not audit['passed'] or audit['content_sha256']!=content_hash({k:v for k,v in audit.items() if k!='content_sha256'})
                or set(audit['tables'])!=set(RAW_BANK_AUDIT_SCHEMAS)
                or any(not item['passed'] or item['anomaly_count'] for item in audit['tables'].values())
                or row['special_positive_gap_edges']!=0):
            raise ValueError('完整订单科学审计或特殊通道证据不一致')
        expected=candidates.get(row['code'])
        if expected is not None and row['pair_counts']['pair_reduction_accepted_pair_rows']!=expected:
            raise ValueError('冻结候选计数与定参收据不一致：'+day+'/'+row['code'])
    return dict(stock_days=len(codes),computed=sum(row['status']=='computed' for row in diagnostics))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--control',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True)
    args=p.parse_args()
    production.revision(args.expected_revision)
    args.control.mkdir(parents=True,exist_ok=True);args.hot.mkdir(parents=True,exist_ok=True)
    pub=production.publication()
    schedule=validate_schedule(pub.read_json(args.output/'tail-schedule.json'))
    catalog,catalog_sha=pub.read_json(production.PHASE_ROOT/'catalog.json',with_sha256=True)
    if catalog_sha!=production.CATALOG_SHA:raise ValueError('全期股票池签收改变')
    manifest=production.production_manifest()
    columns=[row['model_column'] for row in manifest['features']]
    if len(columns)!=340:raise ValueError('冻结范围不是 340 列')
    stores,accepted,gaps={},set(),set()
    for batch,key in [('A','a_dates'),('B','b_dates')]:
        days=schedule[key]
        if not days:continue
        root=args.output/batch/'factor-bank'
        identity=pub.read_json(root/'run_identity.json')
        if (identity['canonical_dates']!=days or identity['runtime_sha256']!=production.RUNTIME_SHA
                or identity['scope_sha256']!=manifest['scope_sha256']):
            raise ValueError('批次日历、运行包或 340 列身份改变')
        hot=args.hot/batch;hot.mkdir(exist_ok=True)
        store=ReceiptStore(root,hot,identity,manifest,publisher=pub)
        complete=pub.read_json(args.output/batch/'complete.json')
        batch_gaps=set(complete.get('gaps',[]))
        if not batch_gaps<=set(days):raise ValueError('缺口越出批次')
        for day in days:
            if day in batch_gaps:gaps.add(day)
            else:accepted.add(day)
            stores[day]=store
    register=pub.read_json(args.output/'gaps.json',optional=True) or dict(dates=[])
    registered={row['date']:row for row in register['dates']}
    if set(registered)!=gaps:raise ValueError('未签收日期没有完整缺口登记')
    for row in registered.values():
        if (not row.get('reason') or not row.get('corrective_action') or len(row.get('attempts',[]))<2
                or row.get('final_retry',{}).get('status')!='failed'):
            raise ValueError('缺口未满足针对性修复和最终重试合同')
    if sorted(accepted|gaps)!=schedule['dates'] or accepted&gaps:
        raise ValueError('601 日覆盖存在缺失、重叠或未登记日')
    inventory=pub.read_json(args.output/'tail-inventory.json')['inventory']
    local=args.hot/'stock-days.jsonl.gz'
    if not local.exists():
        pub.stage_verified(Path(inventory['path']),local,expected_sha256=inventory['sha256'],maximum_bytes=128*1024**2)
    if production.sha(local)!=inventory['sha256']:raise ValueError('全期候选清单内容改变')
    tasks=[]
    with gzip.open(local,'rt',encoding='utf-8') as stream:
        rows=map(json.loads,stream)
        for day,group in itertools.groupby(rows,key=lambda row:row['date']):
            values=list(group)
            if day in accepted:tasks.append((day,{row['code']:row['candidate_edges'] for row in values}))
    def verify(task):
        day,candidates=task
        store=stores[day]
        receipt=store.load(day,'model328')
        if receipt is None:raise ValueError('正式日 COMMIT 没有可回读的签收：'+day)
        panel=source_panel_frame(store,next(row for row in receipt['artifacts'] if row['role']=='panel'))
        codes=catalog['days'][day]['requested_codes']
        if (list(panel.columns)!=['date','code',*columns] or list(panel.code.astype(str))!=codes
                or not panel.date.astype(str).eq(day).all() or panel.duplicated(['date','code']).any()):
            raise ValueError('持久面板列或股票日覆盖不一致')
        diagnostics=store.read_json(Path('stock_diagnostics')/(day+'.json.gz'))['stocks']
        counts=verify_stock_rows(day,codes,diagnostics,panel,columns,candidates)
        audit_view=SimpleNamespace(manifest={'content_sha256':manifest['scope_sha256']},root=store.root,
            publisher=pub,identity=store.identity,load=store.load)
        audit,reference=read_accepted_day_audit(audit_view,day)
        return dict(date=day,receipt_sha256=store.receipt_hash(day,'model328'),
            panel_sha256=next(row['sha256'] for row in receipt['artifacts'] if row['role']=='panel'),
            **counts,censoring=audit['censoring'],special_positive_gap_edges=audit['special_positive_gap_edges'],
            scientific_audit=reference,all_source_artifacts_readback_exact=True)
    completed=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(verify,tasks,buffersize=4):
            completed.append(result)
            if len(completed)%50==0:print(json.dumps(dict(event='final_dates_verified',dates=len(completed))),flush=True)
    months={}
    for month in sorted({row['date'][:7] for row in completed}):
        selected=[row for row in completed if row['date'].startswith(month)]
        months[month]=dict(censoring=sum_censoring_counts(row['censoring'] for row in selected),
            special_positive_gap_edges=sum(row['special_positive_gap_edges'] for row in selected))
    if any(not row['censoring']['passed'] or row['special_positive_gap_edges'] for row in months.values()):
        raise ValueError('全期月级 D9 或特殊通道门没有通过')
    if len(completed)!=len(accepted):raise ValueError('完整回读未覆盖全部签收日期')
    value=dict(schema_version='sse-factor-campaign-final-acceptance-v1',revision=args.expected_revision,
        passed=True,scientific_complete=not bool(gaps),expected_dates=601,accepted_dates=sorted(accepted),
        gaps=register['dates'],stock_days=sum(row['stock_days'] for row in completed),
        expected_stock_days=1370521,columns=340,days=completed,months=months,
        all_source_artifacts_readback_exact=True,candidate_inventory_sha256=inventory['sha256'],
        scope_sha256=manifest['scope_sha256'],runtime_sha256=production.RUNTIME_SHA)
    value['content_sha256']=content_hash(value)
    target=args.control/'final-acceptance.json';durable_json(target,value)
    publish_file(target,args.output/target.name,object_publication=pub,prepare_parent=False)
    print(json.dumps(dict(event='final_acceptance',accepted=len(accepted),gaps=len(gaps),
        stock_days=value['stock_days'],columns=340)),flush=True)


if __name__=='__main__':main()
