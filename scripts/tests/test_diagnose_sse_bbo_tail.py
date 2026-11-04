import numpy as np
import pytest
from pathlib import Path
from types import SimpleNamespace

from diagnose_sse_bbo_tail import RangeCapture, diagnostic_args, load_fixture, range_prefix, save_fixture


def replay_verdict(actual, reference, *, wall_seconds=2., maximum_seconds=3.):
    from diagnose_sse_bbo_tail import assess_replay
    return assess_replay(actual, reference['actual'], fixture_sha256='fixture',
        graph_edges=4, graph_sha256=actual.get('graph_sha256', 'graph'),
        reference=reference, wall_seconds=wall_seconds, maximum_seconds=maximum_seconds)


def replay_reference():
    return dict(fixture_sha256='fixture', graph_edges=4, graph_sha256='graph', actual=dict(
        source_count=10, positive_count=12, rejected_count=2, best_sha256='support',
        traversal=dict(event_candidates=10, indexed_candidates=0)))


def test_replay_accepts_complete_graph_with_different_traversal():
    reference = replay_reference()
    actual = dict(reference['actual'], traversal=dict(event_candidates=0, indexed_candidates=10))
    verdict = replay_verdict(actual, reference)
    assert verdict['correctness_passed'] is True
    assert verdict['performance_passed'] is True


@pytest.mark.parametrize('field,value', [('graph_sha256', 'changed-winner'),
    ('source_count', 9), ('positive_count', 11), ('rejected_count', 1),
    ('best_sha256', 'changed-support')])
def test_replay_rejects_changed_scientific_output_with_same_edge_count(field, value):
    reference = replay_reference()
    actual = dict(reference['actual'], **{field:value})
    verdict = replay_verdict(actual, reference)
    assert verdict['correctness_passed'] is False
    assert verdict['mismatches']


def test_replay_reports_correctness_separately_from_elapsed_limit():
    reference = replay_reference()
    verdict = replay_verdict(dict(reference['actual']), reference, wall_seconds=4.)
    assert verdict['correctness_passed'] is True
    assert verdict['performance_passed'] is False


def test_replay_requires_same_fixture_and_complete_graph_reference():
    from diagnose_sse_bbo_tail import assess_replay
    reference = replay_reference()
    verdict = assess_replay(reference['actual'], reference['actual'], fixture_sha256='fixture',
        graph_edges=4, graph_sha256='graph', reference=None, wall_seconds=1.)
    assert verdict['correctness_passed'] is None
    assert verdict['performance_passed'] is None
    reference['fixture_sha256'] = 'different-input'
    assert replay_verdict(dict(reference['actual']), reference)['correctness_passed'] is False


@pytest.mark.parametrize('field', ['scores', 'times', 'sequences', 'cancels', 'ordinals'])
def test_graph_digest_detects_changed_winner_at_unchanged_coverage(field):
    from diagnose_sse_bbo_tail import graph_digest
    grid = SimpleNamespace(cells=2, scores=np.array([.5, .6]),
        **{name:np.array([1, 2], dtype=np.int64) for name in
            ('times', 'sequences', 'cancels', 'ordinals')})
    before = graph_digest(grid)
    getattr(grid, field)[1] += .1 if field == 'scores' else 1
    assert np.count_nonzero(grid.scores > 0) == 2
    assert graph_digest(grid) != before


def test_contiguous_prefix_preserves_offsets_and_caps_real_visits():
    starts = np.array([2, 7, 11])
    stops = np.array([5, 12, 20])
    events = np.array([8, 8, 3])
    left, right, selected, visits = range_prefix(starts, stops, events,
        maximum_visits=6, maximum_events=2)
    np.testing.assert_array_equal(left, [2, 7])
    np.testing.assert_array_equal(right, [5, 10])
    np.testing.assert_array_equal(selected, [8])
    assert visits == 6
    assert right[0] - left[0] == stops[0] - starts[0]


def test_prefix_stops_before_exceeding_distinct_event_budget():
    left, right, selected, visits = range_prefix(np.array([0, 4, 8]), np.array([4, 8, 12]),
        np.array([2, 3, 2]), maximum_visits=100, maximum_events=1)
    np.testing.assert_array_equal(left, [0])
    np.testing.assert_array_equal(right, [4])
    np.testing.assert_array_equal(selected, [2])
    assert visits == 4


