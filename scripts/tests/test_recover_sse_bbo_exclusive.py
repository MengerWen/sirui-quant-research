from concurrent.futures import Future
from dataclasses import replace, fields
from contextlib import contextmanager
import json
from pathlib import Path
import pickle
import sys

import numpy as np
import pandas as pd
import pytest

import recover_sse_bbo_exclusive as exclusive
from algobench.formal_engine import _produce_pair_candidate_source
from algobench.formal_pair_reducers import PairReductionPlan, PairReducerSink, PAIR_REDUCER_STREAM_COLUMNS
from algobench.formal_pair_execution import plan_pair_execution
from algobench.formal_pairing import PairCandidateBatchConfig
from algobench.formal_pair_shard_execution import PairShardExecution
from algobench.formal_response_engine import build_pair_stock_context
from snapshot.resource_ledger import ResourceLedger

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'因子/algobench/tests'))
from test_formal_pair_reducers import _store, _artifacts, _ts, PARAMS


class InlinePool:
    def __init__(self, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def submit(self, function, task):
        future = Future()
        try: future.set_result(pickle.loads(pickle.dumps(function(task))))
        except BaseException as error: future.set_exception(error)
        return future


@pytest.mark.parametrize('fingerprint', [False, True])
@pytest.mark.parametrize('legacy_checkpoints', [False, True])
def test_complete_sides_preserve_canonical_results_and_reuse_legacy_checkpoints(
        tmp_path, monkeypatch, fingerprint, legacy_checkpoints):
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
        ('best_quote_response', replace(PARAMS, contract_version=2, lambda42=.001,
            registered_logic=logic, matching='match_global1to1'))
        for logic in ('best_quote_response_own_bbo', 'best_quote_response_opposite_bbo')]+[
        ('best_quote_response', replace(PARAMS, registered_logic='best_quote_response_own_bbo'))])
    plan = replace(original.plan, signatures=tuple(sorted(set(original.plan.signatures+response.signatures))),
        bbo_specs=response.bbo_specs, transform_specs=response.transform_specs, response_plan=response.response_plan)
    context = _artifacts(lifecycle, prestate, source)
    context = replace(context, pair_stock_context=build_pair_stock_context(context, include_responses=True))
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        max_wall_seconds=60., projected_columns=PAIR_REDUCER_STREAM_COLUMNS,
        compute_logical_fingerprint=fingerprint,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=3))
    def new_sink():
        sink = PairReducerSink(plan, response_execution_mode='optimized', capture_exactness_evidence=True,
            enable_adaptive_response_prelookup=True)
        sink.bind_context(context)
        return sink
    reference, candidate = new_sink(), new_sink()
    expected = _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(reference,), **kwargs)
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 16*1024**3)
    settings = PairShardExecution(enabled=True, max_shards=3, input_rows=1, minimum_input_rows=1,
        minimum_candidate_pairs=1, target_pairs_per_shard=1, ledger=ledger,
        bbo_side_partition_minimum_pairs=1, bbo_checkpoint_root=str(tmp_path/'checkpoints'),
        bbo_checkpoint_scratch=str(tmp_path/'checkpoint-hot'), bbo_checkpoint_contract='frozen-test-contract')
    if legacy_checkpoints:
        monkeypatch.setattr('concurrent.futures.ProcessPoolExecutor', InlinePool)
        monkeypatch.setattr(exclusive.parallel.mp, 'get_all_start_methods', lambda:['fork'])
        monkeypatch.setattr(exclusive.parallel.mp, 'get_context', lambda name:None)
        monkeypatch.setattr('snapshot.resource_ledger.scope_memory_headroom', lambda **kwargs:64*1024**3)
        with ledger.acquire(1, 1024, label='stock'):
            exclusive.parallel.produce_parallel_production_pairs(lifecycle=lifecycle, prestate=prestate,
                context=context, sink=new_sink(), settings=settings, **kwargs)
        monkeypatch.setattr('algobench.formal_bbo_side_execution.BboSideSink',
            lambda *a, **k:pytest.fail('完整侧必须复用原生断点'))
    with ledger.acquire(1, 1024, label='stock'):
        observed = exclusive.produce_complete_sides(lifecycle=lifecycle, prestate=prestate,
            context=context, sink=candidate, settings=settings, **kwargs)
        assert ledger.snapshot()['active_slots'] == 1
        assert ledger.snapshot()['reserved_bytes'] == 1024
    assert ledger.snapshot()['active_slots'] == 0
    assert observed.summary.logical_fingerprint == expected.summary.logical_fingerprint
    for field in fields(expected.stats):
        if field.name.endswith('_count'):
            assert getattr(observed.stats, field.name) == getattr(expected.stats, field.name)
    for name in ['local_best', 'transformed_local_best']:
        for key, frame in getattr(reference.result, name).items():
            pd.testing.assert_frame_equal(getattr(candidate.result, name)[key], frame, check_exact=True)
    assert candidate.result.burst_evidence == reference.result.burst_evidence
    for key, result in reference.result.bbo_results.items():
        actual = candidate.result.bbo_results[key]
        pd.testing.assert_frame_equal(actual.matches, result.matches, check_exact=True)
        np.testing.assert_array_equal(actual.best_positive.view(np.uint64), result.best_positive.view(np.uint64))
        for name in ['positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges', 'matched_edges']:
            assert actual.telemetry[name] == result.telemetry[name]
    records = candidate.result.telemetry_details['production_pair_bbo_side_records']
    assert len(records) == 4 and all(row['checkpoint_reused'] == legacy_checkpoints for row in records)
    assert candidate.result.telemetry_details['production_pair_admission']['child_processes'] == 0


