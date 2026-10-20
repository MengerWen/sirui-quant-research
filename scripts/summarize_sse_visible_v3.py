"""汇总v3股票日派生向量与不变性回执；不读取逐笔数据。"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import runpy

import numpy as np
import pandas as pd

runpy.run_path(str(Path(__file__).resolve().with_name('_bootstrap.py')))
from algobench.audits.comparison import error_summary
from algobench.audits.server_inputs import ROOT, sha
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.sse_visible_v3 import registration_rows, union_inventory


def column_statistics(original, changed, codes, *, full_scale=None):
    original, changed = np.asarray(original,float), np.asarray(changed,float)
    result = error_summary(original,changed,scale_reference=full_scale)
    valid = np.isfinite(original) & np.isfinite(changed)
    affected = valid & ~np.isclose(original,changed,rtol=1e-10,atol=1e-12,equal_nan=True)
    result['affected_stock_days'] = int(affected.sum())
    result['affected_share'] = float(affected.sum()/valid.sum()) if valid.any() else None
    position = result.pop('maximum_position')
    result['maximum_code'] = codes[position] if position is not None else None
    a,b = pd.Series(original[valid]).rank(method='average'),pd.Series(changed[valid]).rank(method='average')
    result['rank_correlation'] = float(a.corr(b)) if len(a)>1 and a.std()>0 and b.std()>0 else None
    return result


def error_label(stats):
    p99 = stats['p99']
    if p99 is None:
        return '无有限比较值'
    if p99 == 0 and stats['maximum'] == 0 and stats['missing_changes'] == 0:
        return '误差为0'
    if p99 <= 1e-4:
        return 'p99≤1e-4；最大值、影响占比和缺失须共同核对'
    if p99 <= 1e-2:
        return '需用户裁定：1e-4<p99≤1e-2'
    return 'p99>1e-2：仅保留独立可见定义'


def pooled_union(records, variant):
    rows = [record['union'][variant] for record in records]
    total = {key:sum(row['moments'][key] for row in rows) for key in ('n','x','y','xx','yy','xy')}
    n,x,y,xx,yy,xy = (total[key] for key in ('n','x','y','xx','yy','xy'))
    denominator = (n*xx-x*x)*(n*yy-y*y)
    correlation = float((n*xy-x*y)/np.sqrt(denominator)) if denominator>0 else None
    families = {}
    for family in union_inventory():
        changed = sum(row['family_member_winners'][family]['changed'] for row in rows)
        eligible = sum(row['family_member_winners'][family]['eligible'] for row in rows)
        families[family] = dict(changed=changed,eligible=eligible,share=changed/eligible if eligible else None)
    return dict(orders=n,correlation=correlation,
        winning_family_changed=sum(row['family_winner_changed'] for row in rows),
        winning_family_changed_share=sum(row['family_winner_changed'] for row in rows)/n if n else None,
        exclusion_winner_changed=sum(row['exclusion_winner_changed'] for row in rows),family_members=families)


def summarize(receipt):
    records = [row for row in receipt['records'] if row['status']=='passed']
    columns = receipt['identity']['columns']
    codes = [row['code'] for row in records]
    full_market = receipt['scope']=='full' and len(records)==receipt.get('available_stocks')
    by_name = {name:np.array([row['values'][name] for row in records],float).reshape(len(records),len(columns))
               for name in ('original','px','act','px_true_limit')}
    inventory = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    registration = registration_rows(inventory)
    rows, strata = [], []
    for registered in registration:
        column = registered['source_column']
        position = columns.index(column)
        variant = registered['version'] if registered['version'] in ('px','act') else 'px'
        metrics = column_statistics(by_name['original'][:,position],by_name[variant][:,position],codes)
        e2 = column_statistics(by_name['px_true_limit'][:,position],by_name['px'][:,position],codes)
        audit = {name:all(column not in record['audits'][variant][name]['changed_columns'] for record in records)
                 for name in ('masked','placeholder_a','placeholder_b')}
        measured = bool(records)
        rows.append(dict(source_column=column,column=registered['column'],category=registered['category'],
            version=registered['version'],registration_identity=registered['registration_identity'],
            definition_sha256=registered['definition_sha256'],tested_stock_days=len(records),
            masking_consistency='passed' if measured and audit['masked'] else 'unmeasured_or_failed',
            placeholder_audit='passed' if measured and audit['placeholder_a'] and audit['placeholder_b'] else 'unmeasured_or_failed',
            original_p99=metrics['p99'],original_maximum=metrics['maximum'],original_maximum_code=metrics['maximum_code'],
            original_affected_share=metrics['affected_share'],original_missing_changes=metrics['missing_changes'],
            cross_section_rank_correlation=metrics['rank_correlation'],
            E2_p99=e2['p99'] if variant=='px' else None,E2_maximum=e2['maximum'] if variant=='px' else None,
            E2_maximum_code=e2['maximum_code'] if variant=='px' else None,
            E2_affected_share=e2['affected_share'] if variant=='px' else None,
            E2_missing_changes=e2['missing_changes'] if variant=='px' else None,
            bounded_error_annotation=(('样本统计不可用于全市场准入；' if not full_market else '')+error_label(metrics))
                if registered['category'] in (1,2) else '独立可见定义；差异不是通过门',
            measurement_scope=receipt['scope'] if len(records)>=30 else 'single_stock',
            full_market_acceptance=full_market,
            measurement_status=('full_measured' if full_market else 'sample_only_full_unmeasured') if measured else 'unmeasured'))
        for board in ('main','chinext'):
            selected = np.array([row['board']==board for row in records],bool)
            if not selected.any():
                continue
            selected_codes = [code for code,keep in zip(codes,selected) if keep]
            for comparison, original, changed in (('original',by_name['original'][:,position],by_name[variant][:,position]),
                                                  ('E2',by_name['px_true_limit'][:,position],by_name['px'][:,position])):
                if comparison=='E2' and variant!='px':
                    continue
                stats = column_statistics(original[selected],changed[selected],selected_codes,full_scale=original)
                strata.append(dict(column=registered['column'],version=registered['version'],board=board,
                    side='buy' if '__side_buy' in column or column.endswith('_buy') else 'sell',comparison=comparison,**stats))
    branch_totals = defaultdict(lambda:dict(total_score=0.,pure_score=0.,orders=0,pure_orders=0))
    for record in records:
        for variant in ('px','act'):
            for row in record['audits'][variant]['winning_branch_contributions']:
                key = (variant,row['member'],row['branch'],row['profile'],row['side'])
                for name in ('total_score','pure_score','orders','pure_orders'):
                    branch_totals[key][name] += row[name]
    branches = [dict(version=key[0],member=key[1],branch=key[2],profile=key[3],side='buy' if key[4]==0 else 'sell',
        pure_score_share=value['pure_score']/value['total_score'] if value['total_score'] else None,**value)
        for key,value in branch_totals.items()]
    summary = dict(scope=receipt['scope'],attempted=len(receipt['records']),passed=len(records),
        full_market_acceptance=full_market,
        unavailable=[{key:row.get(key) for key in ('code','status','error_type','error')} for row in receipt['records'] if row['status']!='passed'],
        source_columns=len(columns),registered_columns=len(rows),union_members={key:len(value) for key,value in union_inventory().items()},
        default_regression_passed=bool(records) and all(row['default_regression']['passed'] for row in records),
        union={variant:pooled_union(records,variant) for variant in ('px','act')} if records else {},
        speed={key:receipt.get(key) for key in ('workers','read_seconds','warmup_seconds','compute_seconds','cpu_seconds','average_cores','throughput','estimated_full_seconds','conservative_full_seconds')},
        E2_native_limit_coverage=dict(pure=sum(row['pure_orders'] for row in records),
            with_native_limit=sum(row['E2_pure_with_native_limit'] for row in records),
            without_native_limit=sum(row['E2_without_native_limit'] for row in records)))
    if len(records)<30:
        summary['speed']['estimated_full_seconds'] = None
        summary['speed']['conservative_full_seconds'] = None
    return pd.DataFrame(rows),pd.DataFrame(strata),pd.DataFrame(branches),summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    receipt = read_receipt(args.receipt)
    columns,strata,branches,summary = summarize(receipt)
    args.output.mkdir(parents=True,exist_ok=True)
    columns.to_csv(args.output/'columns.csv',index=False)
    strata.to_csv(args.output/'board-side-comparisons.csv',index=False)
    branches.to_csv(args.output/'response-winning-branches.csv',index=False)
    save_receipt(args.output/'summary.json.gz',dict(source_receipt=str(args.receipt),source_sha256=sha(args.receipt),
        identity=receipt['identity'],summary=summary))
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
