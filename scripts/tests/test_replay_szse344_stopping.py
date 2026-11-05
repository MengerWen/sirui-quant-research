"""Checkpoint replay uses signed past information and explicit censoring."""
import math
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import replay_szse344_stopping as replay
from algobench.ml.contracts import ContractError


def score(mean=1., sd=2.):
    return dict(days=104, mean_bp=mean, t=math.sqrt(104) * mean / sd,
                sharpe=math.sqrt(252) * mean / sd)


def test_standard_errors_recover_sample_error_and_annualized_iid_scaling():
    values = np.linspace(-.002, .003, 104)
    original = replay.metrics(replay.accumulator(values))
    errors = replay.standard_errors(original)
    assert errors['mean_bp'] == pytest.approx(values.std(ddof=1) * 1e4 / math.sqrt(104))
    assert errors['sharpe'] == pytest.approx(math.sqrt((252 + original['sharpe'] ** 2 / 2) / 104))
    with pytest.raises(ContractError, match='identifiable'):
        replay.standard_errors(score(mean=0))
    with pytest.raises(ContractError, match='104-day'):
        replay.standard_errors(dict(original, days=103))


def test_threshold_uses_prior_qualified_best_errors_and_accumulates_small_gains():
    lane = ('L', .2)
    stop = replay.StandardErrorStopper(.1, [lane], .5)
    # With sd=sqrt(104), the initial mean error is exactly 1 bp.
    initial = score(mean=1., sd=math.sqrt(104))
    stop.update(10, {lane: initial})
    small = score(mean=1.25, sd=1.25 * math.sqrt(104))
    stop.update(20, {lane: small})
    assert stop.best[lane, 'mean_bp'] == 1.
    equal = score(mean=1.5, sd=1.5 * math.sqrt(104))
    stop.update(25, {lane: equal})
    assert stop.best[lane, 'mean_bp'] == 1.
    # Gain .6 exceeds the prior error times .5, but not the proposed error times .5.
    big = score(mean=1.6, sd=1.6 * math.sqrt(104))
    stop.update(30, {lane: big})
    assert stop.best[lane, 'mean_bp'] == 1.6
    assert stop.improved_at[lane] == 30
    assert not stop.update(220, {lane: big})
    assert stop.update(230, {lane: big})


def test_all_tracked_lanes_and_either_metric_refresh_patience():
    a, b = ('L', .2), ('A', .2)
    stop = replay.StandardErrorStopper(.1, [a, b], .25)
    first = score()
    stop.update(10, {a: first, b: first})
    better_sharpe = score(mean=1., sd=.1)
    assert not stop.update(200, {a: better_sharpe, b: first})
    assert not stop.update(390, {a: better_sharpe, b: first})
    assert stop.update(400, {a: better_sharpe, b: first})


def unit_fixture():
    row = dict(id='R1-S-morning-0.1', rate=.1, target='R1', tree='S', horizon='morning',
               stopped_iteration=210, ceiling=1000, stop_reason='complete_oof_patience',
               checkpoint_curve=[])
    for iteration in (10, 210):
        rows = [dict(score(), strategy=s, q=q, subset='all') for s, q in replay.LANES]
        row['checkpoint_curve'].append(dict(iteration=iteration, metrics=rows))
    d8 = dict(post_first_primary_best_variation={replay.lane_name(*lane):
              dict(mean_bp=dict(range=None)) for lane in replay.LANES})
    return row, d8


def test_censoring_keeps_unknown_stop_savings_and_terminal_losses_null():
    row, d8 = unit_fixture()
    row['checkpoint_curve'] = row['checkpoint_curve'][:1]
    row.update(stopped_iteration=10, ceiling=10, stop_reason='round_ceiling')
    result = replay.candidate_result(row, dict(family='regression'), d8, .5)
    assert result['censored'] and result['censor_boundary'] == 'round_ceiling'
    assert result['stopped_iteration'] is result['rounds_saved_fraction'] is None
    assert all(r['loss']['mean_bp'] is None for r in result['lanes'].values())
    summary = replay.summarize([result])
    assert summary['censored'] == 1 and summary['pooled_rounds_saved_fraction'] is None
    assert summary['units_any_mean_loss_exceeds_d8'] == 0


def test_best_mean_and_sharpe_are_selected_independently_before_stop():
    row, _ = unit_fixture()
    for m in row['checkpoint_curve'][0]['metrics']:
        m.update(mean_bp=3., sharpe=1.)
    for m in row['checkpoint_curve'][1]['metrics']:
        m.update(mean_bp=2., sharpe=2.)
    result = replay.best_before(row, 210)['L:0.2']
    assert result['mean_bp'] == dict(value=3., iterations=[10])
    assert result['sharpe'] == dict(value=2., iterations=[210])


def test_candidate_replay_cannot_run_before_all_r0_stops_match(monkeypatch):
    row, _ = unit_fixture()
    row['stopped_iteration'] = 220
    catalog = {row['id']: dict(unit=dict(candidates=[dict(family='regression')]))}
    monkeypatch.setattr(replay, 'load_signed_units', lambda: ({}, catalog, [row] * 54))
    monkeypatch.setattr(replay, 'candidate_result', lambda *a: pytest.fail('candidate replay before R0 gate'))
    with pytest.raises(ContractError, match='R0 differs'):
        replay.run()
