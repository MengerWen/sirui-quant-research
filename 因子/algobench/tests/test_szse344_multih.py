"""用手算答案及原生路径替身验证344合同；不调用模型拟合。"""
from dataclasses import replace
from datetime import date
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_contract import ExpandingFold
from algobench.ml.open5m_330_runtime import DayBlock
from algobench.ml.open5m_330_runtime import assemble_training_block
from algobench.ml.szse344_contract import CONFIG, load_contract, checkpoints, immutable_json, require_authorization
from algobench.ml.szse344_data import (build_labels, validate_panel, combine_batches, preprocess_features,
    day_block, index_members, common_test_end, production_days)
from algobench.ml.szse344_evaluation import (portfolio_day, accumulator, metrics, merge_accumulators,
    evaluate_checkpoint, CohortStopper, tracked_lanes, split_test_report)
from algobench.ml.szse344_search import (tree_catalog, build_stage_manifest, training_units,
    summarize_development, select_results, validate_stage_manifest)
from algobench.ml.szse344_runtime import (run_cohort,run_development,training_spec,final_refit,check_memory,
    execution_identity,execution_resources)
from algobench.ml.szse344_inputs import PreparedInputs

REPO = CONFIG.parents[3]


@pytest.mark.parametrize('threads,workers',[(0,16),(2,9),(1.5,8),(True,8),(1,None)])
def test_execution_rejects_invalid_resource_identity(threads,workers):
    with pytest.raises(ContractError,match='正整数'):
        execution_resources(threads,workers)


def test_execution_identity_binds_model_threads_and_advance_workers():
    from types import SimpleNamespace
    contract=SimpleNamespace(contract_hash=lambda:'same-science')
    first=execution_identity(contract,dict,threads=1,workers=16)
    second=execution_identity(contract,dict,threads=2,workers=8)
    assert first['contract_hash']==second['contract_hash']=='same-science'
    assert first['resources']==dict(model_threads=1,advance_workers=16)
    assert second['resources']==dict(model_threads=2,advance_workers=8)
    assert first!=second
    bins=SimpleNamespace(execution_identity=lambda:{'root':'cache','identity':{'bin_threads':16}})
    cached=execution_identity(contract,dict,threads=1,workers=16,input_cache_days=425,dataset_cache=bins)
    assert cached['input_cache_days']==425 and cached['dataset_cache']['identity']['bin_threads']==16


@pytest.fixture(scope='module')
def contract():
    return load_contract()


@pytest.fixture(scope='module')
def trees(contract):
    return tree_catalog(contract)


def authorization(contract, phase, input_hash='input', **extra):
    return dict(user_confirmed=True, reference='synthetic-test-record', phases=[phase],
        contract_hash=contract.contract_hash(), input_hash=input_hash, **extra)


def candidate(contract, **extra):
    return {**contract.science.methods.method_candidates()[0], 'candidate_id': 'synthetic',
        'learning_rate': .1, 'max_boost_round': 30, **extra}


def test_contract_keeps_old_methods_and_cpu_identity(contract, trees):
    assert contract.study_id == 'szse344_multih_v1'
    assert len(contract.science.methods.method_candidates()) == 133
    assert contract.science.tree_axes.lambda_l2 == (0, 1, 10, 100, 1000)
    assert sum('regularization_probe' in r['roles'] for r in trees) == 3
    assert contract.science.backend_identity.device_type == 'cpu'
    assert checkpoints(.02, 5000)[-1] == 5000
    assert contract.config['selection']['continue_after_development'] is False


def bars_and_reference():
    rows = []
    for code in ['000001', '000002', '000003']:
        for clock, price in [('09:35', 999), ('09:36', 10), ('09:45', 999), ('09:46', 11), ('11:30', 12), ('15:00', 13)]:
            rows.append(dict(code=code, timestamp=f'2024-07-01 {clock}', volume=100,
                total_turnover=price*100, low=price-.004, high=price+.004, close=price+.02))
    reference = pd.DataFrame(dict(code=['000001','000002','000003'], limit_up=[10, 11, np.nan],
        limit_down=[9, 10, np.nan], halted=[False,False,True], new_listing=[True,False,False]))
    return pd.DataFrame(rows), reference


