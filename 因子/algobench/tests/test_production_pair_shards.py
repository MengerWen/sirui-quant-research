from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_bbo_matching import BboEdgeAccumulator
from algobench.formal_pair_shard_execution import PairShardExecution
from algobench.formal_parallel_production_pairs import merge_local_frames, split_production_plan
from algobench.formal_pair_reducers import PairReductionPlan, PairScoreSignature, BurstReductionSpec, GroupReductionSpec
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger


def test_heavy_stock_slot_serializes_shared_children_and_releases_on_failure(tmp_path):
    from algobench.formal_parallel_production_pairs import heavy_production_slot
    ledger=ResourceLedger(str(tmp_path/'ledger'),16,80*1024**3)
    ledger.snapshot()
    settings=PairShardExecution(enabled=True,serialize_heavy_stocks=True,ledger=ledger)
    started,entered,release=threading.Event(),threading.Event(),threading.Event()
    def first():
        with pytest.raises(RuntimeError):
            with heavy_production_slot(settings):
                started.set();assert release.wait(3)
                raise RuntimeError('stock failed')
    def second():
        assert started.wait(2)
        with heavy_production_slot(settings):entered.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        left,right=pool.submit(first),pool.submit(second)
        try:
            assert started.wait(2)
            assert not entered.wait(.1)
            with heavy_production_slot(replace(settings,serialize_heavy_stocks=False)):
                assert not entered.is_set()
        finally:release.set()
        left.result(timeout=3);right.result(timeout=3)
    assert entered.is_set()


def test_contiguous_cuts_balance_estimated_work_without_reordering_anchors():
    from algobench.formal_parallel_production_pairs import contiguous_workload_cuts
    work = np.array([1]*90+[50]*10, dtype=np.int64)
    cuts = contiguous_workload_cuts(work, 3)
    assert cuts[0] == 0 and cuts[-1] == len(work)
    assert all(a <= b for a,b in zip(cuts,cuts[1:]))
    assert max(sum(work[a:b]) for a,b in zip(cuts,cuts[1:])) <= sum(work)/3+max(work)
    assert contiguous_workload_cuts(np.zeros(2,dtype=np.int64), 3) == (0,0,1,2)


def _graph_rows():
    # Duplicate graph keys include complete ties, score ties with different
    # action priorities, and a later better score. Winning payload is observable.
    return pd.DataFrame(dict(event=[0, 1, 0, 0, 1, 2, 2, 0], side=[0]*8,
        replacement=[10, 11, 10, 10, 11, 12, 12, 13],
        score=[.5, .6, .5, .5, .7, .8, .8, .9],
        action_ts=[100, 101, 100, 99, 101, 105, 105, 106],
        action_seq=[5, 6, 5, 4, 6, 8, 8, 9],
        cancel=[3, 4, 3, 2, 4, 5, 5, 6],
        new_ts=[90, 91, 999, 89, 91, 92, 999, 93],
        new_seq=[1, 2, 99, 1, 2, 3, 99, 4]))


def _append(graph, frame):
    graph.append(*(frame[name].to_numpy(dtype=np.float64 if name=='score' else np.int64)
        for name in ('event', 'side', 'replacement', 'score', 'action_ts', 'action_seq', 'cancel', 'new_ts', 'new_seq')))


@pytest.mark.parametrize('shards', [2, 3, 4, 8])
def test_graph_shards_preserve_complete_ties_source_ordinals_and_global_matching(shards):
    source = _graph_rows()
    reference = BboEdgeAccumulator()
    _append(reference, source)
    merged = BboEdgeAccumulator()
    for positions in np.array_split(np.arange(len(source)), shards):
        part = BboEdgeAccumulator()
        _append(part, source.iloc[positions])
        order = np.argsort(part.data[8, :part.count], kind='stable')
        merged.merge_graph(part.data[:, order], part.scores[order], part.source_count)
    ts, seq = np.array([10, 20, 30]), np.array([1, 2, 3])
    assert_frame_equal(merged.frame(ts, seq), reference.frame(ts, seq), check_exact=True)
    assert_frame_equal(merged.match(ts, seq, .1), reference.match(ts, seq, .1), check_exact=True)
    assert merged.source_count == len(source)
    assert merged.frame(ts, seq).loc[lambda row:row.replacement_order_id.eq(12), 'replacement_submit_ts'].tolist() == [92]


