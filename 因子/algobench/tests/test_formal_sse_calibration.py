import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))

from algobench.formal_sse_calibration import (
    OBSERVED_SCALES, bind_marketability, kernel_config, scope_manifest,
)


def test_scope_digest_reuses_validation_and_preserves_version_gate(monkeypatch):
    import algobench.formal_sse_calibration as source
    original=source.scope_manifest
    calls=[]
    def validated(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    source.scope_content_sha256.cache_clear()
    monkeypatch.setattr(source,'scope_manifest',validated)
    try:
        for _ in range(4):
            assert source.scope_content_sha256(method_version=3)==original(method_version=3)['content_sha256']
        assert len(calls)==1
        with pytest.raises(ValueError,match='已否决'):
            source.scope_content_sha256(method_version=2)
    finally:
        source.scope_content_sha256.cache_clear()


def test_sse_scope_has_340_sources_518_identities_and_eight_groups():
    scope = scope_manifest()
    assert len(scope['columns']) == 340
    assert len(scope['registrations']) == 518
    assert len(scope['active_groups']) == 8
    assert scope['excluded_groups'] == {'z12_depth_scales': 'excluded/no_active_consumer'}
    config = kernel_config()
    assert config.market == 'sse'
    assert config.scale_names == (*OBSERVED_SCALES, 'theta_marketability_ticks')
    assert config.source_kind('theta_marketability_ticks') == 'public_order'
    assert all(config.source_kind(name) == 'accepted_candidate' for name in OBSERVED_SCALES)
    assert config.p == 1 and config.quantity_gate_fraction == .1
    assert config.pair_candidate_window_nanoseconds == 3_110_000_000


def test_sse_sixth_kernel_is_a_source_bound_derived_field():
    observed = dict(zip(OBSERVED_SCALES, [1., 2., 3., 4., 7.]))
    actual, source = bind_marketability(observed, source_sha256='a'*64,
                                       marketability_method='bbo-reference-v1')
    assert actual['theta_marketability_ticks'] == actual['theta_bbo_ticks'] == 7.
    assert source['independently_estimated'] is False
    assert source['derived_from'] == 'theta_bbo_ticks'
    assert 'theta_marketability_ticks' not in observed
    observed['theta_bbo_ticks'] = 0.
    with pytest.raises(ValueError, match='positive support'):
        bind_marketability(observed, source_sha256='a'*64, marketability_method='bbo-reference-v1')


def test_sse_independent_entry_requires_six_observed_fields_and_allows_distinct_scale():
    observed = dict.fromkeys(OBSERVED_SCALES, 2.)
    with pytest.raises(ValueError, match='explicit observed scales'):
        bind_marketability(observed, source_sha256='a'*64)
    observed['theta_marketability_ticks'] = 13.
    scales, source = bind_marketability(observed, source_sha256='a'*64)
    assert scales['theta_marketability_ticks'] == 13.
    assert scales['theta_bbo_ticks'] == 2.
    assert source['independently_estimated'] is True
    assert source['version'] == 'sse-public-entry-marketability-v1'
    assert 'derived_from' not in source
    for bad in (0., -1., float('nan'), float('inf')):
        with pytest.raises(ValueError, match='positive support'):
            bind_marketability({**observed, 'theta_marketability_ticks': bad}, source_sha256='a'*64)


def test_observed_lineage_resolves_the_actual_sse_replay():
    import pandas as pd
    from algobench.formal_calibration_lineage import observed_replay_lineage
    from algobench.replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    options = ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True)
    frame = pd.DataFrame()
    frame.attrs.update(replay_options=options.resolve(is_sse=True).metadata(),
                       trade_price_source='execution-v1')
    expected = options.resolve(is_sse=True)
    if expected.cutoff_truncation is not None:
        frame.attrs['cutoff_truncation_diagnostics'] = {'contract': expected.cutoff_truncation}
    assert observed_replay_lineage(frame, replay_options=options, is_sse=True)['resolved_replay_options'] == expected.metadata()


