import json
from pathlib import Path

import pytest

from algobench.formal_sse_production import production_manifest, production_window, build_production_engine
from algobench.formal_structural_binding import structural_content_hash


@pytest.mark.parametrize('failed', [False, True])
def test_stock_reclaims_after_local_arrays_leave_scope_with_configured_threshold(monkeypatch, failed):
    import gc
    import weakref
    import sys
    import numpy as np
    from types import SimpleNamespace
    from algobench import formal_sse_production as production
    from algobench import formal_worker_memory as memory
    references, calls = [], []
    result = dict(values=np.array([1., -0., np.nan]))
    def consume(*args, **kwargs):
        temporary = np.ones(32)
        references.append(weakref.ref(temporary))
        assert not gc.isenabled()
        if failed:
            raise ValueError('stock failure')
        return result
    def reclaim(*, minimum_resident_bytes):
        calls.append(minimum_resident_bytes)
        if not failed:
            assert references[0]() is None
        return dict(reclaimed=False, reclaim_seconds=.01)
    monkeypatch.setattr(production, '_score_stock', consume)
    monkeypatch.setattr(production, '_WORKER', dict(worker_reclaim_threshold_bytes=1536*1024**2))
    monkeypatch.setattr(memory, 'reclaim_worker_memory', reclaim)
    monkeypatch.setitem(sys.modules, 'resource', SimpleNamespace(RUSAGE_CHILDREN=0,
        getrusage=lambda _: (0.,0.)))
    enabled = gc.isenabled()
    item = SimpleNamespace(date='2026-03-12', code='601868', input_rows=3)
    if failed:
        with pytest.raises(ValueError, match='stock failure'):
            production.score_stock(item, SimpleNamespace(excluded=False))
    else:
        value = production.score_stock(item, SimpleNamespace(excluded=False))
        assert value is result
        assert value['worker_lifecycle']['allocator_reclaimed'] is False
        assert value['wall_seconds'] >= 0 and value['cpu_seconds'] >= 0
    assert calls == [1536*1024**2]
    assert gc.isenabled() == enabled


def test_stock_binds_frozen_native_object_hashes_only_for_candidate(monkeypatch):
    import sys
    from types import SimpleNamespace
    from algobench import formal_exactness_native as exact
    from algobench import formal_sse_production as production

    library = object()
    calls = []
    monkeypatch.setattr(production, '_WORKER', dict(exact_object_build='verified-build'))
    monkeypatch.setattr(exact, 'load_exact_object_library', lambda path: library)
    monkeypatch.setitem(sys.modules, 'resource', SimpleNamespace(RUSAGE_CHILDREN=0,
        getrusage=lambda _: (0.,0.)))

    def score(*args, **kwargs):
        calls.append(exact._OBJECT_SCOPE.get())
        return {}

    monkeypatch.setattr(production, '_score_stock', score)
    item = SimpleNamespace(date='2026-03-12', code='601868', input_rows=0)
    phase = SimpleNamespace(excluded=False)
    production.score_stock(item, phase)
    production.score_stock(item, phase, use_native_exact_object=False)
    production.score_stock(item, phase, reference=True)
    assert calls == [library, None, None]
    assert exact._OBJECT_SCOPE.get() is None


def test_f40_reuse_inventory_is_scoped_before_ordinary_stock_scoring(tmp_path):
    from algobench.formal_sse_production import f40_cache_entries_by_stock
    cache=tmp_path/'matches'/'aa'
    cache.mkdir(parents=True)
    key='a'*64
    receipt=cache/(key+'.json')
    receipt.write_text(json.dumps(dict(identity=dict(stock='2025-07-16/600930'))))
    grouped=f40_cache_entries_by_stock([cache.parent])
    assert grouped=={'2025-07-16/600930':{key:str(receipt.resolve())}}
    assert grouped.get('2024-10-29/600839',{})=={}


def test_stock_keeps_exact_f40_counts_without_retaining_matching_histograms():
    from copy import deepcopy
    from algobench.formal_sse_production import f40_candidate_workload
    assert f40_candidate_workload({}) is None
    row=dict(candidates=11,retained_candidates=7,positive_candidate_degree_by_side=[
        dict(episode=dict(edge_count=3)),dict(episode=dict(edge_count=4))])
    assert f40_candidate_workload(dict(f40_matching=[row,deepcopy(row)]))==dict(
        candidate_edges=11,positive_edges=7,maximum_side_edges=4)
    changed=deepcopy(row);changed['retained_candidates']=8
    with pytest.raises(ValueError):f40_candidate_workload(dict(f40_matching=[row,changed]))


