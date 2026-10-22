"""Complete the reviewed report, bounded auction examples and resource ledger."""
from __future__ import annotations
from datetime import datetime,timezone
from collections import Counter,defaultdict
import gzip
import json
from pathlib import Path
import runpy
import shutil
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import write,sha
from fetch_sse_certification_r2_snapshots import ROOT
from finalize_sse_native_certification_r2 import guard
from report_sse_native_certification_r2 import report
from sse_certification_r2_independent import parse_queue


def opening_samples(root):
    catalog=json.loads((root/'supplement/catalog.json').read_text())
    result=[]
    metrics=('numtrades','totalvolumetrade','lastpx')
    queues=('buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue')
    def values(row):
        return {**{k:int(row[k]) for k in metrics},**{k:parse_queue(row[k]) for k in queues}}
    def bbo(value):
        return [value[k][0] for k in queues]
    for page in sorted(catalog['pages'],key=lambda p:(p['date'],p['path'])):
        if page['label']!='auction':continue
        if sha(page['path'])!=page['sha256']:raise ValueError('auction sample source hash differs')
        frame=pd.read_parquet(page['path'],use_threads=False)
        frame['mdtime']=frame.mdtime.astype('int64')
        for code,part in frame.groupby('code',sort=True):
            ordered=part.sort_values('mdtime',kind='stable').to_dict('records')
            before=values(ordered[0])
            for row in ordered[1:]:
                after=values(row)
                changed=[key for key in before if before[key]!=after[key]]
                if changed:
                    result.append(dict(label='【事实】',date=page['date'],code=str(code),
                        first_mdtime=int(ordered[0]['mdtime']),mdtime=int(row['mdtime']),changed_fields=changed,
                        before={k:before[k] for k in metrics},after={k:after[k] for k in metrics},
                        before_bbo=bbo(before),after_bbo=bbo(after),source_sha256=page['sha256']))
                    break
            if len(result)==20:return result
    return result