def test_public_kernel_direct_arrays_match_lifecycle_candidate_summary(monkeypatch):
    from dataclasses import replace
    from test_sse_order_flow import tables, book
    from test_sse_public_adapter import adapt_tables, WINDOW
    from algobench.formal_sse_calibration import collect_kernels
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench import formal_lifecycle_accel as lifecycle_accel
    if lifecycle_accel.njit is None:
        monkeypatch.setattr(lifecycle_accel, 'njit', True)
    raw = tables(book()+[(4, '09:30:00', 10, 'B', 100, 9.98),
                         (6, '09:30:02', 11, 'B', 100, 9.98)], [],
                 [(5, '09:30:01', 10, 'B', 100)])
    value, _ = adapt_tables(raw)
    quote = resolve_quote_tick_metadata(date='2026-06-30', code='600000', exchange='XSHG')
    results = [collect_kernels(value, window_spec=replace(WINDOW, market='XSHG'), quote=quote,
        config=kernel_config(), direct_pairs=direct) for direct in (False, True)]
    assert results[0] == results[1]
    assert results[0]['candidate_edge_count'] > 0
    projected, _ = adapt_tables(raw, kernel_projection=True)
    assert all(not row for row in projected.lifecycle.cancel_events)
    assert results[0] == collect_kernels(projected, window_spec=replace(WINDOW, market='XSHG'),
        quote=quote, config=kernel_config())
    with pytest.raises(ValueError, match='direct event arrays'):
        collect_kernels(projected, window_spec=replace(WINDOW, market='XSHG'),
            quote=quote, config=kernel_config(), direct_pairs=False)