def test_local_winner_merge_keeps_contractual_tie_order_and_all_response_payloads():
    frame = pd.DataFrame(dict(cancel_order_id=[1, 1, 1, 2], cancel_seq=[2, 2, 2, 4],
        replacement_order_id=[11, 10, 9, 20], replacement_submit_seq=[3, 3, 3, 5],
        edge_score=[.5, .5, .5, np.nan], abs_delta_t_seconds=[.1, .1, .1, .1],
        response_source=['first', 'second', 'third', 'missing']))
    from algobench.formal_pairing import reduce_local_best
    expected = reduce_local_best(None, frame)
    for pieces in (2, 3, 4):
        merged = {}
        for positions in np.array_split(np.arange(len(frame)), pieces):
            merge_local_frames(merged, {'signature':reduce_local_best(None, frame.iloc[positions])})
        assert_frame_equal(merged['signature'], expected, check_exact=True)


def test_empty_shards_preserve_payload_schema_and_typed_empty_results():
    frame = pd.DataFrame(dict(cancel_order_id=[1], cancel_seq=[2], replacement_order_id=[3],
        replacement_submit_seq=[4], edge_score=[.5], abs_delta_t_seconds=[.1],
        response_action_ts=pd.to_datetime(['2024-01-02']), response_source=['own']))
    empty_response = frame[['response_action_ts', 'response_source']].iloc[:0]
    for parts in ((empty_response, frame, empty_response), (frame, empty_response),
                  (empty_response, frame.iloc[:0], empty_response)):
        merged = {}
        for part in parts:
            merge_local_frames(merged, {'response':part})
        expected = frame if any(len(part) for part in parts) else frame.iloc[:0]
        assert_frame_equal(merged['response'], expected, check_exact=True)


def test_shard_configuration_is_off_by_default_and_workload_threshold_changes_only_admission():
    settings = PairShardExecution(input_rows=1_000_000)
    assert settings.requested_shards(3_000_000_000) == 0
    enabled = replace(settings, enabled=True)
    assert enabled.requested_shards(99_999_999) == 0
    assert enabled.requested_shards(100_000_000) == 2
    assert replace(enabled, minimum_candidate_pairs=50_000_000).requested_shards(50_000_000) == 2
    assert enabled.requested_shards(300_000_000) == 3
    assert enabled.requested_shards(3_000_000_000) == 15
    assert replace(enabled, input_rows=1).requested_shards(3_000_000_000) == 0
    assert 'ledger' not in enabled.metadata() and 'input_rows' not in enabled.metadata()
    with pytest.raises(ValueError):
        replace(enabled, max_shards=16)


def test_stock_external_and_child_leases_share_one_budget_and_release_after_failure(tmp_path):
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 1000)
    started, finish = threading.Event(), threading.Event()
    def stock():
        started.set()
        assert finish.wait(10)
    with ThreadPoolExecutor(max_workers=4) as pool:
        shared = SharedCompute(pool, workers=4, memory_bytes=1000, resource_ledger=ledger)
        future = shared.try_submit(600, stock)
        assert started.wait(5)
        try:
            with ledger.acquire(3, 150, allow_fewer=True, label='shards') as child:
                assert child.slots == 2 and child.memory_bytes == 300
                assert shared.try_submit(200, lambda:None) is None
                with shared.external(1):
                    assert ledger.snapshot()['active_slots'] == 4
                    assert ledger.acquire(1) is None
                with pytest.raises(RuntimeError):
                    with ledger.acquire(1):
                        raise RuntimeError('worker failure')
        finally:
            finish.set()
        future.result(timeout=5)
    observed = ledger.snapshot()
    assert observed['active_slots'] == observed['reserved_bytes'] == 0
    assert observed['peak_slots'] == 4 and observed['peak_reserved_bytes'] == 900


def _reserve_from_independent_process(path, started, release, sender):
    ledger = ResourceLedger(path, 16, 1000)
    assert started.wait(10)
    with ledger.acquire(8, 50, allow_fewer=True, label='independent-process') as lease:
        sender.send(lease.slots)
        assert release.wait(10)
    sender.close()


def test_independent_processes_share_one_atomic_cpu_and_memory_envelope(tmp_path):
    import multiprocessing as mp
    if 'fork' not in mp.get_all_start_methods():
        pytest.skip('native file-lock admission needs Linux fork')
    ctx = mp.get_context('fork')
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 1000)
    started, release = ctx.Event(), ctx.Event()
    processes, readers = [], []
    with ledger.acquire(1, 400, label='stock'):
        try:
            for _ in range(2):
                reader, sender = ctx.Pipe(duplex=False)
                process = ctx.Process(target=_reserve_from_independent_process,
                    args=(ledger.path, started, release, sender))
                process.start()
                sender.close()
                processes.append(process)
                readers.append(reader)
            started.set()
            assert all(reader.poll(10) for reader in readers)
            assert sorted(reader.recv() for reader in readers) == [4, 8]
            snapshot = ledger.snapshot()
            assert snapshot['active_slots'] == snapshot['peak_slots'] == 13
            assert snapshot['reserved_bytes'] == snapshot['peak_reserved_bytes'] == 1000
            assert ledger.acquire(4) is None
            assert ledger.acquire(1, 1) is None
        finally:
            release.set()
            for process in processes:
                process.join(10)
                if process.is_alive():
                    process.terminate()
                    process.join(10)
            for reader in readers:
                reader.close()
        assert all(process.exitcode == 0 for process in processes)
    assert ledger.snapshot()['active_slots'] == ledger.snapshot()['reserved_bytes'] == 0


