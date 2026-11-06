"""B6第一段的已批准清单、S5描述性排名和成本速度门。"""
from __future__ import annotations

from collections import defaultdict
import math
import statistics

import pandas as pd

from .contracts import ContractError, logical_hash
from .szse344_b6 import build_design, HORIZONS, FIVE
from .szse344_contract import require_authorization
from .szse344_search import training_units, summarize_development


def stage1_manifest(contract, horizon, input_hash, authorization):
    if contract.config['schema_version'] != 'szse344_multih_v2' or horizon not in HORIZONS:
        raise ContractError('Only the published v2 first stage is allowed')
    require_authorization(authorization,phase='search-stage-1',contract_hash=contract.contract_hash(),input_hash=input_hash)
    if authorization.get('allowed_stages') != [1] or authorization.get('stop_after') != 'stage1':
        raise ContractError('First-stage-only approval is required')
    draft = next(s for s in build_design(contract)['first_stage'] if s['horizon']==horizon)
    candidates = []
    for row in draft['candidates']:
        row = {k:v for k,v in row.items() if k!='candidate_id'}
        key = dict(study=contract.study_id,input_hash=input_hash,candidate=row)
        candidates.append(dict(row,candidate_id='sz344v2-'+logical_hash(key)[:24]))
    return dict(schema='szse344-stage-v2',study_id=contract.study_id,stage=1,horizon=horizon,
        input_hash=input_hash,contract_hash=contract.contract_hash(),approval=authorization,
        stopping_rule='D8',fold_indices=list(FIVE),candidates=candidates,
        method_ids=list(dict.fromkeys(c['method_id'] for c in candidates)),
        tree_ids=list(dict.fromkeys(c['tree_id'] for c in candidates)),stop_after='stage1')


def validate_stage1(contract, manifest):
    expected = stage1_manifest(contract,manifest['horizon'],manifest['input_hash'],manifest['approval'])
    if manifest != expected:
        raise ContractError('First-stage manifest differs from approved coverage')
    return manifest


def verify_unit(manifest, unit, result, expected_folds, *, through=None):
    if result.get('manifest_hash') != logical_hash(manifest) or result.get('unit_id') != unit['unit_id']:
        raise ContractError('Signed unit belongs to another manifest')
    # 完整身份先核对；投影只让原审计函数核验这个单元的全部折与检查点。
    projected = dict(manifest,candidates=unit['candidates'])
    view = dict(result,manifest_hash=logical_hash(projected))
    return summarize_development(projected,{unit['unit_id']:view},expected_folds=expected_folds,through=through)


def dispatch_order(manifests):
    groups = defaultdict(list)
    priority = {'R1':0,'R3':1,'R5':2,'R2':3,'R4':4,'LONG20':0,'SHORT20':1,'LONG10':2,'SHORT10':2}
    for manifest in manifests:
        for unit in training_units(manifest):
            c = unit['candidates'][0]
            groups[manifest['horizon'],c['family'],unit['tree_id']].append((unit,manifest))
    for rows in groups.values():
        rows.sort(key=lambda r:(r[0]['candidates'][0]['history_id']!='full_no_decay',
            priority[r[0]['candidates'][0]['target_id']],r[0]['method_id']))
    result = []
    while any(groups.values()):
        for key in sorted(groups):
            if groups[key]:result.append(groups[key].pop(0))
    return result


def first_stage_projection(jobs, completed, elapsed, cores, *, reserve=3600.):
    if elapsed<0 or not 0<cores<=16.05 or not completed:
        raise ContractError('Speed gate requires actual elapsed time, CPU and completed units')
    groups = defaultdict(list)
    for job in jobs:
        if job['id'] in completed:
            groups[job['cost_group']].append(completed[job['id']]['raw_cpu_seconds']/job['proxy_cpu_seconds'])
    pending=[]
    for job in jobs:
        if job['id'] in completed:continue
        donors=groups.get(job['cost_group'])
        if not donors:
            raise ContractError('Speed gate is missing a first-stage cost stratum')
        pending.append(dict(id=job['id'],cpu_seconds=job['proxy_cpu_seconds']*statistics.mean(donors)))
    remaining=sum(r['cpu_seconds'] for r in pending)/cores
    # 队列、发布和已确认等待已在elapsed/cores内；另保留不可拆单元尾部。
    tail=max((r['wall_seconds'] for r in completed.values()),default=0.) if pending else 0.
    total=elapsed+remaining+tail+reserve
    return dict(boundary='first stage elapsed + pending calibrated CPU/effective cores + longest completed unit tail + 1h reserve',
        completed=len(completed),remaining=len(pending),elapsed_seconds=elapsed,effective_cores=cores,
        pending_cpu_seconds=sum(r['cpu_seconds'] for r in pending),tail_seconds=tail,reserve_seconds=reserve,
        projected_seconds=total,admitted=total<=43200,pending=pending)


