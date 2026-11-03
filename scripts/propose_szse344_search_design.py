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
    if record.get('setup_cpu_seconds') is not None and record.get('fit_cpu_seconds') is not None:
        setup=min(cpu,record['setup_cpu_seconds']);fit=min(cpu,record['fit_cpu_seconds'])
        initialization=min(setup,sum(r.get('initialization_cpu_seconds',0) for r in record['path_timings']))
        input_cpu=setup-initialization;serialization=cpu-fit
        native=min(max(0,fit-setup),advance_cpu);evaluation=max(0,fit-setup-native)
        fixed=setup+serialization;variable=native+evaluation
        basis='measured_setup_advance_and_evaluation_cpu'
    else:
        variable=min(cpu,max(advance_cpu,cpu-fixed_proxy));fixed=cpu-variable
        input_cpu=serialization=evaluation=0.;initialization=fixed;native=variable
        basis='phase_wall_proxy_with_measured_thread_cpu_floor'
    cap=tree['max_boost_round']*tree['learning_rate']
    stop=record['result']['stopped_iteration']*tree['learning_rate'] if completed else cap
    return dict(fixed_cpu=fixed,cpu_per_progress=variable/observed,input_cpu=input_cpu,
        initialization_cpu=initialization,serialization_cpu=serialization,
        native_cpu_per_progress=native/observed,evaluation_cpu_per_progress=evaluation/observed,
        observed_progress=observed,stop_progress=stop,ceiling_progress=cap,
        checkpoint_progress_step=math.ceil(1/tree['learning_rate'])*tree['learning_rate'],censored=not completed,
        fixed_cpu_basis=basis)


def profile_cpu(profile,progress):
    return profile['fixed_cpu']+profile['cpu_per_progress']*max(0,progress)


def scale_profile(profile,*,training,validation,folds):
    result=dict(profile)
    result.update(initialization_cpu=profile['initialization_cpu']*training,
        serialization_cpu=profile['serialization_cpu']*folds,
        native_cpu_per_progress=profile['native_cpu_per_progress']*training,
        evaluation_cpu_per_progress=profile['evaluation_cpu_per_progress']*validation)
    result['fixed_cpu']=result['input_cpu']+result['initialization_cpu']+result['serialization_cpu']
    result['cpu_per_progress']=result['native_cpu_per_progress']+result['evaluation_cpu_per_progress']
    return result


def halving_work(profiles,*,checkpoints=(5.,10.,20.),ceiling=False,slow_survivors=False):
    """每方法的树集合逐次向上取半；未知幸存者给均匀与偏慢情景。"""
    if len(profiles)<1 or tuple(checkpoints)!=tuple(sorted(set(checkpoints))):
        raise ContractError('树集合或减半检查点无效')
    total=sum(p['fixed_cpu'] for p in profiles);count=len(profiles);previous=0.;stages=[]
    for end in (*checkpoints,None):
        work=[]
        for p in profiles:
            stop=p['ceiling_progress'] if ceiling else p['stop_progress']
            step=p.get('checkpoint_progress_step',1.)
            lower=min(stop,math.ceil(previous/step-1e-12)*step)
            upper=stop if end is None else min(stop,math.ceil(end/step-1e-12)*step)
            work.append(p['cpu_per_progress']*max(0,upper-lower))
        amount=sum(sorted(work,reverse=True)[:count]) if slow_survivors else sum(work)*count/len(profiles)
        total+=amount;stages.append(dict(start=previous,end=end,tree_count=count,cpu_seconds=amount))
        if end is not None:previous=end;count=math.ceil(count/2)
    return dict(cpu_seconds=total,stages=stages)


