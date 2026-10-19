"""用配对秩相关、窗口诊断和原来源拆分生成v5建议；不修改注册定义。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd

from analyze_visible_factor_ranks import DAY, load_values
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt
from summarize_visible_g1_acceptance import write_csv
from algobench.audits.server_inputs import ROOT, sha
from algobench.sse_visible_definitions import visible_union_inventory

FAITHFUL='可见口径忠实版本'
DECIDE='需用户裁定'
NEW='沪市新因子'
STATES={'f87':'z02','f88':'z03','f89':'z04','f90':'z05','f135':'z05b','f92':'z07','f93':'z08','f94':'z09','f95':'z10','f96':'z11'}


def state_flag(variant,token,*,published=False):
    flags=variant['published_observed'] if published else variant['observed']
    return next(v for k,v in flags.items() if k.partition('_')[0]==token)


def recommendation(row, *, explained=True):
    if row['paired_stocks']<100 or not np.isfinite(row['rho']) or row['constant_cross_section']:
        return DECIDE
    if row['rho']<.90:return NEW
    missing=row['original_missing_to_finite']+row['finite_to_missing']
    if row['rho']<.95 or not explained or missing/max(row['observations'],1)>=.01:return DECIDE
    return FAITHFUL


def repair_projection(diagnostic,base):
    columns=[c for c in base if c.startswith('f92_')]
    if len(columns)!=2:raise ValueError('窗口价格修复必须覆盖f92双方向两列')
    by_code={r['code']:r for r in diagnostic['records']}
    if set(by_code)!=set(base.index):raise ValueError('窗口重算股票范围不同')
    records=[]
    for code in base.index:
        result=[]
        variant=by_code[code]['variants']['v2']
        for column in columns:
            side=column.split('__side_')[1].split('__')[0]
            attention=next(c for c in base if c.startswith('f54_') and '__side_'+side+'__' in c)
            token='z07_'
            state=next(k for k in variant['published_state_values'] if k.startswith(token))
            result.append(float(base.at[code,attention])*float(variant['published_state_values'][state])
                if variant['published_observed'][state] else None)
        records.append([code,*result])
    return columns,records


def window_summary(full):
    output={}
    for name in ('original','pure_no_rest','v2'):
        variants=[r['variants'][name] for r in full['records']]
        output[name]=dict(stock_days=len(variants),crossed_stock_days=sum(v['quotes']['crossed_quotes']>0 for v in variants),
            crossed_trade_quotes=sum(v['quotes']['crossed_trade_quotes'] for v in variants),
            observed_by_state={state:sum(v['observed'][state] for v in variants) for state in variants[0]['observed']},
            missing_without_crossed_quotes_by_state={state:sum(not v['observed'][state] and v['quotes']['crossed_quotes']==0 for v in variants) for state in variants[0]['observed']},
            actual_trade_observed_by_state={state:sum(v['actual_trade_price_counterfactual']['observed'][state] for v in variants) for state in variants[0]['observed']})
    transitions=[]
    for token in STATES.values():
        recovered=sum(not state_flag(r['variants']['original'],token) and state_flag(r['variants']['v2'],token,published=True) for r in full['records'])
        isolated=sum(not state_flag(r['variants']['original'],token) and state_flag(r['variants']['pure_no_rest'],token) and state_flag(r['variants']['v2'],token,published=True) for r in full['records'])
        transitions.append(dict(state=token,missing_to_finite=recovered,pure_no_rest_support=isolated))
    return dict(status='passed',date=DAY,variants=output,transitions=transitions)


def missing_explanation(rank,full,detail=None):
    token=rank['column'].partition('_')[0]
    changes=int(rank['original_missing_to_finite']+rank['finite_to_missing'])
    if not changes:
        detail='当日缺失状态不变'
        if token=='f92':detail+='；保存v2的6股/方向丢值由成交腿M/0价格触发，已按实际T价格和方向修复'
        return dict(explained=True,text=detail,state_transition_support=0,pure_no_rest_support=0)
    if token=='f132':
        if detail is None:raise ValueError('f132需要被动覆盖门的单条件诊断')
        before=detail['variants']['original']['purpose']
        after=detail['variants']['v2']['purpose']
        counter=detail['passive_coverage_counterfactual']
        text=(f"joint_recovery/Nv跨过0.8，两方向共用门；000620原{before['joint_observed']}/{before['base_orders']}，"
            f"新{after['joint_observed']}/{after['base_orders']}；保留新其他门但恢复旧被动可观测集合时为"
            f"{counter['new_joint_with_original_passive']}/{counter['new_denominator']}。无A被动贡献已知为零的覆盖变化见f132-detail；不归为union新增。")
        return dict(explained=True,text=text,state_transition_support=changes,pure_no_rest_support=None)
    states=[STATES[token]] if token in STATES else ['z10','z11','z12'] if token in ('f129','f130') else None
    if states is None:return dict(explained=False,text='需补充本列缺失路径证据',state_transition_support=0,pure_no_rest_support=None)
    supported,pure=0,0
    for r in full['records']:
        variants=r['variants']
        old=all(state_flag(variants['original'],s) for s in states)
        new=all(state_flag(variants['v2'],s,published=True) for s in states)
        isolated=all(state_flag(variants['pure_no_rest'],s) for s in states)
        supported+=old!=new
        pure+=not old and new and isolated
    explained=supported==changes
    gate='有效相邻实际T成交对≥10；保存v2的M/0丢值已修复' if token=='f92' else '价差有效时间≥80%' if token=='f96' else '32+4变化完整窗口覆盖≥80%且至少30窗' if token=='f94' else '可观测冲击成交≥10且占成交≥80%' if token=='f95' else 'z10/z11/z12三个状态均可观测' if token in ('f129','f130') else '1秒相邻路径覆盖≥80%；峰度另需≥30变化和非零方差'
    return dict(explained=explained,text=f'{gate}；窗口门变化解释{supported}/{changes}个股票日，单独禁止纯成交单入簿可解释其中{pure}个；原单的提交前态与成交前态分开核对',state_transition_support=supported,pure_no_rest_support=pure)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--diagnostics',type=Path,required=True)
    p.add_argument('--ranks',type=Path)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--repair-only',action='store_true')
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':p.error('只允许wenjie运行')
    full=read_receipt(args.diagnostics)
    if full['status']!='passed' or full['mode']!='full' or full['stock_days']!=2887 or full['date']!=DAY:raise ValueError('需要完整单日窗口诊断')
    args.output.mkdir(parents=True,exist_ok=True)
    base,reference,identity=load_values()
    for field in ('sources','parameters_sha256','price_reference_sha256','runtime_cache_sha256','packages'):
        if full['identity'][field]!=identity['source_identity'][field]:raise ValueError('窗口诊断与保存分片输入不同：'+field)
    if args.repair_only:
        columns,records=repair_projection(full,base)
        summary=window_summary(full)
        save_receipt(args.output/'window-diagnostic-summary.json.gz',summary)
        payload=dict(status='passed',date=DAY,codes=list(base.index),columns=columns,records=records,
            diagnostics=dict(path=str(args.diagnostics),sha256=sha(args.diagnostics)),
            identity=identity,code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            projection='正式归约的状态×同方向U_v/Nv；复用保存f54，不重新评分成员',persisted_detail_rows=0)
        repair_path=args.output/'window-repairs.json.gz'
        if repair_path.exists():
            prior=read_receipt(repair_path)
            if any(prior[key]!=payload[key] for key in ('date','codes','columns','records','diagnostics','identity')):
                raise ValueError('已发布窗口重算结果身份不同，不能覆盖')
        else:save_receipt(repair_path,payload)
        print(json.dumps(dict(status='passed',recomputed_columns=columns,stocks=len(records),window_summary=summary),ensure_ascii=False))
        return
    if args.ranks is None:p.error('v5需要最终秩相关CSV')
    validation_path=args.output/'window-repair-validation.json.gz'
    validation=read_receipt(validation_path)
    if (validation['status']!='passed' or validation['stocks']!=50
            or validation['unchanged_columns']!=268 or not validation['lightweight_repair_matches_complete_engine']):
        raise ValueError('窗口两列修复尚未通过50股完整引擎逐位核对')
    sample_detail=read_receipt(args.output/'f132-detail.json.gz')
    if sample_detail['status']!='passed' or sample_detail['stock_days']!=1 or sample_detail['records'][0]['code']!='000620':
        raise ValueError('f132单条件诊断范围不同')
    ranks=pd.read_csv(args.ranks).set_index('column')
    v4=pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv',keep_default_na=False)
    source_tables={name:pd.read_csv(ROOT/f'reports/2026-10/2026-10-17-sse-g1-overnight-evidence/attribution-{name}.csv') for name in ('g1','depth')}
    rows=[]
    explanations=[]
    for row in v4.to_dict('records'):
        if row['column'] not in ranks.index:
            row.update(recommended_class='停用：沿用v4',rho_2026_06_30='',minimum_rho='',rho_2024_07_08='',rho_2025_06_30='')
            rows.append(row);continue
        rank=ranks.loc[row['column']].to_dict();rank['column']=row['column']
        explanation=missing_explanation(rank,full,sample_detail['records'][0])
        grade=recommendation(rank,explained=explanation['explained'])
        row.update(rho_2026_06_30=rank['rho'] if np.isfinite(rank['rho']) else None,
            rho_2024_07_08=None,rho_2025_06_30=None,minimum_rho=rank['rho'] if np.isfinite(rank['rho']) else None,
            paired_stocks_2026_06_30=rank['paired_stocks'],rank_band=rank['rank_band'],
            both_zero_fraction=rank['both_zero_fraction'],equal_value_fraction=rank['equal_value_fraction'],
            current_affected_fraction=rank['affected_fraction'],current_relative_median=rank['median'],current_relative_p99=rank['p99'],
            current_missing_to_finite=rank['original_missing_to_finite'],current_finite_to_missing=rank['finite_to_missing'],
            recommended_class=grade,missing_changes_explained=explanation['explained'],missing_change_explanation=explanation['text'],
            evidence_v5='2026-10-17-visible-g1-ranks-evidence/rank-correlations-final.csv;2026-10-17-visible-g1-ranks-evidence/missing-full.json.gz;2026-10-17-visible-g1-ranks-evidence/missing-sample.json.gz;2026-10-17-visible-g1-ranks-evidence/f132-detail.json.gz;2026-10-17-visible-g1-ranks-evidence/additional-days.json.gz',
            validation_v5='2026-10-17-visible-g1-ranks-evidence/window-repair-validation.json.gz；57成员/其余268列保持不变，两列与完整引擎一致；270列扰动通过',
            minimum_rho_scope='仅2026-06-30；另两日无认证三表，跳过',
            grading_policy='ρ>=.95且无未解释缺失变化；缺失变化>=当日股票数1%视为较大；n<100或常数截面交用户裁定')
        sources=source_tables['depth'] if row['bank']=='depth_match' else source_tables['g1']
        chosen=sources.loc[sources.column.eq(row['column'])]
        row['source_attribution_summary']=json.dumps(chosen[['source','affected_fraction','p99','finite','stocks']].replace({np.nan:None}).to_dict('records'),ensure_ascii=False)
        row['source_attribution_scope']='保存v2的50股八组合；f92的成交价格修复另见当前诊断，原分解不冒充修复后重算' if row['column'].startswith('f92_') else ('深度全市场2887股八组合' if row['bank']=='depth_match' else 'G1为认证50股八组合；G0沿用既有单日结果')
        rows.append(row)
        if rank['original_missing_to_finite']+rank['finite_to_missing'] or row['column'].startswith('f92_'):
            explanations.append(dict(column=row['column'],**explanation))
    rows=[{k:None if isinstance(v,float) and not np.isfinite(v) else v for k,v in row.items()} for row in rows]
    write_csv(args.output/'factor-decisions-v5.csv',rows)
    write_csv(args.output/'missingness-explanations.csv',explanations)
    by_column={r['column']:r for r in rows}
    members=[]
    union=[]
    for family,inventory in visible_union_inventory().items():
        for member in inventory['G1_visible']:
            projections=[r for r in rows if r['column'].startswith(member+'__')]
            if len(projections)!=2:raise ValueError('成员必须有买卖两列：'+member)
            grades={r['recommended_class'] for r in projections}
            grade=NEW if NEW in grades else DECIDE if DECIDE in grades else FAITHFUL
            rho=[r['minimum_rho'] for r in projections if r['minimum_rho'] is not None]
            entry=dict(member=member,family=family,recommended_class=grade,
                minimum_rho=min(rho) if len(rho)==2 else None,
                rho_buy=next(r['minimum_rho'] for r in projections if r['direction']=='buy'),
                rho_sell=next(r['minimum_rho'] for r in projections if r['direction']=='sell'),
                faithful=grade==FAITHFUL)
            members.append(entry)
            if entry['faithful']:union.append(dict(member=member,family=family,source_group='G1'))
        for member in inventory['G0_retained']:
            projections=[r for r in rows if r['column'].startswith(member+'__')]
            if len(projections)!=2 or any(r['recommended_class']!=FAITHFUL for r in projections):raise ValueError('G0成员未通过忠实门')
            union.append(dict(member=member,family=family,source_group='G0'))
    if len(members)!=57:raise ValueError('G1成员数不同')
    write_csv(args.output/'union-members57.csv',members)
    write_csv(args.output/'faithful-union-candidate.csv',union)
    summary=dict(status='passed',date=DAY,columns=len(rows),ranked_columns=len(ranks),G1_columns=270,G0_columns=80,
        grades={g:dict(Counter(r['recommended_class'] for r in rows if r['P_group']==g and r['column'] in ranks.index)) for g in ('G0','G1')},
        members57=dict(Counter(r['recommended_class'] for r in members)),
        faithful_members_by_family=dict(Counter(r['family'] for r in members if r['faithful'])),
        candidate_union_by_family=dict(Counter(r['family'] for r in union)),
        candidate_union_members=len(union),candidate_union_families=len({r['family'] for r in union}),
        unexplained_missing_columns=[r['column'] for r in explanations if not r['explained']],
        registration_definitions_modified=False,candidate_union_implemented=False,
        v4_sha256=sha(ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv'),ranks_sha256=sha(args.ranks),
        repair_validation_sha256=sha(validation_path),
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    save_receipt(args.output/'v5-summary.json.gz',summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
