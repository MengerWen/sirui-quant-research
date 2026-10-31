from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
import multiprocessing
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_f40_cache as cache
from algobench import formal_f40_stages as stages
from algobench.formal_f40_execution import F40Execution, f40_execution, current_f40_execution
from algobench.formal_panel import FormalPanelConsumer
from test_f40_streaming_matching import graph_case
from test_formal_f40_stages import lifecycle_case


def test_scoring_uses_shared_matching_and_reuses_stock_workspace(monkeypatch):
    from algobench.formal_scorers import score_iceberg_like_replenishment, ScoreParameters
    from algobench.formal_scoring_workspace import ScoringWorkspace
    orders = lifecycle_case()
    artifacts = SimpleNamespace(lifecycle=orders, canonical_events=None, pair_stock_context=None,
        date="2026-04-22", code="000001", quote_tick_metadata=SimpleNamespace(
            date="2026-04-22", code="000001", raw_units_per_tick=1),
        structural_parameters={"bundle": {"parameter_groups": {
            "f40_matching_gates": {"values": {"episode_wall_seconds": .3, "episode_event_gate": 10,
                "search_wall_seconds": 3.11, "search_event_gate": 100, "price_upper_ticks": 4, "theta40_L": 1.}},
            "lambda40": {"values": {"lambda40": .001}}}}})
    params = ScoreParameters(theta_wall_seconds=2., theta_events=100., contract_version=2)
    shared = stages.match_f40_sources
    def reference(episodes, orders, parameters, *, raw_units_per_tick):
        candidates, _ = stages.build_f40_candidates(episodes, orders, parameters,
            raw_units_per_tick=raw_units_per_tick, minimum_weight=parameters.lambda40)
        return stages.match_f40_candidates(candidates, episodes, orders, penalty=parameters.lambda40), {}
    monkeypatch.setattr(stages, "match_f40_sources", reference)
    expected = score_iceberg_like_replenishment(artifacts, params)
    calls = []
    def observed(*args, **kwargs):
        calls.append(True)
        return shared(*args, **kwargs)
    monkeypatch.setattr(stages, "match_f40_sources", observed)
    workspace = ScoringWorkspace()
    with workspace.activate():
        actual = score_iceberg_like_replenishment(artifacts, params)
        again = score_iceberg_like_replenishment(artifacts, params)
    assert len(calls) == 1
    records = workspace.cached_values("f40_matching_telemetry")
    assert len(records) == 1 and "positive_candidate_degree_by_side" in records[0]
    pd.testing.assert_series_equal(actual.scores, expected.scores, check_exact=True)
    pd.testing.assert_series_equal(actual.horizon_anchors, expected.horizon_anchors, check_exact=True)
    np.testing.assert_array_equal(again.scores.to_numpy().view(np.uint64), expected.scores.to_numpy().view(np.uint64))


def _settings(tmp_path):
    return F40Execution(matching_lock=str(tmp_path / "matching.lock"),
        cache_root=str(tmp_path / "matches"), reference_root=str(tmp_path / "references"), stock="2024-11-01/000001")


def test_required_cache_miss_refuses_an_unbounded_integrated_graph(tmp_path,monkeypatch):
    episodes,orders,params=graph_case(15)
    telemetry={}
    settings=replace(_settings(tmp_path),require_matching_cache=True,matching_cache_telemetry=telemetry)
    monkeypatch.setattr(stages,'_match_f40_sources',lambda *a,**k:pytest.fail('integrated graph allocated'))
    with f40_execution(settings),pytest.raises(ValueError,match='complete current dependency'):
        stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=1.)
    assert len(telemetry['requested_keys'])==1 and not telemetry.get('reused_keys')


def test_cached_edges_gain_degree_audit_without_matching_again(tmp_path, monkeypatch):
    episodes, orders, params = graph_case(8, tied=True)
    expected, counts = stages._match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    legacy_counts = {key: counts[key] for key in ("candidates", "retained_candidates")}
    monkeypatch.setattr(cache, "cached_f40_matching", lambda *args: (expected, legacy_counts))
    def forbidden(*args, **kwargs):
        raise AssertionError("accepted matching edges must be reused")
    monkeypatch.setattr(stages, "_match_f40_sources", forbidden)
    with f40_execution(_settings(tmp_path)):
        actual, complete = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert complete == counts
    assert "positive_candidate_degree_by_side" not in legacy_counts