def test_empty_ranges_do_not_exhaust_active_event_budget():
    left, right, selected, visits = range_prefix(np.zeros(100, np.int64),
        np.r_[np.zeros(99, np.int64), 3], np.arange(100), maximum_visits=2, maximum_events=1)
    assert len(left) == 100 and visits == 2
    np.testing.assert_array_equal(selected, [99])
    assert right[-1] == 2


@pytest.mark.parametrize('visits,events', [(0, 1), (1, 0)])
def test_prefix_rejects_invalid_limits(visits, events):
    with pytest.raises(ValueError):
        range_prefix(np.array([0]), np.array([1]), np.array([0]),
            maximum_visits=visits, maximum_events=events)


def test_capture_retains_actual_call_granularity_and_global_source_bases():
    capture = RangeCapture()
    starts, stops, events = np.array([0, 2, 4]), np.array([2, 4, 4]), np.array([1, 1, 2])
    args = starts, stops, events, np.ones(3), np.ones(4), np.arange(4), {}
    capture.append_ranges(*args)
    capture.append_event_ranges(*args)
    assert capture.source_count == 8
    assert [row['source_offset'] for row in capture.calls] == [0, 4]
    assert [row['route'] for row in capture.calls] == ['direct', 'event']
    assert capture.calls[0]['events'] == 1
    assert capture.calls[0]['maximum_ranges_per_event'] == 2
    assert capture.samples['first'][-1] == 0
    assert capture.samples['last'][-1] == 4


def test_diagnostic_namespace_keeps_science_and_removes_production_grid_options(tmp_path):
    request = dict(command=['python', 'scripts/run_guarded.py', '--', 'python',
        '/published/recover_sse_bbo_grid.py', 'stock', '--date', '2026-07-27', '--code', '688825',
        '--control', '/old/control', '--hot', '/old/hot', '--attempt', 'old',
        '--expected-revision', 'score-sha', '--helper-revision', 'operation-sha',
        '--specification', '1', '--event-workers', '16', '--grid-side-only', '--prefault-grid',
        '--construction-cpus', '0,1,2,3',
        '--bbo-side-checkpoints', '--bbo-checkpoint-root', '/checkpoints'])
    args = diagnostic_args(request, tmp_path / 'control', tmp_path / 'hot')
    assert args.command == 'stock'
    assert args.date == ['2026-07-27'] and args.code == ['688825']
    assert args.expected_revision == 'score-sha'
    assert args.control == tmp_path / 'control' and args.hot == tmp_path / 'hot'
    assert args.attempt == 'tail-diagnostic'
    assert args.bbo_side_checkpoints and args.bbo_checkpoint_root == Path('/checkpoints')


def test_diagnostic_cancel_stratum_keeps_original_order_and_complete_context():
    from dataclasses import make_dataclass
    from diagnose_sse_bbo_tail import select_diagnostic_cancels
    Cancels=make_dataclass('Cancels',[('cancel_old_position',np.ndarray),('cancel_seq',np.ndarray)])
    Prepared=make_dataclass('Prepared',[('orders',object),('cancels',object),('children',object)])
    orders=SimpleNamespace(side_code=np.array([-1,1,-1,1,-1,-1]))
    cancels=Cancels(np.arange(6),np.arange(6)+10)
    prepared=Prepared(orders,cancels,object())
    source=dict(kwargs=dict(prepared_inputs=prepared),bbo_checkpoint_identity='full-source')
    selected=select_diagnostic_cancels(source,.5,2)
    result=selected['kwargs']['prepared_inputs']
    assert result.orders is orders and result.children is prepared.children
    np.testing.assert_array_equal(result.cancels.cancel_old_position,[4,5])
    np.testing.assert_array_equal(result.cancels.cancel_seq,[14,15])
    np.testing.assert_array_equal(cancels.cancel_old_position,np.arange(6))
    assert selected['diagnostic_selection']['total']==4
    assert selected['diagnostic_selection']['full_replacement_and_event_context']
    assert selected['bbo_checkpoint_identity']=='full-source'


@pytest.mark.parametrize('fraction,count',[(-.1,1),(1.,1),(.5,0),(.5,4097)])
def test_diagnostic_cancel_selection_rejects_unbounded_request(fraction,count):
    from diagnose_sse_bbo_tail import select_diagnostic_cancels
    with pytest.raises(ValueError,match='分层参数'):
        select_diagnostic_cancels({},fraction,count)