def test_actual_memory_headroom_reduces_shards_even_when_book_budget_is_free(tmp_path):
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 10000)
    with ledger.acquire(15, 100, allow_fewer=True, headroom_bytes=230) as lease:
        assert lease.slots == 2
        assert lease.memory_bytes == 200
    assert ledger.acquire(15, 100, allow_fewer=True, headroom_bytes=99) is None


@pytest.mark.parametrize('rows, expected_shards', [(992730, 4), (1252879, 3), (1, 15)])
def test_input_row_memory_forecast_bounds_total_stock_and_shard_reservations(tmp_path, rows, expected_shards):
    settings = PairShardExecution(enabled=True, input_rows=rows)
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 80*1024**3)
    with ledger.acquire(1, rows*20000, label='stock'):
        with ledger.acquire(15, settings.shard_memory_bytes(), allow_fewer=True) as lease:
            assert lease.slots == expected_shards
            assert ledger.snapshot()['reserved_bytes'] <= 80*1024**3
            assert ledger.snapshot()['active_slots'] <= 16
    assert ledger.snapshot()['active_slots'] == 0


@pytest.mark.parametrize('shards', [2, 3, 5])
def test_cancellation_partition_keeps_canonical_burst_groups_fingerprint_and_winners(tmp_path, monkeypatch, shards):
    from test_formal_pair_reducers import _store, _artifacts
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_pairing import PairCandidateBatchConfig
    from algobench.formal_response_engine import build_pair_stock_context
    import algobench.formal_parallel_production_pairs as parallel
    lifecycle, prestate, store, original = _store(tmp_path, replacements=9, include_groups=True)
    context = _artifacts(lifecycle, prestate, store)
    context = replace(context, pair_stock_context=build_pair_stock_context(context, include_responses=False))
    plan = original.plan
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=3))
    reference = PairReducerSink(plan, response_execution_mode='optimized')
    reference.bind_context(context)
    expected = _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(reference,), **kwargs)
    serial_plan, child_plan = split_production_plan(plan, {})
    assert serial_plan.burst_specs == plan.burst_specs and child_plan.burst_specs == ()
    serial_sink = PairReducerSink(serial_plan, response_execution_mode='optimized')
    serial_sink.bind_context(context)
    serial = _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(serial_sink,), **kwargs)
    monkeypatch.setattr(parallel, '_FORK_INPUT', dict(lifecycle=lifecycle, prestate=prestate,
        context=context, plan=child_plan, shards=shards,
        kwargs=dict(kwargs, compute_logical_fingerprint=False, collect_replacement_order_ids=False)))
    merged, rows = {}, []
    for index in range(shards):
        row = parallel._run_shard(index)
        import pickle
        row = pickle.loads(pickle.dumps(row))
        rows.append(row)
        merge_local_frames(merged, row['local_best'])
    assert sum(row['stats'].candidate_row_count for row in rows) == expected.stats.candidate_row_count
    for key, frame in reference.result.local_best.items():
        assert_frame_equal(merged[key], frame, check_exact=True)
    assert serial_sink.result.burst_evidence == reference.result.burst_evidence
    assert serial.summary.logical_fingerprint == expected.summary.logical_fingerprint
    np.testing.assert_array_equal(serial.summary.replacement_order_ids, expected.summary.replacement_order_ids)
    for name in ('split_groups', 'merge_groups'):
        for spec, groups in getattr(reference.result, name).items():
            for key, frame in groups.items():
                assert_frame_equal(getattr(serial_sink.result, name)[spec][key], frame, check_exact=True)