def test_persistent_matching_reuses_exact_edges_and_keeps_path_scale_independent(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "MIN_CACHE_EDGES", 0)
    episodes, orders, params = graph_case(30)
    settings = _settings(tmp_path)
    with f40_execution(settings):
        first, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    entries = cache.index_matching_cache([settings.cache_root])
    assert len(entries) == 1
    before = {p: p.read_bytes() for p in Path(settings.cache_root).rglob('*') if p.is_file()}
    # Read-only source remains sufficient when a different output run reuses it.
    telemetry={}
    consumer = replace(settings, cache_root=str(tmp_path / "new-matches"), cache_entries=entries,
        matching_cache_telemetry=telemetry)
    monkeypatch.setattr(stages, "_match_f40_sources", lambda *a, **k: pytest.fail("matching repeated"))
    with f40_execution(consumer):
        second, again_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(first, second, check_exact=True)
    assert counts == again_counts
    assert len(telemetry['reused_keys'])==1
    assert telemetry['requested_keys']==telemetry['reused_keys']
    assert before == {p: p.read_bytes() for p in before}
    assert not Path(consumer.cache_root).exists()
    assert cache.validate_matching_references(settings.reference_root) == 1
    ids = np.r_[episodes.order_id, orders.order_id]
    a, _ = stages.score_f40_paths(first, episodes, ids, theta_length=1.)
    b, _ = stages.score_f40_paths(second, episodes, ids, theta_length=2.)
    assert np.any(a != b)


@pytest.mark.parametrize("change", ["input", "penalty", "tick", "order", "stock"])
def test_matching_reuse_requires_identical_dependencies(tmp_path, monkeypatch, change):
    monkeypatch.setattr(cache, "MIN_CACHE_EDGES", 0)
    episodes, orders, params = graph_case(15)
    settings = _settings(tmp_path)
    with f40_execution(settings):
        stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    tick = 1.
    if change == "input": orders.loc[0, "submit_qty"] += 1
    if change == "penalty": params = replace(params, lambda40=.002)
    if change == "tick": tick = 2.
    if change == "order": orders = orders.iloc[::-1]
    if change == "stock": settings = replace(settings, stock="2024-11-01/000002")
    original = stages._match_f40_sources
    calls = []
    def compute(*a, **k):
        calls.append(True)
        return original(*a, **k)
    monkeypatch.setattr(stages, "_match_f40_sources", compute)
    with f40_execution(settings):
        stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=tick)
    assert calls == [True]


@pytest.mark.parametrize("target", ["edges", "receipt", "reference"])
def test_matching_evidence_tampering_fails_closed(tmp_path, monkeypatch, target):
    monkeypatch.setattr(cache, "MIN_CACHE_EDGES", 0)
    episodes, orders, params = graph_case(15)
    settings = _settings(tmp_path)
    with f40_execution(settings):
        stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    receipt = Path(next(iter(settings.cache_entries.values())))
    if target == "edges":
        with receipt.with_suffix('.parquet').open('ab') as f: f.write(b'corrupt')
    elif target == "receipt":
        record = json.loads(receipt.read_text()); record['matches'] += 1
        receipt.write_text(json.dumps(record))
    else:
        ref = next(Path(settings.reference_root).glob('*/*.json'))
        record = json.loads(ref.read_text()); record['key'] = 'wrong'
        ref.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="(hash|identity).*mismatch"):
        cache.validate_matching_references(settings.reference_root)


def test_light_stock_matching_does_not_publish_remote_cache_files(tmp_path):
    episodes, orders, params = graph_case(15)
    settings = _settings(tmp_path)
    with f40_execution(settings):
        stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert not Path(settings.cache_root).exists()
    assert not Path(settings.reference_root).exists()