def test_entry_binds_saved_probe_and_enforces_requested_checkpoint_reuse(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['recover_sse_bbo_exclusive.py', 'stock',
        '--date', '2026-07-28', '--code', '688825', '--stock-mode', 'candidate',
        '--expected-revision', 'production', '--helper-revision', 'helper',
        '--control', str(tmp_path), '--hot', str(tmp_path/'hot'), '--output', str(tmp_path/'output'),
        '--require-bbo-reuse'])
    monkeypatch.setattr(exclusive.subprocess, 'check_output', lambda *a, **k:Path(exclusive.__file__).read_bytes())
    monkeypatch.setattr(exclusive.production, 'revision', lambda revision:None)
    monkeypatch.setattr(exclusive.production, 'observe_scope_resources',
        lambda:dict(cpu_cores=16, memory_max_bytes=100*1024**3))
    monkeypatch.setattr(exclusive.production, 'load_preflight', lambda args:dict(content_sha256='preflight'))
    monkeypatch.setattr(exclusive.production, 'counter', lambda:None)
    monkeypatch.setattr(exclusive.production, 'delta', lambda before:dict(seconds=1))
    entered = []
    @contextmanager
    def require(enabled):
        entered.append(enabled)
        yield
    monkeypatch.setattr(exclusive.production, 'require_bbo_reuse', require)
    def stock(args, preflight):
        path=args.control/'probes'/(args.attempt+'.json');path.parent.mkdir()
        path.write_text(json.dumps(dict(records=[dict(passed=True)])))
        return dict(path='saved-probe', sha256='probe-sha')
    monkeypatch.setattr(exclusive.production, 'stock_probe', stock)
    saved = []
    monkeypatch.setattr(exclusive.production, 'save', lambda args, name, value:saved.append(value))
    exclusive.main()
    assert entered == [True]
    assert saved[0]['records'] == [dict(passed=True)]
    assert saved[0]['probe']['sha256'] == 'probe-sha'
    assert saved[0]['operation_revision'] == 'helper'
    assert saved[0]['factor_production_accepted'] is False


@pytest.mark.parametrize('compressed', [False, True])
def test_signed_stock_reference_reads_its_plain_or_compressed_diagnostic(compressed):
    calls = []
    def read(store, relative, *, optional):
        calls.append((relative.as_posix(), optional))
        if relative.suffix == '.json' and compressed:
            return None
        return dict(stocks=['signed-row'])
    value = exclusive.read_reference_json(read, object(), 'stock_diagnostics/2026-07-28.json')
    assert value == dict(stocks=['signed-row'])
    assert calls == [('stock_diagnostics/2026-07-28.json', True)] + (
        [('stock_diagnostics/2026-07-28.json.gz', False)] if compressed else [])


def test_reference_reader_propagates_integrity_errors_and_preserves_other_receipt_paths():
    def rejected(store, relative, *, optional):
        assert relative.as_posix() == 'stock_diagnostics/2026-07-28.json'
        raise ValueError('object integrity differs')
    with pytest.raises(ValueError, match='integrity'):
        exclusive.read_reference_json(rejected, object(), 'stock_diagnostics/2026-07-28.json')
    calls=[]
    exclusive.read_reference_json(lambda store, path, **options:calls.append((path.as_posix(), options)),
        object(), 'receipts/2026-07-28.json', optional=True)
    assert calls == [('receipts/2026-07-28.json', dict(optional=True))]