@pytest.mark.parametrize('own', [True, False])
def test_bbo_collector_graph_transfer_keeps_counts_support_and_final_matching(own):
    from test_formal_bbo_matching import _fixture, _pairs, _ts, PARAMS
    from algobench.formal_bbo_matching import BboResponseCollector
    artifacts = _fixture(side='B' if own else 'S', old_price=99 if own else 105)
    params = replace(PARAMS, registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo')
    reference, merged = (BboResponseCollector(artifacts, params) for _ in range(2))
    for value in (.4, .9, .9, np.nextafter(.9, 1.)):
        batch = _pairs(edge_score=[value], side=['B' if own else 'S'])
        reference.consume(batch)
        part = BboResponseCollector(artifacts, params)
        part.consume(batch)
        merged.merge_graph(part.export_graph())
    expected, observed = reference.finish(), merged.finish()
    assert_frame_equal(observed.matches, expected.matches, check_exact=True)
    np.testing.assert_array_equal(observed.best_positive.view(np.uint64), expected.best_positive.view(np.uint64))
    for key in ('positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges', 'matched_edges'):
        assert observed.telemetry[key] == expected.telemetry[key]


def test_disabled_path_returns_before_preparation_or_resource_access():
    from algobench.formal_parallel_production_pairs import produce_parallel_production_pairs
    assert produce_parallel_production_pairs(lifecycle=None, prestate=None, context=None,
        sink=None, settings=PairShardExecution()) is None


def test_concurrent_stock_keeps_existing_fork_input_and_uses_serial_path():
    from types import SimpleNamespace
    import algobench.formal_parallel_production_pairs as parallel
    sink = SimpleNamespace()
    with parallel._FORK_OWNER:
        assert parallel.produce_parallel_production_pairs(lifecycle=None, prestate=None,
            context=None, sink=sink, settings=PairShardExecution(enabled=True)) is None
    assert sink._production_shard_admission['reason'] == 'process_fork_input_in_use'
    assert not parallel._FORK_OWNER.locked()


def test_pending_heavy_stock_admission_drains_capacity_without_preempting_active_work(tmp_path):
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 1000)
    with ledger.acquire(1, 200, label='heavy-stock'):
        other = ledger.acquire(2, 400, label='already-running')
        with ledger.child_admission() as token:
            assert token is not None
            assert ledger.acquire(1, 100, label='new-stock') is None
            with ledger.child_admission() as second:
                assert second is None
            other.release()
            with ledger.acquire(3, 200, allow_fewer=True, admission_token=token) as children:
                assert children.slots == 3
                assert ledger.snapshot()['active_slots'] == 4
        with ledger.acquire(1, 100):
            assert ledger.snapshot()['active_slots'] == 2
    assert 'child_admission' not in ledger.snapshot()


def test_output_comparison_detects_one_bit_signed_zero_missing_and_dtype():
    from compare_production_pair_stock import frame_bit_comparison
    frame = pd.DataFrame({'value': [1., 0., np.nan]})
    assert frame_bit_comparison(frame, frame.copy())['passed']
    for row, value in ((0, np.nextafter(1., 2.)), (1, -0.), (2, 0.)):
        candidate = frame.copy()
        candidate.loc[row, 'value'] = value
        assert not frame_bit_comparison(frame, candidate)['passed']
    assert not frame_bit_comparison(frame, frame.astype('float32'))['passed']
    nan_payloads = np.array([0x7ff8000000000001, 0x7ff8000000000002], dtype=np.uint64).view(np.float64)
    assert not frame_bit_comparison(pd.DataFrame({'value':nan_payloads[:1]}),
        pd.DataFrame({'value':nan_payloads[1:]}))['passed']


def _pair_scientific_receipt():
    return dict(pair_candidate_logical_fingerprint='pair-fingerprint',
        pair_candidate_replacement_order_id_count=1, pair_candidate_replacement_order_ids_hash='order-ids',
        pair_candidate_schema_version='pair_candidates_v5', candidate_policy_schema_version='fixed_candidate_policy_v1',
        candidate_policy_hash='policy', quantity_gate_fraction=.1, ordinary_price_hard_gate=False,
        price_semantics_version='continuous_price_no_hard_gate_v1', pair_no_event_cap=True)


def test_stock_comparison_checks_all_auxiliary_audits_and_input_identity(tmp_path):
    import copy, json
    from compare_production_pair_stock import compare_stock
    roots = [tmp_path/name for name in ('reference', 'candidate')]
    payload = dict(date='2024-01-02', code='000001', scientific_identity={'runtime':'frozen'},
        revision='source', measurements={}, burst_evidence={'lifecycle':'identity'},
        old=dict(exactness_evidence={}, factor_telemetry=[], pair_reduction_counts={}, pair_reduction_telemetry={},
            **_pair_scientific_receipt()),
        cancel=dict(input_hash='input', input_rows=3, results={side:[{}, {'count':1}] for side in ('buy','sell')}),
        depth=[{}, {'count':1}])
    for root in roots:
        root.mkdir()
        for name in ('factors.parquet', 'old-output.parquet'):
            pd.DataFrame({'value':[.5]}).to_parquet(root/name)
        (root/'result.json').write_text(json.dumps(payload))
    assert compare_stock(*roots)['passed']
    for kind in ('input', 'buy', 'sell', 'depth', 'replacement_ids', 'pair_policy', 'missing_pair_receipt'):
        changed = copy.deepcopy(payload)
        if kind == 'input': changed['cancel']['input_hash']='different'
        elif kind == 'depth': changed['depth'][1]['count']=2
        elif kind == 'replacement_ids': changed['old']['pair_candidate_replacement_order_ids_hash']='different'
        elif kind == 'pair_policy': changed['old']['candidate_policy_hash']='different'
        elif kind == 'missing_pair_receipt': del changed['old']['pair_candidate_replacement_order_ids_hash']
        else: changed['cancel']['results'][kind][1]['count']=2
        (roots[1]/'result.json').write_text(json.dumps(changed))
        assert not compare_stock(*roots)['passed']