def test_matching_identity_ignores_unrelated_lifecycle_attributes():
    episodes, orders, _ = graph_case(15)
    before = cache._frame_hash(orders, cache.ORDER_COLUMNS)
    class WorkspacePayload:
        def __deepcopy__(self, memo):
            raise AssertionError('unrelated workspace payload copied')
    orders.attrs['other_pair_arrays'] = WorkspacePayload()
    assert cache._frame_hash(orders, cache.ORDER_COLUMNS) == before
    assert 'other_pair_arrays' in orders.attrs


def test_interrupted_cache_publication_is_recomputed_before_reuse(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, 'MIN_CACHE_EDGES', 0)
    episodes, orders, params = graph_case(15)
    settings = _settings(tmp_path)
    publish = cache.atomic_write_json
    monkeypatch.setattr(cache, 'atomic_write_json', lambda *a, **k: (_ for _ in ()).throw(OSError('interrupted')))
    with f40_execution(settings), pytest.raises(OSError, match='interrupted'):
        stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert list(Path(settings.cache_root).glob('*/*.parquet'))
    assert cache.index_matching_cache([settings.cache_root]) == {}
    monkeypatch.setattr(cache, 'atomic_write_json', publish)
    with f40_execution(settings):
        matches, _ = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert len(matches) == 15
    assert cache.validate_matching_references(settings.reference_root) == 1


@pytest.mark.parametrize("local_scratch", [False, True])
@pytest.mark.parametrize("variant", ["optimized", "reference", "shadow"])
@pytest.mark.parametrize("persist_cache", [False, True])
def test_runner_carries_resources_without_serializing_cache_inventory(tmp_path, monkeypatch, local_scratch, variant, persist_cache):
    monkeypatch.setattr('algobench.formal_raw_bank_startup.prepare_worker_parameter_preload',lambda path:None)
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import run_open5m_raw_bank as runner
    monkeypatch.setattr(runner, 'run', lambda args: args)
    args = runner.main(['--config', 'config.yaml', '--runtime-parameters', 'runtime.json',
        '--output-root', str(tmp_path/'output'), '--scratch-root', str(tmp_path/'scratch'),
        '--local-temp-root', str(tmp_path/'local'), '--expected-revision', 'revision'])
    args.local_derived_scratch = local_scratch
    args.execution_variant = variant
    args.persist_f40_matching_cache = persist_cache
    monkeypatch.setattr(runner, 'load_config', lambda path: None)
    observed = []
    def panel(*a, **kwargs):
        settings = current_f40_execution()
        assert settings.cache_entries == {}
        assert settings.cache_root == (str((args.output_root / "f40_matches").resolve()) if persist_cache else None)
        assert (Path(settings.cache_index_path).is_file() if persist_cache else settings.cache_index_path is None)
        assert (args.output_root / "f40_matches").exists() is persist_cache
        assert (settings.reference_root is not None) is persist_cache
        assert kwargs['compute_workers'] == 2 and kwargs['compute_queue_depth'] == 4
        assert kwargs['materialized_day_limit'] == 1 and kwargs['workers'] == 1
        assert kwargs['pair_scoring_mode'] == {"optimized": "stream", "reference": "store", "shadow": "shadow"}[variant]
        assert kwargs['train_artifact_mode'] == ("sufficient" if variant == "optimized" else "full")
        expected_scratch = Path(settings.matching_lock).parent / "derived" if local_scratch else args.scratch_root
        assert kwargs['derived_scratch_root'] == expected_scratch
        effective = json.loads((args.output_root / "effective_config.json").read_text())
        assert effective["effective_derived_scratch_root"] == str(expected_scratch.resolve())
        with f40_execution(settings):
            consumer = ResourceProbeConsumer(cfg=None, output_root=tmp_path)
        assert consumer.f40_resources == settings
        observed.append(Path(settings.matching_lock).parent)
        return 'complete'
    monkeypatch.setattr(runner, 'run_formal_windows', panel)
    assert runner.compute_panel(args, None, SimpleNamespace(window_id='open5m', output_token='open5m'), ['2024-01-02'],
        Path('registry.yaml'), SimpleNamespace(gate=None, bundle_sha256='hash'), effective_config={}) == 'complete'
    assert not observed[0].exists()
    with pytest.raises(SystemExit):
        runner.main(['--config','c','--runtime-parameters','r','--output-root','o',
            '--scratch-root','s','--expected-revision','rev','--compute-workers','0'])


