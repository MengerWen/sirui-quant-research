"""完整回读有界沪市生产对照，并签发公共执行兼容凭证。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import _bootstrap
import pandas as pd

import run_sse_public340_factor_production as production
from benchmark_sse_public340_factor_production import exact_values
from algobench.formal_factor_execution_compatibility import certify_comparison
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
from algobench.formal_model328_sources import source_panel_frame


SCIENTIFIC_FIELDS = ('code','status','reason','input_rows','events','orders','audit','pair_counts',
    'special_positive_gap_edges','censoring','factor_values_sha256','factor_column_count','factor_nan_count')


def compare_day(left, right, left_stocks, right_stocks):
    pd.testing.assert_frame_equal(left,right,check_exact=True)
    if not exact_values(left.iloc[:,2:].to_numpy(float).ravel(),right.iloc[:,2:].to_numpy(float).ravel()):
        raise ValueError('因子浮点位、符号零或NaN位置改变')
    scientific=lambda rows:[{key:row.get(key) for key in SCIENTIFIC_FIELDS} for row in rows]
    source,target=scientific(left_stocks),scientific(right_stocks)
    if source!=target:
        raise ValueError('股票覆盖、候选或四类科学审计改变')
    return dict(status='accepted',values_exact=True,nan_positions_exact=True,
        compared_columns=len(left.columns)-2,stock_days=len(left),
        old_scientific_evidence_sha256=production.content_hash(source),
        target_scientific_evidence_sha256=production.content_hash(target))


def read_guard(path):
    text=Path(path).read_text().strip()
    guard=json.loads(text) if text.startswith('{') else production.publication().read_json(Path(text))
    events=guard.get('scope',{}).get('events_delta',{})
    if (guard.get('exit_code')!=0 or guard.get('killed_by_guard') is True
            or guard.get('memory_max')!='100G' or guard.get('cpu_quota')!='1600%'
            or str(guard.get('memory_swap_max'))!='0'
            or not 0 < guard.get('scope_memory_peak_bytes',0) < 100*1024**3
            or any(events.get(name,0) for name in ('max','oom','oom_kill'))):
        raise ValueError('有界对照guard没有正常通过')
    return guard


def read_run_record(pub,default,retained=None):
    if retained is None:return pub.read_json(default)
    path=Path(retained)
    if path.is_relative_to(production.MOUNT):return pub.read_json(path)
    return json.loads(path.read_text(encoding='utf-8'))


def diagnostic_path(store,preflight,day):
    return store.root/'stock_diagnostics'/(day+('.json.gz' if preflight.get('formal_production') else '.json'))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--candidate',type=Path,required=True)
    parser.add_argument('--baseline-guard',type=Path,required=True)
    parser.add_argument('--candidate-guard',type=Path,required=True)
    parser.add_argument('--baseline-complete',type=Path,help='保留的原始全新计算complete凭证')
    parser.add_argument('--candidate-complete',type=Path)
    parser.add_argument('--baseline-preflight',type=Path)
    parser.add_argument('--candidate-preflight',type=Path)
    parser.add_argument('--date-file',type=Path,help='两次全新完成的完整交易日子集')
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True)
    args=parser.parse_args(argv)
    selected=(list(production.dates(json.loads(args.date_file.read_text(encoding='utf-8')),formal=True))
        if args.date_file else None)
    production.revision(args.expected_revision)
    args.hot.mkdir(parents=True,exist_ok=True)
    pub=production.publication()
    manifest=production.production_manifest()
    columns=[row['model_column'] for row in manifest['features']]
    runs=[]
    for label,root,guard_path in [('baseline',args.baseline,args.baseline_guard),
                                  ('candidate',args.candidate,args.candidate_guard)]:
        preflight=read_run_record(pub,root/'preflight.json',getattr(args,label+'_preflight'))
        identity=pub.read_json(root/'factor-bank/run_identity.json')
        complete=read_run_record(pub,root/'complete.json',getattr(args,label+'_complete'))
        guard=read_guard(guard_path)
        expected=selected or preflight['dates']
        if (guard['git_revision']!=preflight['revision'] or complete['revision']!=preflight['revision']
                or identity['preflight_sha256']!=preflight['content_sha256']
                or identity['resources']!=preflight['resources']
                or not set(expected)<=set(preflight['dates'])
                or not complete['passed'] or complete['dates']!=expected
                or any(row['reused'] for row in complete['accepted'])):
            raise ValueError('对照必须绑定实际执行版本、完整日期和全新计算')
        hot=args.hot/label;hot.mkdir(parents=True,exist_ok=True)
        store=ReceiptStore(root/'factor-bank',hot,identity,manifest,publisher=pub)
        static=preflight.get('resource_profile',preflight['resources'])
        code=(production.execution_business_code() if label=='candidate' else
            dict(scoring_sources_sha256=production.revision_scoring_sources_identity(preflight['revision']),
                entry_sha256=hashlib.sha256(subprocess.check_output(['git','show',
                    preflight['revision']+':scripts/run_sse_public340_factor_production.py'],cwd=production.ROOT)).hexdigest()))
        runs.append(dict(label=label,root=root,preflight=preflight,identity=identity,complete=complete,
            guard=guard,store=store,static=static,code=code))
    source,target=runs
    if (not selected and source['preflight']['dates']!=target['preflight']['dates']
            or target['preflight']['revision']!=args.expected_revision):
        raise ValueError('有界对照的日期或目标版本不一致')
    comparisons=[]
    for day in selected or target['preflight']['dates']:
        clocks=[pub.read_json(run['root']/'clocks'/day/'clock.json') for run in runs]
        if any(clocks[0].get(key)!=clocks[1].get(key) for key in ('stock_sources','stock_rows','content_sha256')):
            raise ValueError('两遍取数中的建钟来源身份改变')
        panels,stocks,samples=[],[],[]
        for run in runs:
            store=run['store']
            if any(store.load(day,name) is None for name in (*SOURCES,'model328')):
                raise ValueError('对照缺少完整四来源和日签收')
            receipt=store.load(day,'model328')
            panels.append(source_panel_frame(store,next(row for row in receipt['artifacts'] if row['role']=='panel')))
            diagnostic,diagnostic_sha=pub.read_json(diagnostic_path(store,run['preflight'],day),with_sha256=True)
            stocks.append(diagnostic['stocks'])
            if list(panels[-1].columns)!=['date','code',*columns] or not receipt['completion_timing']['complete_business_timing']:
                raise ValueError('对照面板或完整业务计时不一致')
            from algobench.formal_factor_collection import scientific_identity
            samples.append(dict(date=day,columns=columns,business_correctness_passed=True,resource_passed=True,
                fresh_process=True,complete_business_timing=True,profile_instrumented=False,
                identity=dict(scientific_identity=scientific_identity(store,'XSHG'),
                    revision=run['preflight']['revision'],business_code=run['code'],resource_configs=run['static']),
                receipt_sha256=store.receipt_hash(day,'model328'),diagnostics_sha256=diagnostic_sha,
                measurement=run['complete']['measurement']))
        comparison=dict(compare_day(*panels,*stocks),date=day,clock_source_identity_exact=True)
        references=[production.save(args,Path('samples')/(run['label']+'-'+day+'.json'),sample)
            for run,sample in zip(runs,samples)]
        proof=certify_comparison(*samples,comparison,source_reference=references[0],target_reference=references[1])
        proof_reference=production.save(args,Path('compatibility')/(day+'.json'),proof)
        comparisons.append(dict(comparison,compatibility=proof_reference))
    measured={run['label']:dict(business=run['complete']['measurement'],guard=run['guard'],
        worker_pools=run['complete'].get('worker_pools',[])) for run in runs}
    result=dict(passed=True,dates=selected or target['preflight']['dates'],comparisons=comparisons,measurement=measured,
        baseline_revision=source['preflight']['revision'],candidate_revision=target['preflight']['revision'],
        comparison_entry_sha256=production.sha(Path(__file__)),
        business_wall_reduction_fraction=1-target['complete']['measurement']['wall_seconds']/source['complete']['measurement']['wall_seconds'],
        cpu_reduction_fraction=1-target['complete']['measurement']['cpu_seconds']/source['complete']['measurement']['cpu_seconds'])
    production.save(args,Path('comparison.json'),result)
    print(json.dumps({key:value for key,value in result.items() if key!='measurement'}),flush=True)
    return result


if __name__=='__main__':
    main()