def test_derived_fixture_restores_exact_arrays_and_rejects_changed_payload(tmp_path):
    values = np.array([1, 2], np.int64)
    p = dict(positions=values - 1, new_id=values, scores=np.array([.5, np.nextafter(.5, 1.)]))
    capture = RangeCapture()
    capture.append_event_ranges(np.array([0]), np.array([2]), np.array([0]),
        np.array([1.]), p['scores'], np.arange(2), p)
    collector = SimpleNamespace(ts=values, seq=values, bid=np.array([10., 10.]),
        ask=np.array([11., 11.]), bid_changed=np.array([True, False]),
        delta=np.array([1., -1.]), strength=np.array([.2, .3]), own=True,
        params=SimpleNamespace(registered_logic='best_quote_response_own_bbo', p=1.,
            theta_wall_seconds=1., theta_events=10., lambda42=.1),
        positive_count=2, rejected_count=0, traversal_diagnostics={'indexed_candidates':0},
        best=np.zeros((2, 2)))
    axes = SimpleNamespace(orders=SimpleNamespace(order_id=values, submit_ts_ns=values,
        submit_seq=values, side_code=-np.ones(2, np.int64)),
        cancels=SimpleNamespace(cancel_ts_ns=values, cancel_seq=values))
    source = dict(kwargs=dict(prepared_inputs=axes, max_wall_seconds=3.11),
        bbo_native_build_manifest=None, bbo_checkpoint_identity='source-sha')
    payload = tmp_path / 'fixture.npz'
    metadata = save_fixture(source, collector, capture, payload)
    meta, loaded, orders, cancels, restored = load_fixture(payload.with_suffix('.json'))
    assert meta == metadata and loaded.own
    np.testing.assert_array_equal(restored['scores'].view(np.uint64), p['scores'].view(np.uint64))
    np.testing.assert_array_equal(orders.order_id, values)
    np.testing.assert_array_equal(cancels.cancel_seq, values)
    assert loaded.traversal_diagnostics == {'indexed_candidates':0}
    payload.write_bytes(payload.read_bytes() + b'x')
    with pytest.raises(ValueError, match='原字节'):
        load_fixture(payload.with_suffix('.json'))


def test_non_bbo_identity_preserves_float_bits_and_logical_counts():
    from diagnose_sse_bbo_tail import non_bbo_identity
    import pandas as pd
    result=SimpleNamespace(local_best={'score':pd.DataFrame(dict(value=[.9]))},split_groups={},
        merge_groups={},burst_evidence={},transformed_local_best={},transform_errors={},
        telemetry_counts={'candidates':3})
    before=non_bbo_identity(result)
    result.local_best['score'].loc[0,'value']=np.nextafter(.9,1.)
    after=non_bbo_identity(result)
    assert after['local_best']!=before['local_best']
    result.telemetry_counts['candidates']=4
    assert non_bbo_identity(result)['telemetry_counts']!=after['telemetry_counts']


def test_non_bbo_measurement_persists_the_actual_readonly_stream_telemetry(tmp_path):
    import json
    from dataclasses import fields
    from types import MappingProxyType
    from algobench.formal_pair_stream import ReducedPairCandidateSource,PairStreamSummary
    from algobench.formal_pairing import PairCandidateBuildStats
    from algobench.formal_pair_reducers import PairReductionResult
    from algobench.durable_control import durable_json
    from diagnose_sse_bbo_tail import non_bbo_measurement
    stats=PairCandidateBuildStats(**{f.name:0. if f.name.endswith('_seconds') else 0
        for f in fields(PairCandidateBuildStats)})
    result=PairReductionResult({}, {}, {}, {}, {}, {}, {'rows':0})
    value=ReducedPairCandidateSource(PairStreamSummary(stats,np.empty(0,np.int64),None),'stream',
        _pair_reduction_result=result,_stream_telemetry={'phase_seconds':{'pair_score_reduce':.5}})
    assert isinstance(value.stream_telemetry,MappingProxyType)
    row=non_bbo_measurement(value,'reference',1.,.5)
    path=tmp_path/'measurement.json'
    durable_json(path,row)
    loaded=json.loads(path.read_text())
    assert loaded['stream_telemetry']=={'phase_seconds':{'pair_score_reduce':.5}}
    assert loaded['scientific_counts']['candidate_row_count']==0
    assert loaded['scientific_identity']==row['scientific_identity']


