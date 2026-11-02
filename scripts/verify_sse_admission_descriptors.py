"""将候选描述符逐股对照全新340列生产签收中的实际候选及F40计数。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import _bootstrap
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_model328_sources import source_panel_frame
from inspect_sse_factor_admission import checked_descriptor,day_identity
from verify_sse_factor_campaign import verify_stock_rows
import run_sse_public340_factor_production as production


def compare_stocks(described,scored):
    if [row['code'] for row in described]!=[row['code'] for row in scored]:
        raise ValueError('描述符与实际生产股票覆盖不同')
    for left,right in zip(described,scored,strict=True):
        status='described' if right['status']=='computed' else right['status']
        if (left['status']!=status or left['input_rows']!=right['input_rows']):
            raise ValueError('描述符与实际生产股票状态或原始行数不同：'+left['code'])
        if status!='described':continue
        graph=right.get('f40_candidate_workload')
        if (graph is None or left['candidate_edges']!=right['pair_counts']['pair_reduction_accepted_pair_rows']
                or left['f40_maximum_side_edges']!=graph['maximum_side_edges']
                or left['f40_retained_candidates']!=graph['positive_edges']
                or sum(row['candidate_edges'] for row in left['f40_sides'])!=graph['candidate_edges']):
            raise ValueError('描述符与实际kernel或冻结F40图计数不同：'+left['code'])


def verify(args):
    production.revision(args.expected_revision)
    pub=production.publication()
    preflight=pub.read_json(args.production_output/'preflight.json')
    complete,complete_sha=pub.read_json(args.production_output/'complete.json',with_sha256=True)
    if (preflight['revision']!=args.expected_revision or complete['revision']!=args.expected_revision
            or complete.get('passed') is not True or complete['dates']!=preflight['dates']
            or any(row['reused'] for row in complete['accepted'])
            or preflight['content_sha256']!=production.content_hash({k:v for k,v in preflight.items() if k!='content_sha256'})):
        raise ValueError('描述符资格对照须绑定当前版本全新完整日生产')
    identity=pub.read_json(args.production_output/'factor-bank/run_identity.json')
    hot=args.hot/'readback';hot.mkdir(parents=True,exist_ok=True)
    store=ReceiptStore(args.production_output/'factor-bank',hot,identity,
        production.production_manifest(),publisher=pub)
    results=[]
    columns=[row['model_column'] for row in preflight['manifest']['features']]
    for day in preflight['dates']:
        path=args.descriptor_output/'admission'/(day+'.json.gz')
        described,digest=pub.read_json(path,with_sha256=True)
        checked_descriptor(described,day_identity(args,preflight,day),preflight['members'][day])
        clock=pub.read_json(args.production_output/'clocks'/day/'clock.json')
        descriptor_clock,clock_sha=pub.read_json(Path(described['clock']['path']),with_sha256=True)
        if (clock_sha!=described['clock']['sha256'] or any(clock.get(key)!=descriptor_clock.get(key)
                for key in ('stock_sources','stock_rows','content_sha256'))):
            raise ValueError('描述符与正式生产的完整频道时钟来源不同')
        merged=store.load(day,'model328')
        if merged is None:raise ValueError('描述符对照日期尚未完整签收')
        panel=source_panel_frame(store,next(row for row in merged['artifacts'] if row['role']=='panel'))
        suffix='.json.gz' if preflight.get('formal_production') else '.json'
        scored=store.read_json(Path('stock_diagnostics')/(day+suffix))['stocks']
        compare_stocks(described['stocks'],scored)
        coverage=verify_stock_rows(day,preflight['members'][day],scored,panel,columns,
            {row['code']:row['candidate_edges'] for row in described['stocks']})
        results.append(dict(date=day,**coverage,descriptor=dict(path=str(path),sha256=digest),
            production_receipt_sha256=store.receipt_hash(day,'model328'),counts_exact=True))
    value=dict(schema_version='sse-admission-qualification-v1',status='accepted',
        execution_revision=args.expected_revision,dates=preflight['dates'],
        stock_days=sum(row['stock_days'] for row in results),days=results,
        complete=dict(path=str(args.production_output/'complete.json'),sha256=complete_sha),
        all_kernel_and_f40_counts_exact=True,all_actual_340_value_hashes_verified=True,
        parameters_reestimated=False,sql_queries=0)
    value['content_sha256']=production.content_hash(value)
    return production.save(args,Path('descriptor-qualification.json'),value)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    for name in ('production-output','descriptor-output','control','hot','output'):
        p.add_argument('--'+name,type=Path,required=True)
    verify(p.parse_args())


if __name__=='__main__':main()
