"""从已验收股票日收据生成v4表、定义差、成员真值及来源拆分汇总。"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt, reference_values
from algobench.audits.comparison import error_summary
from algobench.audits.server_inputs import ROOT


def write_csv(path, rows):
    rows = list(rows)
    if not rows:
        return
    keys = tuple(dict.fromkeys(key for row in rows for key in row))
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys, lineterminator='\n')
        writer.writeheader()
        writer.writerows({key: '' if value is None else value for key,value in row.items()} for row in rows)


def load_complete(directory, mode, stocks=None):
    result = read_receipt(directory/'complete.json.gz')
    if result['status'] not in ('passed','complete') or result['mode'] != mode:
        raise ValueError('需要已完成验收的收据：'+str(directory))
    if stocks is not None and result['stock_days'] != stocks:
        raise ValueError('验收股票数不同：'+str(directory))
    return result


def normalized_error(original, changed, scale):
    return np.abs(changed-original)/np.maximum(np.abs(original),scale)


def recovery_summary(codes, columns, reference, v1_records, v2_records):
    output = []
    for position, column in enumerate(columns):
        original = reference.loc[codes,column].to_numpy(float)
        first = np.array([record['values'][position] for record in v1_records],float)
        second = np.array([record['values'][position] for record in v2_records],float)
        stats = [error_summary(original, values, scale_reference=reference[column]) for values in (first,second)]
        finite = np.isfinite(original) & np.isfinite(first) & np.isfinite(second)
        e1 = normalized_error(original[finite], first[finite], stats[0]['scale'])
        e2 = normalized_error(original[finite], second[finite], stats[0]['scale'])
        exact1 = original[finite].view(np.uint64) == first[finite].view(np.uint64)
        exact2 = original[finite].view(np.uint64) == second[finite].view(np.uint64)
        row = dict(column=column, stock_days=len(codes), paired_finite=int(finite.sum()),
            normalized_error_sum_v1=float(e1.sum()) if len(e1) else None, normalized_error_sum_v2=float(e2.sum()) if len(e2) else None,
            recovered_fraction=float(1-e2.sum()/e1.sum()) if e1.sum() else None,
            exactly_restored_stock_days=int(np.count_nonzero(~exact1 & exact2)),
            exactness_lost_stock_days=int(np.count_nonzero(exact1 & ~exact2)),
            closer_stock_days=int(np.count_nonzero(e2 < e1)), farther_stock_days=int(np.count_nonzero(e2 > e1)))
        for version, summary in zip(('v1','v2'),stats):
            maximum = summary.pop('maximum_position')
            row.update({version+'_'+key:value for key,value in summary.items()})
            row[version+'_maximum_code'] = codes[maximum] if maximum is not None else None
        output.append(row)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v2',type=Path,required=True)
    parser.add_argument('--v1',type=Path,required=True)
    parser.add_argument('--perturbation',type=Path,required=True)
    parser.add_argument('--degeneracy',type=Path,required=True)
    parser.add_argument('--timing',type=Path,nargs='+',required=True)
    parser.add_argument('--price-reference',type=Path,required=True)
    parser.add_argument('--depth-attribution',type=Path)
    parser.add_argument('--g1-attribution',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie')
    args.output.mkdir(parents=True,exist_ok=True)
    full, first, perturb = load_complete(args.v2,'v2'), load_complete(args.v1,'v1',50), load_complete(args.perturbation,'perturbation',50)
    degen = read_receipt(args.degeneracy)
    if degen['status'] != 'passed' or degen['column_count'] != 270 or degen['member_count'] != 57:
        raise ValueError('联合退化未通过')
    if full['truth']['contradictions']:
        raise ValueError('逐成员真值存在矛盾')
    columns = full['identity']['columns']
    codes, sample_codes = full['identity']['codes'], first['identity']['codes']
    if len(columns) != 270 or set(sample_codes) != set(perturb['identity']['codes']) or not set(sample_codes).issubset(codes):
        raise ValueError('列或50股验收范围不同')
    for field in ('parameters_sha256','sources','price_reference_sha256','runtime_cache_sha256','algorithm_tree_sha256'):
        if first['identity'][field] != full['identity'][field] or perturb['identity'][field] != full['identity'][field]:
            raise ValueError('科学输入身份不同：'+field)
    reference, reference_sources = reference_values(columns)
    if hashlib.sha256(args.price_reference.read_bytes()).hexdigest() != full['identity']['price_reference_sha256']:
        raise ValueError('价格参考收据与v2验收不同')
    price_reference = json.loads(args.price_reference.read_text())
    price_source = price_reference['reference']
    if hashlib.sha256(Path(price_source['path']).read_bytes()).hexdigest() != price_source['sha256']:
        raise ValueError('价格参考表SHA不同')
    prices = pd.read_parquet(price_source['path']).set_index('code')
    with (ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv').open(encoding='utf-8-sig',newline='') as stream:
        activity_codes = {row['code'] for row in csv.DictReader(stream)}
    known_price_codes = set(prices.index[prices.band_status.eq('known')])
    expected = (activity_codes & known_price_codes & set(reference.index))-{'302132'}
    if full['identity']['universe'] == 'full' and set(codes) != expected:
        raise ValueError('全市场验收未覆盖认证可用股票集合')
    universe = dict(price_reference_stocks=len(prices),activity_stocks=len(activity_codes),qualified_stock_days=len(codes),
        absent_from_certified_activity=sorted(set(prices.index)-activity_codes),
        no_certified_daily_band=sorted(activity_codes-known_price_codes),
        missing_original_factor_reference=sorted(activity_codes & known_price_codes-set(reference.index)),
        prior_input_reference_exclusion=['302132'])
    records = [read_receipt(args.v2/f'{code}.json.gz') for code in codes]
    phase_statistics = {}
    for phase in ('visible_transform','policy_construction','event_conversion','baseline_load','engine','depth'):
        values = np.array([record['phases'][phase] for record in records],float)
        phase_statistics[phase] = dict(median=float(np.median(values)),p99=float(np.quantile(values,.99)),
            maximum=float(values.max()),maximum_code=codes[int(np.argmax(values))],sum=float(values.sum()),
            unit='stock_phase_wall_seconds; sums include concurrent stocks and are not CPU seconds')
    by_code = {record['code']:record for record in records}
    sample_v1 = [read_receipt(args.v1/f'{code}.json.gz') for code in sample_codes]
    sample_v2 = [by_code[code] for code in sample_codes]
    if any(record['status'] != 'complete' for record in records+sample_v1):
        raise ValueError('包含未完成股票')
    recovery = recovery_summary(sample_codes,columns,reference,sample_v1,sample_v2)
    write_csv(args.output/'recovery50.csv',recovery)
    write_csv(args.output/'differences-v2.csv',full['differences'])
    truth_members = full['truth']['members']
    if len(truth_members) != 59:
        raise ValueError('需要57成员和dm09/dm10的真值证据')
    candidate_counts, public_scores = {}, {}
    visible_totals, label_counts = Counter(), Counter()
    for record in records:
        for member, counts in record['counts'].items():
            candidate_counts.setdefault(member,Counter()).update(counts)
        for member, counts in record['member_public_statistics']['members'].items():
            public_scores.setdefault(member,Counter()).update(counts)
        diagnostics = record.get('visible_diagnostics',{})
        visible_totals.update({key:value for key,value in diagnostics.items() if isinstance(value,int)})
        label_counts.update(diagnostics.get('counts',{}))
    member_rows = []
    for member, truth in truth_members.items():
        condition, qualification = truth['condition_counts'],truth['qualification']
        member_rows.append(dict(member=member, **{name:int(condition.get(name,0)) for name in ('TRUE','FALSE','UNKNOWN')},
            unknown_fraction=truth['unknown_fraction'], contradictions=truth['contradictions'],
            **{'qualification_'+name:int(qualification.get(name,0)) for name in ('TRUE','FALSE','UNKNOWN')},
            qualification_unknown_fraction=qualification.get('UNKNOWN',0)/sum(qualification.values()) if sum(qualification.values()) else None,
            **public_scores.get(member,{})))
    write_csv(args.output/'members59.csv',member_rows)
    write_csv(args.output/'runtime-candidate-counts57.csv',[dict(member=member,**counts) for member,counts in candidate_counts.items()])
    attribution = {}
    for name, directory in (('depth',args.depth_attribution),('g1',args.g1_attribution)):
        if directory is not None:
            result = load_complete(directory,name)
            expected_codes = codes if name == 'depth' else sample_codes
            if set(result['identity']['codes']) != set(expected_codes):
                raise ValueError('来源拆分股票范围不同：'+name)
            attribution[name] = dict(stock_days=result['stock_days'],identity=result['identity'])
            if name == 'depth':
                old_g0 = read_receipt(ROOT/'reports/2026-10/2026-10-16-sse-visible-factor-evidence/G0-difference.json.gz')
                if (old_g0['status'] != 'passed' or old_g0['sources'] != full['identity']['sources']
                        or old_g0['parameters']['sha256'] != full['identity']['parameters_sha256']):
                    raise ValueError('深度来源与既有G0认证输入不同')
                old_by_code = {record['code']:dict(zip(old_g0['columns'],record['values'])) for record in old_g0['records']}
                shared = list(result['columns'])
                source_positions = [result['columns'].index(column) for column in shared]
                for code in codes:
                    source = read_receipt(directory/f'{code}.json.gz')
                    if source['identity_sha256'] != result['identity_sha256']:
                        raise ValueError('深度来源股票身份不同：'+code)
                    accepted = {**old_by_code[code],**dict(zip(columns,by_code[code]['values']))}
                    left = np.asarray([accepted[column] for column in shared],dtype='<f8')
                    right = np.asarray(source['values']['v2'],dtype='<f8')[source_positions].copy()
                    left[np.isnan(left)] = np.nan
                    right[np.isnan(right)] = np.nan
                    if not np.array_equal(left.view(np.uint64),right.view(np.uint64)):
                        raise ValueError('深度来源终值与270列验收不同：'+code)
                g0_path = ROOT/'reports/2026-10/2026-10-16-sse-visible-factor-evidence/G0-difference.json.gz'
                attribution[name]['final_v2_bitwise_consistency'] = dict(status='passed',columns=shared,stock_days=len(codes),
                    g0_reference=dict(path=str(g0_path),sha256=hashlib.sha256(g0_path.read_bytes()).hexdigest()))
            write_csv(args.output/f'attribution-{name}.csv',result['attribution'])
    definitions_path = ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv'
    with definitions_path.open(encoding='utf-8-sig',newline='') as stream:
        definitions = {row['column']:row for row in csv.DictReader(stream)}
    template = ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv'
    with template.open(encoding='utf-8-sig',newline='') as stream:
        table = list(csv.DictReader(stream))
    full_differences = {row['column']:row for row in full['differences']}
    first_differences = {row['column']:row for row in first['differences']}
    recovery_by_column = {row['column']:row for row in recovery}
    timing = [read_receipt(path) for path in args.timing]
    estimates = {str(row['workers']):row['single_version_estimated_seconds']['2'] for row in timing}
    evidence = '2026-10-17-sse-g1-overnight-evidence'
    for row in table:
        if row['column'] not in definitions:
            for key in ('v1_szse_maximum_code','v2_szse_maximum_code'):
                if row[key]:
                    row[key] = str(int(float(row[key]))).zfill(6)
            if row['bank'] == 'depth_match' and 'depth' in attribution:
                if row['P_group'] == 'G0':
                    row['implementation_status'] = '沿用v3已验收G0实现；本轮补充单日深度来源拆分'
                row['evidence'] += ';'+evidence+'/attribution-depth.csv'
            continue
        column = row['column']
        definition = definitions[column]
        if hashlib.sha256(definition['definition_json'].encode()).hexdigest() != definition['definition_sha256']:
            raise ValueError('v2定义SHA不同：'+column)
        if row['v2_definition_sha256'] != definition['definition_sha256']:
            raise ValueError('v4与v2定义SHA不同：'+column)
        member = column.split('__')[0] if row['family'] == 'base_scorer_projection' else row['logical_factor'] if row['bank'] == 'depth_match' else None
        selected = [member] if member else list(candidate_counts)
        combined = Counter()
        for name in selected:
            combined.update(truth_members[name]['condition_counts'])
        total = sum(combined.values())
        row.update(implementation_status='已实现并完成270列验收；未启用沪市生产',
            validation_status='57成员及270列冻结退化、50股扰动逐位通过；逐成员真值矛盾0',
            three_valued_counts_status='股票日汇总已验收；详见members59.csv及完整分支收据',
            three_valued_true=combined['TRUE'],three_valued_false=combined['FALSE'],three_valued_unknown=combined['UNKNOWN'],
            three_valued_unknown_fraction=combined['UNKNOWN']/total if total else None,
            three_valued_count_unit='成员条件计数（上下层可重复），非正分订单数或候选数',
            three_valued_count_scope=member if member else 'union57全域审计汇总，非本列独立计数',
            member_truth_conflicts=sum(truth_members[name]['contradictions'] for name in selected),
            difference_status=f'v1为认证50股；v2为{len(codes)}股单日；定义差只记录，不作沪市准入门槛',
            recovered_fraction=recovery_by_column[column]['recovered_fraction'],
            recovered_fraction_definition='同一50股：1-sum(e_v2)/sum(e_v1)，e=abs(visible-native)/max(abs(native),G0_scale)；v1误差和为0则空',
            recovered_comparison_scope='v1→v2同时包含纯成交参与与A连续可成交性变化，不能解释为纯成交单独因果效应',
            evidence=';'.join([evidence+'/delivery-summary.json.gz',evidence+'/differences-v2.csv',evidence+'/recovery50.csv',evidence+'/members59.csv',evidence+'/f63-audit-degen.json.gz',evidence+'/'+args.perturbation.name+'/complete.json.gz',evidence+'/'+args.v2.name+'/complete.json.gz']+[evidence+'/attribution-'+name+'.csv' for name in attribution]),
            degeneracy_bitwise_status='passed_bitwise_57_members_and_270_columns',perturbation_50_status='passed_bitwise_270_columns_50_stocks',
            full_day_timing_status='passed_measured_full_v2' if full['identity']['universe'] == 'full' and full['wall_seconds'] <= 3600 else 'authorized_fallback',
            full_day_v2_actual_wall_seconds=full['wall_seconds'],full_day_v2_actual_compute_seconds=full['compute_seconds'],
            full_day_v2_stock_cpu_seconds=full['cpu_seconds'],
            full_day_timing_v2_estimates_seconds=json.dumps(estimates,sort_keys=True),
            full_day_timing_completed_strata_partial_seconds='',full_day_timing_v2_only_partial_seconds='')
        for version, difference in (('v1',first_differences[column]),('v2',full_differences[column])):
            row[f'{version}_szse_paired_finite_stock_days'] = difference['paired_finite']
            for suffix, field in (('affected_stock_day_fraction','affected_fraction'),('p99','p99'),('maximum','maximum'),('maximum_code','maximum_code'),('missing_changes','missing_changes'),('scale','scale'),('scale_rule','scale_rule'),('difference_stock_days','observations')):
                row[f'{version}_szse_{suffix}'] = difference[field]
        if full_differences[column]['paired_finite'] == 0:
            row['difference_status'] += '；无有限原值配对，p99和最大值留空，仅报告缺失状态变化'
    if len([row for row in table if row['column'] in definitions]) != 270:
        raise ValueError('v4活跃G1列数不同')
    write_csv(args.output/'factor-decisions-v4.csv',table)
    panels = []
    member_names = sorted(truth_members)
    count_fields = ['condition_TRUE','condition_FALSE','condition_UNKNOWN','qualification_TRUE','qualification_FALSE','qualification_UNKNOWN',
                    'contradictions','pure_positive_orders','pure_observable_orders','pure_score_sum','published_positive_orders',
                    'candidate_TRUE','candidate_FALSE','candidate_UNKNOWN','candidate_requires_A_excluded']
    for offset in range(0,len(records),400):
        chunk = records[offset:offset+400]
        factors = dict(schema='visible-g1-stock-day-values-v2',columns=columns,
            records=[[record['code'],*record['values']] for record in chunk],identity_sha256=full['identity_sha256'])
        counts = []
        for record in chunk:
            members = []
            for name in member_names:
                truth = record['truth']['members'][name]
                public = record['member_public_statistics']['members'].get(name,{})
                candidate = record['counts'].get(name,{})
                members.append([*[truth['condition_counts'].get(key,0) for key in ('TRUE','FALSE','UNKNOWN')],
                    *[truth['qualification'].get(key,0) for key in ('TRUE','FALSE','UNKNOWN')],truth['contradictions'],
                    *[public.get(key) for key in ('pure_positive_orders','pure_observable_orders','pure_score_sum','published_positive_orders')],
                    *[candidate.get(key) for key in ('TRUE','FALSE','UNKNOWN','requires_A_excluded')]])
            counts.append(dict(code=record['code'],members=members,public_quality=record['truth']['public_quality'],
                pure_orders=record['truth']['pure_orders'],pure_orders_on_axis=record['member_public_statistics']['pure_orders_on_axis']))
        for kind,payload in (('factor-panel',factors),('member-counts',dict(schema='visible-g1-stock-day-member-counts-v2',
            members=member_names,fields=count_fields,records=counts,identity_sha256=full['identity_sha256']))):
            path = args.output/f'v2-{kind}-{offset//400:02d}.json.gz'
            save_receipt(path,payload)
            panels.append(dict(path=path.name,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),stock_days=len(chunk),kind=kind))
    result = dict(status='passed',date='2026-06-30',column_count=270,stock_days=len(codes),v1_stock_days=50,
        perturbation_stock_days=50,truth=full['truth'],visible_totals=dict(visible_totals),visible_label_counts=dict(label_counts),
        recovery=recovery,attribution=attribution,timing_estimates_seconds=estimates,panels=panels,
        v2_identity=full['identity'],v1_identity=first['identity'],reference_sources=reference_sources,universe=universe,
        phase_statistics=phase_statistics,code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        recovery_interpretation='v1与v2混合纯成交参与及有A订单二值/连续marketability两项变化；纯成交正分股票日汇总另见members59.csv',
        new_queries=0,persisted_detail_rows=0)
    save_receipt(args.output/'delivery-summary.json.gz',result)
    print(json.dumps({key:result[key] for key in ('status','column_count','stock_days','v1_stock_days')}),flush=True)


if __name__ == '__main__':
    main()
