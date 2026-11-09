from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sse340_search as search
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import load_contract, V2_CONFIG
from algobench.ml.szse344_evaluation import accumulator, evaluate_checkpoint
from algobench.ml.szse344_search import training_units
from algobench.ml.szse344_stopping import StandardErrorStopper


def record(value, iteration=50, fold='f1', values=None):
    values = [value*.9, value*1.1, value] if values is None else values
    total = accumulator(values)
    return dict(subset='all', strategy='L', q=.05, iteration=iteration, fold_id=fold,
        total=total, long=total.copy(), short=accumulator([]), expected_days=len(values),
        missing_days=0, missing_exit=0, return_basis='absolute', A_pending=False,
        unequal_days=0, benchmark=accumulator([.5]*len(values)), excess_long=accumulator([]))


def test_preparation_reuses_all_b6_methods_trees_and_folds_without_publishing():
    base = load_contract(V2_CONFIG)
    before = base.contract_hash()
    result = search.prepared_design(base, 'f'*64, 'a'*64)
    assert result['executable'] is False and result['unresolved']
    assert len(result['methods']) == 63 and len(result['second_stage_trees']) == 31
    assert result['halving_rounds'] == [50, 100, 150, 200]
    assert result['halving_tree_counts'] == [31, 16, 8, 4, 2]
    for manifest in result['manifests']:
        assert manifest['market'] == 'XSHG' and manifest['feature_count'] == 340
        assert len(manifest['candidates']) == 98 and len(training_units(manifest)) == 91
        assert manifest['fold_indices'] == [2, 5, 8, 11, 14]
    assert base.contract_hash() == before == '2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527'


def test_h5_compares_families_trees_and_all_checkpoints_with_frozen_unit_ties():
    candidates = [dict(candidate_id=cid, tree_id=tree, method_id=method, family=family,
        target_id=target, history_id='full_no_decay') for cid, tree, method, family, target in (
            ('a', 't1', 'R1', 'regression', 'R1'), ('b', 't2', 'R1', 'regression', 'R1'),
            ('c', 't1', 'LONG20', 'ranking', 'LONG20'))]
    manifest = dict(horizon='morning', stage=1, input_hash='bound', candidates=candidates)
    units = {c['candidate_id']: u['unit_id'] for u in training_units(manifest) for c in u['candidates']}
    results = {cid: dict(unit_id=units[cid], records=records) for cid, records in (
        ('a', [record(.001)]), ('b', [record(.002), record(.0001, iteration=100)]),
        ('c', [record(.003)]))}
    ranking = search.rank_methods(manifest, results)
    assert [(r['method_id'], r['rank']) for r in ranking] == [('LONG20', 1), ('R1', 2)]
    assert ranking[1]['tree_id'] == 't2' and ranking[1]['iteration'] == 50
    assert search.select_method(ranking)['method_id'] == 'LONG20'
    tied = [dict(r, mean_bp=30.) for r in reversed(ranking)]
    assert search.select_method(tied)['unit_id'] == min(r['unit_id'] for r in tied)
    with pytest.raises(ContractError, match='完整覆盖'):
        search.rank_methods(manifest, {k: v for k, v in results.items() if k != 'c'})


def test_h7_uses_stop_point_instead_of_best_historical_point():
    values = {
        'a': dict(stopped_iteration=100, stop_reason='halving_checkpoint', records=[record(.009, 50), record(.001, 100)]),
        'b': dict(stopped_iteration=50, stop_reason='complete_oof_patience', records=[record(.002, 50)]),
        'c': dict(stopped_iteration=100, stop_reason='halving_checkpoint', records=[record(.003, 100)])}
    result = search.halve_l5(values, 100)
    assert result['survivors'] == ['c', 'b']
    bad = deepcopy(values); bad['b']['stop_reason'] = 'halving_checkpoint'
    with pytest.raises(ContractError, match='合法'):
        search.halve_l5(bad, 100)


def test_h9_requires_same_checkpoint_sharpe_and_only_stops_its_horizon():
    values = {str(i): dict(tree_id='t'+str(i), records=[record(.001+i*.0001, 50),
        record(.001+i*.0001, 100), record(.02, 150, values=[-.4, .2, .26])]) for i in range(6)}
    result = search.select_members(values)
    assert result['status'] == 'frozen' and len(result['members']) == 5
    assert result['members'][0]['tree_id'] == 't5'
    assert all(r['iteration'] == 50 for r in result['members'])
    assert search.select_members(dict(list(values.items())[:4]))['status'] == 'insufficient_qualified_trees'


def test_h14_uses_best_l5_even_below_sharpe_gate():
    from run_sse340_search import best_close_checkpoint

    low_sharpe = [.26, -.4, .2]
    rows = [record(.001, 50), record(.02, 100, values=low_sharpe),
            record(.02, 150, values=low_sharpe)]
    best = best_close_checkpoint(rows)
    assert best['iteration'] == 100
    assert best['sharpe'] < 3


def test_excess_duplicate_or_missing_fold_data_cannot_be_selected():
    wrong = record(.001); wrong['return_basis'] = 'excess'
    with pytest.raises(ContractError, match='绝对'):
        search.l5_points([wrong])
    with pytest.raises(ContractError, match='重复折'):
        search.l5_points([record(.001), record(.002)])
    wrong = record(.001); wrong['missing_days'] = 1
    with pytest.raises(ContractError, match='覆盖'):
        search.l5_points([wrong])