def test_exact_end_labels_three_horizons_and_new_listing():
    bars, ref = bars_and_reference()
    result = build_labels(bars, ref, ref.code, day='2024-07-01', enforce_floor=False)
    for horizon, answer in [('m10', .1), ('morning', .2), ('close', .302)]:
        row = result[horizon].set_index('code').loc['000001']
        assert row.raw_return == pytest.approx(answer)
        assert row.new_listing and row.no_long and not row.no_short
        assert row.entry_vwap == 10
    assert result['m10'].set_index('code').loc['000002'].no_short
    halted = result['m10'].set_index('code').loc['000003']
    assert not halted.label_valid and halted.exclusion_reason == 'halted'


def test_missing_exit_never_substitutes_and_never_changes_selection():
    bars, ref = bars_and_reference()
    bars.loc[(bars.code == '000002') & bars.timestamp.str.endswith('09:46'), 'volume'] = 0
    result = build_labels(bars, ref, ref.code, day='2024-07-01', enforce_floor=False)['m10'].set_index('code')
    assert result.loc['000002'].selection_eligible
    assert not result.loc['000002'].exit_trade_present
    assert np.isnan(result.loc['000002'].raw_return)
    assert result.loc['000002'].exclusion_reason == 'missing_exit_trade'
    assert not result.loc['000003'].label_valid
    with pytest.raises(ContractError, match='门槛'):
        build_labels(bars, ref, ref.code, day='2024-07-01')


def test_limit_extremes_and_half_tick_boundary():
    bars, ref = bars_and_reference()
    selected = (bars.code == '000001') & bars.timestamp.str.endswith('09:36')
    bars.loc[selected, ['low', 'high']] = [9.995, 10.005]
    assert build_labels(bars, ref, ref.code, day='2024-07-01', enforce_floor=False)['m10'].iloc[0].no_long
    bars.loc[selected, 'low'] = 9.994
    assert not build_labels(bars, ref, ref.code, day='2024-07-01', enforce_floor=False)['m10'].iloc[0].no_long
    bars.loc[selected, 'high'] = np.nan
    with pytest.raises(ContractError):
        build_labels(bars, ref, ref.code, day='2024-07-01', enforce_floor=False)


def test_label_unknown_reference_or_duplicate_minute_rejected():
    bars, ref = bars_and_reference()
    with pytest.raises(ContractError):
        build_labels(bars, ref.iloc[:2], ref.code, day='2024-07-01', enforce_floor=False)
    with pytest.raises(ValueError, match='duplicate'):
        build_labels(pd.concat([bars, bars.iloc[:1]]), ref, ref.code, day='2024-07-01', enforce_floor=False)


@pytest.mark.parametrize('q', [.01, .05, .1, .2])
def test_four_quantiles_full_boundary_ties_set_means(q):
    score = np.arange(100, dtype=float)
    score[-2:] = 1000
    returns = np.linspace(-.05, .049, 100)
    locked = np.zeros(100, bool)
    locked[-1] = True
    result = portfolio_day(score, returns, locked, np.zeros(100, bool), q=q)
    k = max(2, int(np.ceil(q*100)))
    assert result['L'] == pytest.approx(returns[-k:-1].mean())
    assert result['S'] == pytest.approx(-returns[:int(np.ceil(q*100))].mean())
    assert result['A'] == pytest.approx((result['L']+result['S'])/2)
    assert result['L_selected'] == k and result['L_trades'] == k-1


def test_missing_exit_priced_set_and_rank_before_exclusion():
    result = portfolio_day([1,2,3,4], [.1,.2,np.nan,.4], [False]*4, [False]*4, q=.5)
    assert result['L'] == .4 and result['L_missing_exit'] == 1
    result = portfolio_day([1,2,3,4], [.1,.2,.3,np.nan], [False]*4, [False]*4, q=.01)
    assert np.isnan(result['L']) and result['L_selected'] == 1
    blocked = portfolio_day([1,2,3,4], [.1,.2,.3,.4], [False,False,False,True], [False]*4, q=.01)
    assert blocked['L'] == 0 and blocked['L_trades'] == 0


