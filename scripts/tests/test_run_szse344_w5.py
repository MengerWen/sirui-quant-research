"""W5 减半、回放恢复、S7 和全期速度门。"""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_szse344_w5 as w5
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import V2_CONFIG, load_contract
from algobench.ml.szse344_evaluation import evaluate_checkpoint
from algobench.ml.szse344_quotes import QuoteDayBlock
from algobench.ml.szse344_search import summarize_development, training_units
from test_measure_szse344_cohort_queue import PathProbe, jobs


def test_frozen_w5_plan_and_s5_compare_only_prefix_or_d8_stop():
    plan = w5.build_plan(load_contract(V2_CONFIG),
        {'manifests': {'morning': 'm', 'close': 'c'}}, 'run-sha', {})
    assert {m['parent_hash'] for m in plan['manifests'].values()} == {'m', 'c'}
    for manifest in plan['manifests'].values():
        assert manifest['fold_indices'] == list(range(15))
        assert len(manifest['candidates']) == 31
        assert {row['method_id'] for row in manifest['candidates']} == {w5.METHOD}

    def curve(iteration, value):
        return dict(iteration=iteration, metrics=[
            dict(subset=subset, strategy=s, q=q, mean_bp=value if subset == 'all' else -value)
            for s, q in w5.LANES for subset in ('all', 'zz500')])

    results = {
        'a-stopped': dict(stopped_iteration=40, stop_reason='complete_oof_patience',
                          checkpoint_curve=[curve(10, 99), curve(40, 1)]),
        'b-live': dict(stopped_iteration=50, stop_reason='halving_checkpoint',
                       checkpoint_curve=[curve(10, 5), curve(50, 3)]),
        'c-live': dict(stopped_iteration=50, stop_reason='halving_checkpoint',
                       checkpoint_curve=[curve(10, 4), curve(50, 4)]),
    }
    assert w5.halving(results, 50)['survivors'] == ['b-live', 'c-live']
    with pytest.raises(ContractError, match='同一减半轮次'):
        w5.halving(results, 30)


def test_queue_replays_trees_and_resumes_d8_at_next_unscored_checkpoint():
    calls = []

    class Path(PathProbe):
        def advance_rounds(self, iteration):
            calls.append(iteration)

    contract = load_contract()
    job = jobs(contract, 1)[0]
    unit = job['unit']
    candidate = dict(unit['candidates'][0], max_boost_round=240)
    job = dict(job, unit=dict(unit, candidates=[candidate]), stopping_rule='D8')
    options = dict(workers=2, cohort_window=1, path_factory=Path)
    direct = run_cohort_queue(contract, [job], **options)[0]
    prefix = run_cohort_queue(contract, [dict(job, through=50)], **options)[0]
    middle = run_cohort_queue(contract, [dict(job, prefix=prefix, through=100)], **options)[0]
    resumed = run_cohort_queue(contract, [dict(job, prefix=middle)], **options)[0]
    assert prefix['status'] == middle['status'] == 'development_checkpoint'
    assert set(calls) == {50, 100}
    for key in ('records', 'checkpoint_curve', 'stopped_iteration', 'stop_reason', 'protection_a'):
        assert direct[key] == resumed[key]
    with pytest.raises(ContractError, match='前缀身份'):
        run_cohort_queue(contract, [dict(job, prefix=dict(prefix, manifest_hash='different'))], **options)


def test_s7_counts_the_exact_members_in_each_lane():
    job = jobs(load_contract(), 1)[0]
    base = job['block_for'](job['folds'][0].validation_dates[0])
    count = base.size
    flags = dict(new_listing=np.arange(count) == count-1, delisting=np.arange(count) == 0)
    block = QuoteDayBlock(base.trade_date, base.features, base.raw_return, base.label_valid,
        base.no_long, base.no_short, base.stock_codes, -base.raw_return, base.raw_return,
        security_flags=flags)
    candidate = job['unit']['candidates'][0]
    scores = [np.arange(count, dtype=float)]
    rows, _ = evaluate_checkpoint(candidate, scores, [block])
    ordinary, _ = evaluate_checkpoint(candidate, scores, [replace(block, security_flags=None)])
    assert ordinary == [{k:v for k,v in r.items() if k != 's7'} for r in rows]
    lanes = {r['strategy']:r['s7'] for r in rows if r['q'] == .2}
    assert lanes['L']['new_listing'] == lanes['S']['delisting'] == 1
    assert lanes['A']['selected'] == lanes['L']['selected'] + lanes['S']['selected']

    manifest = dict(horizon='close', stage=2, input_hash='toy', contract_hash='toy',
                    stopping_rule='D8', candidates=[dict(candidate, tree_id='test')], report_s7=True)
    unit = training_units(manifest)[0]
    queued = dict(job, id=unit['unit_id'], unit=unit, manifest_hash=logical_hash(manifest),
                  stopping_rule='D8', block_for=lambda day: replace(block, trade_date=day))
    [result] = run_cohort_queue(load_contract(), [queued], path_factory=PathProbe, workers=2,
                                evaluation_workers=1)
    folds = {f.fold_id: len(f.validation_dates) for f in job['folds']}
    summarize_development(manifest, {unit['unit_id']: result}, expected_folds=folds)
    assert all('s7' in row for point in result['checkpoint_curve'] for row in point['metrics'])
    del result['records'][0]['s7']
    with pytest.raises(ContractError, match='S7'):
        summarize_development(manifest, {unit['unit_id']: result}, expected_folds=folds)