def test_arrow_output_comparison_preserves_integer_lists_nulls_and_float_bits():
    import pyarrow as pa
    from compare_production_pair_stock import table_bit_comparison
    table = pa.table({'score':[0., 1., np.nan, None], 'ids':[[2**60], [], None, [1, 2]],
        'order':pa.array([2**60, None, 2, 3], type=pa.int64())})
    assert table_bit_comparison(table, table.combine_chunks())['passed']
    for values in ([0., np.nextafter(1., 2.), np.nan, None], [-0., 1., np.nan, None],
                   [0., 1., None, None]):
        candidate = table.set_column(0, 'score', pa.array(values, type=pa.float64()))
        assert not table_bit_comparison(table, candidate)['passed']
    candidate = table.set_column(1, 'ids', pa.array([[2**60+1], [], None, [1, 2]]))
    assert not table_bit_comparison(table, candidate)['passed']
    nan_payloads = np.array([0x7ff8000000000001, 0x7ff8000000000002], dtype=np.uint64).view(np.float64)
    assert not table_bit_comparison(pa.table({'value':pa.array(nan_payloads[:1])}),
        pa.table({'value':pa.array(nan_payloads[1:])}))['passed']


def test_stock_comparison_reads_derived_columns_beyond_declared_hashes(tmp_path):
    import copy, hashlib, json
    import pyarrow as pa
    from algobench.formal_derived_fragments import write_derived_fragment, RAW_BANK_AUDIT_SCHEMAS
    from compare_production_pair_stock import compare_stock
    roots = [tmp_path/name for name in ('a', 'b')]
    payload = dict(date='2024-01-02', code='000001', scientific_identity={'runtime':'frozen'},
        revision='source', measurements={}, burst_evidence={'lifecycle':'identity'},
        old=dict(exactness_evidence={}, factor_telemetry=[], pair_reduction_counts={}, pair_reduction_telemetry={},
            **_pair_scientific_receipt()),
        cancel=dict(input_hash='input', input_rows=3, results={side:[{}, {'count':1}] for side in ('buy','sell')}),
        depth=[{}, {'count':1}])
    def save(root, score, run_id):
        row = dict(date=payload['date'], code=payload['code'], episode_id=1, replacement_order_id=11,
            W=score, episode_end_seq=101, replacement_submit_seq=99, source_order_id=21)
        fragment = write_derived_fragment(root/'derived', run_id=run_id, kind='f40_matching_edges',
            date=payload['date'], code=payload['code'],
            table=pa.Table.from_pylist([row], schema=RAW_BANK_AUDIT_SCHEMAS['f40_matching_edges']),
            schema_version='f40_matching_edges_v1', logical_fingerprint='same-declared-fingerprint')
        value = copy.deepcopy(payload)
        value['old']['derived_fragments'] = [fragment.as_payload()]
        (root/'result.json').write_text(json.dumps(value))
        path = Path(fragment.path)
        (root/'retained.json').write_text(json.dumps([dict(local_path=str(path),
            bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())]))
    from pathlib import Path
    for root in roots:
        root.mkdir()
        for name in ('factors.parquet', 'old-output.parquet'):
            pd.DataFrame({'value':[.5]}).to_parquet(root/name)
        save(root, 0., root.name)
    assert compare_stock(*roots)['passed']
    save(roots[1], -0., 'changed')
    result = compare_stock(*roots)
    assert result['scientific']['derived_receipts']
    assert not result['passed'] and not result['outputs']['derived:f40_matching_edges']['passed']