def block(day=date(2024,7,1)):
    return DayBlock(day, np.arange(12, dtype=float).reshape(4,3), np.array([-.04,-.01,.02,.05]),
        np.ones(4,bool), np.zeros(4,bool), np.zeros(4,bool), np.array(['000001','000002','000003','000004']))


def test_checkpoint_stores_12_strategies_and_both_legs_and_subsets(contract):
    b = block()
    rows, daily = evaluate_checkpoint(candidate(contract), [np.arange(4)], [b],
        subsets={'zz500': {str(b.trade_date): {'000001', '000002'}}})
    assert len(rows) == 24
    assert all(set(r) >= {'total','long','short'} for r in rows)
    all_long = next(r for r in rows if r['subset']=='all' and r['strategy']=='L' and r['q']==.2)
    sub_long = next(r for r in rows if r['subset']=='zz500' and r['strategy']=='L' and r['q']==.2)
    assert all_long['total']['sum'] == .05
    assert sub_long['total']['sum'] == -.01


def test_paired_ranker_high_score_short_and_half_spread(contract):
    b = block()
    c = candidate(contract, family='ranking', side='long', quantile=.1)
    rows, daily = evaluate_checkpoint(c, [np.arange(4)], [b], paired_scores=[-np.arange(4)])
    assert len(rows) == 3
    assert next(r for r in daily if r['strategy']=='A')['value'] == pytest.approx(.045)


def test_accumulators_match_direct_pooled_statistics():
    values = np.array([.01,-.02,.03,.04,-.01])
    pooled = metrics(merge_accumulators([accumulator(values[:2]), accumulator(values[2:])]))
    assert pooled['mean_bp'] == pytest.approx(values.mean()*1e4)
    assert pooled['sharpe'] == pytest.approx(values.mean()/values.std(ddof=1)*np.sqrt(252))
    assert pooled['t'] == pytest.approx(values.mean()/values.std(ddof=1)*np.sqrt(5))


@pytest.mark.parametrize('improving', ['mean_bp','sharpe'])
def test_either_improving_metric_prevents_stop(contract, improving):
    lanes = tracked_lanes(candidate(contract))
    assert len(lanes) == 4
    stopper = CohortStopper(.1, lanes)
    for iteration in range(10, 501, 10):
        scores = {lane: dict(mean_bp=1, sharpe=1) for lane in lanes}
        scores[lanes[0]][improving] = iteration
        assert not stopper.update(iteration, scores)


def test_stop_requires_all_four_lanes_stagnant(contract):
    lanes = tracked_lanes(candidate(contract))
    stopper = CohortStopper(.1, lanes)
    constant = {lane: dict(mean_bp=1, sharpe=1) for lane in lanes}
    assert not stopper.update(10, constant)
    assert not stopper.update(200, constant)
    assert stopper.update(210, constant)


def test_small_cumulative_improvements_refresh_patience():
    stopper=CohortStopper(.1,(('L',.05),))
    for iteration in range(10,501,10):
        assert not stopper.update(iteration,{('L',.05):dict(mean_bp=iteration*.005,sharpe=1)})


def test_market_uses_past_60_distinct_dates_minimum40_and_keeps_stock_rule():
    dates = pd.date_range('2024-01-01', periods=65).strftime('%Y-%m-%d')
    frame = pd.DataFrame([dict(date=d, code=c, market=float(i), stock=float(j))
        for i,d in enumerate(dates) for j,c in enumerate(['000001','000002','000003'])])
    result = preprocess_features(frame, {'market':'market','stock':'stock'})
    assert result.loc[result.date.eq(dates[39]), 'market'].isna().all()
    answer = (40-np.arange(40).mean()) / np.arange(40).std(ddof=1)
    assert result.loc[result.date.eq(dates[40]), 'market'].iloc[0] == pytest.approx(answer)
    changed = frame.copy()
    changed.loc[changed.date.eq(dates[-1]),'market'] = 999999
    earlier = preprocess_features(changed, {'market':'market','stock':'stock'})
    pd.testing.assert_frame_equal(result.loc[result.date.lt(dates[-1])], earlier.loc[earlier.date.lt(dates[-1])])
    assert result.groupby('date').stock.mean().abs().max() < 1e-12