@pytest.mark.parametrize('actual_native', [False,True])
def test_selective_local_native_preserves_complete_source_and_other_execution_modes(tmp_path,monkeypatch,actual_native):
    import os
    import sys
    from dataclasses import fields
    from algobench import formal_response_engine as response
    from algobench.formal_pair_native import PairNativeExecution,current_pair_native_execution,pair_native_execution
    from algobench.formal_pair_reducers import PairReducerSink,PAIR_REDUCER_STREAM_COLUMNS
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pairing import PairCandidateBatchConfig
    from algobench.formal_engine import _produce_pair_candidate_source
    from diagnose_sse_bbo_tail import local_best_execution,non_bbo_identity
    sys.path.insert(0,str(Path.cwd()/'因子/algobench/tests'))
    from test_formal_pair_reducers import _store,_artifacts
    manifest=os.environ.get('SIRUI_TEST_BBO_NATIVE_BUILD')
    if actual_native and not manifest:
        pytest.skip('requires the fixed Linux native build')
    lifecycle,prestate,store,original_sink=_store(tmp_path,replacements=9,include_groups=True)
    context=_artifacts(lifecycle,prestate,store)
    def new_sink():
        sink=PairReducerSink(original_sink.plan,response_execution_mode='optimized',capture_exactness_evidence=True)
        sink.bind_context(context)
        return sink
    def produce(sink=None):
        if sink is None:sink=new_sink()
        return _produce_pair_candidate_source(lifecycle,prestate,pair_candidate_sinks=(sink,),
            execution=plan_pair_execution(phase='score',train_artifact_mode='sufficient',
                pair_scoring_mode='stream',has_active_pair_specs=True),pair_scoring_mode='stream',
            pair_candidate_staging_path=None,date=context.date,code=context.code,max_wall_seconds=60.,
            compute_logical_fingerprint=True,projected_columns=PAIR_REDUCER_STREAM_COLUMNS,
            batch_config=PairCandidateBatchConfig(cancel_batch_size=2,max_pairs_per_batch=3))
    expected=produce()
    ordered=response._ordered_group_local_best_offsets
    calls=[]
    if not actual_native:
        def native_offsets(*args,**kwargs):
            calls.append(current_pair_native_execution())
            assert current_pair_native_execution().enabled
            with pair_native_execution(PairNativeExecution()):
                return ordered(*args,**kwargs)
        monkeypatch.setattr(response,'local_best_offsets',native_offsets)
    import algobench.formal_pair_reducers as reducers
    monkeypatch.setattr(reducers,'score_many',lambda *a,**k:pytest.fail('selective local mode must not change score_many'))
    settings=PairNativeExecution(enabled=True,build_manifest=manifest or 'unused-test-manifest',
        production_algorithms=True,maximum_workspace_bytes=1024**3)
    with local_best_execution(settings):
        assert not current_pair_native_execution().enabled
        actual=produce()
    assert response._ordered_group_local_best_offsets is ordered
    assert not current_pair_native_execution().enabled
    assert actual.summary.logical_fingerprint==expected.summary.logical_fingerprint
    assert non_bbo_identity(actual._pair_reduction_result)==non_bbo_identity(expected._pair_reduction_result)
    for field in fields(actual.stats):
        if field.name.endswith('_count'):
            assert getattr(actual.stats,field.name)==getattr(expected.stats,field.name)
    if not actual_native:
        assert calls and all(s.production_algorithms for s in calls)
        from contextlib import nullcontext
        from diagnose_sse_bbo_tail import InterleavedNonBboSinks
        if os.name=='nt':
            monkeypatch.setattr('diagnose_sse_bbo_tail._resident_bytes',lambda:1024)
        sinks=[new_sink(),new_sink()]
        composite=InterleavedNonBboSinks(sinks,(nullcontext,lambda:local_best_execution(settings)))
        interleaved=produce(composite)
        assert len(composite.batches)>2
        for index,batch in enumerate(composite.batches):
            assert batch['order']==([0,1] if index%2==0 else [1,0])
            assert len(batch['measurements'])==2
        assert sum(b['rows'] for b in composite.batches)==interleaved.stats.candidate_row_count
        assert all(non_bbo_identity(sink.result)==non_bbo_identity(expected._pair_reduction_result) for sink in sinks)


@pytest.mark.parametrize('resident',[None,39*1024**3])
def test_interleaved_diagnostic_stops_when_memory_cannot_be_admitted(monkeypatch,resident):
    from contextlib import nullcontext
    from diagnose_sse_bbo_tail import InterleavedNonBboSinks
    monkeypatch.setattr('diagnose_sse_bbo_tail._resident_bytes',lambda:resident)
    sink=SimpleNamespace(consume_view=lambda view:None)
    composite=InterleavedNonBboSinks([sink,sink],[nullcontext,nullcontext])
    with pytest.raises(MemoryError,match='内存|余量'):
        composite.consume_view(SimpleNamespace(num_rows=1))