@pytest.mark.parametrize('bbo', [False, True])
@pytest.mark.parametrize('real_processes', [False, True])
@pytest.mark.parametrize('fingerprint', [False, True])
@pytest.mark.parametrize('bounded_bbo', [False, True])
def test_production_glue_merges_children_checks_counts_and_releases_budget(tmp_path, monkeypatch, bbo, real_processes, fingerprint, bounded_bbo):
    from concurrent.futures import Future
    from test_formal_pair_reducers import _store, _artifacts, _ts, PARAMS
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_pair_reducers import PairReducerSink, PAIR_REDUCER_STREAM_COLUMNS
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pairing import PairCandidateBatchConfig
    from algobench.formal_response_engine import build_pair_stock_context
    import algobench.formal_parallel_production_pairs as parallel
    class InlinePool:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def submit(self, fn, index):
            import pickle
            future = Future()
            try: future.set_result(pickle.loads(pickle.dumps(fn(index))))
            except BaseException as error: future.set_exception(error)
            return future
    if real_processes:
        if 'fork' not in parallel.mp.get_all_start_methods():
            pytest.skip('the production process path requires Linux fork')
    else:
        monkeypatch.setattr('concurrent.futures.ProcessPoolExecutor', InlinePool)
        monkeypatch.setattr(parallel.mp, 'get_all_start_methods', lambda:['fork'])
        monkeypatch.setattr(parallel.mp, 'get_context', lambda name:None)
    if bounded_bbo:
        def reject_graph_transfer(*args, **kwargs):
            raise AssertionError('完整侧匹配只传结果，不传候选图')
        monkeypatch.setattr('algobench.formal_bbo_matching.BboResponseCollector.export_graph', reject_graph_transfer)
        monkeypatch.setattr('algobench.formal_bbo_matching.BboResponseCollector.merge_graph', reject_graph_transfer)
    monkeypatch.setattr('snapshot.resource_ledger.scope_memory_headroom', lambda **kwargs:64*1024**3)
    lifecycle, prestate, source, original = _store(tmp_path, replacements=9, include_groups=True)
    plan = original.plan
    if bbo:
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
        plan = replace(plan, signatures=tuple(sorted(set(plan.signatures+response.signatures))),
            bbo_specs=response.bbo_specs, transform_specs=response.transform_specs,
            response_plan=response.response_plan)
    context = _artifacts(lifecycle, prestate, source)
    context = replace(context, pair_stock_context=build_pair_stock_context(context, include_responses=bbo))
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        max_wall_seconds=60., projected_columns=PAIR_REDUCER_STREAM_COLUMNS,
        compute_logical_fingerprint=fingerprint,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=3))
    reference, sink = (PairReducerSink(plan, response_execution_mode='optimized',
        capture_exactness_evidence=True, enable_adaptive_response_prelookup=True) for _ in range(2))
    for current in (reference, sink): current.bind_context(context)
    expected = _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(reference,), **kwargs)
    share_bbo_workers = bbo and bounded_bbo
    ledger = ResourceLedger(str(tmp_path/'ledger'), 5 if share_bbo_workers else 4, 16*1024**3)
    settings = PairShardExecution(enabled=True, max_shards=4 if share_bbo_workers else 3, input_rows=1, minimum_input_rows=1,
        minimum_candidate_pairs=1, target_pairs_per_shard=1, ledger=ledger,
        bbo_side_partition_minimum_pairs=1 if bounded_bbo else 0,
        bbo_parallel_specifications=share_bbo_workers)
    if bbo and bounded_bbo:
        settings=replace(settings,bbo_checkpoint_root=str(tmp_path/'checkpoints'),
            bbo_checkpoint_scratch=str(tmp_path/'checkpoint-hot'),bbo_checkpoint_contract='frozen-test-contract')
    with ledger.acquire(1, 1024, label='stock'):
        observed = parallel.produce_parallel_production_pairs(lifecycle=lifecycle, prestate=prestate,
            context=context, sink=sink, settings=settings, **kwargs)
        assert ledger.snapshot()['active_slots'] == 1
    assert parallel._FORK_INPUT is None and ledger.snapshot()['active_slots'] == 0
    if real_processes:
        assert all(row['arrow_cpu_threads'] == row['arrow_io_threads'] == 1
            for row in sink.result.telemetry_details['production_pair_shard_records'])
    assert sink.result.burst_evidence == reference.result.burst_evidence
    assert observed.summary.logical_fingerprint == expected.summary.logical_fingerprint
    for key, frame in reference.result.local_best.items():
        assert_frame_equal(sink.result.local_best[key], frame, check_exact=True)
    for key, frame in reference.result.transformed_local_best.items():
        assert_frame_equal(sink.result.transformed_local_best[key], frame, check_exact=True)
    assert sink.result.telemetry_details.get('response_winner_exactness_evidence') == reference.result.telemetry_details.get('response_winner_exactness_evidence')
    if bbo:
        assert all(row['response_evaluator']['response_adaptive_prelookup_enabled']
            for row in sink.result.telemetry_details['response_execution_shards'])
    for key, value in reference.result.bbo_results.items():
        actual = sink.result.bbo_results[key]
        assert_frame_equal(actual.matches, value.matches, check_exact=True)
        np.testing.assert_array_equal(actual.best_positive.view(np.uint64), value.best_positive.view(np.uint64))
        for name in ('positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges', 'matched_edges'):
            assert actual.telemetry[name] == value.telemetry[name]
    if bbo:
        assert any(value.telemetry['matching_graph_edges'] for value in reference.result.bbo_results.values()), {
            str(key):value.telemetry for key,value in reference.result.bbo_results.items()}
        records = sink.result.telemetry_details.get('production_pair_bbo_side_records', [])
        if bounded_bbo:
            assert len(records) == 2*len(plan.bbo_specs)
            assert sink.result.telemetry_details['production_pair_bbo_max_scheduled_tasks'] == 4
            assert {row['side'] for row in records} == {'B', 'S'}
            assert all(row['transferred_graph_edges'] == 0 for row in records)
            assert all(row['checkpoint_reused'] is False for row in records)
            resumed=PairReducerSink(plan,response_execution_mode='optimized',capture_exactness_evidence=True,
                enable_adaptive_response_prelookup=True)
            resumed.bind_context(context)
            monkeypatch.setattr('algobench.formal_bbo_side_execution.BboSideSink',
                lambda *a,**k:pytest.fail('complete BBO sides must resume without graph evaluation'))
            with ledger.acquire(1,1024,label='resumed-stock'):
                parallel.produce_parallel_production_pairs(lifecycle=lifecycle,prestate=prestate,
                    context=context,sink=resumed,settings=settings,**kwargs)
            for key,value in reference.result.bbo_results.items():
                actual=resumed.result.bbo_results[key]
                assert_frame_equal(actual.matches,value.matches,check_exact=True)
                np.testing.assert_array_equal(actual.best_positive.view(np.uint64),value.best_positive.view(np.uint64))
            reused=resumed.result.telemetry_details['production_pair_bbo_side_records']
            assert all(row['checkpoint_reused'] and row['response_seconds']==row['matching_seconds']==0 for row in reused)
            assert all('historical_cost' in row for row in reused)
        else:
            assert records == []
    assert not parallel._FORK_OWNER.locked()