def complete(root):
    destination=root/'delivery'
    summary=json.loads((destination/'summary.json').read_text())
    resource=json.loads((destination/'resources.json').read_text())
    tail=json.loads((destination/'resource-tail.json').read_text())
    tail_guard=guard(root,'resource-tail-complete')
    if not tail['primary_scope_unchanged'] or not all(r['exact_equal'] for r in tail['comparisons']):
        raise ValueError('resource replay lacks exact scientific equivalence')
    if tail['tail_window_seconds']<299:raise ValueError('resource tail is shorter than five minutes')
    summary['auction_change_samples']=opening_samples(root)
    opening=json.loads((destination/'opening-causal.json').read_text())
    summary['opening_causal']=opening
    overall=[];overall_days=defaultdict(Counter)
    for receipt in sorted((root/'receipts').glob('????-??-??.jsonl.gz')):
        day=receipt.name[:10]
        with gzip.open(root/'opening-causal/receipts'/receipt.name,'rt') as stream:
            by_code={r['code']:r['counts'] for r in map(json.loads,stream)}
        with gzip.open(receipt,'rt') as stream:
            for row in map(json.loads,stream):
                status=row['status'];reason='continuous_primary_'+status
                if status=='passed':
                    counts=by_code[row['code']]
                    if not counts.get('exact_0925_statistics_compared') or not counts.get('auction_result_book_compared'):
                        status='input_blocked';reason='required_opening_snapshot_absent'
                    elif any(counts.get('exact_0925_'+k+'_mismatch',0) for k in ('count','volume','last_price')):
                        status='unverified_external';reason='opening_0925_triple_mismatch'
                    elif counts['auction_result_book_equal']!=counts['auction_result_book_compared']:
                        status='unverified_external';reason='opening_auction_result_book_mismatch'
                    elif counts.get('auction_result_source_after_first_label_stock_days',0):
                        status='unverified_external';reason='opening_source_after_snapshot_label'
                    else:reason='all_required_comparisons_equal'
                overall.append(dict(date=day,code=row['code'],status=status,reason=reason))
                overall_days[day][status]+=1
    if len(overall)!=summary['stock_days']:raise ValueError('overall stock-day denominator differs')
    summary['overall_by_status']=dict(Counter(r['status'] for r in overall))
    summary['overall_by_date']={d:dict(v) for d,v in sorted(overall_days.items())}
    summary['overall_reason_counts']=dict(Counter(r['reason'] for r in overall))
    with gzip.open(destination/'overall-stock-days.jsonl.gz','wt') as stream:
        for row in overall:stream.write(json.dumps(row)+'\n')
    summary['blocked_external_inputs']=[
        dict(item='W4 exact 09:25 cumulative triple',stock_days=opening['counts']['stock_days_without_exact_0925'],
            fields=['numtrades','totalvolumetrade','lastpx'],
            reason='Doris [09:25,09:30) pages contain no row with mdtime=09:25:00 for these stock-days'),
        dict(item='W4 first strictly post-09:25 ten-level snapshot',stock_days=opening['counts']['stock_days_without_first_after_0925'],
            fields=['buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue'],
            reason='Doris [09:25,09:30) pages contain no row strictly later than 09:25 for these stock-days')]
    for name in ('opening-causal','tests-opening'):
        write(destination/(name+'-guard.json'),guard(root,name))
    shutil.copyfile(root/'tests-opening.log',destination/'tests-opening.txt')
    duplicate_rows=sum(r['duplicates'] for r in summary['snapshot_frame_identity_counts'].values())
    duplicate_days={d for d,r in summary['snapshot_frame_identity_counts'].items() if r['duplicates']}
    day_rows={r['value']:r for r in summary['strata'] if r['dimension']=='date'}
    if all(day_rows[d]['w4']['existence_equal']==day_rows[d]['w4']['existence_compared'] for d in duplicate_days):
        summary['independent_frame_existence']=dict(compared=summary['w4_counts']['existence_compared']-duplicate_rows,
            equal=summary['w4_counts']['existence_equal']-duplicate_rows,
            full_source_duplicates=duplicate_rows,
            method='full eight-field duplicates; all duplicate-bearing dates have complete interval equality')
    resource['continuous_five_minute_tail']=tail
    resource['continuous_tail_guard']=tail_guard['resource_usage']
    ledger=[]
    for pointer in sorted(root.glob('*-guard.pointer')):
        value=json.loads(Path(pointer.read_text().strip()).read_text())
        ledger.append(dict(stage=pointer.name.removesuffix('-guard.pointer'),revision=value['git_revision'],
            start=value['start_ts'],end=value['end_ts'],exit_code=value['exit_code'],
            resources=value['resource_usage']))
    resource['all_recorded_stage_cpu_seconds']=sum(r['resources']['cpu_usage_seconds'] or 0 for r in ledger)
    resource['all_recorded_stage_active_wall_seconds']=sum(r['resources']['wall_seconds'] or 0 for r in ledger)
    resource['all_recorded_stage_average_cores']=resource['all_recorded_stage_cpu_seconds']/resource['all_recorded_stage_active_wall_seconds']
    resource['all_stage_resource_scope']='all guard pointers in this task root, including bounded checks and controlled stop; excludes development and inter-stage idle time'
    source=json.loads((destination/'supplement-summary.json').read_text())
    raw_budget=json.loads((root/'source-check/query-budget/budget.json').read_text())['XSHG']
    source.update(known_case_queries=raw_budget['query_count'],known_case_returned_rows=raw_budget['read_rows'],
        known_case_transport_bytes=raw_budget['bytes_read'],known_case_persistent_raw_bytes=0,
        total_snapshot_schema_and_known_case_queries=source['query_count']+raw_budget['query_count'])
    current=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    subprocess.run(['git','fetch','origin','main'],check=True)
    remote=subprocess.check_output(['git','ls-remote','origin','refs/heads/main'],text=True).split()[0]
    for revision in (summary['revision'],tail['revision'],current):
        subprocess.run(['git','merge-base','--is-ancestor',revision,remote],check=True)
    state=dict(local_commit=f"正式认证源码 {summary['revision']}；连续资源复验 {tail['revision']}；交付脚本 {current}，均从本地主 main 提交分发",
        github_push=f"核对 origin/main {remote}，包含上述全部提交",
        wenjie_sync=f"{datetime.now(timezone.utc).isoformat()}，现场 main HEAD {current}；工作区清洁："+str(not subprocess.check_output(['git','status','--porcelain'],text=True).strip()),
        business_run=f"13 日正式运行 SHA {summary['revision']}、来源复验 SHA b0847789ada2c22f3c8d45fc8eddf0b191f315ab、连续资源复验 SHA {tail['revision']}、开盘截点复验 SHA {opening['revision']}，各最终 guard exit_code=0")
    for name,value in (('summary.json',summary),('resources.json',resource),('supplement-summary.json',source),
        ('publication-state.json',state),('resource-stage-ledger.json',ledger),
        ('blocked-external-inputs.json',summary['blocked_external_inputs']),
        ('auction-change-samples.json',summary['auction_change_samples']),('resource-tail-final-guard.json',tail_guard)):
        write(destination/name,value)
    for folder in ('resource-tail-complete','opening-causal'):
        for path in (root/folder/'cleanup').glob('*.json'):
            shutil.copyfile(path,destination/'cleanup'/(folder+'-'+path.name))
    inventory=[p for p in root.rglob('*') if p.is_file()]
    total=sum(p.stat().st_size for p in inventory)
    derived=total-source['snapshot_bytes']
    if derived>256*1024**2:raise ValueError('task-wide derived evidence exceeds 256 MiB')
    resource.update(storage_inventory_utc=datetime.now(timezone.utc).isoformat(),
        task_retained_logical_bytes_at_inventory=total,all_derived_bytes_including_delivery_at_inventory=derived,
        all_derived_budget_bytes=256*1024**2,
        opening_hot_root_absent=not Path('/tmp/wenjie-sse-cert-r2-opening-20261022').exists())
    write(destination/'resources.json',resource)
    report(destination,root/'2026-10-22-sse-native-replay-certification-r2.md')
    files=[dict(path=str(p.relative_to(destination)),bytes=p.stat().st_size,sha256=sha(p)) for p in destination.rglob('*') if p.is_file() and p.name!='manifest.json']
    write(destination/'manifest.json',dict(files=sorted(files,key=lambda r:r['path']),report_sha256=sha(root/'2026-10-22-sse-native-replay-certification-r2.md'),
        primary_identity_sha256=summary['identity_sha256']))
    print(json.dumps(dict(report=str(root/'2026-10-22-sse-native-replay-certification-r2.md'),files=len(files),
        continuous_tail=tail,source_queries=source['total_snapshot_schema_and_known_case_queries'])),flush=True)


if __name__=='__main__':
    complete(ROOT)
