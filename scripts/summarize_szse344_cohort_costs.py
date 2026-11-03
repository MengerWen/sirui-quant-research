"""用B5b停止比例和全程有效核修订既有B5成本，不读取模型收益。"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import statistics

import _bootstrap
import pandas as pd
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_runtime import sha256
import propose_szse344_search_design as proposal


def stopping_estimate(rows,ceiling=1000):
    if not rows or len({r['id'] for r in rows})!=len(rows):
        raise ContractError('停止成本单元为空或重复')
    observed=[];lower=[];upper=[]
    for row in rows:
        if row['censored']:
            if row['stopped_iteration'] is not None:raise ContractError('删失单元不能声称共同停止')
            value=row['last_common_completed_iteration']/ceiling
            if not 0<=value<=1:raise ContractError('删失观察轮次越界')
            lower.append(value);upper.append(1.)
        else:
            value=row['stopped_iteration']/ceiling
            if not 0<value<=1:raise ContractError('共同停止轮次越界')
            observed.append(value);lower.append(value);upper.append(value)
    return dict(completed=len(observed),censored=len(rows)-len(observed),
        unstarted=sum(r['censored'] and r.get('path_progress')==[] for r in rows),
        completed_mean=statistics.mean(observed) if observed else None,
        completed_median=statistics.median(observed) if observed else None,
        completed_min=min(observed) if observed else None,completed_max=max(observed) if observed else None,
        lower_mean=statistics.mean(lower),upper_mean=statistics.mean(upper),
        point_fraction=statistics.mean(upper),point_censoring_policy='unfinished_units_use_original_ceiling',
        source_scope='30_structurally_stratified_method_horizon_units_fast_tree_five_folds')


def run(measured,baseline,audit):
    if (measured['input_hash']!=baseline['input_hash'] or measured['contract_hash']!=baseline['contract_hash']
            or len(measured['measurements'])!=30 or measured['model_artifacts_created']!=0):
        raise ContractError('B5b成本覆盖或输入身份不同')
    estimate=stopping_estimate(measured['measurements'])
    resources=measured['resources'];cores=resources['effective_cores']
    point=proposal.run(baseline,audit,stop_fraction=estimate['point_fraction'],effective_cores=cores)
    ceiling=proposal.run(baseline,audit,stop_fraction=1.,effective_cores=cores)
    lower=(proposal.run(baseline,audit,stop_fraction=estimate['lower_mean'],effective_cores=cores)
        if estimate['lower_mean']>0 else None)
    feasible={o['id'] for o in point['options'] if o['under_twelve_hours']}
    suggested=next((name for name in ('C','B','A') if name in feasible),None)
    return dict(schema='szse344-b5b-revised-cost-v1',approved=False,input_hash=measured['input_hash'],
        contract_hash=measured['contract_hash'],stopping=estimate,resources=resources,
        model_rounds=measured['model_rounds'],model_rounds_per_second=measured['model_rounds_per_second'],
        point=point,censoring_lower_scenario=lower,original_round_ceiling_scenario=ceiling,suggested_option=suggested,
        throughput_basis='actual_native_booster_update_calls',natural_drain_observed=estimate['censored']==0,
        scope_limits=[
            '平均停止比例按冻结子集等权估计；仅覆盖结构边际，未覆盖完整210个方法×周期组合',
            '删失低高情景仅来自冻结子集的未完成轮次范围，不是总体置信区间或全期工期上下界',
            '完整原M10内部评价只用于共同停止，未输出选股收益、方法排名或筛选结果',
            '点估计沿用B5算法，只替换停止比例和有效核；未用新样本改写单位CPU、行数缩放、减半检查点或一小时预留',
            '第一段快速树五折的停止比例迁移到第二段不同树、完整十五折和十分钟周期仍未实测；原轮数上限情景单列',
            '有效核包含本次有效队列的读入、填充、推进和结束关闭；启动准入及恢复间隔另计累计历时',
            ('到点结束未观测完整自然排空，其关闭成本不能代替1050模型队列的自然尾部' if estimate['censored'] else
             '样本末端排空可能大于完整1050模型队列的相对排空；未将其比例从点估计中扣除'),
            '未改变B5对最慢方法、幸存树和四个有效核的压力情景；该情景与实测点估计分别报告',
            '建议只依据成本和预登记规模，仍须用户批准后才能运行B6'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--measurement',type=Path,required=True)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--audit',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    report=run(json.loads(args.measurement.read_text(encoding='utf-8-sig')),
        json.loads(args.baseline.read_text(encoding='utf-8-sig')),pd.read_parquet(args.audit))
    report['sources']={name:dict(path=str(getattr(args,name)),sha256=sha256(getattr(args,name)))
        for name in ('measurement','baseline','audit')}
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__':main()
