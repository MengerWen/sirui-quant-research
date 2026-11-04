"""V4冻结参数、标签边界、OOF最佳点和15槽报告路径。"""
from dataclasses import replace
from datetime import date, timedelta
import json
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import measure_szse344_learning_rates as trial
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import evaluate_checkpoint
from algobench.ml.szse344_quotes import QuoteDayBlock
from test_measure_szse344_cohort_queue import PathProbe, jobs


def test_catalog_exactly_covers_authorized_grid_and_four_learning_rates():
    contract = trial.load_contract()
    rows = trial.catalog(contract)
    assert len(rows) == len({r['id'] for r in rows}) == 54
    assert sum(r['target'] == 'LONG20' for r in rows) == 6
    for row in rows:
        c = row['unit']['candidates'][0]
        assert c['date_weight_alpha'] == 0 and c['history_id'] == 'full_no_decay'
        assert c['max_bin'] == 255 and c['feature_fraction'] == c['bagging_fraction'] == 1
        assert (c['num_leaves'], c['min_data_in_leaf'], c['lambda_l2']) == ((7,3000,1000) if row['tree']=='S' else (63,100,0))
        assert c['max_boost_round'] == {.01:10000,.03:4000,.05:2000,.1:1000}[row['rate']]
    assert {r['rate'] for r in rows[:6]} == set(trial.RATES)
    assert {r['target'] for r in rows[:6]} == {'R1','R3','R5','LONG20'}
    assert len(trial.catalog(contract, supplement=True)) == 2
    assert all(r['target']=='LONG20' and r['rate']==.01 for r in trial.catalog(contract,supplement=True))


def quoted(day=date(2024,9,2)):
    flags = np.zeros(8, bool)
    return QuoteDayBlock(day, np.arange(24.).reshape(8,3), np.linspace(-.04,.04,8),
        ~flags, flags, flags, np.array([f'{i:06}' for i in range(8)]),
        np.linspace(.035,-.045,8), np.linspace(-.03,.05,8))


def test_ranker_four_diagnostic_lanes_preserve_original_l20_stopping_inputs():
    candidate = dict(family='ranking', side='long', quantile=.2)
    blocks, scores = [quoted()], [np.arange(8.)]
    old, _ = evaluate_checkpoint(candidate, scores, blocks)
    new, daily = trial.report_evaluation(candidate, scores, blocks)
    assert [r for r in new if r['strategy']=='L' and r['q']==.2] == old
    assert {(r['strategy'],r['q']) for r in daily} >= set(trial.LANES)


def test_oof_best_uses_mean_and_retains_identical_tied_checkpoints_once():
    days = tuple(date(2024,9,2)+timedelta(days=i) for i in range(3))
    candidate = dict(candidate_id='one', learning_rate=.1, max_boost_round=30)
    audit = trial.DailyAudit([dict(unit=dict(candidates=[candidate]))],
                            [SimpleNamespace(fold_id='fold', validation_dates=days)])
    for values in ([.009,.01,.011], [.04,0.,0.], [.04,0.,0.]):
        daily = [dict(date=str(day), subset='all', strategy=s, q=q, value=value, mid_L=value+.001)
                 for day,value in zip(days,values) for s,q in trial.LANES]
        records=[dict(subset='all',strategy=s,q=q,total=trial.accumulator(values)) for s,q in trial.LANES]
        audit.observe(candidate, [SimpleNamespace(trade_date=d) for d in days], (records,daily))
    best = audit.best['one']['L:0.2']
    assert len(best['groups']) == 1 and best['groups'][0]['iterations'] == [20,30]
    assert best['metrics']['mean_bp'] == pytest.approx(400/3)
    assert best['groups'][0]['mid_long_mean_bp'] == pytest.approx(400/3+10)


def test_paired_returns_align_dates_and_use_existing_hac_lag_one():
    x = np.array([.003,.001,.004,.002,.005])
    y = np.array([.001,0.,.002,.001,.002])
    def best(v, reverse=False):
        rows=[dict(date=str(i),value=float(t)) for i,t in enumerate(v)]
        return dict(groups=[dict(iterations=[10],daily=list(reversed(rows)) if reverse else rows)])
    result = trial.paired_best(best(x), best(y,True))[0]
    assert result['difference_bp'] == pytest.approx((x-y).mean()*1e4)
    expected=(x-y).mean()/trial.newey_west_standard_error(x-y,1)
    assert result['nw_t'] == pytest.approx(expected) and result['nw_lag']==1
    with pytest.raises(ContractError,match='并列'):
        trial.comparison_passes([dict(nw_t=3),dict(nw_t=1)])


