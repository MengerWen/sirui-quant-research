"""D8 锚点、真实最好值及共享队列的有界验收。"""
import math
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import accumulator, metrics
from algobench.ml.szse344_stopping import StandardErrorStopper, standard_errors, summarize_audits
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import logical_hash
from algobench.ml.szse344_search import training_units, summarize_development
from test_measure_szse344_cohort_queue import jobs, PathProbe
from measure_szse344_cohort_queue import load_contract

LANE = ('L', .2)


def score(mean, n=104, se=1.):
    return dict(days=n, mean_bp=mean, t=mean / se,
        sharpe=mean / se * math.sqrt(252 / n))


def test_actual_oof_n_and_accumulators_handle_zero_mean_and_missing_days():
    values = np.array([-.003, .003, np.nan, -.001, .001])
    total = accumulator(values)
    value = dict(metrics(total), total=total)
    errors = standard_errors(value)
    assert value['days'] == 4
    assert errors['mean_bp'] == pytest.approx(np.nanstd(values, ddof=1) * 1e4 / 2)
    assert errors['sharpe'] == pytest.approx(math.sqrt(252 / 4))
    assert standard_errors(score(1., n=308))['sharpe'] < standard_errors(score(1.))['sharpe']
    with pytest.raises(ContractError):
        standard_errors(dict(value, days=5))
    with pytest.raises(ContractError):
        standard_errors(dict(value, days=1))


def test_anchor_uses_its_own_error_and_true_best_keeps_subthreshold_gains():
    stop = StandardErrorStopper(.1, (LANE,))
    stop.update(10, {LANE: score(1.)})
    stop.update(20, {LANE: score(1.2, se=2.)})
    stop.update(30, {LANE: score(1.4, se=2.)})
    stop.update(40, {LANE: score(1.5, se=2.)})
    assert stop.best[LANE, 'mean_bp'] == 1.
    assert not stop.update(200, {LANE: score(1.5, se=2.)})
    assert stop.update(210, {LANE: score(1.5, se=2.)})
    audit = stop.audit(210, 1000, primary_lane=LANE)
    mean = audit['lanes'][0]
    assert mean['last_anchor_iteration'] == 10 and mean['true_best_iteration'] == 40
    assert mean['small_improvements_after_anchor'] == 2 and audit['still_climbing']
    assert mean['stopped_iteration'] == 210
    assert summarize_audits([audit])['still_climbing_fraction'] == 1.


def test_qualifying_gain_resets_small_gain_counter_and_patience():
    stop = StandardErrorStopper(.1, (LANE,))
    for i, mean in [(10, 1.), (20, 1.2), (30, 1.6)]:
        stop.update(i, {LANE: score(mean)})
    assert stop.best[LANE, 'mean_bp'] == 1.6
    assert stop.anchor_at[LANE, 'mean_bp'] == 30
    assert stop.small_improvements[LANE, 'mean_bp'] == 0
    assert not stop.update(220, {LANE: score(1.6)})
    assert stop.update(230, {LANE: score(1.6)})


def test_all_lanes_and_either_metric_refresh_shared_patience():
    other = ('A', .2)
    stop = StandardErrorStopper(.1, (LANE, other))
    first = score(1.)
    stop.update(10, {LANE: first, other: first})
    improved = score(1., se=.1)
    assert not stop.update(200, {LANE: first, other: improved})
    assert not stop.update(390, {LANE: first, other: improved})
    assert stop.update(400, {LANE: first, other: improved})


def test_primary_ceiling_statistic_uses_real_best_and_strict_90_percent():
    stop = StandardErrorStopper(.1, (LANE,))
    stop.update(10, {LANE: score(1.)})
    stop.update(900, {LANE: score(2.)})
    stop.update(910, {LANE: score(2.2)})
    result = stop.audit(910, 1000, primary_lane=LANE)
    assert result['primary_best_after_90pct'] and result['still_climbing']
    assert result['primary_best_iteration'] == 910


def test_d8_is_explicit_in_u7_queue_and_r0_output_has_no_d8_fields():
    contract = load_contract()
    plan = jobs(contract, 2)
    baseline = run_cohort_queue(contract, plan, workers=2, cohort_window=2, path_factory=PathProbe)
    assert all('protection_a' not in r and 'stopping_rule' not in r for r in baseline)
    for job in plan:
        job['stopping_rule'] = 'D8'
    actual = run_cohort_queue(contract, plan, workers=2, cohort_window=2, path_factory=PathProbe,
        evaluation_workers=1)
    for a, b in zip(baseline, actual, strict=True):
        assert a['records'] == b['records'] and a['checkpoint_curve'] == b['checkpoint_curve']
        assert b['stopped_iteration'] == 30 and b['stopping_rule'] == 'D8'
        assert len(b['protection_a']['lanes']) == 8