class ResourceProbeConsumer(FormalPanelConsumer):
    def __post_init__(self):
        pass

    def _consume(self, item):
        from algobench.formal_f40_streaming import _memory_slot
        from snapshot.scheduler import ConsumerOutput
        with _memory_slot(5_000_000):
            start = time.monotonic()
            time.sleep(.15)
            return ConsumerOutput(payload={'probe':(start, time.monotonic(), current_f40_execution().matching_lock)})


def test_runner_reuses_explicit_matching_source_with_read_only_cache_policy(tmp_path, monkeypatch):
    monkeypatch.setattr('algobench.formal_raw_bank_startup.prepare_worker_parameter_preload',lambda path:None)
    import run_open5m_raw_bank as runner
    monkeypatch.setattr(cache, "MIN_CACHE_EDGES", 0)
    episodes, orders, parameters = graph_case(20)
    source = _settings(tmp_path / "source")
    Path(source.matching_lock).parent.mkdir()
    with f40_execution(source):
        expected, counts = stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
    preserved = {p: p.read_bytes() for p in Path(source.cache_root).rglob("*") if p.is_file()}
    monkeypatch.setattr(runner, "run", lambda args: args)
    args = runner.main(["--config", "config.yaml", "--runtime-parameters", "runtime.json",
        "--output-root", str(tmp_path / "output"), "--scratch-root", str(tmp_path / "scratch"),
        "--local-temp-root", str(tmp_path / "local"), "--expected-revision", "revision",
        "--no-persist-f40-matching-cache", "--f40-reuse-root", source.cache_root])
    monkeypatch.setattr(runner, "load_config", lambda path: None)
    monkeypatch.setattr(stages, "_match_f40_sources", lambda *a, **k: pytest.fail("已验收匹配不应重算"))
    def consume(*args, **kwargs):
        settings = replace(current_f40_execution(), stock=source.stock)
        assert settings.cache_root is None and settings.cache_index_path
        with f40_execution(settings):
            actual, actual_counts = stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        assert actual_counts == counts
        return "complete"
    monkeypatch.setattr(runner, "run_formal_windows", consume)
    assert runner.compute_panel(args, None, SimpleNamespace(window_id="open5m", output_token="open5m"),
        ["2024-01-02"], Path("registry.yaml"), SimpleNamespace(gate=None, bundle_sha256="hash"),
        effective_config={}) == "complete"
    assert not (args.output_root / "f40_matches").exists()
    assert cache.validate_matching_references(args.output_root / "f40_references") == 1
    assert preserved == {p: p.read_bytes() for p in preserved}


@pytest.mark.parametrize("method", ["spawn", "forkserver"])
def test_serialized_consumer_uses_current_run_lock_in_each_worker(tmp_path, method, monkeypatch):
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip("process start method unavailable")
    monkeypatch.setenv("SIRUI_F40_MATCH_LOCK", str(tmp_path / "stale.lock"))
    context = multiprocessing.get_context(method)
    for stage in range(2):
        lock = str(tmp_path / f"stage-{stage}.lock")
        with f40_execution(F40Execution(matching_lock=lock)):
            consumer = ResourceProbeConsumer(cfg=None, output_root=tmp_path)
        with ProcessPoolExecutor(2, mp_context=context) as pool:
            results = [row.payload['probe'] for row in pool.map(consumer,
                [SimpleNamespace(date="2024-01-02", code=str(i), input_rows=1) for i in range(4)])]
        assert {row[2] for row in results} == {lock}
        ordered = sorted(results)
        assert all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:]))


def test_run_identity_rejects_changed_parameters_or_scope(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from run_open5m_raw_bank import bind_run_identity
    identity = {"runtime_content_sha256": "a", "dates": ["2024-01-02"]}
    bind_run_identity(tmp_path, identity, resume=False)
    bind_run_identity(tmp_path, identity, resume=True)
    with pytest.raises(ValueError, match="requires --resume"):
        bind_run_identity(tmp_path, identity, resume=False)
    with pytest.raises(ValueError, match="identity differs"):
        bind_run_identity(tmp_path, {**identity, "runtime_content_sha256": "b"}, resume=True)