def test_speed_gate_includes_input_and_complete_probe_and_rejects_over_ten_hours():
    assert trial.projection(120,1800)['projected_wall_seconds']==16380
    assert not trial.projection(120,4000)['admitted']
    with pytest.raises(ContractError,match='前10%'):
        trial.projection(0,1,completed=5)


def test_external_stdin_inspection_requires_cpu_evidence_or_persistent_unknown_identity():
    activity=trial.ExternalActivity()
    row=dict(pid=12,created=100.,command=['/usr/bin/python','-'],cwd='/home/wangly',cpu_seconds=.02)
    assert not activity.observe([row],0)[0]['stop']
    assert not activity.observe([dict(row,cpu_seconds=.03)],5)[0]['stop']
    assert activity.observe([],10)==[]
    assert not activity.observe([dict(row,created=200.)],15)[0]['stop']
    active=activity.observe([dict(row,created=200.,cpu_seconds=4.)],20)[0]
    assert active['stop'] and active['classification']=='external_cpu'
    activity=trial.ExternalActivity()
    activity.observe([row],0)
    unresolved=activity.observe([row],30)[0]
    assert unresolved['stop'] and unresolved['classification']=='unresolved_stdin'
    named=activity.observe([dict(row,command=['python','compute.py'])],35)[0]
    assert named['stop'] and named['classification']=='external_program'


def test_operator_stopped_study_cannot_reenter_training(monkeypatch,tmp_path):
    (tmp_path/'operator-stop.json').write_text('{}')
    monkeypatch.setattr(trial,'CONTROL',tmp_path)
    monkeypatch.setattr(trial.os,'getuid',lambda:1007,raising=False)
    monkeypatch.setattr(trial.subprocess,'check_output',lambda *a,**k:'published-revision\n')
    with pytest.raises(ContractError,match='已有停止记录'):
        trial.run('published-revision')


def test_process_hook_preserves_original_common_stop_and_reports_fold_daily_values():
    contract=trial.load_contract(); plan=jobs(contract,2)
    before=run_cohort_queue(contract,plan,workers=3,cohort_window=2,path_factory=PathProbe)
    seen=[]
    def observe(candidate,blocks,result):
        assert not hasattr(result,'features')
        seen.extend(result[1])
    after=run_cohort_queue(contract,plan,workers=3,cohort_window=2,path_factory=PathProbe,
        evaluation_workers=2,evaluation_function=trial.report_evaluation,evaluation_observer=observe)
    for a,b in zip(before,after):
        for key in ('records','checkpoint_curve','stopped_iteration','stop_reason'):
            assert a[key]==b[key]
        assert b['cohort_thread_cpu_seconds']>=0
    assert seen


def test_prepare_reads_only_development_v2_and_shares_features(monkeypatch):
    root=Path(__file__).resolve().parents[2]
    collection=json.loads((root/'reports/2026-11/2026-11-04-model-szse344-labels-v2b-v3-evidence/v3-collection.json').read_text())
    dates=collection['dates']; columns=[f'x{i}' for i in range(344)]
    features=dict(columns=columns,days=[dict(date=d,artifacts=dict(features=dict(path=d,sha256='f'))) for d in dates])
    monkeypatch.setattr(trial,'read_json',lambda p,h: collection if p.name=='collection.json' else features)
    seen=[]
    def read(record):
        p=Path(record['path']);day=p.name if len(p.parts)==1 else p.parent.name
        assert day<='2025-09-30';seen.append(day)
        base=dict(date=[day]*2,code=['000001','302132'])
        if len(p.parts)==1:
            return pd.DataFrame({**base,**{c:[1.,-1.] for c in columns}})
        return pd.DataFrame(dict(**base,horizon=p.stem,selection_eligible=[True,False],
            raw_return=[.01,np.nan],short_return=[-.011,np.nan],mid_return=[.012,np.nan],
            label_valid=[True,False],no_long=[False,False],no_short=[False,False]))
    monkeypatch.setattr(trial.sources,'read_frame',read)
    data,folds,source=trial.prepare(trial.load_contract())
    assert len(data['close'])==425 and len(seen)==1275
    assert [f.month_id for f in folds]==['2024-09','2024-12','2025-03','2025-06','2025-09']
    assert source['test_payloads_read']==source['sql_queries']==0
    assert data['close']['2024-01-02'].features is data['morning']['2024-01-02'].features
    assert data['close']['2024-01-02'].raw_return[0]==.01


