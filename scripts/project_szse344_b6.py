"""只用已签收B5、U7、V4、V5离线外推B6；不取数或训练。"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import statistics
import time

import _bootstrap
import pandas as pd
import propose_szse344_search_design as b5
from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_data import history_policy_from_method, training_dates_for_policy
from algobench.ml.szse344_b6 import allocate_stage2, build_design, FAST, FIVE, HORIZONS
from algobench.ml.szse344_contract import load_contract
from algobench.ml.szse344_search import tree_catalog

REPO = Path(__file__).resolve().parents[1]
REPORTS = REPO / 'reports/2026-11'
SOURCES = dict(
    b5=REPORTS/'2026-11-03-model-szse344-b45-evidence/b5-measurements.json',
    old_audit=REPORTS/'2026-11-03-model-szse344-b45-evidence/label-audit.parquet',
    labels=REPORTS/'2026-11-04-model-szse344-labels-v2b-v3-evidence/v3-daily-labels.csv',
    u7=REPORTS/'2026-11-03-model-szse344-u7-evidence/measurement.json',
    v4=REPORTS/'2026-11-04-model-szse344-learning-rates-v4-rerun-evidence/final-acceptance-and-unit-summary.json',
    v5=REPORTS/'2026-11-05-model-szse344-stopping-v5-evidence/replay.json')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


class CostModel:
    def __init__(self, baseline, labels, v4, v5):
        self.contract = load_contract()
        self.design = build_design(self.contract)
        self.trees = {r['tree_id']: r for r in tree_catalog(self.contract)}
        self.trees.update({t['tree_id']: t for t in self.design['first_stage_trees'] + self.design['second_stage_trees']})
        self.methods = {m['method_id']: m for m in self.contract.science.methods.method_candidates()}
        self.records = {r['case']['id']: r for r in baseline['measurements']}
        if len(self.records) != len(baseline['measurements']) or any(
                r['valid_cost_sample'] is not True or r['input_hash'] != baseline['input_hash']
                or r['contract_hash'] != baseline['contract_hash'] for r in self.records.values()):
            raise ContractError('B5 cost identity or validity differs')
        self.profiles = {name:b5.progress_profile(r, self.trees[r['case']['tree_id']])
                         for name,r in self.records.items()}
        self.folds = self.contract.folds(sorted(labels.date.unique()))
        self.counts = {(r.date,r.horizon):int(r.valid) for r in labels.itertuples()}
        self.validation = {(r.date,r.horizon):int(r.stocks-r.missing_reference) for r in labels.itertuples()}
        self.v4 = {r['id']:r for r in v4['unit_summary'] if r['rate'] == .1}
        self.v5 = {r['id']:r for r in v5['candidates'] if r['rate'] == .1 and r['k'] == .5}
        if len(self.v4) != 14 or len(self.v5) != 14 or any(r['censored'] for r in self.v5.values()):
            raise ContractError('V4/V5 learning-rate-0.10 stopping coverage differs')
        self.donors = [n for n in self.records if n.startswith('stage2-tree-')] + ['reg-five-close']
        r1 = 'R1-a0-full_no_decay'
        rates = {h:b5.profile_cpu(self.scaled('reg-five-'+h,r1,h,FIVE),100.) /
                 self.exposure(r1,h,FIVE)[0] for h in (*HORIZONS,'m10')}
        self.horizon_factors = {h:rates[h]/rates['close'] for h in rates}

    @lru_cache(None)
    def exposure(self, method_id, horizon, indices):
        method = self.methods[method_id]
        training = sum(sum(self.counts[str(d),horizon] for d in training_dates_for_policy(
            self.folds[i].train_dates, history_policy_from_method(method))) for i in indices)
        validation = sum(self.validation[str(d),horizon] for i in indices for d in self.folds[i].validation_dates)
        return training, validation

    @lru_cache(None)
    def scaled(self, name, method_id, horizon, indices):
        r, profile = self.records[name], dict(self.profiles[name])
        legs = len(r['case']['method_ids'])
        dimensions = r['path_dimensions'][::legs]
        train, valid = self.exposure(method_id,horizon,indices)
        # B5成对单元按方法均摊；全部折和两条腿的原始成本仍在来源中。
        for key in ('fixed_cpu','cpu_per_progress','input_cpu','initialization_cpu',
                    'serialization_cpu','native_cpu_per_progress','evaluation_cpu_per_progress'):
            profile[key] /= legs
        result = b5.scale_profile(profile,
            training=train/sum(d['training_rows'] for d in dimensions),
            validation=valid/sum(d['validation_rows'] for d in dimensions),
            folds=len(indices)/len(r['case']['fold_indices']))
        rate = self.trees[r['case']['tree_id']]['learning_rate']
        for key in ('cpu_per_progress','native_cpu_per_progress','evaluation_cpu_per_progress'):
            result[key] *= rate/.1
        result.update(ceiling_progress=100., checkpoint_progress_step=1.)
        return result

    def distance(self, left, right):
        return sum(weight*math.log(left[k]/right[k])**2 for k,weight in
                   dict(num_leaves=1.,max_bin=1.,min_data_in_leaf=.2,feature_fraction=1.,bagging_fraction=1.).items())

    def nearest(self, tree):
        return min(self.donors, key=lambda n:(self.distance(tree,self.trees[self.records[n]['case']['tree_id']]),n))

    def stopping_progress(self, method, horizon, tree, scenario):
        if scenario == 'ceiling':
            return 100.
        source_horizon = 'close' if horizon == 'm10' else horizon
        targets = {'R1':['R1'],'R2':['R1','R3'],'R3':['R3'],'R4':['R3','R5'],'R5':['R5']}
        if method['family'] == 'ranking':
            keys = [f'LONG20-S-{source_horizon}-0.1']
            weights = [1.]
        else:
            weight = min(1.,max(0.,math.log(tree['num_leaves']/7)/math.log(63/7)))
            keys = [f'{target}-{kind}-{source_horizon}-0.1'
                    for target in targets[method['target_id']] for kind in ('S','D')]
            weights = [v/len(targets[method['target_id']]) for _ in targets[method['target_id']]
                       for v in (1-weight,weight)]
        field = 'stopped_iteration'
        rows = self.v5 if scenario == 'v5_transfer' else self.v4
        return sum(rows[key][field]*weight for key,weight in zip(keys,weights,strict=True))*.1

    def profile(self, method, horizon, tree, indices, scenario):
        mid = method['method_id']
        if method['family'] == 'regression':
            names = {'R1':['reg-five-close'],'R2':['r2-five-weighted'],
                'R3':['r2-five-weighted','r4-five-rolling'], 'R4':['r4-five-rolling'],
                'R5':['r5-five-weighted']}[method['target_id']]
        else:
            names = ['rank-five-pair10' if method['target_id'] in {'LONG10','SHORT10'} else 'rank-five-long20']
        sources = [self.scaled(n,mid,horizon,indices) for n in names]
        fixed = statistics.mean(p['fixed_cpu'] for p in sources)*self.horizon_factors[horizon]
        variable = statistics.mean(p['cpu_per_progress'] for p in sources)*self.horizon_factors[horizon]
        donor = self.nearest(tree)
        if tree['tree_id'] != FAST:
            shaped = self.scaled(donor,mid,horizon,indices)
            reference = self.scaled('reg-five-close',mid,horizon,indices)
            fixed *= shaped['fixed_cpu']/reference['fixed_cpu']
            variable *= shaped['cpu_per_progress']/reference['cpu_per_progress']
        return dict(fixed_cpu=fixed,cpu_per_progress=variable,stop_progress=self.stopping_progress(
            method,horizon,tree,scenario), ceiling_progress=100.,checkpoint_progress_step=1.,
            tree_id=tree['tree_id'],cost_donor=donor)

    def method_cost(self, method, horizon, scenario):
        profiles = [self.profile(method,horizon,t,tuple(range(15)),scenario)
                    for t in self.design['second_stage_trees']]
        second = b5.halving_work(profiles,checkpoints=(5.,10.,15.,20.),
            ceiling=scenario=='ceiling',slow_survivors=scenario=='ceiling')
        m10 = [self.profile(method,'m10',t,tuple(range(15)),scenario)
               for t in self.design['second_stage_trees']]
        # 来源周期各2棵幸存树；点估均匀，压力取最慢，不扣跨周期去重收益。
        m10_costs = [b5.profile_cpu(p,p['stop_progress']) for p in m10]
        supplemental = 2*(max(m10_costs) if scenario=='ceiling' else statistics.mean(m10_costs))
        return dict(second_stage_cpu_seconds=second['cpu_seconds'],m10_cpu_seconds=supplemental)


def project(model, cores, scenario):
    first, method_rows = [], []
    per_unit, conversion, family_costs = {}, {}, {}
    for horizon in HORIZONS:
        first_costs = {}
        for family in ('regression','ranking'):
            methods = [m for m in model.design['methods'] if m['family']==family]
            kind_trees = model.design['first_stage_trees'] if family=='regression' else model.design['first_stage_trees'][:1]
            stage1 = []
            for tree in kind_trees:
                costs = [b5.profile_cpu(p,p['stop_progress']) for m in methods
                         for p in [model.profile(m,horizon,tree,FIVE,scenario)]]
                stage1.extend(costs)
                first.append(dict(horizon=horizon,family=family,tree_id=tree['tree_id'],methods=len(methods),
                    cpu_seconds=sum(costs),wall_hours=sum(costs)/cores/3600))
            first_costs[family] = statistics.mean(stage1)
            costs = []
            for method in methods:
                cost = model.method_cost(method,horizon,scenario)
                costs.append(cost)
                method_rows.append(dict(horizon=horizon,method_id=method['method_id'],family=family,**cost))
            means = {key:statistics.mean(r[key] for r in costs) for key in costs[0]}
            family_costs[horizon,family] = means
            conversion.setdefault(horizon,{})[family] = dict(
                stage2=means['second_stage_cpu_seconds']/first_costs[family],
                m10=means['m10_cpu_seconds']/first_costs[family])
        per_unit[horizon] = first_costs
    first_seconds = sum(r['wall_hours'] for r in first)*3600
    remaining = max(0.,43200-3600-first_seconds)
    quota = allocate_stage2(remaining,per_unit,cores,conversion)
    second = supplement = 0.
    for horizon,period in quota['periods'].items():
        for family in ('regression','ranking'):
            costs = family_costs[horizon,family]
            second += period[family]*costs['second_stage_cpu_seconds']/cores
            supplement += period[family]*costs['m10_cpu_seconds']/cores
    return dict(scenario=scenario,effective_cores=cores,first_stage=first,
        first_stage_hours=first_seconds/3600,second_stage_hours=second/3600,
        m10_hours=supplement/3600,reserve_hours=1.,total_hours=(first_seconds+second+supplement)/3600+1,
        first_stage_budget_overrun_seconds=max(0.,first_seconds+3600-43200),
        quota=quota,method_costs=method_rows,approved=False)


def run():
    started = time.perf_counter()
    baseline, u7, v4, v5 = [read_json(SOURCES[k]) for k in ('b5','u7','v4','v5')]
    labels = pd.read_csv(SOURCES['labels'],dtype={'date':str})
    model = CostModel(baseline,labels,v4,v5)
    cores = u7['resources']['effective_cores']
    old = b5.run(baseline,pd.read_parquet(SOURCES['old_audit']),effective_cores=cores)
    scenarios = [project(model,cores,s) for s in ('v5_transfer','r0_15fold','ceiling')]
    source_costs = [dict(id=r['id'],cpu_seconds=r['cpu_seconds'],r0_rounds=r['stopped_iteration'],
        d8_rounds=model.v5[r['id']]['stopped_iteration'],linear_d8_cpu_proxy=r['cpu_seconds'] *
        model.v5[r['id']]['stopped_iteration']/r['stopped_iteration']) for r in model.v4.values()]
    return dict(schema='szse344-b6-offline-cost-v1',approved=False,models_fitted=0,
        sources={k:dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for k,p in SOURCES.items()},
        draft_hash=model.design['draft_hash'],v4_cost_sanity=source_costs,
        first_stage_oof_days=104,second_stage_oof_days=308,se_ratio_15_to_5=math.sqrt(104/308),
        scenarios=scenarios,horizon_cost_factors=model.horizon_factors,
        interpolation_error=dict(median=old['absolute_relative_error_median'],
            maximum=old['absolute_relative_error_max'],basis='signed_B5_leave_one_tree_out_diagnostic'),
        tree_cost_donors=[dict(tree_id=t['tree_id'],donor_case=model.nearest(t),
            donor_tree=model.records[model.nearest(t)]['case']['tree_id'],
            exact_parameters=all(t[k]==model.trees[model.records[model.nearest(t)]['case']['tree_id']][k]
                for k in ('num_leaves','max_bin','learning_rate','min_data_in_leaf','lambda_l1','lambda_l2',
                    'max_depth','feature_fraction','bagging_fraction')))
            for t in model.design['second_stage_trees']],
        wall_seconds=time.perf_counter()-started,
        assumptions=[
            'B5 profile_cpu/scale_profile/halving_work unchanged; fixed, native and evaluation CPU kept separate',
            'Training scales by label-v2 valid stock-days; evaluation by non-missing-reference stock-days; serialization by folds',
            'B5 nearest-parameter distance unchanged; per-progress cost rescales by donor learning_rate/0.10',
            'B5 whole-unit horizon CPU-per-training-row ratios retained; phase ratios are not multiplied independently',
            'R3 cost interpolates R2/R4; unmeasured R2/R4 stop progress interpolates neighboring V4 targets',
            'Tree stopping progress interpolates V4 shallow/deep by log leaf count; ranking proxies LONG20 shallow only',
            'v5_transfer uses five-fold D8 stopping savings at 15 folds; r0_15fold removes that saving; ceiling uses1000 rounds and slow tree survivors',
            'All stage2 ranking trees, other ranking targets, histories, m10 D8 stopping, and full15-fold continuous operation are unmeasured',
            'M10 retrains/evaluates two survivors per selected method per source horizon; duplicate configurations are not credited',
            'One-hour reserve is budgeted, not measured; effective cores transferred from complete U7 shared-queue measurement',
            'Quota uses within-family average method cost; selected-method composition and interpolation errors can exceed remaining headroom',
            'No new server cost training, selection, refit or test was performed'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    result = run()
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps([{k:r[k] for k in ('scenario','first_stage_hours','second_stage_hours','m10_hours','total_hours')}
                      | dict(slots={h:r['quota']['periods'][h]['methods'] for h in HORIZONS}) for r in result['scenarios']]))


if __name__ == '__main__':
    main()