def test_shard_initializer_caps_arrow_threads_and_detaches_parent_progress():
    import pyarrow as pa
    from algobench.formal_parallel_production_pairs import _initialize_production_shard
    from snapshot.scheduler import _ACTIVE_WORKER_PROGRESS
    previous_cpu, previous_io = pa.cpu_count(), pa.io_thread_count()
    token = _ACTIVE_WORKER_PROGRESS.set(object())
    try:
        pa.set_cpu_count(4)
        pa.set_io_thread_count(4)
        _initialize_production_shard()
        assert pa.cpu_count() == pa.io_thread_count() == 1
        assert _ACTIVE_WORKER_PROGRESS.get() is None
    finally:
        _ACTIVE_WORKER_PROGRESS.reset(token)
        pa.set_cpu_count(previous_cpu)
        pa.set_io_thread_count(previous_io)


@pytest.mark.parametrize('headroom', [0, 3*1024**3])
def test_large_bbo_waits_for_two_admitted_children_and_releases_partial_grant(tmp_path, monkeypatch, headroom):
    from types import SimpleNamespace
    from test_formal_pair_reducers import _store, PARAMS
    import algobench.formal_parallel_production_pairs as parallel
    lifecycle, prestate, _, _ = _store(tmp_path, replacements=9)
    plan = PairReductionPlan.from_parameter_specs([('best_quote_response', replace(PARAMS,
        contract_version=2, lambda42=.001, registered_logic='best_quote_response_own_bbo',
        matching='match_global1to1'))])
    sink = SimpleNamespace(plan=plan, response_execution_mode='optimized')
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 16*1024**3)
    settings = PairShardExecution(enabled=True, max_shards=3, input_rows=1, minimum_input_rows=1,
        minimum_candidate_pairs=1, target_pairs_per_shard=1, ledger=ledger,
        bbo_side_partition_minimum_pairs=1, admission_wait_seconds=1)
    monkeypatch.setattr(parallel.mp, 'get_all_start_methods', lambda:['fork'])
    monkeypatch.setattr('snapshot.resource_ledger.scope_memory_headroom', lambda **kwargs:headroom)
    with ledger.acquire(1, 1024):
        with pytest.raises(ValueError, match='至少两个'):
            parallel.produce_parallel_production_pairs(lifecycle=lifecycle, prestate=prestate,
                context=SimpleNamespace(date='2024-01-02', code='000001'),
                sink=sink, settings=settings, max_wall_seconds=60.)
        assert ledger.snapshot()['active_slots'] == 1
        assert ledger.snapshot()['reserved_bytes'] == 1024
        assert 'child_admission' not in ledger.snapshot()
    assert not parallel._FORK_OWNER.locked()