def test_development_reconstructs_protection_a_and_rejects_altered_audit():
    contract = load_contract()
    job = jobs(contract, 1)[0]
    candidate = dict(job['unit']['candidates'][0], tree_id='toy-tree')
    manifest = dict(candidates=[candidate], horizon='close', stage=1, input_hash='toy',
        contract_hash=contract.contract_hash(), stopping_rule='D8')
    job.update(unit=training_units(manifest)[0], manifest_hash=logical_hash(manifest), stopping_rule='D8')
    result = run_cohort_queue(contract, [job], workers=2, path_factory=PathProbe)[0]
    expected = {f.fold_id: len(f.validation_dates) for f in job['folds']}
    summary = summarize_development(manifest, {job['unit']['unit_id']: result}, expected_folds=expected)
    assert summary['protection_a']['candidates'] == 1
    assert summary['next_phase'] == 'await_sharpe_threshold'
    result['protection_a']['still_climbing'] = not result['protection_a']['still_climbing']
    with pytest.raises(ContractError, match='保护A'):
        summarize_development(manifest, {job['unit']['unit_id']: result}, expected_folds=expected)


@pytest.mark.parametrize('target,tree_kind',[('R1','shallow'),('R3','deep'),('LONG20','shallow')])
def test_native_b6_r0_reference_and_d8_share_model_predictions_and_selection(target,tree_kind):
    import os
    if os.name != 'posix' or os.getuid() != 1007:
        pytest.skip('Original LightGBM verification requires an exclusive wangly window')
    pytest.importorskip('lightgbm')
    from datetime import date,timedelta
    import hashlib
    import subprocess
    from types import ModuleType
    from algobench.ml.open5m_330_contract import ExpandingFold
    from algobench.ml.open5m_330_runtime import DayBlock
    from algobench.ml.open5m_330_candidates import build_formal_candidates
    from algobench.ml.open5m_330_evaluation import select_quantile_group
    from algobench.ml.szse344_b6 import build_design
    from algobench.ml.szse344_runtime import NativePath
    repo = Path(__file__).resolve().parents[2]
    source = subprocess.check_output(['git','show',
        '819b57ee:因子/algobench/src/algobench/ml/szse344_runtime.py'],cwd=repo).decode('utf-8')
    reference = ModuleType('algobench.ml._b6_reference')
    reference.__package__ = 'algobench.ml'
    reference.__file__ = str(repo/'因子/algobench/src/algobench/ml/szse344_runtime.py')
    exec(compile(source,reference.__file__,'exec'),reference.__dict__)
    contract = load_contract()
    tree = build_design(contract)['first_stage_trees'][tree_kind=='deep']
    candidate = next(c for c in build_formal_candidates(contract.science,[tree],
        list(contract.science.methods.method_candidates())) if c['target_id']==target
        and c['history_id']=='full_no_decay' and c['date_weight_alpha']==0)
    candidate = dict(candidate,candidate_id='native-probe',max_boost_round=30)
    days = [date(2024,7,1)+timedelta(days=i) for i in range(8)]
    rng = np.random.default_rng(819)
    blocks = {}
    for i,day in enumerate(days):
        x = rng.normal(size=(2048,16))
        blocks[day] = DayBlock(trade_date=day,stock_codes=np.arange(2048).astype(str),features=x,
            raw_return=.002*x[:,0]+.0002*rng.normal(size=2048)+i*.00001,
            label_valid=np.ones(2048,bool),no_long=np.zeros(2048,bool),no_short=np.zeros(2048,bool))
    folds = [ExpandingFold('a','2024-07',tuple(days[:4]),tuple(days[4:6])),
             ExpandingFold('b','2024-07',tuple(days[:6]),tuple(days[6:]))]
    unit = dict(unit_id='native',candidates=[candidate])
    fingerprints = {}
    class Probe(NativePath):
        def advance(self,iteration):
            values = super().advance(iteration)
            selected = b''.join(select_quantile_group(v,quantile=q,tail=tail).members.tobytes()
                for v in values for q in (.01,.05,.1,.2) for tail in ('top','bottom'))
            fingerprints[str(self.validation[0].trade_date),iteration] = (
                hashlib.sha256(self.booster.model_to_string().encode()).hexdigest(),
                hashlib.sha256(b''.join(v.tobytes() for v in values)).hexdigest(),
                hashlib.sha256(selected).hexdigest())
            return values
    baseline, states = reference.run_cohort(contract,unit,folds,blocks.__getitem__,
        manifest_hash='native',workers=2,path_factory=Probe)
    expected = dict(fingerprints)
    for _,_,paths in states:
        for path in paths:
            path.close()
    assert len(expected)==6
    for rule in ('R0','D8'):
        fingerprints.clear()
        job = dict(id='native',unit=unit,folds=folds,block_for=blocks.__getitem__,
            manifest_hash='native',stopping_rule=rule)
        actual = run_cohort_queue(contract,[job],workers=16,cohort_window=1,
            evaluation_workers=2,path_factory=Probe)[0]
        assert fingerprints==expected
        for field in ('records','checkpoint_curve','stopped_iteration','stop_reason'):
            assert actual[field]==baseline[field]
