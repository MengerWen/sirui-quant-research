"""归约 priorityworse 全市场验收材料并更新逐列登记。"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd

import diagnose_sse_priorityworse as diag
import run_sse_public_corrections as run
from algobench.audits.server_inputs import ROOT,sha,write
from algobench.audits.visible_factors import read_receipt
from summarize_sse_public_corrections import pointer
from summarize_sse_substitution_acceptance_r2 import exact_equal,metrics


def pool_union(rows):
    moments={k:sum(r['moments'][k] for r in rows) for k in ('n','x','y','xx','yy','xy')}
    n,x,y,xx,yy,xy=(moments[k] for k in ('n','x','y','xx','yy','xy'))
    denominator=(n*xx-x*x)*(n*yy-y*y)
    families={}
    for family in ('L','P','C','R'):
        items=[r['family_member_winners'][family] for r in rows]
        matrix=np.sum([r['confusion'] for r in items],axis=0)
        changed=sum(r['changed'] for r in items);eligible=sum(r['eligible'] for r in items)
        families[family]=dict(labels=items[0]['labels'],confusion=matrix.tolist(),changed=changed,
            eligible=eligible,changed_share=changed/eligible if eligible else None)
    changed=sum(r['family_winner_changed'] for r in rows)
    eligible=sum(r['family_winner_eligible'] for r in rows)
    return dict(orders=n,moments=moments,correlation=float((n*xy-x*y)/np.sqrt(denominator)) if denominator>0 else None,
        family_changed=changed,family_eligible=eligible,family_changed_share=changed/n if n else None,
        family_changed_share_eligible=changed/eligible if eligible else None,
        family_labels=rows[0]['family_labels'],family_confusion=np.sum([r['family_confusion'] for r in rows],axis=0).tolist(),
        families=families)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--numeric-commit',required=True)
    parser.add_argument('--tests',required=True,type=int)
    args=parser.parse_args()
    output=args.root/'delivery';output.mkdir(parents=True,exist_ok=True)
    receipt=run.prior.read_acceptance_receipt(args.root/'market-final/full.json.gz')
    w1=read_receipt(args.root/'w1/w1.json.gz')
    pd.DataFrame([dict(code=r['code'],**v) for r in w1['records'] if r['status']=='completed' for v in r['rows']]).to_csv(output/'w1-directional-differences.csv',index=False)
    pd.DataFrame([dict(code=r['code'],old_orders_with_pair_change=r['old_orders_with_pair_change'],
        pure_to_display_old_orders=r['pure_to_display_old_orders'],public_v4_to_shared_pair_changes=r['public_v4_to_shared_pair_changes'])
        for r in w1['records'] if r['status']=='completed']).to_csv(output/'w1-pairing-counts.csv',index=False)
    old=run.prior.read_acceptance_receipt(run.REFERENCE)
    v4=run.prior.read_acceptance_receipt(diag.V4)
    rows=receipt['records'];failed=[r for r in rows if r['status']=='needs_repair']
    if failed:raise ValueError('repair required '+str([(r['code'],r['variant']) for r in failed]))
    by_code=defaultdict(dict)
    for row in rows:by_code[row['code']][row['variant']]=row
    codes=sorted(c for c,group in by_code.items() if len(group)==3 and all(r['status']=='completed' for r in group.values()))
    unavailable=[dict(code=c,variants={v:r['status'] for v,r in group.items()}) for c,group in by_code.items() if c not in codes]
    expected={r['code']:r for r in old['records'] if r['status']=='completed'}
    historical={r['code']:r for r in v4['records'] if r['status']=='completed'}
    columns=receipt['identity']['columns']
    matrices={v:np.array([by_code[c][v]['values'] for c in codes],float) for v in ('native','px','act')}
    reference=np.array([expected[c]['values']['native'] for c in codes],float)
    native_equal=exact_equal(matrices['native'],reference)
    if not native_equal.all():raise AssertionError('native full market regression differs')
    static=set(receipt['identity']['unaffected_columns'])
    keep=np.array([c in static for c in columns])
    inventory=pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    class12=inventory.set_index('column').reindex(columns).recommended_class.isin((1,2)).to_numpy()
    comparisons=[];regression={}
    for version in ('px','act'):
        before=np.array([historical[c]['values'][version] for c in codes],float)
        same=exact_equal(before,matrices[version])
        same_domain=exact_equal(reference,matrices[version])
        if not same[:,keep].all() or not same_domain[:,class12].all():raise AssertionError('public static regression differs')
        regression[version]=dict(unaffected_columns=int(keep.sum()),unaffected_items=int(same[:,keep].size),unaffected_all_equal=True,
            class12_columns=int(class12.sum()),class12_items=int(same_domain[:,class12].size),class12_all_equal=True)
        for j,column in enumerate(columns):
            for comparison,a,b in (('v4_vs_native',reference[:,j],before[:,j]),
                ('current_vs_native',reference[:,j],matrices[version][:,j]),('current_vs_v4',before[:,j],matrices[version][:,j])):
                comparisons.append(dict(column=column,version=version,comparison=comparison,
                    w2_affected=not keep[j],**metrics(a,b,codes)))
    pd.DataFrame(comparisons).to_csv(output/'source-comparisons.csv',index=False)
    union_records={r['code']:r['union'] for r in rows if 'union' in r}
    if set(union_records)!=set(codes):raise AssertionError('full union coverage differs')
    unions={}
    for version in ('px','act'):
        unions[version]={}
        for board in ('all','main','chinext'):
            selected=[c for c in codes if board=='all' or c.startswith('30')==(board=='chinext')]
            unions[version][board]=pool_union([union_records[c][version] for c in selected])
    write(output/'union.json',unions)
    attribution=pd.DataFrame(receipt['attribution_rows'])
    examples=[]
    for row in receipt['attribution_rows']:
        for example in row.get('examples',[]):examples.append({**{k:row[k] for k in ('code','column','version','reason')},**example})
    attribution.drop(columns=['examples'],errors='ignore').to_csv(output/'order-attribution.csv',index=False)
    pd.DataFrame(examples).to_csv(output/'order-examples.csv.gz',index=False,compression={'method':'gzip','mtime':0})
    pd.DataFrame(receipt['attribution_checks']).to_csv(output/'order-closure.csv',index=False)
    pd.DataFrame(receipt['identity']['attribution_selection']).to_csv(output/'attribution-selection.csv',index=False)
    selected_columns=defaultdict(set)
    for row in receipt['identity']['attribution_selection']:
        if row['code'] in codes:selected_columns[row['column'],row['version']].add(row['code'])
    if any(len(v)<5 for v in selected_columns.values()):raise AssertionError('attribution fewer than five stocks')
    source_revision=receipt['identity']['code_revision']
    definition=receipt['identity']['public_definition']
    from algobench.sse_visible_v3 import registration_rows,priorityworse_revision_reasons
    old_registry={r['column']:r for r in registration_rows(inventory,public_definition='v4')}
    new_registry={r['column']:r for r in registration_rows(inventory,public_definition=definition)}
    registry_path=ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-columns.csv'
    current=pd.read_csv(registry_path,dtype=str,keep_default_na=False)
    identity_checks=[]
    stats={(r['column'],r['version']):r for r in comparisons if r['comparison']=='current_vs_native'}
    report_name='2026-10-22-sse-priorityworse-union-attribution.md'
    for i,row in current.iterrows():
        before,reg=old_registry[row.column],new_registry[row.column]
        historical_equal=row.registration_identity==before['registration_identity']
        if not historical_equal:raise AssertionError('historical v4 registry differs '+row.column)
        changed=before['registration_identity']!=reg['registration_identity']
        identity_checks.append(dict(column=row.column,old_identity=row.registration_identity,
            current_identity=reg['registration_identity'],changed=changed,historical_v4_equal=historical_equal))
        for name in ('registration_identity','definition_sha256','definition_json'):current.at[i,name]=reg[name]
        version=row.version if row.version!='shared' else 'px';st=stats[row.source_column,version]
        for name,key in [('original_p99','p99'),('original_maximum','maximum'),('original_maximum_code','maximum_code'),
                         ('original_affected_share','bitwise_changed_share'),('original_missing_changes','missing_changes'),('cross_section_rank_correlation','rank_correlation')]:
            current.at[i,name]='' if pd.isna(st[key]) else str(st[key])
        current.at[i,'native_default_cross_sha_check']=f'{len(codes)}_stocks_352_columns_bitwise_passed'
        current.at[i,'new_union_order_scope']='full_market_order_moments_family_confusions_by_board'
        current.at[i,'full_market_correctness_regression']='passed'
        current.at[i,'tested_stock_days']=str(len(codes))
        current.at[i,'acceptance_report']=report_name
        current.at[i,'candidate_code_revision']=source_revision
        current.at[i,'registration_code_revision']=source_revision
        current.at[i,'validation_state']='full_market_bitwise_regression_union_and_bounded_order_attribution'
        if changed:
            current.at[i,'public_definition']='v5'
            current.at[i,'revision_reasons']=';'.join(priorityworse_revision_reasons(row.source_column))
            current.at[i,'current_definition']=json.loads(reg['definition_json'])['construction']
            current.at[i,'implementation']='public-input-substitution-v1; sse-public-v5'
            current.at[i,'bounded_error_annotation']='匹配后纯成交priorityworse置零；完整截面、union充分统计与订单归因分别验收；未解释残差独立披露'
            current.at[i,'full_market_acceptance']='False'
            current.at[i,'masking_consistency']='historical_passed; v5_real_cache_not_run_per_user_scope'
            current.at[i,'placeholder_audit']='historical_passed; v5_real_cache_not_run_per_user_scope'
    current.to_csv(output/registry_path.name,index=False)
    pd.DataFrame(identity_checks).to_csv(output/'registration-identity-check.csv',index=False)
    rule_path=registry_path.with_name('2026-10-21-sse-visible-v3-substitution-rules.csv')
    rules=pd.read_csv(rule_path,dtype=str,keep_default_na=False)
    for i,row in rules.iterrows():
        regs=[r for r in new_registry.values() if r['source_column']==row.column]
        if not regs:continue
        rules.at[i,'candidate_code_revision']=source_revision
        rules.at[i,'registration_code_revision']=source_revision
        rules.at[i,'tested_stock_days']=str(len(codes))
        if definition=='v5' and priorityworse_revision_reasons(row.column):
            rules.at[i,'single_value_construction']=json.loads(regs[0]['definition_json'])['construction']
            rules.at[i,'revision_reasons']=';'.join(priorityworse_revision_reasons(row.column))
            rules.at[i,'registration_identities']=';'.join(r['registration_identity'] for r in regs)
            rules.at[i,'registration_status']='sse-public-v5已注册；生产与定参未启动'
            rules.at[i,'validation_state']='v5_full_market_bitwise_union_and_order_attribution'
    rules.to_csv(output/rule_path.name,index=False)
    timings=[dict(code=r['code'],variant=r['variant'],**{k:r[k] for k in ('task_start','task_finish','wall_seconds','cpu_seconds')},
        evaluation_wall_seconds=r['timing']['wall_seconds'],evaluation_cpu_seconds=r['timing']['cpu_seconds']) for r in rows if r['status']=='completed']
    pd.DataFrame(timings).to_csv(output/'engine-timings.csv',index=False)
    samples=receipt['cpu_samples'];end=samples[-1]
    start=min(samples,key=lambda r:abs(r['wall']-(end['wall']-300)))
    tail_wall=end['wall']-start['wall'];tail_cpu=end['cpu_seconds']-start['cpu_seconds']
    resource=dict(scope_samples=samples,tail_wall_seconds=tail_wall,tail_cpu_seconds=tail_cpu,
        tail_average_cores=tail_cpu/tail_wall,tail_quota_utilization=tail_cpu/tail_wall/16)
    write(output/'resources.json',resource)
    summary=dict(stocks=len(codes),unavailable=unavailable,native_bitwise_items=int(native_equal.size),native_bitwise_equal=True,
        public_regression=regression,w1=w1['decision'],numeric_definition_commit=args.numeric_commit,
        execution_commit=source_revision,public_definition=definition,tests=args.tests,
        changed_registration_rows=sum(r['changed'] for r in identity_checks),
        changed_source_columns=len({r['column'].rsplit('_px',1)[0].rsplit('_act',1)[0] for r in identity_checks if r['changed']}),
        union=unions,attribution_columns=len(selected_columns),attribution_stocks=len({r['code'] for r in receipt['identity']['attribution_selection']}),
        raw_queries=0,engine_runs=len(rows),guard=pointer(args.root/'market-final-guard.json'),
        initial_guard=pointer(args.root/'market-guard.json'),resume=receipt['identity'].get('resume'),
        resources=resource)
    write(output/'summary.json',summary)
    print(json.dumps({k:v for k,v in summary.items() if k not in ('union','guard','resources')}),flush=True)


if __name__=='__main__':
    main()
