"""将已完成的残差、跨日及沪市准入凭证归约为可审阅的小型交付。"""
from __future__ import annotations

from collections import defaultdict
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess

ROOT=Path('/home/wenjie/hdd-store/outputs/sirui/sse-residual-polish-20261024')
MEMBER='f16_priorityworse_c'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean(value):
    if isinstance(value,float) and not math.isfinite(value):return None
    if isinstance(value,dict):return {k:clean(v) for k,v in value.items()}
    if isinstance(value,list):return [clean(v) for v in value]
    return value


def write(path,value):
    payload=(json.dumps(clean(value),ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
    path.write_bytes(payload)
    if path.read_bytes()!=payload:raise ValueError('delivery readback differs: '+str(path))


def csv_write(path,rows):
    with path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)


def guard(pointer,*,require_success=True):
    path=Path(pointer.read_text().strip());value=json.loads(path.read_text())
    if require_success and value['exit_code']!=0:raise ValueError('guard did not complete: '+str(path))
    return dict(path=str(path),sha256=sha(path),revision=value['git_revision'],exit_code=value['exit_code'],
        business_command_timing=value['business_command_timing'],resource_usage=value['resource_usage'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--october-result',default='crossday-2024-10-08')
    parser.add_argument('--october-guard',default='crossday-2024-10-08-guard.json')
    args=parser.parse_args()
    if any(Path(x).name!=x for x in (args.october_result,args.october_guard)):raise ValueError('result name outside task root')
    output=ROOT/'delivery';output.mkdir(exist_ok=True)
    source=ROOT/'market.json';market=json.loads(source.read_text())
    groups=defaultdict(lambda:dict(orders=0,stocks=0,signed=0.,absolute=0.))
    stocks=[];counter=[];maximum=0.
    for row in market['records']:
        if row['status']!='completed' or not all(c['bitwise_equal'] for c in row['checks'].values()):
            raise ValueError('residual reference check failed: '+row['code'])
        for detail in row['details']:
            if detail['variant']!='px':continue
            if detail['member']==MEMBER:
                for item in detail['groups']:
                    total=groups[(item['side'],item['reason'])];total['stocks']+=1
                    for key in ('orders','signed','absolute'):total[key]+=item[key]
                for check in detail['closure']:
                    parts=[g for g in detail['groups'] if g['side']==check['side']]
                    grouped=sum(g['signed'] for g in parts)
                    error=abs(check['formal_difference']-check['order_difference']);maximum=max(maximum,error)
                    if not math.isclose(grouped,check['formal_difference'],rel_tol=5e-12,abs_tol=5e-14):
                        raise ValueError('classified contribution does not close: '+row['code'])
                    stocks.append(dict(code=row['code'],**check,classified_difference=grouped,
                        changed_order_records=sum(g['orders'] for g in parts),
                        unexplained_order_records=sum(g['orders'] for g in parts if g['reason']=='unexplained')))
            else:
                counter.extend(dict(code=row['code'],member=detail['member'],**item) for item in detail['counterfactual'])
    csv_write(output/'priorityworse-stock-closure.csv',stocks)
    group_rows=[dict(side=k[0],reason=k[1],**v) for k,v in sorted(groups.items())]
    csv_write(output/'priorityworse-groups.csv',group_rows)
    csv_write(output/'f76-f78-counterfactual.csv',counter)
    result=dict(revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        market=dict(path=str(source),sha256=sha(source),counts=market['counts'],stocks=len(market['records']),
            reference_bitwise_equal=True,unexplained_order_records=sum(r['unexplained_order_records'] for r in stocks),
            maximum_order_sum_closure_error=maximum,groups=group_rows,timing=market['timing'],
            slowest_stocks=[{k:r[k] for k in ('code','wall_seconds','cpu_seconds')} for r in
                sorted(market['records'],key=lambda r:r['wall_seconds'],reverse=True)[:5]],
            guard=guard(ROOT/'market-guard.json')),
        response=dict(records=len(counter),unique_orders=len({(r['code'],r['order_id']) for r in counter}),
            all_counterfactual_restored=all(r['restored'] for r in counter)),crossday=[])
    for day in ('2024-07-01','2024-10-08'):
        directory=ROOT/(args.october_result if day=='2024-10-08' else 'crossday-'+day)
        path=directory/'summary.json';value=json.loads(path.read_text())
        if not all(r['status']=='completed' for r in value['records']):raise ValueError('crossday incomplete: '+day)
        entry={k:value[k] for k in ('date','revision','selection','publication_timing','clock_timing','timing','end_to_end_seconds')}
        entry.update(path=str(path),sha256=sha(path),input_unequal_stocks=sum(any(not c['equal'] for c in r['comparison'].values()) for r in value['records']),
            parameter_sha256=value['identity']['parameter_sha256'],
            guard=guard(ROOT/(args.october_guard if day=='2024-10-08' else 'crossday-'+day+'-guard.json')),comparisons={})
        if value.get('resume'):
            entry['resume']=value['resume']
            entry['initial_guard']=guard(ROOT/('crossday-'+day+'-guard.json'),require_success=False)
        for comparison in value['tables']:
            source_csv=directory/(comparison+'.csv')
            with source_csv.open() as stream:rows=list(csv.DictReader(stream))
            finite=lambda key:[float(r[key]) for r in rows if r[key] and math.isfinite(float(r[key]))]
            worst=max(rows,key=lambda r:float(r['scaled_p99']) if r['scaled_p99'] and math.isfinite(float(r['scaled_p99'])) else -1)
            maximum_row=max(rows,key=lambda r:float(r['scaled_max']) if r['scaled_max'] and math.isfinite(float(r['scaled_max'])) else -1)
            weakest_rank=min((r for r in rows if r['spearman'] and math.isfinite(float(r['spearman']))),key=lambda r:float(r['spearman']))
            entry['comparisons'][comparison]=dict(changed_columns=sum(int(r['changed'])>0 for r in rows),
                missing_changes=sum(int(r['missing_changes']) for r in rows),
                min_spearman=min(finite('spearman')),largest_p99=worst,largest_max=maximum_row,weakest_rank=weakest_rank,
                priorityworse=[r for r in rows if r['column'].startswith(MEMBER)],
                f76_f78=[r for r in rows if r['column'].startswith(('f76_','f78_'))])
            target=output/(day+'-'+comparison+'.csv');target.write_bytes(source_csv.read_bytes())
            if sha(target)!=sha(source_csv):raise ValueError('comparison readback differs')
        result['crossday'].append(entry)
    path=ROOT/'clock-tail-300187.json';tail=json.loads(path.read_text())
    compact={k:tail[k] for k in ('date','code','column','revision','source_vector_path','source_vector_sha256','changed_connections')}
    compact['details']={label:{k:v for k,v in detail.items() if k not in ('edges','clusters','timing')}
        | {'clusters':len(detail['clusters']),'cluster_sizes':[c['node_count'] for c in detail['clusters']],
           'cluster_scores':[c['score'] for c in detail['clusters']],
           'cluster_depth':[{'first_order_id':c['first_order_id'],'first_opponent_depth':c['first_opponent_depth'],
               'depth_consumption':c['depth_consumption']} for c in detail['clusters']]} for label,detail in tail['details'].items()}
    compact['source_sha256']=sha(path)
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import run_sse_visible_v3_acceptance as common
    from algobench.formal_aggregation import HorizonSpec,factor_observability
    window=common.load_formal_evaluation_specs(common.ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    for label,detail in tail['details'].items():
        parameters=detail['parameters']
        horizon=HorizonSpec(logic='aggressive_burst',anchor_column='cluster_end_ts',
            theta_wall_seconds=parameters['theta_wall_seconds'],p=parameters['p'])
        anchors=common.pd.Series([c['cluster_end_ts'] for c in detail['clusters']])
        observable=factor_observability(anchors,horizon,window_spec=window)
        compact['details'][label]['right_censoring']=dict(horizon_seconds=horizon.horizon_seconds,
            kernel_floor=horizon.kernel_floor,window_spec_hash=window.spec_hash,
            cluster_end_times=anchors.tolist(),observable=[bool(v) for v in observable],
            observable_orders=sum(c['node_count'] for c,ok in zip(detail['clusters'],observable) if ok))
    write(output/'clock-tail-300187.json',compact)
    result['clock_tail']=dict(path=str(path),sha256=sha(path),guard=guard(ROOT/'clock-tail-guard.json'))
    result['depth_projection_recheck']=[]
    for day,label in (('2024-07-01','july'),('2024-10-08','october')):
        path=ROOT/('depth-index-'+day)/'summary.json';check=json.loads(path.read_text())
        codes=check['resume']['rechecked_stocks'];records=[r for r in check['records'] if r['code'] in codes]
        if len(records)!=8 or not all(r.get('recheck_bitwise_equal') for r in records):
            raise ValueError('depth projection recheck incomplete: '+day)
        item=dict(date=day,path=str(path),sha256=sha(path),revision=check['revision'],
            stocks=codes,all_six_vectors_bitwise_equal=True,publication_timing=check['publication_timing'],
            clock_timing=check['clock_timing'],timing=check['timing'],
            guard=guard(ROOT/('depth-index-'+label+'-guard.json')),records=[{k:r[k] for k in
                ('code','execution_revision','phase_costs','timings')} for r in records])
        result['depth_projection_recheck'].append(item)
    path=ROOT/'real-sse-admission.json';admission=json.loads(path.read_text())
    write(output/'real-sse-admission.json',admission)
    result['admission']=dict(path=str(path),sha256=sha(path),production_admitted=admission['production_admitted'])
    write(output/'summary.json',result)
    write(output/'manifest.json',dict(files=[dict(name=p.name,bytes=p.stat().st_size,sha256=sha(p))
        for p in sorted(output.iterdir()) if p.name!='manifest.json']))
    print(json.dumps(dict(output=str(output),bytes=sum(p.stat().st_size for p in output.iterdir()),
        unexplained=result['market']['unexplained_order_records'],response=result['response'])))


if __name__=='__main__':main()