def test_transform_blocked_state_keeps_canonical_batch_boundary_and_partial_winners(tmp_path, monkeypatch):
    from concurrent.futures import Future
    import pickle
    from test_formal_pair_reducers import _store, _artifacts, PARAMS
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pairing import PairCandidateBatchConfig
    from algobench.formal_response_engine import build_pair_stock_context
    import algobench.formal_parallel_production_pairs as parallel
    import algobench.formal_scorers as scorers
    original_transform = scorers.build_pair_stream_array_transform
    class FactorBlocked(ValueError):
        pass
    class InlinePool:
        def __init__(self, **kwargs):pass
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def submit(self, fn, index):
            future = Future()
            try:future.set_result(pickle.loads(pickle.dumps(fn(index))))
            except BaseException as error:future.set_exception(error)
            return future
    def transform(*args, base_logic, **kwargs):
        if base_logic != 'urgent_repost':
            return original_transform(*args, base_logic=base_logic, **kwargs)
        def score(source):
            if np.any(source.array('cancel_order_id') == 2):
                raise FactorBlocked('factor-specific blocked observation')
            return source.array('edge_score')
        return score
    monkeypatch.setattr(scorers, 'build_pair_stream_array_transform', transform)
    monkeypatch.setattr('concurrent.futures.ProcessPoolExecutor', InlinePool)
    monkeypatch.setattr(parallel.mp, 'get_all_start_methods', lambda:['fork'])
    monkeypatch.setattr(parallel.mp, 'get_context', lambda name:None)
    monkeypatch.setattr('snapshot.resource_ledger.scope_memory_headroom', lambda **kwargs:64*1024**3)
    lifecycle, prestate, source, _ = _store(tmp_path, replacements=9)
    context = _artifacts(lifecycle, prestate, source)
    context = replace(context, pair_stock_context=build_pair_stock_context(context, include_responses=False))
    plan = PairReductionPlan.from_parameter_specs([('soft_repost', PARAMS), ('urgent_repost', PARAMS)])
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        max_wall_seconds=60., batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=1000))
    reference, sink = (PairReducerSink(plan, response_execution_mode='optimized',
        capture_exactness_evidence=True) for _ in range(2))
    for current in (reference, sink):current.bind_context(context)
    expected = _produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(reference,), **kwargs)
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 16*1024**3)
    settings = PairShardExecution(enabled=True, max_shards=3, input_rows=1, minimum_input_rows=1,
        minimum_candidate_pairs=1, target_pairs_per_shard=1, ledger=ledger)
    with ledger.acquire(1, 1024):
        observed = parallel.produce_parallel_production_pairs(lifecycle=lifecycle, prestate=prestate,
            context=context, sink=sink, settings=settings, **kwargs)
        assert ledger.snapshot()['active_slots'] == 1
    assert reference.result.transform_errors
    for key, frame in reference.result.transformed_local_best.items():
        assert_frame_equal(sink.result.transformed_local_best[key], frame, check_exact=True)
    assert {k:(type(v),str(v)) for k,v in sink.result.transform_errors.items()} == {
        k:(type(v),str(v)) for k,v in reference.result.transform_errors.items()}
    admission = sink.result.telemetry_details['production_pair_admission']
    assert admission['status'] == 'serial' and admission['reason'] == 'transform_error_canonical_replay'
    assert sink.result.telemetry_details['production_pair_attempted_shards'] == 3
    assert observed.summary.logical_fingerprint == expected.summary.logical_fingerprint
    assert ledger.snapshot()['active_slots'] == 0 and parallel._FORK_INPUT is None



def test_burst_observer_matches_canonical_reference_without_mutating_scoring(tmp_path):
    from test_formal_pair_reducers import _store, _artifacts
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pairing import PairCandidateBatchConfig
    from production_pair_burst_evidence import capture_bursts, burst_identity
    import algobench.formal_engine as engine
    lifecycle, prestate, source, original = _store(tmp_path, replacements=9, include_groups=True)
    context = _artifacts(lifecycle, prestate, source)
    kwargs = dict(execution=plan_pair_execution(phase='score', train_artifact_mode='sufficient',
        pair_scoring_mode='stream', has_active_pair_specs=True), pair_scoring_mode='stream',
        pair_candidate_staging_path=None, date=context.date, code=context.code,
        batch_config=PairCandidateBatchConfig(cancel_batch_size=2, max_pairs_per_batch=3))
    reference = PairReducerSink(original.plan, response_execution_mode='optimized')
    reference.bind_context(context)
    engine._produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(reference,), **kwargs)
    with capture_bursts() as evidence:
        sink = PairReducerSink(original.plan, response_execution_mode='optimized')
        sink.bind_context(context)
        engine._produce_pair_candidate_source(lifecycle, prestate, pair_candidate_sinks=(sink,), **kwargs)
    assert evidence['bursts'] == burst_identity(reference.result)
    assert evidence['boundaries']