@pytest.fixture
def runtime(tmp_path):
    root = Path(__file__).resolve().parents[3]
    path = root / 'reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    import hashlib
    for name in ('kernel', 'structural'):
        raw = json.dumps(value[name + '_calibration']).encode()
        source = tmp_path / (name + '.json')
        source.write_bytes(raw)
        value['source_files'][name] = dict(path=str(source), sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    value['content_sha256'] = structural_content_hash({k:v for k,v in value.items() if k != 'content_sha256'})
    return value


def test_manifest_matches_frozen_340_columns_and_272_shared_engine_outputs():
    value = production_manifest()
    assert len(value['features']) == 340
    assert value['source_counts'] == dict(old=272, cancel_buy=24, cancel_sell=24, depth=20)
    assert len({row['model_column'] for row in value['features']}) == 340
    assert not any(row['original_column'].startswith(('dm03_', 'dm04_')) for row in value['features'])


def test_incremental_new_stock_uses_frozen_board_fallback_without_mutating_calibration(runtime,tmp_path):
    from copy import deepcopy
    from algobench.formal_sse_incremental import additional_metadata
    from algobench.formal_structural_binding import resolve_stock_structural_scales, resolve_stock_metadata
    from algobench.formal_sse_runtime import verify_sse_resolvers
    original=deepcopy(runtime)
    history=runtime['structural_calibration']['parameter_groups']['f85_depth_scale']['values']['stock_metadata_history']
    # 选择未出现在该冻结样本中的明确新代码，覆盖两个板块。
    main=next(f'605{n:03}' for n in range(999,0,-1) if f'605{n:03}' not in history)
    star=next(f'688{n:03}' for n in range(999,0,-1) if f'688{n:03}' not in history)
    members={'2026-07-01':['600000',main,star]}
    metadata=additional_metadata(runtime,members)
    engine=build_production_engine(runtime,tmp_path,additional_stock_metadata=metadata)
    binding=engine.structural_parameters
    assert binding['bundle']==runtime['structural_calibration']
    assert runtime==original
    assert resolve_stock_metadata(binding,main,date='2026-07-01')==dict(exchange='XSHG',board='Main',liquidity='global')
    assert resolve_stock_metadata(binding,star,date='2026-07-01')==dict(exchange='XSHG',board='STAR',liquidity='global')
    assert resolve_stock_structural_scales(binding,main,date='2026-07-01')==resolve_stock_structural_scales(binding,'600000',date='2026-06-30')
    assert verify_sse_resolvers(runtime,members,additional_stock_metadata=metadata)['stock_days']==3
    with pytest.raises(ValueError):
        resolve_stock_metadata(binding,main,date='2026-06-30')


@pytest.mark.parametrize('change',['known_stock','earlier_date','exchange','board','liquidity','parameter'])
def test_incremental_metadata_rejects_changes_outside_new_stock_classification(runtime,change):
    from algobench.formal_sse_incremental import scoring_binding
    code='605999'
    row=dict(date='2026-07-01',exchange='XSHG',board='Main',liquidity='global')
    if change=='known_stock':code='600000'
    elif change=='earlier_date':row['date']='2026-06-30'
    elif change=='parameter':row['theta_D_f85']=1.
    else:row[change]='other'
    with pytest.raises(ValueError):
        scoring_binding(dict(bundle=runtime['structural_calibration']),{code:[row]})


def test_formal_sse_runtime_binds_shared_matrix_engine_without_deep_market_fallback(runtime, tmp_path):
    engine = build_production_engine(runtime, tmp_path)
    assert len(engine.formal_columns) == 272
    assert engine.config.stock_scoring_mode == 'matrix'
    assert engine.config.window_spec.market == 'XSHG'
    assert engine.catalog._document['open5m_structural_parameters']['bundle'] == runtime['structural_calibration']
    assert engine.structural_parameters['benchmark_only'] is False
    assert engine.historical_baseline_kinds == ()


def test_production_audits_match_with_shared_artifact_capture_disabled(runtime, tmp_path):
    from contextlib import nullcontext
    from dataclasses import replace
    import numpy as np
    import pandas as pd
    from algobench.formal_lifecycle_accel import capture_replayed_pair_children
    from algobench.formal_raw_bank_diagnostics import verify_in_memory_order_audits
    from snapshot.events import build_event_stream
    from test_sse_order_flow import tables, book
    from test_sse_public_adapter import adapt_tables

    raw = tables(book() + [
        (6, '09:30:00', 10, 'B', 400, 10.),
        (8, '09:30:02', 11, 'B', 300, 9.98),
    ], [(5, '09:30:00', 10, 2, 'B', 600, 10.)], [(7, '09:30:01', 10, 'B', 300)])
    outputs = []
    for capture, reuse_pairs in ((True, False), (False, False), (False, True)):
        engine = build_production_engine(runtime, tmp_path, capture_exactness_evidence=capture,
            capture_version_comparisons=capture)
        pair_capture = capture_replayed_pair_children() if reuse_pairs else nullcontext(())
        with pair_capture as children:
            public, _ = adapt_tables(raw)
        if reuse_pairs:
            assert len(children) == 1
            public = replace(public, _pair_children=children[0])
        result = engine.run_stock_day(build_event_stream(*raw), date='2026-06-30', code='600000',
            factor_input=public)
        try:
            _, audit = verify_in_memory_order_audits(result.audit_tables, dict(result.proxy_bank_telemetry),
                date='2026-06-30', code='600000', window_token=production_window().output_token)
            outputs.append((result.row.loc[:, list(engine.formal_columns)], result.pair_reduction_counts, audit))
            assert bool(result.exactness_evidence) is capture
            assert bool(result.pair_candidates.stream_telemetry.get('pair_child_axes_reused')) is reuse_pairs
            for name in ('context_version_comparison', 'window_state_comparison'):
                assert (name in result.proxy_bank_telemetry) is capture
        finally:
            result.pair_candidates.close()
    left = outputs[0][0]
    for right, counts, audit in outputs[1:]:
        pd.testing.assert_frame_equal(left, right, check_exact=True)
        np.testing.assert_array_equal(left.to_numpy(float).view(np.uint64), right.to_numpy(float).view(np.uint64))
        assert outputs[0][1:] == (counts, audit)


def test_parameter_source_change_is_rejected(runtime, tmp_path):
    source = Path(runtime['source_files']['kernel']['path'])
    source.write_text('{}')
    with pytest.raises(ValueError, match='source'):
        build_production_engine(runtime, tmp_path)


def test_timing_only_runtime_cannot_enter_factor_production(runtime, tmp_path):
    runtime['timing_only'] = True
    runtime['content_sha256'] = structural_content_hash({k:v for k,v in runtime.items() if k != 'content_sha256'})
    with pytest.raises(ValueError):
        build_production_engine(runtime, tmp_path)


def test_bounded_two_pass_runtime_requires_its_own_frozen_kernel(runtime,tmp_path):
    from hashlib import sha256
    from algobench.formal_sse_runtime import validate_sse_runtime
    kernel, structural = runtime['kernel_calibration'], runtime['structural_calibration']
    dates = ['2024-10-28', '2024-10-29', '2024-10-30']
    kernel.update(dates=dates, timing_only=True)
    kernel['bundle_sha256'] = structural_content_hash({k:v for k,v in kernel.items() if k!='bundle_sha256'})
    structural.update(dates=dates, selected_dates_sha256=sha256(('\n'.join(dates)+'\n').encode()).hexdigest(),
        kernel_source=runtime['source_files']['kernel'], kernel_estimation_scope='selected_dates',
        engineering_kernel_source_sha256=None)
    runtime['timing_only'] = True
    def validate():
        runtime['content_sha256'] = structural_content_hash({k:v for k,v in runtime.items() if k!='content_sha256'})
        return validate_sse_runtime(runtime,timing_only=True,verify_sources=False)
    for name in ('kernel','structural'):
        if name=='structural':
            structural['kernel_source']=runtime['source_files']['kernel']
        raw=json.dumps(runtime[name+'_calibration']).encode()
        path=tmp_path/(name+'-interval.json')
        path.write_bytes(raw)
        runtime['source_files'][name]=dict(path=str(path),sha256=sha256(raw).hexdigest(),bytes=len(raw))
    assert validate()['timing_only']
    probe=build_production_engine(runtime,tmp_path,interval_probe=True)
    assert probe.structural_parameters['benchmark_only'] and len(probe.formal_columns)==272
    with pytest.raises(ValueError):
        build_production_engine(runtime,tmp_path)
    name = next(iter(structural['kernel_values_used']))
    structural['kernel_values_used'][name] *= 2
    runtime['parameters'][name] = structural['kernel_values_used'][name]
    with pytest.raises(ValueError,match='frozen interval kernel'):
        validate()


def test_window_is_the_frozen_exclusive_opening_window():
    from datetime import time
    window = production_window()
    assert window.window_id == 'open5m_v1'
    assert (window.evidence_start, window.evidence_end_exclusive) == (time(9,30), time(9,35))
