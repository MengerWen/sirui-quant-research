from dataclasses import replace
from pathlib import Path
import sys
import threading

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import _produce_pair_candidate_source
from algobench.formal_pair_execution import plan_pair_execution
from algobench.formal_pair_reducers import PairReductionPlan, PairReducerSink, PAIR_REDUCER_STREAM_COLUMNS
from algobench.formal_pairing import PairCandidateBatchConfig
from algobench.formal_response_engine import ArrayLocalBestPairReducer, build_pair_stock_context
from snapshot.resource_ledger import ResourceLedger
from diagnose_sse_bbo_tail import non_bbo_identity
from sse_non_bbo_reducers import ParallelReducers

sys.path.insert(0, str(Path.cwd()/'因子/algobench/tests'))
from test_formal_pair_reducers import _store, _artifacts, _ts, PARAMS


def case(tmp_path):
    lifecycle, prestate, source, original = _store(tmp_path, replacements=9, include_groups=True)
    lifecycle['terminal_ts'] = _ts(100)
    prestate = pd.concat([pd.DataFrame(dict(seq=[5, 6], event_leg=['order']*2,
        action_order_id=[999, 998], spread_ticks_pre=[200.]*2)), prestate], ignore_index=True)
    prestate['event_pos'] = np.arange(len(prestate))
    prestate['channel_no'] = 2014
    prestate['ts'] = [_ts(int(value)) for value in prestate.seq]
    prestate['best_bid_tick_pre'] = [9900., 9950., 9950., 9950.]
    prestate['best_ask_tick_pre'] = [10400., 10400., 10350., 10350.]
    response = PairReductionPlan.from_parameter_specs([
        ('best_quote_response', replace(PARAMS, registered_logic=logic))
        for logic in ('best_quote_response_own_bbo', 'best_quote_response_opposite_bbo')])
    plan = replace(original.plan, signatures=tuple(sorted(set(original.plan.signatures+response.signatures))),
        transform_specs=response.transform_specs, response_plan=response.response_plan)
    assert not plan.bbo_specs
    context = _artifacts(lifecycle, prestate, source)
    context = replace(context, pair_stock_context=build_pair_stock_context(context, include_responses=True))
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        max_wall_seconds=60., projected_columns=PAIR_REDUCER_STREAM_COLUMNS,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=3))
    def new_sink():
        sink = PairReducerSink(plan, response_execution_mode='optimized', capture_exactness_evidence=True,
            enable_adaptive_response_prelookup=True)
        sink.bind_context(context)
        return sink
    def produce(sink, **options):
        return _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(sink,),
            **dict(kwargs, **options))
    return new_sink, produce


@pytest.mark.parametrize('workers', [2, 4])
@pytest.mark.parametrize('fingerprint', [False, True])
def test_original_reducers_preserve_complete_results_across_batch_barriers(tmp_path, monkeypatch, workers, fingerprint):
    new_sink, produce = case(tmp_path)
    reference = produce(new_sink(), compute_logical_fingerprint=fingerprint)
    threads = set()
    original = ArrayLocalBestPairReducer.consume_arrays
    def observed(self, value):
        threads.add(threading.current_thread().name)
        return original(self, value)
    monkeypatch.setattr(ArrayLocalBestPairReducer, 'consume_arrays', observed)
    candidate = new_sink()
    previous = candidate.consume_view
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 16*1024**3)
    with ledger.acquire(1, 1024, label='stock'):
        with ParallelReducers(candidate, workers, ledger=ledger) as pool:
            actual = produce(candidate, compute_logical_fingerprint=fingerprint)
            assert pool.summary()['batches'] > 1
            assert not pool.jobs
        assert ledger.snapshot()['active_slots'] == 1
    assert candidate.consume_view == previous
    assert ledger.snapshot()['active_slots'] == 0
    assert any(name.startswith('non-bbo-reducer') for name in threads)
    assert non_bbo_identity(actual._pair_reduction_result) == non_bbo_identity(reference._pair_reduction_result)
    assert actual.summary.logical_fingerprint == reference.summary.logical_fingerprint
    assert actual.stats.candidate_row_count == reference.stats.candidate_row_count


def test_transform_failure_is_retained_and_pool_releases_original_state(tmp_path):
    new_sink, produce = case(tmp_path)
    reference, candidate = new_sink(), new_sink()
    spec = next(iter(reference.transform_reducers))
    method = 'consume_response' if hasattr(reference.transform_reducers[spec], 'consume_response') else 'consume_arrays'
    def fail(*args):
        raise ValueError('bounded transform failure')
    setattr(reference.transform_reducers[spec], method, fail)
    setattr(candidate.transform_reducers[spec], method, fail)
    expected = produce(reference)
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 16*1024**3)
    with ParallelReducers(candidate, 2, ledger=ledger):
        actual = produce(candidate)
    assert non_bbo_identity(actual._pair_reduction_result) == non_bbo_identity(expected._pair_reduction_result)
    assert getattr(candidate.transform_reducers[spec], method) is fail
    assert ledger.snapshot()['active_slots'] == 0


def test_local_failure_is_raised_after_workers_finish_and_lease_is_released(tmp_path):
    new_sink, produce = case(tmp_path)
    candidate = new_sink()
    reducer = next(iter(candidate.locals.values()))
    def fail(*args):
        raise RuntimeError('local reducer failed')
    reducer.consume_arrays = fail
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 16*1024**3)
    with pytest.raises(RuntimeError, match='local reducer failed'):
        with ParallelReducers(candidate, 2, ledger=ledger):
            produce(candidate)
    assert reducer.consume_arrays is fail
    assert ledger.snapshot()['active_slots'] == 0


def test_parallel_reducers_respect_existing_parent_slots(tmp_path):
    new_sink, _ = case(tmp_path)
    sink = new_sink()
    previous = sink.consume_view
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 16*1024**3)
    with ledger.acquire(3, 1024, label='stock'):
        with pytest.raises(MemoryError, match='原父'):
            ParallelReducers(sink, 2, ledger=ledger)
        assert ledger.snapshot()['active_slots'] == 3
    assert sink.consume_view == previous