def test_structural_build_accepts_the_default_candidate_producer(monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from dataclasses import replace
    from test_sse_public_adapter import WINDOW
    from algobench import formal_engine
    from algobench.formal_factor_input import FactorInputOptions
    from algobench.formal_sse_calibration import _build
    from algobench.formal_price_units import resolve_quote_tick_metadata
    received={}
    def build(events,**kwargs):
        received.update(kwargs)
        return 'built'
    monkeypatch.setattr(formal_engine,'build_shared_artifacts',build)
    value=SimpleNamespace(events=pd.DataFrame(),event_prestate=pd.DataFrame(),
        options=FactorInputOptions(public_order_behavior=True,response_variant='px'))
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    assert _build(value,window_spec=replace(WINDOW,market='XSHG'),quote=quote,
        sinks=(),execution=None)=='built'
    assert received['pair_candidate_replay'] is None


@pytest.mark.parametrize('budget_bytes,capture_candidates', [(1, True), (1024**2, True), (1, False)])
def test_current_run_candidates_preserve_fresh_kernels_and_supports(monkeypatch,budget_bytes,capture_candidates):
    pytest.importorskip('numba')
    import multiprocessing
    import numpy as np
    from dataclasses import replace
    from test_sse_order_flow import tables,book
    from test_sse_public_adapter import adapt_tables,WINDOW
    from algobench.formal_sse_calibration import collect_kernels,collect_structural
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_memory_pairs import CurrentRunPairReplay
    from algobench.formal_worker_memory import SharedByteBudget
    from algobench.formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
    from algobench import formal_engine
    monkeypatch.setattr(formal_engine,'COUNT_PROXY_PAIR_BATCH_CONFIG',
        replace(formal_engine.COUNT_PROXY_PAIR_BATCH_CONFIG,cancel_batch_size=1,max_pairs_per_batch=2))
    initial=book()
    initial[0]=(1,'09:29:58',1,'B',500,9.96)
    raw=tables(initial+[(4,'09:30:00',10,'B',100,9.97),
        (5,'09:30:00.2',20,'B',100,9.98),(7,'09:30:01',11,'B',100,9.99),
        (10,'09:30:02',12,'B',100,9.99)],[],
        [(6,'09:30:00.5',10,'B',50),(9,'09:30:01.5',10,'B',50)])
    value,_=adapt_tables(raw,calibration_projection=True)
    window=replace(WINDOW,market='XSHG')
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    budget=SharedByteBudget(budget_bytes,multiprocessing.get_context())
    replay=CurrentRunPairReplay(value,window=window,quote=quote,
        columns=PAIR_REDUCER_STREAM_COLUMNS if capture_candidates else (),budget=budget,
        capture_candidates=capture_candidates)
    original=collect_kernels(value,window_spec=window,quote=quote,config=kernel_config())
    captured=collect_kernels(value,window_spec=window,quote=quote,config=kernel_config(),candidate_replay=replay)
    assert original==captured and original['candidate_edge_count']>0
    assert replay.ready==(capture_candidates and budget_bytes>1)
    assert replay.overflowed==(capture_candidates and budget_bytes==1)
    assert budget.used.value==replay.byte_count<=budget_bytes
    if not capture_candidates:
        assert replay.byte_count == 0 and not replay.views
    if not replay.overflowed:
        from algobench.event_windows import CanonicalEventBlock
        assert isinstance(replay.canonical_events,CanonicalEventBlock) and replay.prepared_inputs is not None
    for theta in (1.,3.):
        scales=dict.fromkeys((*OBSERVED_SCALES,'theta_marketability_ticks'),theta)
        diagnostics=[{},{}]
        results=[]
        for out,source in zip(diagnostics,(None,replay)):
            with monkeypatch.context() as scoped:
                if source is not None and not source.overflowed:
                    def repeated(*args,**kwargs):
                        raise AssertionError('prepared current-run inputs were recomputed')
                    scoped.setattr(formal_engine,'canonicalize_event_block',repeated)
                    scoped.setattr(formal_engine,'_prepare_direct_pair_inputs',repeated)
                results.append(collect_structural(value,window_spec=window,quote=quote,scales=scales,
                    telemetry_out=out,candidate_replay=source))
        assert diagnostics[0]['bbo_positive_candidate_counts']==diagnostics[1]['bbo_positive_candidate_counts']
        assert diagnostics[1]['candidate_replay']['prepared_inputs_reused'] is not replay.overflowed
        for lane in (0,3):
            a,b=(r[0].supports if lane==0 else r[3] for r in results)
            for name in a:
                assert a[name].eligible_observations==b[name].eligible_observations
                np.testing.assert_array_equal(a[name].values.view(np.uint64),b[name].values.view(np.uint64))
                np.testing.assert_array_equal(a[name].weights.view(np.uint64),b[name].weights.view(np.uint64))
    with pytest.raises(ValueError,match='original current-run input'):
        collect_structural(replace(value),window_spec=window,quote=quote,scales=scales,candidate_replay=replay)
    if replay.ready:
        from algobench.formal_candidate_gates import CandidateGateConfig
        with pytest.raises(ValueError,match='contract differs'):
            replay.replay(sinks=(),lifecycle=value.lifecycle,event_prestate=value.event_prestate,
                gate=CandidateGateConfig(pair_horizon_seconds=2.),quote=quote,date=quote.date,code=quote.code,
                cancel_shard_index=0,cancel_shard_count=1,cancel_shard_mode='contiguous',
                projected_columns=PAIR_REDUCER_STREAM_COLUMNS)
    replay.close()
    assert budget.used.value==0 and not replay.ready


@pytest.mark.parametrize('side,price,opponent,gap', [
    ('B', 9900, 10100, 2.), ('S', 10300, 10100, 2.),
    ('B', 10100, 10100, 0.), ('S', 10100, 10100, 0.),
    ('B', 10200, 10100, 0.), ('S', 10000, 10100, 0.),
])
def test_public_limit_candidates_positive_adverse_gap_is_in_bbo_observation_lane(side, price, opponent, gap):
    from algobench.formal_candidate_gates import evaluate_price_gate
    result = evaluate_price_gate(side=side,cancel_ord_type='L',replacement_ord_type='L',
        cancel_price_tick=10000,replacement_price_tick=price,
        replacement_best_opponent_tick_pre=opponent,replacement_effective_price_tick_pre=price,
        limit_price_gate_ticks=None,raw_units_per_tick=100)
    measured = max((1 if side=='B' else -1)*(opponent-price),0)/100
    assert measured == gap and result.accepted
    assert (result.lane=='limit_tick') == (gap>0)
    if gap==0:
        assert result.marketability_tick_gap==0


@pytest.mark.parametrize('projection',[False,True])
@pytest.mark.parametrize('replacement_kind',['visible','mixed','pure'])
def test_public_shared_windows_preserve_both_variant_supports_across_batches(monkeypatch,tmp_path,projection,replacement_kind):
    pytest.importorskip('numba')
    import numpy as np
    from dataclasses import replace
    from test_sse_order_flow import tables, book
    from test_sse_public_adapter import adapt_tables, WINDOW
    from algobench.formal_sse_calibration import collect_structural
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench import formal_engine
    monkeypatch.setattr(formal_engine, 'COUNT_PROXY_PAIR_BATCH_CONFIG',
        replace(formal_engine.COUNT_PROXY_PAIR_BATCH_CONFIG,cancel_batch_size=1,max_pairs_per_batch=2))
    initial = book()
    initial[0] = (1,'09:29:58',1,'B',500,9.96)
    additions=[(4,'09:30:00',10,'B',100,9.97),
        (5,'09:30:00.2',20,'B',100,9.98),(7,'09:30:01',11,'B',100,9.99),
        (10,'09:30:02',12,'B',100,9.99)]
    pure_ids=set() if replacement_kind=='visible' else {20} if replacement_kind=='mixed' else {20,11,12}
    trades=[(s,t,oid,2,'B',q,10.) for s,t,oid,side,q,p in additions if oid in pure_ids]
    raw = tables(initial+[row for row in additions if row[2] not in pure_ids],trades,
        [(6,'09:30:00.5',10,'B',50),(9,'09:30:01.5',10,'B',50)])
    value, _ = adapt_tables(raw,calibration_projection=projection)
    full, _ = adapt_tables(raw)
    quote = resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    scales = dict.fromkeys(OBSERVED_SCALES,1.)
    scales['theta_marketability_ticks'] = 7.
    diagnostics = [{},{}]
    full_impact_calls=[]
    original_impacts=formal_engine.build_market_impacts
    def full_impacts(*args,**kwargs):
        full_impact_calls.append(True)
        return original_impacts(*args,**kwargs)
    monkeypatch.setattr(formal_engine,'build_market_impacts',full_impacts)
    results = [collect_structural(value if shared else full,window_spec=replace(WINDOW,market='XSHG'),quote=quote,
        scales=scales,share_window_features=shared,telemetry_out=diagnostic,liquidity_impacts=shared,
        f40_source_path=tmp_path/(str(shared)+'.parquet'))
        for shared,diagnostic in zip((False,True),diagnostics)]
    assert len(full_impact_calls)==1
    from algobench.formal_exactness import frame_exactness_identity
    import pandas as pd
    assert frame_exactness_identity(pd.read_parquet(tmp_path/'False.parquet'))==frame_exactness_identity(pd.read_parquet(tmp_path/'True.parquet'))
    assert results[0][2]==results[1][2]
    if replacement_kind=='visible':
        assert all(run.eligible_observations>0 for run in results[0][3].values())
        assert diagnostics[1]['bbo_window_features']['shared_window_chunks']>0
        assert diagnostics[1]['bbo_window_features']['shared_window_pairs']>0
    assert diagnostics[0]['bbo_positive_candidate_counts']==diagnostics[1]['bbo_positive_candidate_counts']
    from multiprocessing import get_all_start_methods
    if projection and replacement_kind == 'visible' and 'fork' in get_all_start_methods():
        shard_diagnostics = {}
        sharded = collect_structural(value, window_spec=replace(WINDOW, market='XSHG'), quote=quote,
            scales=scales, telemetry_out=shard_diagnostics, pair_workers=4,
            f40_source_path=tmp_path/'sharded.parquet')
        assert shard_diagnostics['structural_pair_shards']['parallel_workers'] == 4
        assert shard_diagnostics['bbo_positive_candidate_counts'] == diagnostics[1]['bbo_positive_candidate_counts']
        assert frame_exactness_identity(pd.read_parquet(tmp_path/'sharded.parquet')) == frame_exactness_identity(
            pd.read_parquet(tmp_path/'True.parquet'))
        assert sharded[2] == results[1][2]
        results.append(sharded)
    for other in results[1:]:
        for a,b in ((results[0][0].supports,other[0].supports),(results[0][3],other[3])):
            assert set(a)==set(b)
            for name in a:
                assert a[name].eligible_observations==b[name].eligible_observations
                np.testing.assert_array_equal(a[name].values.view(np.uint64),b[name].values.view(np.uint64))
                np.testing.assert_array_equal(a[name].weights.view(np.uint64),b[name].weights.view(np.uint64))


def test_nonmarketability_structural_supports_are_exact_with_a_distinct_sixth_kernel():
    pytest.importorskip('numba')
    from dataclasses import replace
    import numpy as np
    from test_sse_order_flow import tables,book
    from test_sse_public_adapter import adapt_tables,WINDOW
    from algobench.formal_sse_calibration import collect_structural
    from algobench.formal_price_units import resolve_quote_tick_metadata
    initial=book();initial[0]=(1,'09:29:58',1,'B',500,9.96)
    raw=tables(initial+[(4,'09:30:00',10,'B',100,9.97),
        (5,'09:30:00.2',20,'B',100,9.98),(7,'09:30:01',11,'B',100,9.99),
        (10,'09:30:02',12,'B',100,9.99)],[],
        [(6,'09:30:00.5',10,'B',50),(9,'09:30:01.5',10,'B',50)])
    value,_=adapt_tables(raw,calibration_projection=True)
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    supports=[]
    for marketability in (.25,7.):
        scales={**dict.fromkeys(OBSERVED_SCALES,1.),'theta_marketability_ticks':marketability}
        result,*_=collect_structural(value,window_spec=replace(WINDOW,market='XSHG'),quote=quote,scales=scales)
        supports.append(result.supports)
    for name in ('f16.price_priority_ticks','f16.queue_improvement_ratio','f31.bottleneck_quality',
                 'f85.two_sided_best_depth','lambda_RV.v32','p03.depletion'):
        a,b=(runs[name] for runs in supports)
        assert a.eligible_observations==b.eligible_observations
        np.testing.assert_array_equal(a.values.view(np.uint64),b.values.view(np.uint64))
        np.testing.assert_array_equal(a.weights.view(np.uint64),b.weights.view(np.uint64))