def test_market_inconsistent_same_day_is_rejected():
    frame = pd.DataFrame(dict(date=['2024-01-01']*2, code=['000001','000002'], m=[1,2]))
    with pytest.raises(ContractError):
        preprocess_features(frame, {'m':'market'})


def test_344_input_checks_column_order_duplicate_keys_and_overlap():
    columns = [f'f{i:03}' for i in range(344)]
    frame = pd.DataFrame([['2024-01-02','000001',*range(344)]],columns=['date','code',*columns])
    assert validate_panel(frame, columns).shape == (1,346)
    for broken in [frame.iloc[:,:-1], frame[['date','code',*columns[::-1]]], pd.concat([frame,frame])]:
        with pytest.raises(ContractError):
            validate_panel(broken,columns)
    with pytest.raises(ContractError):
        combine_batches(frame,frame,columns)
    second=frame.copy();second['date']='2024-01-03'
    assert len(combine_batches(frame,second,columns)) == 2


def test_constituents_strictly_before_d_minus_one_and_test_coverage():
    snapshots = pd.DataFrame(dict(index_code=['zz500']*3,date=['2024-05-31','2024-06-30','2024-07-31'],code=['000001','000002','000003']))
    assert index_members(snapshots,'2024-07-01','zz500') == {'000001'}
    assert index_members(snapshots,'2024-07-02','zz500') == {'000002'}
    assert common_test_end(['2025-10-09','2025-10-10'],['2025-10-09'],['2025-10-09','2025-10-10'],completed_through='2025-10-10') == '2025-10-09'
    with pytest.raises(ContractError):
        common_test_end(['2025-10-10'],['2025-10-10'],['2025-10-09','2025-10-10'],completed_through='2025-10-10')


def test_constituents_use_actual_month_end_snapshot_date():
    snapshots=pd.DataFrame(dict(index_code=['zz500']*3,
        date=['2024-05-31','2024-06-28','2024-07-31'],code=['000001','000002','000003']))
    assert index_members(snapshots,'2024-07-01','zz500')=={'000002'}
    assert index_members(snapshots,'2024-08-01','zz500')=={'000002'}
    with pytest.raises(ContractError,match='缺失'):
        index_members(snapshots.loc[snapshots.date.ne('2024-06-28')],'2024-07-02','zz500')


def test_stage_manifests_require_approval_and_all133_methods(contract, trees, tmp_path):
    methods = [r['method_id'] for r in contract.science.methods.method_candidates()]
    ids = [trees[0]['tree_id']]
    approval = authorization(contract,'search-stage-1',tree_ids=ids,method_ids=methods,screening_rule='用户批准的测试集合')
    manifest = build_stage_manifest(contract,stage=1,horizon='m10',tree_ids=ids,method_ids=methods,approval=approval,input_hash='input')
    assert len(manifest['candidates']) == 133 and len(training_units(manifest)) == 126
    other = build_stage_manifest(contract,stage=1,horizon='close',tree_ids=ids,method_ids=methods,approval=approval,input_hash='input')
    assert {r['candidate_id'] for r in manifest['candidates']}.isdisjoint({r['candidate_id'] for r in other['candidates']})
    with pytest.raises(ContractError):
        build_stage_manifest(contract,stage=1,horizon='m10',tree_ids=ids,method_ids=methods[:1],approval=approval,input_hash='input')
    immutable_json(tmp_path/'manifest.json',manifest)
    with pytest.raises(ContractError):
        immutable_json(tmp_path/'manifest.json',other)


def test_selection_is_postprocessing_mean_first_threshold_optional():
    def row(tree,mean,sharpe,subset='all'):
        return dict(horizon='m10',method_id='R',strategy='L',q=.2,tree_id=tree,iteration=10,
            subset=subset,mean_bp=mean,sharpe=sharpe)
    summary=dict(status='development_complete',contract_hash='contract',input_hash='input',manifest_hash='manifest',horizon='m10',stage=1,
        rows=[row('high-mean',5,1),row('high-sharpe',2,4),row('subset',99,99,'zz500')])
    assert select_results(summary)['selected'] == []
    assert select_results(summary,0)['selected'][0]['tree_id'] == 'high-mean'
    assert select_results(summary,2)['selected'][0]['tree_id'] == 'high-sharpe'
    summary['rows'].append(row('tie',5,2))
    assert len(select_results(summary,0)['selected']) == 2
    assert select_results(summary,100)['status']=='no_eligible_results'