def method_results(manifest, results):
    by_method=defaultdict(list)
    for unit in training_units(manifest):
        result=results[unit['unit_id']]
        for c in unit['candidates']:
            by_method[c['method_id']].append((c,result))
    rows=[]
    for mid,units in by_method.items():
        candidate=units[0][0]
        lanes=(('L',.05),('A',.05),('L',.2),('A',.2)) if candidate['family']=='regression' else (
            ('L' if candidate['side']=='long' else 'S',float(candidate['quantile'])),)
        best={}
        for side,q in lanes:
            points=[dict(iteration=p['iteration'],tree_id=c['tree_id'],**score)
                    for c,r in units for p in r['checkpoint_curve'] for score in p['metrics']
                    if score['subset']=='all' and score['strategy']==side and score['q']==q
                    and score['mean_bp'] is not None and math.isfinite(score['mean_bp'])]
            if not points:raise ContractError('S5 method has no finite checkpoint metrics')
            value=max(p['mean_bp'] for p in points)
            best[f'{side}:{q:g}']=dict(mean_bp=value,best_points=[p for p in points if p['mean_bp']==value])
        rows.append(dict(horizon=manifest['horizon'],method_id=mid,family=candidate['family'],
            target_id=candidate['target_id'],history_id=candidate['history_id'],lanes=best))
    regression=[r for r in rows if r['family']=='regression']
    rank_regression_lanes(regression)
    ranks=pd.Series([r['s5_score'] for r in regression]).rank(ascending=True,method='min')
    for row,rank in zip(regression,ranks,strict=True):row['family_rank']=int(rank)
    ranking=[r for r in rows if r['family']=='ranking']
    ranks=pd.Series([next(iter(r['lanes'].values()))['mean_bp'] for r in ranking]).rank(ascending=False,method='min')
    for row,rank in zip(ranking,ranks,strict=True):
        row['s5_score']=next(iter(row['lanes'].values()))['mean_bp'];row['family_rank']=int(rank)
    for target in {r['target_id'] for r in ranking}:
        group=[r for r in ranking if r['target_id']==target]
        ranks=pd.Series([r['s5_score'] for r in group]).rank(ascending=False,method='min')
        for row,rank in zip(group,ranks,strict=True):row['strategy_rank']=int(rank)
    return sorted(rows,key=lambda r:(r['family'],r['family_rank'],r['method_id']))


def rank_regression_lanes(regression):
    """S5 对四条全市场序列等权，收益并列使用平均名次。"""
    for lane in ('L:0.05','A:0.05','L:0.2','A:0.2'):
        ranks=pd.Series([r['lanes'][lane]['mean_bp'] for r in regression],dtype=float).rank(ascending=False,method='average')
        for row,rank in zip(regression,ranks,strict=True):row.setdefault('lane_ranks',{})[lane]=float(rank)
    for row in regression:row['s5_score']=statistics.mean(row['lane_ranks'].values())


def ranking_regression_comparison(manifest, results, methods):
    regression=defaultdict(dict)
    for unit in training_units(manifest):
        c=unit['candidates'][0]
        if c['family']!='regression':continue
        for point in results[unit['unit_id']]['checkpoint_curve']:
            for score in point['metrics']:
                if score['subset']=='all' and score['mean_bp'] is not None:
                    lane=(score['strategy'],score['q'])
                    regression[lane][c['method_id']]=max(score['mean_bp'],regression[lane].get(c['method_id'],-math.inf))
    rows=[]
    for method in methods:
        if method['family']!='ranking':continue
        name,best=next(iter(method['lanes'].items()));side,q=name.split(':')
        peers=list(regression[side,float(q)].values())
        if not peers:raise ContractError('Ranking comparison lacks matching regression strategies')
        value=best['mean_bp']
        rows.append(dict(horizon=manifest['horizon'],method_id=method['method_id'],strategy=side,q=float(q),
            ranking_mean_bp=value,regression_methods=len(peers),regression_best_mean_bp=max(peers),
            regression_median_mean_bp=statistics.median(peers),difference_to_best_bp=value-max(peers),
            regression_methods_beaten=sum(value>v for v in peers)))
    return rows
