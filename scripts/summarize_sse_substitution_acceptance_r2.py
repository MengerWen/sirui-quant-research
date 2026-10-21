"""汇总 r2 因子向量、订单充分统计及数据拒绝；不读取原始逐笔。"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

import run_sse_visible_substitution_acceptance as run
from summarize_sse_visible_v3 import column_statistics
from algobench.audits.server_inputs import ROOT, write, sha
from algobench.sse_visible_v3 import registration_rows


def exact_equal(left,right):
    left,right=np.asarray(left,float),np.asarray(right,float)
    return (left.view(np.uint64)==right.view(np.uint64)) | (np.isnan(left)&np.isnan(right))


def metrics(left,right,codes,*,full_scale=None):
    result=column_statistics(left,right,codes,full_scale=full_scale)
    same=exact_equal(left,right)
    result.update(bitwise_changed_stock_days=int((~same).sum()),
        bitwise_changed_share=float((~same).mean()) if len(same) else None,
        available_stock_days=len(codes))
    return result


def pooled_union(records,variant):
    rows=[r['union'][variant] for r in records]
    sums={key:sum(r['moments'][key] for r in rows) for key in ('n','x','y','xx','yy','xy')}
    n,x,y,xx,yy,xy=(sums[k] for k in ('n','x','y','xx','yy','xy'))
    denominator=(n*xx-x*x)*(n*yy-y*y)
    families={}
    for family in ('L','P','C','R'):
        value={key:sum(r['family_member_winners'][family].get(key,0) for r in rows)
               for key in ('eligible','changed','exclusion_eligible','exclusion_changed')}
        value['changed_share']=value['changed']/value['eligible'] if value['eligible'] else None
        value['exclusion_changed_share']=value['exclusion_changed']/value['exclusion_eligible'] if value['exclusion_eligible'] else None
        families[family]=value
    excluded=sum(r.get('exclusion_eligible',0) for r in rows)
    excluded_changed=sum(r['exclusion_winner_changed'] for r in rows)
    return dict(orders=n,order_correlation=float((n*xy-x*y)/np.sqrt(denominator)) if denominator>0 else None,
        winning_family_changed=sum(r['family_winner_changed'] for r in rows),
        winning_family_changed_share=sum(r['family_winner_changed'] for r in rows)/n if n else None,
        exclusion_eligible=excluded,exclusion_winner_changed=excluded_changed,
        exclusion_winner_changed_share=excluded_changed/excluded if excluded else None,families=families)


def member(column):
    return column.split('__')[0]


def number(column):
    match=re.match(r'f(\d+)',column)
    return int(match.group(1)) if match else 0


def attribution(column,roots):
    logical=number(column)
    clauses='reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2.md'
    if logical in (38,41) or (logical==43 and 'eventmatch' not in column):
        return '公开显示队列及即时完成响应', '纯成交不产生显示新增量；部分成交挂单只用余量；即时完成 ahead=0 的响应按公式计算',clauses+'：第3/4类语义分界；f43设计；public_order_behavior'
    if logical==43 and 'eventmatch' in column:
        return '即时完成前排量', '纯成交 ahead=0，trigger_qty>0 时 queue=(0+trigger_qty-0)/trigger_qty=1；旧 V/未知前排处理未表达此规则',clauses+'：即时完成 ahead=0；上一轮 acceptance 的 f43 旧错误登记'
    if logical==51:
        return '成交价代理的五环', '纯成交 L/pX 进入 BBO 环，保留五环及即时完成 ahead=0；旧 V 被 L/U 资格拒绝',clauses+'：LC019；上一轮 acceptance 的 f51 旧错误登记'
    if logical>=54 and roots:
        return '成员得分经公开 union 和上下文传播','上游变化：'+','.join(roots)+'；保持该列原公开聚合公式',clauses+'：union方案A及上层构造'
    return '待核对','需要定位到具体分支，不能由列名前缀认定通过',clauses


def summarize(receipt,output,dm_domain=None):
    output.mkdir(parents=True,exist_ok=True)
    records=[r for r in receipt['records'] if r['status']=='completed']
    if not records:
        raise ValueError('没有完成的三口径记录')
    columns=receipt['identity']['columns']
    codes=[r['code'] for r in records]
    matrices={v:np.array([r['values'][v] for r in records],float) for v in ('native','px','act','native_residual')}
    inventory=pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    registrations=registration_rows(inventory)
    registered_lookup={(r['source_column'],r['version']):r for r in registrations}
    metadata=inventory.set_index('column')
    saved=run.legacy_values(run.read_receipt(run.REFERENCE))
    source_rows,strata,queue_rows=[],[],[]
    source_stats={}
    for position,column in enumerate(columns):
        original=matrices['native'][:,position]
        for variant in ('px','act'):
            row=dict(column=column,version=variant,category=int(metadata.loc[column,'recommended_class']),
                     **metrics(original,matrices[variant][:,position],codes))
            source_rows.append(row)
            source_stats[column,variant]=row
            for board in ('main','chinext'):
                mask=np.array([c.startswith('30')==(board=='chinext') for c in codes])
                if not mask.any():continue
                strata.append(dict(column=column,version=variant,board=board,
                    side=str(metadata.loc[column,'direction']),
                    comparison='native_to_visible',**metrics(original[mask],matrices[variant][mask,position],
                        [c for c,keep in zip(codes,mask) if keep],full_scale=original)))
        queue_rows.append(dict(column=column,**metrics(original,matrices['native_residual'][:,position],codes)))
    columns_rows=[]
    full_market=receipt['mode']=='full' and len(receipt['records'])==receipt['population']
    raw12_passed=not any(any(r['class12'].values()) for r in records)
    for registered in registrations:
        variant=registered['version'] if registered['version']!='shared' else 'px'
        column=registered['source_column']
        stats=source_stats[column,variant]
        audits=all(len(r['audits'][variant])==2 and all(a['input_tables_bitwise_equal'] and a['output_columns']['passed']
            and a['dm_recomputed_columns']>=20 for a in r['audits'][variant]) for r in records)
        e2=registered['version']=='px' or registered['category']==4
        columns_rows.append(dict(**registered,tested_stock_days=len(records),measurement_scope=receipt['mode'],
            full_market_acceptance=full_market and raw12_passed,
            original_class12_bitwise_equal=(stats['bitwise_changed_stock_days']==0) if registered['category'] in (1,2) else None,
            measurement_status='full_measured' if full_market else 'sample_measured',
            masking_consistency='passed' if audits else 'failed',placeholder_audit='passed' if audits else 'failed',
            original_p99=stats['p99'],original_maximum=stats['maximum'],original_maximum_code=stats['maximum_code'],
            original_affected_share=stats['bitwise_changed_share'],original_missing_changes=stats['missing_changes'],
            cross_section_rank_correlation=stats['rank_correlation'],
            E2_p99=source_stats[column,'px']['p99'] if e2 else None,
            E2_maximum=source_stats[column,'px']['maximum'] if e2 else None,
            E2_maximum_code=source_stats[column,'px']['maximum_code'] if e2 else None,
            E2_affected_share=source_stats[column,'px']['bitwise_changed_share'] if e2 else None,
            E2_missing_changes=source_stats[column,'px']['missing_changes'] if e2 else None))
    branches=defaultdict(lambda:dict(total_score=0.,pure_score=0.,orders=0,pure_orders=0))
    queues=defaultdict(lambda:dict(events=0,strength=0.))
    legacy=[]
    legacy_summary=[]
    timing=[]
    for record in records:
        board='chinext' if record['code'].startswith('30') else 'main'
        for variant in ('px','act'):
            trace=record['trace'][variant]
            for domain,source in (('template_winner',trace['template_branches']),
                    ('classic_selected_edges',trace['selected_classic_branches'])):
                for row in source:
                    key=(variant,board,domain,row['member'],str(row.get('branch','')),str(row.get('profile','')),str(row['side']))
                    for name in ('total_score','pure_score'):
                        branches[key][name]+=row[name]
                    branches[key]['orders']+=row.get('orders',row.get('rows',0))
                    branches[key]['pure_orders']+=row.get('pure_orders',row.get('pure_rows',0))
            changed=record.get('legacy_comparison',{}).get(variant,{}).get('changed_columns',[])
            roots=sorted({member(c) for c in changed if number(c)<54})
            if variant in saved.get(record['code'],{}):
                legacy_summary.append(dict(code=record['code'],version=variant,compared_columns=len(columns),
                    changed_columns=len(changed),root_members=','.join(roots),
                    missing_changes=record['legacy_comparison'][variant]['missing_changes']))
            for column in changed:
                reason,detail,spec=attribution(column,[r for r in roots if not r.startswith('f51_')])
                position=columns.index(column)
                old_value=saved[record['code']][variant][position]
                new_value=record['values'][variant][position]
                legacy.append(dict(code=record['code'],version=variant,column=column,
                    root_members=','.join(roots),attribution=reason,reason=detail,specification=spec,
                    specification_card=str(metadata.loc[column,'row_id']),reference_value=old_value,candidate_value=new_value,
                    reference_float_hex=float(old_value).hex() if old_value is not None else None,
                    candidate_float_hex=float(new_value).hex() if new_value is not None else None,
                    reviewed=reason!='待核对'))
        for row in record['queue_events']:
            for name in ('events','strength'):
                queues[board,row['category'],row['side']][name]+=row[name]
        for variant,values in record['timing'].items():
            timing.append(dict(code=record['code'],version=variant,cpu_seconds=values['cpu_seconds'],wall_seconds=values['wall_seconds'],
                adapter_cpu_seconds=values.get('adapter_cpu_seconds',0.),phases=json.dumps(values.get('phases',{}),sort_keys=True),
                scorers=json.dumps(values.get('scorers',{}),sort_keys=True)))
    branch_rows=[dict(version=k[0],board=k[1],domain=k[2],member=k[3],branch=k[4],profile=k[5],side=k[6],
        pure_score_share=v['pure_score']/v['total_score'] if v['total_score'] else None,**v) for k,v in branches.items()]
    total_events=sum(v['events'] for v in queues.values())
    total_strength=sum(v['strength'] for v in queues.values())
    queue_events=[dict(board=k[0],category=k[1],side=k[2],event_share=v['events']/total_events if total_events else None,
        strength_share=v['strength']/total_strength if total_strength else None,**v) for k,v in queues.items()]
    class12_failures=[dict(code=r['code'],version=v,columns=r['class12'][v]) for r in records for v in ('px','act') if r['class12'][v]]
    explained={r['code'] for r in (dm_domain or {}).get('records',[]) if r['domain_aligned_class12_passed']}
    unexplained=[r for r in class12_failures if r['code'] not in explained or any(
        c[:4] not in ('dm01','dm02','dm05','dm06','dm07','dm08','dm11','dm12') for c in r['columns'])]
    default=[dict(code=r['code'],**r['scope344_comparison']) for r in records if 'scope344_comparison' in r]
    summary=dict(date='2026-06-30',identity=receipt['identity'],scope=receipt['mode'],attempted=len(receipt['records']),
        available=len(records),unavailable=receipt.get('unavailable',[]),errors=[r for r in receipt['records'] if r['status']=='error'],
        class12_failures=class12_failures,scope344_default=default,legacy_compared_stocks=sum(bool(r.get('legacy_comparison')) for r in records),
        legacy_unattributed=[r for r in legacy if not r['reviewed']],
        dynamic_integrity=all(len(r['audits'][v])==2 and all(a['output_columns']['passed'] for a in r['audits'][v]) for r in records for v in ('px','act')),
        union={v:pooled_union(records,v) for v in ('px','act')},queue_events=total_events,queue_strength=total_strength,
        queue_affected_columns=[r['column'] for r in queue_rows if r['bitwise_changed_stock_days']],
        worker_cpu_seconds=sum(r['cpu_seconds'] for r in receipt['records']),
        active_compute_seconds=receipt['compute_seconds']+receipt.get('resumed_compute_seconds',0.),
        end_to_end_script_wall_seconds=receipt['wall_seconds']+receipt.get('resumed_wall_seconds',0.),
        primary_engine_cpu_seconds=sum(t['cpu_seconds'] for r in records for v,t in r['timing'].items() if v in ('native','px','act')),
        queue_engine_cpu_seconds=sum(r['timing']['native_residual']['cpu_seconds'] for r in records),
        full_market_acceptance=full_market and not class12_failures and not any(r['status']=='error' for r in receipt['records']),
        specification_correctness=full_market and not unexplained and not any(r['status']=='error' for r in receipt['records']),
        class12_unexplained=unexplained,dm_domain_audited=(dm_domain or {}).get('audited',0),
        class12_reference_note='原始深市值原样保留；DM另按既定Z/R、Qv、t0公共经济订单域核对')
    for filename,rows in (('source-comparisons.csv',source_rows),('board-side-comparisons.csv',strata),
            ('columns.csv',columns_rows),('response-branch-contributions.csv',branch_rows),('queue-impact-events.csv',queue_events),
            ('queue-impact-column-comparisons.csv',queue_rows),('legacy-differences.csv',legacy),('engine-timing.csv',timing),
            ('legacy-summary.csv',legacy_summary),
            ('unavailable-stock-days.csv',receipt.get('unavailable',[]))):
        pd.DataFrame(rows).to_csv(output/filename,index=False)
    write(output/'summary.json',summary)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--dm-domain',type=Path)
    args=parser.parse_args()
    domain=json.loads(args.dm_domain.read_text()) if args.dm_domain else None
    if domain is not None and (not domain['passed'] or domain['receipt_sha256']!=sha(args.receipt)):
        raise ValueError('DM订单域证据失败或不对应当前完整回执')
    summary=summarize(run.read_acceptance_receipt(args.receipt),args.output,domain)
    print(json.dumps({k:summary[k] for k in ('scope','attempted','available','dynamic_integrity','full_market_acceptance')},ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
