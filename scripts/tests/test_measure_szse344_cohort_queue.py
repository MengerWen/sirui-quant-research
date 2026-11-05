"""共享队列的数值等价、资源边界及成本用途隔离。"""
from datetime import date, timedelta
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import measure_szse344_cohort_queue as trial
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.open5m_330_contract import ExpandingFold
from algobench.ml.szse344_runtime import run_cohort


def jobs(contract, count=4):
    from algobench.ml.open5m_330_runtime import DayBlock
    def block(day):
        return DayBlock(trade_date=day,stock_codes=np.array(['000001','000002','000003','000004']),
            features=np.arange(12,dtype=float).reshape(4,3),raw_return=np.array([.01,-.02,.03,.04]),
            label_valid=np.ones(4,dtype=bool),no_long=np.zeros(4,dtype=bool),no_short=np.zeros(4,dtype=bool))
    days=[date(2024,7,1)+timedelta(days=i) for i in range(3)]
    folds=[ExpandingFold('f1','2024-07',(days[0],),(days[1],)),
           ExpandingFold('f2','2024-07',tuple(days[:2]),(days[2],))]
    candidate={**contract.science.methods.method_candidates()[0], 'candidate_id':'toy',
        'learning_rate':.1,'max_boost_round':30}
    return [dict(id=str(i),unit=dict(unit_id=str(i),candidates=[candidate]),folds=folds,
        block_for=block,manifest_hash='toy') for i in range(count)]


class PathProbe:
    current=peak=closed=0
    lock=threading.Lock()
    def __init__(self,contract,candidate,training,validation,*,observer=None,**kwargs):
        self.validation=validation;self.observer=observer
    def advance(self,iteration):
        with self.lock:
            PathProbe.current+=1;PathProbe.peak=max(PathProbe.peak,PathProbe.current)
        try:
            time.sleep(.01)
            if self.observer:self.observer('round',.01)
            return [np.arange(b.size,dtype=float) for b in self.validation]
        finally:
            with self.lock:PathProbe.current-=1
    def close(self):
        with self.lock:PathProbe.closed+=1


def test_subset_is_deterministic_balanced_and_covers_all_structural_axes():
    c=trial.load_contract();a=trial.subset(c)
    assert a==trial.subset(c) and not a['approved']
    assert len(a['rows'])==30 and len(set(r['id'] for r in a['rows']))==30
    for h in ('morning','close'):
        rows=[r for r in a['rows'] if r['horizon']==h]
        assert len(rows)==15
        assert len(set(r['target_id'] for r in rows))==5
        assert len(set(r['date_weight_alpha'] for r in rows))==3
        assert len(set(r['history_id'] for r in rows))==7
    assert a['fold_indices']==[2,5,8,11,14] and a['limit_seconds']==7200


def test_minute_snapshot_persists_resource_and_progress_with_one_timestamp(tmp_path,monkeypatch,capsys):
    import json
    group=tmp_path/'scope';group.mkdir()
    for name,content in {'cpu.stat':'usage_usec 1000000\n','memory.current':'100',
        'memory.peak':'200','memory.swap.current':'0','memory.events':'max 0\noom 0\noom_kill 0\n'}.items():
        (group/name).write_text(content)
    monkeypatch.setattr(trial,'scope_path',lambda:group);monkeypatch.setattr(trial,'CONTROL',tmp_path)
    monitor=trial.Monitor();monitor.rounds=12;row=monitor.sample()
    assert row['model_rounds']==12 and row['memory_peak_bytes']==200
    emitted=json.loads(capsys.readouterr().out)
    assert emitted['event']=='b5b_minute' and emitted['utc']==row['utc']
    assert json.loads((tmp_path/'minute.jsonl').read_text())==row


def test_shared_pool_matches_original_common_stop_and_caps_native_concurrency():
    contract=trial.load_contract();plan=jobs(contract)
    baseline,_=run_cohort(contract,plan[0]['unit'],plan[0]['folds'],plan[0]['block_for'],
        manifest_hash='toy',path_factory=PathProbe,workers=2)
    PathProbe.peak=PathProbe.closed=0
    actual=run_cohort_queue(contract,plan,workers=3,cohort_window=4,path_factory=PathProbe)
    assert PathProbe.peak==3 and PathProbe.closed==8
    for row in actual:
        for key in ('records','checkpoint_curve','stopped_iteration','stop_reason'):
            assert row[key]==baseline[key]
    costs=run_cohort_queue(contract,plan,workers=3,cohort_window=4,path_factory=PathProbe,retain_metrics=False)
    assert all(not ({'records','checkpoint_curve'}&set(r)) and r['stopped_iteration']==30 for r in costs)


def test_expired_queue_is_censored_without_fitting_or_resetting_budget():
    contract=trial.load_contract();plan=jobs(contract)
    def forbidden(*args,**kwargs):pytest.fail('expired queue cannot initialize a model')
    rows=run_cohort_queue(contract,plan,deadline=time.monotonic()-1,path_factory=forbidden,retain_metrics=False)
    assert all(r['censored'] and r['stopped_iteration'] is None and r['model_rounds']==0 for r in rows)


def test_completion_rejection_cancels_queued_units_and_releases_models():
    contract=trial.load_contract();plan=jobs(contract)
    completed=[];initialized=[];PathProbe.closed=0
    def event(kind,**fields):
        if kind=='model_initialized':initialized.append(fields['id'])
    def reject(job,result,states):
        if result['censored']:return
        completed.append(job['id'])
        raise RuntimeError('completion rejected')
    with pytest.raises(RuntimeError,match='completion rejected'):
        run_cohort_queue(contract,plan,workers=2,cohort_window=1,path_factory=PathProbe,on_complete=reject,event=event)
    assert completed==[plan[0]['id']]
    assert initialized==[plan[0]['id']]*len(plan[0]['folds'])
    assert PathProbe.closed==len(plan[0]['folds'])


def test_native_scheduler_equivalence_with_synthetic_inputs():
    pytest.importorskip('lightgbm')
    # 合成训练只验证执行顺序与原库输出，不读取正式标签。
    contract=trial.load_contract();plan=jobs(contract,2)
    from algobench.ml.open5m_330_candidates import build_formal_candidates
    tree=next(t for t in trial.tree_catalog(contract) if t['tree_id']==trial.design.FAST)
    candidate=build_formal_candidates(contract.science,[tree],list(contract.science.methods.method_candidates()))[0]
    for job in plan:job['unit']['candidates']=[dict(candidate,max_boost_round=30)]
    models=[]
    def capture(job,result,states):
        models.append([p.booster.model_to_string() for _,_,paths in states for p in paths])
    baseline,states=run_cohort(contract,plan[0]['unit'],plan[0]['folds'],plan[0]['block_for'],manifest_hash='toy',workers=2)
    expected=[p.booster.model_to_string() for _,_,paths in states for p in paths]
    for _,_,paths in states:
        for path in paths:path.close()
    queued=run_cohort_queue(contract,plan,workers=4,cohort_window=2,on_complete=capture)
    assert all(row['stopped_iteration']==baseline['stopped_iteration'] for row in queued)
    assert models==[expected,expected]