def test_gate_charges_restart_prefixes_and_evaluation_only_supplement():
    profiles = {(h, str(i)): dict(fixed_cpu=100, cpu_per_progress=20, stop_progress=30, native_share=.75)
                for h in ('morning', 'close', 'm10') for i in range(31)}
    sample = [('morning', str(i)) for i in range(3)] + [('close', str(i)) for i in range(4)]
    gate = w5.replay_projection(profiles, sample, 500, 1400, 400)
    cpu = gate['remaining_proxy_cpu_seconds']
    assert cpu['r100'] == 32 * (100 + 20*(5+5*.75))
    assert cpu['m10'] == 4 * (100+20*30)
    assert gate['projected_seconds'] == pytest.approx(500+sum(cpu.values())/3.5+3600)
    assert not w5.replay_projection(profiles, sample, 500, 1400, 1000)['admitted']


def test_resume_gate_charges_only_new_sample_time_and_subtracts_inherited_work():
    profiles = {(h, str(i)): dict(fixed_cpu=100, cpu_per_progress=20, stop_progress=30, native_share=.75)
                for h in ('morning', 'close', 'm10') for i in range(31)}
    carry = [('morning',str(i)) for i in range(4)] + [('close',str(i)) for i in range(3)]
    sample = [(h,str(i)) for h in w5.HORIZONS for i in range(5,8)]
    gate = w5.replay_projection(profiles, sample, 200, 1200, 100,
                                inherited=carry, limit=w5.RESUME_LIMIT)
    assert gate['sampled_units'] == 6 and gate['limit_seconds'] == w5.RESUME_LIMIT
    assert gate['remaining_proxy_cpu_seconds']['r50_remaining'] == (62-7-6)*200
    assert gate['projected_seconds'] == pytest.approx(200+3600+sum(
        gate['remaining_proxy_cpu_seconds'].values())/12)
    with pytest.raises(ContractError):
        w5.replay_projection(profiles, [*sample[:-1],carry[0]], 200, 1200, 100,
                             inherited=carry, limit=w5.RESUME_LIMIT)


def test_parallel_fold_evaluation_preserves_the_signed_fold_order():
    contract = load_contract()
    plan = [dict(j, stopping_rule='D8') for j in jobs(contract, 2)]
    options = dict(workers=4, cohort_window=2, path_factory=PathProbe, evaluation_workers=2)
    reference = run_cohort_queue(contract, plan, **options)
    parallel = run_cohort_queue(contract, plan, **options, fold_parallel=True, bin_slots=2)
    assert [w5.first.payload(x) for x in parallel] == [w5.first.payload(x) for x in reference]


def test_second_resume_admits_three_cohorts_from_the_measured_scope():
    state = w5.resident_admission(38_005_432_320, 2, 1 << 30)
    assert state['cohort_window'] == 3
    assert state['projected_peak_bytes']['3'] < 80 << 30 < state['projected_peak_bytes']['4']
    with pytest.raises(ContractError, match='内存余量'):
        w5.resident_admission(38_005_432_320, 2, 68 << 30)


def test_second_resume_uses_signed_first_rung_without_calling_the_gate(monkeypatch):
    plan = dict(manifests={h: {'horizon': h} for h in w5.HORIZONS}, speed_gate_seconds=None)
    signed = {h: {h + '-carry': dict(status='development_checkpoint', stopped_iteration=50)}
              for h in w5.HORIZONS}
    dispatched, objects = {}, {}

    def jobs(manifest, *args):
        return [dict(id=uid, unit=dict(candidates=[dict(candidate_id=uid, max_bin=63)]))
                for uid in (manifest['horizon'] + '-carry', manifest['horizon'] + '-new')]

    def phase(name, manifest, pending, through, **kwargs):
        dispatched[name] = list(pending)
        return {j['id']: dict(status='development_checkpoint', stopped_iteration=through)
                for j in pending}, {}

    def unexpected(*args, **kwargs):
        pytest.fail('Second resume has no speed gate')

    monkeypatch.setattr(w5, 'jobs_for', jobs)
    monkeypatch.setattr(w5, 'speed_gate', unexpected)
    monkeypatch.setattr(w5, 'halving', lambda rows, through: dict(survivors=sorted(rows)[:1]))
    monkeypatch.setattr(w5, 'protection', lambda row: row)
    monkeypatch.setattr(w5, 'summarize_audits', lambda rows: {})
    monkeypatch.setattr(w5, 'm10_jobs', lambda *args, **kwargs: [])
    run = SimpleNamespace(store=SimpleNamespace(put=objects.__setitem__),
        ledger=SimpleNamespace(candidates={}), contract=SimpleNamespace(contract_hash=lambda: 'contract'),
        phase=phase, check_time=lambda: None)
    data = dict.fromkeys((*w5.HORIZONS, 'm10'), {})
    assert w5.business(plan, run, data, [], {}, lambda: 0, inherited=signed) == 'await_sharpe_threshold'
    for h in w5.HORIZONS:
        assert [j['id'] for j in dispatched[h + '-50']] == [h + '-new']
        assert dispatched[h + '-100'][0]['prefix'] == signed[h][h + '-carry']
    assert objects['m10/manifest.json']['purpose'] == 'evaluation_only'
    assert objects['result.json']['speed_gate'] is None