def quote_block(day, blocked=False):
    flags = np.zeros(100, bool)
    flags[-1] = blocked
    return SimpleNamespace(trade_date=day, size=100, stock_codes=np.arange(100).astype(str),
        raw_return=np.linspace(-.01, .01, 100), short_return=np.linspace(.005, -.015, 100),
        mid_return=np.linspace(-.005, .015, 100), no_long=flags, no_short=np.zeros(100, bool))


def test_d20_fullmarket_l5_is_available_for_each_ranking_head():
    scores = [np.arange(100.)]*2
    blocks = [quote_block('2024-09-02'), quote_block('2024-09-03')]
    for side in ('long', 'short'):
        rows, daily = search.fullmarket_l5(dict(family='ranking', side=side, quantile=.2), scores, blocks)
        assert rows[0]['total']['n'] == 2 and len(daily) == 2
        assert all(r['value'] == r['L'] for r in daily)
        assert rows[0]['return_basis'] == 'absolute'


def test_d8_pending_a_requires_decision_without_changing_deep_stopper():
    candidate = dict(family='regression')
    blocks = [quote_block('2024-09-02', True), quote_block('2024-09-03')]
    records, _ = evaluate_checkpoint(candidate, [np.arange(100.)]*2, blocks)
    assert any(r.get('A_pending') for r in records)
    with pytest.raises(search.StoppingDecisionRequired, match='D8'):
        search.validate_stopping_scores(candidate, records)
    from algobench.ml.szse344_evaluation import checkpoint_summary
    scores = {(r['strategy'], r['q']): r for r in checkpoint_summary(records) if r['subset'] == 'all'}
    stopper = StandardErrorStopper(.1, (('L', .05), ('A', .05), ('L', .2), ('A', .2)))
    with pytest.raises(ContractError, match='at least two actual OOF days'):
        stopper.update(10, {k: scores[k] for k in stopper.lanes})


def test_signed_label_diagnostic_uses_only_eligible_rows_and_deterministic_scores():
    import pandas as pd
    from audit_sse340_search_admission import diagnostic_block
    frame = pd.DataFrame(dict(date=['2024-09-02']*3, code=['600002', '600001', '600003'],
        selection_eligible=[True, True, False], raw_return=[.001, .002, .003],
        short_return=[-.001, -.002, -.003], mid_return=[.003, .004, .005],
        no_long=[False, True, False], no_short=[False]*3))
    block, scores = diagnostic_block(frame)
    assert block.stock_codes.tolist() == ['600001', '600002']
    assert scores.argmax() == 0 and block.no_long[0]
    assert block.raw_return.tolist() == [.002, .001]


def test_d23_unequal_and_empty_legs_are_finite_d8_inputs():
    from sse340_evaluation import evaluate_search, portfolio_day
    blocks = [quote_block('2024-09-02', True), quote_block('2024-09-03')]
    scores = [np.arange(100.), np.arange(100.)]
    rows, daily = evaluate_search(dict(family='regression'), scores, blocks)
    a5 = next(r for r in daily if r['strategy'] == 'A' and r['q'] == .05)
    assert a5['L_trades'] != a5['S_trades']
    assert a5['value'] == (a5['L']+a5['S'])/2
    stopper = StandardErrorStopper(.1, (('L', .05), ('A', .05), ('L', .2), ('A', .2)))
    tracked = search.validate_stopping_scores(dict(family='regression'), rows)
    assert not stopper.update(10, {k: tracked[k] for k in stopper.lanes})
    block = blocks[0]
    mid = block.mid_return.copy()
    mid[-1] = np.nan
    val = portfolio_day(scores[0], block.raw_return, np.ones(100, bool), block.no_short,
                        q=.05, short_return=block.short_return, mid_return=mid)
    assert val['A_L_trades'] == 0 and val['A_L'] == 0.
    assert val['A'] == val['A_S']/2
    assert val['benchmark'] == mid[:-1].mean()


def test_shanghai_executable_manifest_can_promote_a_single_ranking_head():
    from run_sse340_search import load_contract, stage2_manifest, training_units as units
    contract = load_contract()
    design = search.prepared_design(contract, 'f'*64, 'a'*64, executable=True)
    first = design['manifests'][0]
    promoted = next(c for c in first['candidates'] if c['target_id'] == 'SHORT10')
    second = stage2_manifest(contract, first, promoted['method_id'], design['second_stage_trees'],
                             maximum=2300)
    assert design['executable'] and first['market'] == 'XSHG'
    assert len(units(first)) == 91
    assert len(units(second))+len(second['skipped_trees']) == 31
    assert all(len(u['candidates']) == 1 and u['candidates'][0]['target_id'] == 'SHORT10'
               for u in units(second))


def test_market_evaluation_worker_callbacks_are_serializable():
    import pickle
    from sse340_evaluation import evaluate_report, evaluate_search
    for evaluator in (evaluate_report, evaluate_search):
        assert pickle.loads(pickle.dumps(evaluator)) is evaluator
