"""根据正式标签成本样本外推搜索规模；不批准清单或选择研究配置。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import statistics

import _bootstrap
import pandas as pd

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_data import history_policy_from_method,training_dates_for_policy
from algobench.ml.szse344_contract import load_contract
from algobench.ml.szse344_search import tree_catalog
from measure_szse344_search_design import FAST,FIVE,design_catalog


def progress_profile(record,tree):
    """超时样本保留删失状态，剩余训练按原轮数上限外推。"""
    completed=record['status']=='completed'
    if completed:
        observed=record['result']['stopped_iteration']*tree['learning_rate']
    else:
        traces=record.get('path_checkpoints',[])
        rounds=[max(r.get('rounds',0),max((e['iteration'] for e in traces[i]),default=0) if i<len(traces) else 0)
            for i,r in enumerate(record['path_timings'])]
        observed=statistics.median(rounds)*tree['learning_rate']
    cpu=record['cpu_seconds']-record.get('m10_supplement',{}).get('cpu_seconds',0)
    if observed<=0 or cpu<=0:raise ContractError('样本尚无有效训练轨迹')
    fixed_proxy=min(cpu,sum(r.get('assemble',0)+r.get('binning',0) for r in record['path_timings']))
    advance_cpu=sum(e['cpu_seconds'] for path in record.get('path_checkpoints',[]) for e in path)
    variable=min(cpu,max(advance_cpu,cpu-fixed_proxy))
    fixed=cpu-variable
    cap=tree['max_boost_round']*tree['learning_rate']
    stop=record['result']['stopped_iteration']*tree['learning_rate'] if completed else cap
    return dict(fixed_cpu=fixed,cpu_per_progress=(cpu-fixed)/observed,
        observed_progress=observed,stop_progress=stop,ceiling_progress=cap,censored=not completed,
        fixed_cpu_basis='phase_wall_proxy_with_measured_thread_cpu_floor')


def profile_cpu(profile,progress):
    return profile['fixed_cpu']+profile['cpu_per_progress']*max(0,progress)


def halving_work(profiles,*,checkpoints=(5.,10.,20.),ceiling=False,slow_survivors=False):
    """每方法的树集合逐次向上取半；未知幸存者给均匀与偏慢情景。"""
    if len(profiles)<1 or tuple(checkpoints)!=tuple(sorted(set(checkpoints))):
        raise ContractError('树集合或减半检查点无效')
    total=sum(p['fixed_cpu'] for p in profiles);count=len(profiles);previous=0.;stages=[]
    for end in (*checkpoints,None):
        work=[]
        for p in profiles:
            stop=p['ceiling_progress'] if ceiling else p['stop_progress']
            upper=stop if end is None else min(stop,end)
            work.append(p['cpu_per_progress']*max(0,upper-previous))
        amount=sum(sorted(work,reverse=True)[:count]) if slow_survivors else sum(work)*count/len(profiles)
        total+=amount;stages.append(dict(start=previous,end=end,tree_count=count,cpu_seconds=amount))
        if end is not None:previous=end;count=math.ceil(count/2)
    return dict(cpu_seconds=total,stages=stages)


def run(summary,audit):
    contract=load_contract();trees={t['tree_id']:t for t in tree_catalog(contract)}
    methods={m['method_id']:m for m in contract.science.methods.method_candidates()}
    measurements={r['case']['id']:r for r in summary['measurements']}
    if len(measurements)!=len(summary['measurements']):raise ContractError('成本项重复')
    if any(r['input_hash']!=summary['input_hash'] or r['contract_hash']!=summary['contract_hash']
            or r.get('valid_cost_sample') is not True for r in measurements.values()):
        raise ContractError('正式成本来源或有效性不同')
    dates=sorted(audit.date.unique());folds=contract.folds(dates)
    counts={(r.date,r.horizon):int(r.valid) for r in audit.itertuples()}
    def exposure(method,horizon,indices):
        return sum(sum(counts[(str(d),horizon)] for d in training_dates_for_policy(
            f.train_dates,history_policy_from_method(method))) for f in (folds[i] for i in indices))
    profiles={name:progress_profile(r,trees[r['case']['tree_id']]) for name,r in measurements.items()}
    def scaled(name,method,horizon,indices,*,progress=None):
        record=measurements[name];sample=record['case'];p=profiles[name]
        denominator=exposure(methods[sample['method_ids'][0]],sample['horizon'],sample['fold_indices'])
        scale=exposure(method,horizon,indices)/denominator
        return profile_cpu(p,p['stop_progress'] if progress is None else progress)*scale
    r1=methods['R1-a0-full_no_decay']
    r1_cost={h:scaled('reg-five-'+h,r1,h,FIVE) for h in ('close','morning','m10')}
    horizon_factor={h:(r1_cost[h]/exposure(r1,h,FIVE))/(r1_cost['close']/exposure(r1,'close',FIVE))
        for h in r1_cost}
    family={'R1':('reg-five-close',),'R2':('r2-five-weighted',),
        'R3':('r2-five-weighted','r4-five-rolling'),'R4':('r4-five-rolling',),'R5':('r5-five-weighted',)}
    full_factor=scaled('reg-full-close',r1,'close',range(15))/scaled('reg-five-close',r1,'close',range(15))
    def method_cpu(method,horizon,indices):
        if method['family']=='regression':
            return statistics.mean(scaled(n,method,horizon,indices) for n in family[method['target_id']])*horizon_factor[horizon]
        name='rank-five-pair10' if method['target_id'] in ('LONG10','SHORT10') else 'rank-five-long20'
        return scaled(name,method,horizon,indices)*horizon_factor[horizon]/len(measurements[name]['case']['method_ids'])
    regression=[m for m in methods.values() if m['family']=='regression']
    ranking=[m for m in methods.values() if m['family']=='ranking']
    method_factors={h:[method_cpu(m,h,FIVE)/r1_cost[h] for m in regression] for h in r1_cost}
    selected=design_catalog(contract)['tree_ids'];stage2_profiles=[]
    for name,record in measurements.items():
        if not name.startswith('stage2-tree-'):continue
        sample=record['case'];p=profiles[name]
        scale=exposure(r1,'close',range(15))/exposure(r1,'close',sample['fold_indices'])
        stage2_profiles.append(dict(p,tree_id=sample['tree_id'],fixed_cpu=p['fixed_cpu']*scale,
            cpu_per_progress=p['cpu_per_progress']*scale))
    if {p['tree_id'] for p in stage2_profiles}!=set(selected):raise ContractError('12树成本覆盖不完整')
    stage2=halving_work(stage2_profiles)
    stage2_slow=halving_work(stage2_profiles,ceiling=True,slow_survivors=True)
    stage1={h:sum(method_cpu(m,h,FIVE) for m in regression) for h in r1_cost}
    ranks={h:sum(method_cpu(m,h,FIVE) for m in ranking) for h in r1_cost}
    supplement=measurements['reg-five-morning'].get('m10_supplement')
    if not supplement:raise ContractError('尚无10分钟补算评价成本')
    scalable=supplement['model_load_wall_seconds']+supplement['prediction_wall_seconds']
    tree_scale=max(1.,trees[FAST]['max_boost_round']/min(supplement['source_actual_trees']))
    supplemental_seconds=(supplement['wall_seconds']-scalable+scalable*tree_scale)*308/104
    def option(name,quota,*,m10_search=False):
        hs=('morning','close','m10') if m10_search else ('morning','close')
        first=sum(stage1[h] for h in hs)
        second=sum(stage2['cpu_seconds']*statistics.mean(method_factors[h])*horizon_factor[h]*quota for h in ('morning','close'))
        second_stress=sum(stage2_slow['cpu_seconds']*max(method_factors[h])*horizon_factor[h]*quota for h in ('morning','close'))
        # 每周期每方法末端两树、每树最多四个源检查点；不按收益预选。
        supplement_wall=0 if m10_search else supplemental_seconds*(2*quota*2*4)
        reserve=3600.;point=first/8+second/8+supplement_wall+reserve
        return dict(id=name,levers=['L2','L3','L4'] if m10_search else ['L1','L2','L3','L4'],
            first_stage_k=1,first_stage_tree_ids=[FAST],first_stage_horizons=list(hs),
            first_stage_methods=105,first_stage_folds=list(FIVE),second_stage_regression_slots_per_horizon=quota,
            second_stage_ranking_slots_per_horizon=0,second_stage_tree_ids=selected,second_stage_folds=list(range(15)),
            halving_progress=[5,10,20],first_stage_cpu_seconds=first,second_stage_cpu_seconds=second,
            first_stage_wall_hours=first/8/3600,second_stage_wall_hours=second/8/3600,
            m10_supplement_wall_hours=supplement_wall/3600,reserve_hours=1.,total_wall_hours=point/3600,
            stress_hours=(first/4+second_stress/4+supplement_wall+reserve)/3600,
            under_twelve_hours=point<=43200,approved=False)
    options=[option('A',1),option('B',2),option('C',4),option('D',2,m10_search=True)]
    # 成对覆盖之外的42树只做成本插值，不声称已经测量。
    axes={'num_leaves':1.,'max_bin':1.,'min_data_in_leaf':.2,'feature_fraction':1.,'bagging_fraction':1.}
    def distance(a,b):return sum(w*math.log(a[k]/b[k])**2 for k,w in axes.items())
    def interpolated(tree,exclude=None):
        nearest=min((p for p in stage2_profiles if p['tree_id']!=exclude),
            key=lambda p:(distance(tree,trees[p['tree_id']]),p['tree_id']))
        base=trees[nearest['tree_id']]
        return dict(nearest,tree_id=tree['tree_id'],
            cpu_per_progress=nearest['cpu_per_progress']*base['learning_rate']/tree['learning_rate'],
            stop_progress=min(nearest['stop_progress'],tree['learning_rate']*tree['max_boost_round']),
            ceiling_progress=tree['learning_rate']*tree['max_boost_round'])
    loo=[]
    for p in stage2_profiles:
        target=trees[p['tree_id']];estimate=interpolated(target,exclude=p['tree_id'])
        actual=profile_cpu(p,p['observed_progress']);predicted=profile_cpu(estimate,p['observed_progress'])
        loo.append(dict(tree_id=p['tree_id'],actual_cpu=actual,predicted_cpu=predicted,relative_error=predicted/actual-1))
    full_profiles=[next((p for p in stage2_profiles if p['tree_id']==t['tree_id']),None) or interpolated(t) for t in trees.values()]
    full_stage2=halving_work(full_profiles)
    error=[abs(r['relative_error']) for r in loo]
    return dict(schema='szse344-b5-cost-proposal-v1',approved=False,input_hash=summary['input_hash'],
        contract_hash=summary['contract_hash'],options=options,
        first_stage_regression_cpu=stage1,first_stage_ranking_cpu=ranks,
        second_stage_r1_twelve=stage2,second_stage_r1_full54=full_stage2,
        full_fold_cost_correction=full_factor,horizon_cost_factors=horizon_factor,
        five_fold_cpu=sum(stage1[h] for h in ('morning','close')),
        full_fold_cpu=sum(stage1[h] for h in ('morning','close'))*
            exposure(r1,'close',range(15))/exposure(r1,'close',FIVE)*full_factor,
        leave_one_tree_out=loo,absolute_relative_error_median=statistics.median(error),absolute_relative_error_max=max(error),
        censored_cases=[n for n,p in profiles.items() if p['censored']],profiles=profiles,
        assumptions=[
            '点估计按全流程平均8个有效核；B6的16核打包、阶段切换与尾部排空尚未完整验收',
            '初始化CPU以装配、分箱墙钟近似；剩余CPU随累计学习率进度线性外推',
            '删失样本按原轮数上限；已完成3折的M10停止不能证明完整15折停止',
            'R3在R2和R4间插值；未测日期权重和半衰期复用同族成本；排序行数近似用有效标签数',
            '第二段点估计假设入选方法成本等于105种回归平均，树幸存者成本均匀；压力情景使用最重方法和最慢树、轮数上限及4个有效核',
            '收盘以外的第二段树成本按第一段实测周期比例外推；完整54树的42个未测树采用最近参数插值',
            '预留1小时由45分钟交易冻结及15分钟筛选、发布、恢复组成；这是预算预留，未当作完整实测',
            '10分钟补算按每周期每方法末端两树、每树最多四个源检查点估算，实际重复配置可去重',
            '10分钟补算从序列化模型重新载入和预测；模型载入及预测按原轮数上限/样本实际树数放大，不含持久模型下载',
            '留一树误差是有限样本诊断，不是置信区间或确定上界；方案尚未获用户批准'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--measurements',type=Path,required=True);parser.add_argument('--audit',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    report=run(json.loads(args.measurements.read_text(encoding='utf-8-sig')),pd.read_parquet(args.audit))
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__':main()