class FakePath:
    def __init__(self, contract, candidate, train_blocks, validation, **kwargs):
        self.validation=validation
    def advance(self, iteration):
        return [np.arange(b.size,dtype=float) for b in self.validation]
    def save(self,path):
        Path(path).write_text('synthetic-path-test-double',encoding='utf-8')
        return dict(actual_trees=1,terminal=True)


def test_cohort_common_checkpoints_and_complete_folds_without_fitting(contract):
    days=[date(2024,7,i) for i in range(1,5)]
    folds=[ExpandingFold('f1','2024-07',(days[0],),(days[1],)),ExpandingFold('f2','2024-07',tuple(days[:2]),tuple(days[2:]))]
    unit=dict(unit_id='unit',candidates=[candidate(contract)])
    result, states=run_cohort(contract,unit,folds,block,manifest_hash='manifest',path_factory=FakePath)
    assert result['status']=='development_complete' and result['stopped_iteration']==30
    assert len(result['records'])==3*2*12
    assert set(r['fold_id'] for r in result['records'])=={'f1','f2'}
    cache=object();seen=[]
    class CachedPath(FakePath):
        def __init__(self,*args,dataset_cache,**kwargs):
            assert dataset_cache is cache
            seen.append(dataset_cache)
            super().__init__(*args,**kwargs)
    cached,_=run_cohort(contract,unit,folds,block,manifest_hash='manifest',path_factory=CachedPath,dataset_cache=cache)
    assert len(seen)==2
    for key in ('records','checkpoint_curve','stopped_iteration','stop_reason'):
        assert result[key]==cached[key]


def test_final_refit_requires_threshold_and_confirmation_before_path_factory(contract,tmp_path):
    manifest={'input_hash':'input'}
    for approval,threshold in [(None,None),(authorization(contract,'final-refit'),None),
            (authorization(contract,'final-refit',sharpe_threshold=1),2)]:
        with pytest.raises(ContractError):
            final_refit(contract,manifest,{},lambda _:pytest.fail('不应读取数据'),[],tmp_path,
                authorization=approval,threshold=threshold,path_factory=lambda *a,**k:pytest.fail('不应拟合'))


def test_test_report_two_segments_and_t_values():
    daily=pd.DataFrame(dict(date=['2026-06-29','2026-06-30','2026-07-01','2026-07-02'],
        subset=['all']*4,strategy=['A']*4,q=[.1]*4,value=[.01,.03,.02,.04]))
    result=split_test_report(daily,end='2026-07-02')
    assert [r['segment'] for r in result]==['seen','unseen']
    assert [r['days'] for r in result]==[2,2]
    assert result[0]['mean_bp']==pytest.approx(200)
    assert result[0]['t']==pytest.approx(2)