def run(summary,audit,*,stop_fraction=None,effective_cores=8.):
    if not 0<effective_cores<=16 or stop_fraction is not None and not 0<stop_fraction<=1:
        raise ContractError('停止比例与有效核必须在实测可用范围')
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
    if stop_fraction is not None:
        profiles={name:dict(p,stop_progress=p['ceiling_progress']*stop_fraction) for name,p in profiles.items()}
    validation_rows=measurements['reg-full-close'].get('validation_rows_by_day',{})
    def validation_exposure(horizon,indices):
        return sum(validation_rows.get(str(d),counts[(str(d),horizon)]) for i in indices for d in folds[i].validation_dates)
    def source_training(record):
        sample=record['case'];dimensions=record.get('path_dimensions')
        if dimensions:return sum(r['training_rows'] for r in dimensions[::len(sample['method_ids'])])
        return exposure(methods[sample['method_ids'][0]],sample['horizon'],sample['fold_indices'])
    def scaled(name,method,horizon,indices,*,progress=None):
        record=measurements[name];sample=record['case'];p=profiles[name]
        normalized=scale_profile(p,training=exposure(method,horizon,indices)/source_training(record),
            validation=validation_exposure(horizon,indices)/validation_exposure(sample['horizon'],sample['fold_indices']),
            folds=len(indices)/len(sample['fold_indices']))
        return profile_cpu(normalized,p['stop_progress'] if progress is None else progress)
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
        normalized=scale_profile(p,training=exposure(r1,'close',range(15))/source_training(record),
            validation=validation_exposure('close',range(15))/validation_exposure('close',sample['fold_indices']),
            folds=15/len(sample['fold_indices']))
        stage2_profiles.append(dict(normalized,tree_id=sample['tree_id']))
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
    m10_exposure=exposure(r1,'m10',range(15))/exposure(r1,'close',range(15))
    def refit_cpu(profile,*,ceiling=False):
        # 来源周期固定方法和树；10分钟重新拟合沿用原M10停止规则。
        stop_ratio=profiles['reg-five-m10']['stop_progress']/profiles['reg-five-close']['stop_progress']
        progress=profile['ceiling_progress'] if ceiling else min(profile['ceiling_progress'],profile['stop_progress']*stop_ratio)
        ratio=(profile_cpu(profiles['reg-five-m10'],progress)/exposure(r1,'m10',FIVE))/(
            profile_cpu(profiles['reg-five-close'],progress)/exposure(r1,'close',FIVE))
        return profile_cpu(profile,progress)*ratio*m10_exposure
    m10_refit_mean=statistics.mean(refit_cpu(p) for p in stage2_profiles)
    m10_refit_slow=max(refit_cpu(p,ceiling=True) for p in stage2_profiles)
    def option(name,quota,*,m10_search=False,halving=(5.,10.,15.,20.)):
        hs=('morning','close','m10') if m10_search else ('morning','close')
        first=sum(stage1[h] for h in hs)
        schedule=halving_work(stage2_profiles,checkpoints=halving)
        slow_schedule=halving_work(stage2_profiles,checkpoints=halving,ceiling=True,slow_survivors=True)
        survivors=schedule['stages'][-1]['tree_count']
        second=sum(schedule['cpu_seconds']*statistics.mean(method_factors[h])*horizon_factor[h]*quota for h in ('morning','close'))
        second_stress=sum(slow_schedule['cpu_seconds']*max(method_factors[h])*horizon_factor[h]*quota for h in ('morning','close'))
        # 对末端幸存配置补算；M10只在该固定配置内停止，不筛选方法或树。
        supplement_cpu=0 if m10_search else 2*m10_refit_mean*survivors*quota*statistics.mean(method_factors['m10'])
        supplement_stress_cpu=0 if m10_search else 2*m10_refit_slow*survivors*quota*max(method_factors['m10'])
        cold_reload_stress=0 if m10_search else supplemental_seconds*(2*quota*survivors*4)
        reserve=3600.;point=(first+second+supplement_cpu)/effective_cores+reserve
        return dict(id=name,levers=['L2','L3','L4'] if m10_search else ['L1','L2','L3','L4'],
            first_stage_k=1,first_stage_tree_ids=[FAST],first_stage_horizons=list(hs),
            first_stage_methods=105,first_stage_folds=list(FIVE),second_stage_regression_slots_per_horizon=quota,
            second_stage_ranking_slots_per_horizon=0,second_stage_tree_ids=selected,second_stage_folds=list(range(15)),
            halving_progress=list(halving),halving_tree_counts=[r['tree_count'] for r in schedule['stages']],
            halving_rounds={tid:[min(trees[tid]['max_boost_round'],
                math.ceil(v/(math.ceil(1/trees[tid]['learning_rate'])*trees[tid]['learning_rate'])-1e-12)*
                math.ceil(1/trees[tid]['learning_rate'])) for v in halving] for tid in selected},
            first_stage_cpu_seconds=first,second_stage_cpu_seconds=second,
            first_stage_wall_hours=first/effective_cores/3600,second_stage_wall_hours=second/effective_cores/3600,
            m10_policy='first_stage_search' if m10_search else 'refit_selected_method_tree_on_m10_with_original_m10_stopping',
            m10_refit_cpu_seconds=supplement_cpu,m10_supplement_wall_hours=supplement_cpu/effective_cores/3600,
            reserve_hours=1.,total_wall_hours=point/3600,
            stress_hours=(first/4+second_stress/4+supplement_stress_cpu/4+cold_reload_stress+reserve)/3600,
            under_twelve_hours=point<=43200,approved=False)
    options=[option('A',1,halving=(3.,6.,12.,20.)),option('B',1),option('C',2)]
    for item in options:
        slots=item['second_stage_regression_slots_per_horizon']
        per_slot=(item['second_stage_wall_hours']+item['m10_supplement_wall_hours'])/slots
        item['max_regression_slots_per_horizon_in_twelve_hours']=max(0,min(105,
            math.floor((12-item['reserve_hours']-item['first_stage_wall_hours'])/per_slot)))
    counterfactuals=dict(m10_first_stage=option('m10_first_stage',2,m10_search=True))
    # 成对覆盖之外的42树只做成本插值，不声称已经测量。
    axes={'num_leaves':1.,'max_bin':1.,'min_data_in_leaf':.2,'feature_fraction':1.,'bagging_fraction':1.}
    def distance(a,b):return sum(w*math.log(a[k]/b[k])**2 for k,w in axes.items())
    def interpolated(tree,exclude=None):
        nearest=min((p for p in stage2_profiles if p['tree_id']!=exclude),
            key=lambda p:(distance(tree,trees[p['tree_id']]),p['tree_id']))
        base=trees[nearest['tree_id']]
        return dict(nearest,tree_id=tree['tree_id'],
            checkpoint_progress_step=math.ceil(1/tree['learning_rate'])*tree['learning_rate'],
            cpu_per_progress=nearest['cpu_per_progress']*base['learning_rate']/tree['learning_rate'],
            native_cpu_per_progress=nearest['native_cpu_per_progress']*base['learning_rate']/tree['learning_rate'],
            evaluation_cpu_per_progress=nearest['evaluation_cpu_per_progress']*base['learning_rate']/tree['learning_rate'],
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
        contract_hash=summary['contract_hash'],options=options,counterfactuals=counterfactuals,
        effective_cores_input=effective_cores,stop_fraction_input=stop_fraction,
        first_stage_regression_cpu=stage1,first_stage_ranking_cpu=ranks,
        second_stage_r1_twelve=stage2,second_stage_r1_full54=full_stage2,
        full_fold_cost_correction=full_factor,horizon_cost_factors=horizon_factor,
        five_fold_cpu=sum(stage1[h] for h in ('morning','close')),
        full_fold_cpu=sum(stage1[h] for h in ('morning','close'))*
            exposure(r1,'close',range(15))/exposure(r1,'close',FIVE)*full_factor,
        leave_one_tree_out=loo,absolute_relative_error_median=statistics.median(error),absolute_relative_error_max=max(error),
        censored_cases=[n for n,p in profiles.items() if p['censored']],profiles=profiles,
        assumptions=[
            f'点估计按输入的全流程平均{effective_cores:.6f}个有效核；B6完整阶段切换与尾部排空尚未验收',
            'CPU按实测公共准备、模型初始化、原生推进、检查点评价与调度分解；旧样本缺少分项时用墙钟代理，并在profiles中标明',
            '公共读入按单元保留，训练初始化与原生推进按纳入训练行数缩放，评价按验证股票日缩放，序列化按折数缩放；各轮成本随累计学习率进度线性外推',
            ('删失样本按原轮数上限；已完成3折的M10停止不能证明完整15折停止' if stop_fraction is None else
             f'轮数输入为B5b实测停止比例{stop_fraction:.8f}；迁移至第二段不同树、15折及10分钟属于未覆盖假设，须另看原轮数上限情景'),
            'R3在R2和R4间插值；未测日期权重和半衰期复用同族成本；排序行数近似用有效标签数',
            '第二段点估计假设入选方法成本等于105种回归平均，树幸存者成本均匀；压力情景使用最重方法和最慢树、轮数上限及4个有效核',
            '减半位置按累计学习率进度登记，并逐树向上对齐原M10检查点；halving_rounds给出固定实际轮次',
            '收盘以外的第二段树成本按第一段实测周期比例外推；完整54树的42个未测树采用最近参数插值',
            '预留1小时由45分钟交易冻结及15分钟筛选、发布、恢复组成；这是预算预留，未当作完整实测',
            '10分钟补算对来源周期末端幸存的方法和树重新拟合，沿用原M10检查点与停止规则；10分钟指标不参与方法或树的筛选',
            '10分钟重新拟合按正式10分钟训练成本和停止进度相对收盘的比例外推，截到原轮数上限；未计来源配置重复时的去重收益',
            '冷模型载入及预测另作恢复压力诊断，按原轮数上限/样本实际树数放大，不含持久模型下载，不代替10分钟重新拟合成本',
            '留一树误差是有限样本诊断，不是置信区间或确定上界；方案尚未获用户批准'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--measurements',type=Path,required=True);parser.add_argument('--audit',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    report=run(json.loads(args.measurements.read_text(encoding='utf-8-sig')),pd.read_parquet(args.audit))
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__':main()