def test_rule_one_and_long20_supplement_use_only_l20_with_other_lanes_reported():
    reports=[]
    for row in trial.catalog(trial.load_contract()):
        best={}
        for side,q in trial.LANES:
            signal={.01:.003,.03:.004,.05:.002,.1:.001}[row['rate']]
            values=signal+np.arange(1,6)*row['rate']*.0005
            if (side,q)!=('L',.2): values=-values
            daily=[dict(date=f'2024-09-{i+2:02}',value=float(v),mid_L=float(v+.0001)) for i,v in enumerate(values)]
            best[trial.lane_name(side,q)]=dict(metrics=trial.metrics(trial.accumulator(values)),
                groups=[dict(iterations=[10],daily=daily)])
        reports.append(dict(row,best=best,ceiling=1000,stopped_iteration=1000,stop_reason='round_ceiling',
            checkpoint_curve=[dict(iteration=10,metrics=[])]))
    result=trial.analyze(reports)
    assert result['long20_supplement_required']
    selected=next(x for x in result['rule1'] if x['lower_rate']==.03)
    assert selected['both_horizons_majority']
    auxiliary=[x for x in result['paired_comparisons'] if x['target']=='LONG20' and x['lower_rate']==.03 and x['lane']!='L:0.2']
    assert auxiliary and all(not x['passes'] for x in auxiliary)
    assert len(result['rule3_spearman'])==12 and len(result['d8'])==54


def test_recovery_checks_receipt_full_content_and_complete_m10_grid(monkeypatch):
    candidate=dict(family='regression',learning_rate=.1,max_boost_round=30)
    row=dict(id='one',unit=dict(candidates=[candidate]))
    values=[dict(date='2024-09-02',value=.01,mid_L=.012)]
    best={trial.lane_name(s,q):dict(groups=[dict(daily=values,daily_sha256=trial.logical_hash(values),iterations=[10])])
          for s,q in trial.LANES}
    metrics=[dict(subset='all',strategy=s,q=q,mean_bp=100.,sharpe=None) for s,q in trial.LANES]
    value=dict(id='one',study_hash='study',censored=False,status='development_complete',
        stopped_iteration=30,stop_reason='round_ceiling',best=best,
        checkpoint_curve=[dict(iteration=i,metrics=metrics) for i in (10,20,30)])
    target=trial.OUTPUT/'units/one.json';receipt=trial.OUTPUT/'receipts/one.json'
    raw=json.dumps(value).encode()
    pointer=dict(id='one',study_hash='study',artifact=dict(path=str(target),sha256=hashlib.sha256(raw).hexdigest()))
    stored={str(target):raw,str(receipt):json.dumps(pointer).encode()}
    class Publication:
        def read_json(self,path,with_sha256=False):
            b=stored[str(path)];d=json.loads(b)
            return (d,hashlib.sha256(b).hexdigest()) if with_sha256 else d
    monkeypatch.setattr(trial.ObjectPublication,'for_path',lambda p:Publication())
    monkeypatch.setattr(trial,'client',lambda account:SimpleNamespace(absent=lambda key:False))
    accepted,artifacts=trial.recover_units([row],'study')
    assert accepted['one']==value and artifacts['one']['sha256']==pointer['artifact']['sha256']
    changed=dict(value,stopped_iteration=20)
    with pytest.raises(ContractError,match='检查点'):
        trial.validate_unit(changed,row,'study')
    changed=dict(value,stop_reason='complete_oof_patience')
    with pytest.raises(ContractError,match='M10'):
        trial.validate_unit(changed,row,'study')
    stored[str(target)]=raw.replace(b'0.01',b'0.02')
    with pytest.raises(ContractError,match='签收JSON'):
        trial.recover_units([row],'study')