def test_current_calendar_has_complete_15_folds(contract):
    calendar=(CONFIG.parent/'open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()
    folds=contract.folds(calendar)
    assert len(folds)==15 and sum(len(f.validation_dates) for f in folds)==308
    with pytest.raises(ContractError):
        contract.folds(calendar[1:])


def test_training_assembly_preserves_daily_counts_without_native_fitting(contract):
    blocks=[block(date(2024,7,i)) for i in (1,2,3)]
    training=assemble_training_block(contract.science,candidate(contract),blocks)
    assert training['max_daily_cross_section']==4
    assert training['features'].shape==(12,3)
    np.testing.assert_allclose(training['weight'],np.ones(12))


def test_development_completes_stops_resumes_and_rejects_tampering(contract,tmp_path):
    science=replace(contract.science,rounds=replace(contract.science.rounds,
        max_boost_round_by_learning_rate={.1:20,.05:20,.03:20,.02:20,.01:20}))
    toy=replace(contract,science=science)
    trees=tree_catalog(toy)
    methods=[m['method_id'] for m in toy.science.methods.method_candidates()]
    approval=authorization(toy,'search-stage-1',tree_ids=[trees[0]['tree_id']],method_ids=methods,screening_rule='合成流程测试')
    manifest=build_stage_manifest(toy,stage=1,horizon='m10',tree_ids=approval['tree_ids'],method_ids=methods,approval=approval,input_hash='input')
    days=(CONFIG.parent/'open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()
    folds=toy.folds(days)
    run_authorization=authorization(toy,'development')
    def varying(day):
        b=block(day)
        return replace(b,raw_return=b.raw_return*(1+(day.toordinal()%7)/10))
    result=run_development(toy,manifest,folds,varying,tmp_path,authorization=run_authorization,path_factory=FakePath)
    assert result['status']=='development_complete' and result['next_phase']=='await_sharpe_threshold'
    assert not (tmp_path/'FROZEN.json').exists() and not (tmp_path/'test.json').exists()
    assert all(r['expected_days']==308 for r in result['rows'])
    again=run_development(toy,manifest,folds,varying,tmp_path,authorization=run_authorization,path_factory=FakePath)
    assert result==again
    from types import SimpleNamespace
    with pytest.raises(ContractError,match='分箱缓存与Development输入'):
        run_development(toy,manifest,folds,varying,tmp_path,authorization=run_authorization,
            path_factory=FakePath,dataset_cache=SimpleNamespace(input_hash='other-input'))
    with pytest.raises(ContractError,match='不可变'):
        run_development(toy,manifest,folds,varying,tmp_path,authorization=run_authorization,
            path_factory=FakePath,input_cache_days=425)
    with pytest.raises(ContractError,match='不可变'):
        run_development(toy,manifest,folds,varying,tmp_path,authorization=run_authorization,
            path_factory=FakePath,threads=2,workers=8)
    selected=select_results(result,0)
    selected['horizon']='morning'
    with pytest.raises(ContractError,match='独立选优结果'):
        final_refit(toy,manifest,selected,varying,[],tmp_path/'bad-refit',
            authorization=authorization(toy,'final-refit',sharpe_threshold=0,selection_hash=logical_hash(selected)),
            threshold=0,development=result,path_factory=FakePath)
    broken=json.loads(json.dumps(manifest));broken['candidates'][0]['max_boost_round']=1
    with pytest.raises(ContractError,match='候选参数'):
        validate_stage_manifest(toy,broken)
    unit=training_units(manifest)[0]
    bad_records=[]
    for fold in folds:
        rows,_=evaluate_checkpoint(unit['candidates'][0],[np.arange(4)]*len(fold.validation_dates),
            [varying(d) for d in fold.validation_dates])
        bad_records.extend(dict(**r,fold_id=fold.fold_id,iteration=20) for r in rows[:1])
    incomplete=dict(manifest_hash=logical_hash(manifest),status='development_complete',records=bad_records,
        stopped_iteration=20,stop_reason='round_ceiling')
    all_results={u['unit_id']:json.loads((tmp_path/u['unit_id']/'metrics.json').read_text(encoding='utf-8')) for u in training_units(manifest)}
    all_results[unit['unit_id']]=incomplete
    with pytest.raises(ContractError,match='全部已登记策略'):
        summarize_development(manifest,all_results,expected_folds={f.fold_id:len(f.validation_dates) for f in folds})
    # 正向最终入口只使用本地替身，检查允许阶段和模型冻结；不拟合LightGBM。
    one={**result,'rows':[result['rows'][0]]}
    selection=select_results(one,-1000)
    confirmation=authorization(toy,'final-refit',sharpe_threshold=-1000,selection_hash=logical_hash(selection))
    frozen=final_refit(toy,manifest,selection,varying,[date.fromisoformat(d) for d in days],tmp_path/'refit',
        authorization=confirmation,threshold=-1000,development=one,path_factory=FakePath)
    assert frozen['status']=='frozen' and len(frozen['models'])==1


def test_input_identity_calendar_and_shard_content_are_bound(contract,tmp_path):
    columns=[f'f{i:03}' for i in range(344)]
    document=dict(schema='szse344-input-v1',contract_hash=contract.contract_hash(),columns=columns,
        metadata={c:'stock' for c in columns},dates=['2025-10-09','2025-10-13'],
        days=[dict(date=d,artifacts={}) for d in ['2025-10-09','2025-10-13']],
        calendar=['2025-10-09','2025-10-10','2025-10-13'])
    document['input_hash']=logical_hash(document)
    path=tmp_path/'inputs.json';path.write_text(json.dumps(document),encoding='utf-8')
    with pytest.raises(ContractError,match='缺少独立日历'):
        PreparedInputs(contract,path,'m10')
    with pytest.raises(ContractError,match='预期输入身份'):
        PreparedInputs(contract,path,'m10',expected_hash='different-input')
    document.pop('input_hash');document['calendar']=document['dates'];document['input_hash']=logical_hash(document)
    path.write_text(json.dumps(document),encoding='utf-8')
    prepared=PreparedInputs(contract,path,'m10',cache_days=425)
    assert prepared.block.cache_info().maxsize==prepared.cache_days==425
    for cache_days in (0,684,True):
        with pytest.raises(ContractError,match='日块缓存'):
            PreparedInputs(contract,path,'m10',cache_days=cache_days)


def test_stage2_requires_full_tree_coverage_and_paired_methods(contract,trees):
    methods=list(contract.science.methods.method_candidates())
    ids=[trees[0]['tree_id']]
    first_approval=authorization(contract,'search-stage-1',tree_ids=ids,
        method_ids=[m['method_id'] for m in methods],screening_rule='合成第一段')
    parent=build_stage_manifest(contract,stage=1,horizon='m10',tree_ids=ids,method_ids=first_approval['method_ids'],
        approval=first_approval,input_hash='input')
    selected=[methods[0]['method_id']]
    second_approval=authorization(contract,'search-stage-2',tree_ids=[t['tree_id'] for t in trees],method_ids=selected,screening_rule='合成筛选')
    second=build_stage_manifest(contract,stage=2,horizon='m10',tree_ids=second_approval['tree_ids'],method_ids=selected,
        approval=second_approval,input_hash='input',parent=parent)
    assert len(second['candidates'])==len(trees)
    with pytest.raises(ContractError,match='完整树集合'):
        build_stage_manifest(contract,stage=2,horizon='m10',tree_ids=ids,method_ids=selected,
            approval=second_approval,input_hash='input',parent=parent)
    long10=next(m['method_id'] for m in methods if m['target_id']=='LONG10')
    approval=authorization(contract,'search-stage-2',tree_ids=second_approval['tree_ids'],method_ids=[long10],screening_rule='合成筛选')
    with pytest.raises(ContractError,match='成对保留'):
        build_stage_manifest(contract,stage=2,horizon='m10',tree_ids=approval['tree_ids'],method_ids=[long10],
            approval=approval,input_hash='input',parent=parent)


def test_memory_admission_counts_live_ancestor_headroom(monkeypatch):
    import algobench.ml.szse344_runtime as runtime
    monkeypatch.setattr(runtime,'process_tree_rss_bytes',lambda:10)
    monkeypatch.setattr(runtime,'ancestor_memory_snapshot',lambda:[{'memory.current':'95','memory.max':'100','memory.high':'max'}])
    with pytest.raises(ContractError,match='账户内存'):
        check_memory(1000,reserve=6)


def test_cli_final_refit_refuses_without_threshold_before_model_loading(tmp_path):
    path=Path(__file__).resolve().parents[3]/'scripts/run_szse344_multih.py'
    spec=importlib.util.spec_from_file_location('szse344_cli',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    request=tmp_path/'request.json';request.write_text(json.dumps({'input_hash':'input'}))
    with pytest.raises(ContractError):
        module.main(['final-refit','--request',str(request),'--output',str(tmp_path/'output')])
    assert not (tmp_path/'output').exists()


@pytest.mark.parametrize('fail_run',[False,True])
def test_cli_development_forwards_runtime_and_closes_cache(tmp_path,monkeypatch,fail_run):
    from types import SimpleNamespace
    import algobench.ml.szse344_dataset_cache as cache_module
    path=REPO/'scripts/run_szse344_multih.py'
    spec=importlib.util.spec_from_file_location('szse344_cli_runtime',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    contract=SimpleNamespace(folds=lambda days:[SimpleNamespace(validation_dates=days)])
    monkeypatch.setattr(module,'load_contract',lambda:contract)
    def prepared(c,path,horizon,*,expected_hash,cache_days):
        assert c is contract and horizon=='close' and expected_hash=='input' and cache_days==425
        return SimpleNamespace(cache_days=cache_days,document={'dates':['2024-07-01']},
            block=lambda day:None,subsets=lambda days:{})
    monkeypatch.setattr(module,'PreparedInputs',prepared)
    closed=[];created=[];seen=[]
    class Cache:
        def __init__(self,root,input_hash,*,bin_threads,temporary_root):
            assert input_hash=='input' and bin_threads==16 and temporary_root==str(tmp_path/'hot')
            created.append(self)
        def close(self):closed.append(self)
    monkeypatch.setattr(cache_module,'DatasetCache',Cache)
    def run(*args,**kwargs):
        seen.append(kwargs)
        if fail_run:raise RuntimeError('run failed')
        return {'status':'development_complete'}
    monkeypatch.setattr(module,'run_development',run)
    manifest=tmp_path/'manifest.json';manifest.write_text(json.dumps({'horizon':'close','input_hash':'input'}))
    request=tmp_path/'request.json';payload=dict(manifest=str(manifest),inputs='prepared-inputs.json',runtime=dict(
        model_threads=2,advance_workers=8,day_cache_days=425,bin_cache_root=str(tmp_path/'hot/bins'),
        bin_threads=16,temporary_root=str(tmp_path/'hot')))
    request.write_text(json.dumps(payload))
    argv=['development','--request',str(request),'--output',str(tmp_path/'output')]
    if fail_run:
        with pytest.raises(RuntimeError,match='run failed'):module.main(argv)
    else:assert module.main(argv)==0
    assert closed==created and len(closed)==1
    assert seen[0]['threads']==2 and seen[0]['workers']==8 and seen[0]['input_cache_days']==425
    assert seen[0]['dataset_cache'] is created[0]
    payload['runtime']['unknown']=1;request.write_text(json.dumps(payload))
    with pytest.raises(ContractError,match='未知Development执行配置'):module.main(argv)


def test_final_ranker_strategies_train_only_used_legs_and_share_models(contract,trees,tmp_path):
    methods=[m['method_id'] for m in contract.science.methods.method_candidates()]
    approval=authorization(contract,'search-stage-1',tree_ids=[trees[0]['tree_id']],method_ids=methods,screening_rule='合成流程测试')
    manifest=build_stage_manifest(contract,stage=1,horizon='m10',tree_ids=approval['tree_ids'],method_ids=methods,approval=approval,input_hash='input')
    unit=next(u for u in training_units(manifest) if len(u['candidates'])==2)
    rows=[dict(horizon='m10',stage=1,subset='all',strategy=side,q=.1,unit_id=unit['unit_id'],
        method_id=unit['method_id'],tree_id=unit['tree_id'],iteration=10,mean_bp=1.,sharpe=1.) for side in ['L','S','A']]
    summary=dict(status='development_complete',contract_hash=contract.contract_hash(),input_hash='input',
        manifest_hash=logical_hash(manifest),horizon='m10',stage=1,rows=rows)
    selection=select_results(summary,0)
    calls=[]
    class CountedPath(FakePath):
        def __init__(self,contract,candidate,*args,**kwargs):
            calls.append(candidate['side'])
            super().__init__(contract,candidate,*args,**kwargs)
    dates=(CONFIG.parent/'open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()
    frozen=final_refit(contract,manifest,selection,block,[date.fromisoformat(d) for d in dates],tmp_path,
        authorization=authorization(contract,'final-refit',sharpe_threshold=0,selection_hash=logical_hash(selection)),
        threshold=0,development=summary,path_factory=CountedPath)
    assert sorted(calls)==['long','short']
    by_strategy={row['selection']['strategy']:row['models'] for row in frozen['models']}
    assert len(by_strategy['L'])==len(by_strategy['S'])==1 and len(by_strategy['A'])==2
    assert by_strategy['A'][0]==by_strategy['L'][0] and by_strategy['A'][1]==by_strategy['S'][0]
