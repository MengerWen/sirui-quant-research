from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import io

from algobench.formal_f40_stages import write_f40_source, read_f40_source, collect_f40_stage, match_f40_candidates, score_f40_paths, archive_f40_sources, local_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters, build_f40_candidates, best_positive_per_anchor


def lifecycle_case():
    start = pd.Timestamp("2026-04-22 09:30")
    trades = []
    for i, end in enumerate((.5, 1.5, 2.5)):
        trades.append([{"seq": i*10+4+j, "ts": start+pd.Timedelta(seconds=end-.2+.2*j), "qty": 50., "price_tick": 100.+i} for j in range(2)])
    return pd.DataFrame({"order_id": [900, 700, 500, 300], "side": "B", "ord_type": "L", "submit_seq": [1, 11, 21, 31],
        "submit_ts": [start+pd.Timedelta(seconds=x) for x in (0., 1.2, 1.8, 3.)], "submit_price_tick": [100., 101., 102., 103.],
        "submit_qty": 100., "trade_events": trades+[[]]})


def write_source(root):
    replay = SimpleNamespace(lifecycle=lifecycle_case(), canonical_events=None, quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1.))
    path = root / "000001.parquet"
    receipt = write_f40_source(path, replay, date="2026-04-22", code="000001")
    return path, receipt


@pytest.mark.parametrize('use_dictionary',[False,True])
@pytest.mark.parametrize('empty_trades', [False, True])
def test_fact_and_prepared_readers_preserve_sparse_column_types(tmp_path, empty_trades,use_dictionary):
    import algobench.formal_f40_stages as module
    lifecycle = lifecycle_case()
    if empty_trades:
        lifecycle['trade_events'] = [[] for _ in range(len(lifecycle))]
    replay = SimpleNamespace(lifecycle=lifecycle, canonical_events=None,
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1.))
    source_path = tmp_path/'source.parquet'
    source = module.write_f40_source(source_path, replay, date='2026-04-22', code='000001',use_dictionary=use_dictionary)
    parameters = StructuralCalibrationParameters()
    prepared_path = tmp_path/'prepared.parquet'
    prepared = module.prepare_f40_source((source_path, source, parameters, prepared_path),use_dictionary=use_dictionary)
    for path, actual, kinds in (
        (source_path, module.read_f40_source(source_path, source), ('order', 'trade')),
        (prepared_path, module.read_f40_prepared_source(prepared_path, prepared, parameters), ('order', 'episode'))):
        table = module.pq.ParquetFile(path).read(use_threads=False)
        for frame, kind in zip(actual[:2], kinds):
            columns = [name for name in table.column_names if name.startswith(kind+'_')]
            reference = table.filter(module.pc.equal(table['kind'], kind)).select(columns).to_pandas()
            reference = reference.rename(columns=lambda name:name[len(kind)+1:]).reset_index(drop=True)
            pd.testing.assert_frame_equal(frame, reference, check_exact=True)
        assert actual[2] == 1.


def test_stock_fact_conversion_keeps_one_worker_and_identical_parquet_bytes(tmp_path, monkeypatch):
    import algobench.formal_f40_stages as module
    arrow = module.pa
    calls = []
    def convert(frame, **kwargs):
        calls.append(kwargs['nthreads'])
        return arrow.Table.from_pandas(frame, **kwargs)
    def reference(frame, **kwargs):
        return arrow.Table.from_pandas(frame, **{**kwargs, 'nthreads':None})
    monkeypatch.setattr(module,'pa',SimpleNamespace(Table=SimpleNamespace(from_pandas=reference),
        concat_tables=arrow.concat_tables))
    expected, expected_receipt = write_source(tmp_path/'reference')
    monkeypatch.setattr(module,'pa',SimpleNamespace(Table=SimpleNamespace(from_pandas=convert),
        concat_tables=arrow.concat_tables))
    actual, actual_receipt = write_source(tmp_path/'single')
    assert calls == [1,1]
    assert actual_receipt == expected_receipt
    assert actual.read_bytes() == expected.read_bytes()


@pytest.mark.parametrize('fault', [None, 'manifest', 'upload'])
def test_streaming_archive_captures_closed_sources_and_keeps_failed_evidence(tmp_path, monkeypatch, fault):
    import threading
    import algobench.formal_f40_stages as module
    root, archive_path = tmp_path/'sources', tmp_path/'publication'/'f40_sources.tar'
    captured = threading.Event()
    original = module._write_f40_archive_member
    def append(bundle, path, **kwargs):
        result = original(bundle, path, **kwargs)
        captured.set()
        return result
    monkeypatch.setattr(module, '_write_f40_archive_member', append)
    monkeypatch.setattr(module.os, 'getuid', lambda:1007, raising=False)
    monkeypatch.setattr(module.os, 'getgid', lambda:1007, raising=False)
    class Input(io.BytesIO):
        def close(self):
            self.payload = self.getvalue()
            super().close()
    class Process:
        def __init__(self):
            self.stdin, self.exited = Input(), False
        def wait(self):
            self.exited = True
            return 1 if fault == 'upload' else 0
        def poll(self):
            return (1 if fault == 'upload' else 0) if self.exited else None
        def kill(self):
            self.exited = True
    process = Process()
    creating_thread = threading.get_ident()
    def popen(argv, **kwargs):
        assert threading.get_ident() == creating_thread
        assert argv[:3] == ['mc','pipe','--quiet']
        assert argv[argv.index('--part-size')+1] == '16MiB'
        assert argv[argv.index('--concurrent')+1] == '4'
        assert argv[-1] == 'company/bucket/owned/f40_sources.tar'
        return process
    monkeypatch.setattr(module.subprocess, 'Popen', popen)
    publication = SimpleNamespace(executable='mc', target=lambda path:'company/bucket/owned/f40_sources.tar')
    capture = module.StreamingF40Archive(root, archive_path, publication=publication,
        target=tmp_path/'remote/f40_sources.tar')
    try:
        first_path, first = write_source(root)
        assert captured.wait(3), 'completed stock facts should enter the archive before the day finishes'
        if fault == 'manifest':
            first['sha256'] = '0'*64
        capture.stop()
        if fault:
            with pytest.raises((RuntimeError, ValueError), match='upload|members'):
                capture.finish([first])
            assert first_path.is_file()
            with pytest.raises(ValueError, match='verification'):
                capture.cleanup_sources()
        else:
            metadata = capture.finish([first])
            assert process.stdin.payload == archive_path.read_bytes()
            manifest = archive_path.with_name('f40_sources.json')
            manifest.write_text(json.dumps(dict(sources=[first], archive=metadata)))
            module.validate_f40_sources(manifest)
            capture.cleanup_sources()
            assert not root.exists()
            assert metadata['sha256'] == hashlib.sha256(archive_path.read_bytes()).hexdigest()
    finally:
        capture.stop()
        capture._executor.shutdown(wait=True)


def test_streaming_archive_returns_cpu_capacity_while_waiting_for_sources(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import threading
    from algobench import formal_f40_stages as module, formal_parallel_structural_pairs as slots
    active = []
    ready = threading.Event()
    @contextmanager
    def lease(root):
        active.append(True)
        try:
            yield
        finally:
            active.pop()
    writer = module._archive_bundle_writer
    @contextmanager
    def opened(*args, **kwargs):
        with writer(*args, **kwargs) as archive:
            ready.set()
            yield archive
    monkeypatch.setattr(slots, 'structural_cpu_slot', lease)
    monkeypatch.setattr(module, '_archive_bundle_writer', opened)
    capture = module.StreamingF40Archive(tmp_path/'sources', tmp_path/'facts.tar', cpu_slots=tmp_path/'slots')
    try:
        assert ready.wait(3)
        assert not active, '等待新结果时应归还计算槽'
    finally:
        capture.stop()
        capture.finish([])
    assert not active


def test_target_scorer_assigns_completed_path_time_to_all_members():
    from algobench.formal_scorers import score_iceberg_like_replenishment, ScoreParameters
    orders = lifecycle_case()
    artifacts = SimpleNamespace(lifecycle=orders, canonical_events=None, pair_stock_context=None,
        date="2026-04-22", code="000001",
        quote_tick_metadata=SimpleNamespace(date="2026-04-22", code="000001", raw_units_per_tick=1),
        structural_parameters={"bundle": {"parameter_groups": {
            "f40_matching_gates": {"values": {"episode_wall_seconds": .3, "episode_event_gate": 10,
                "search_wall_seconds": 3.11, "search_event_gate": 100, "price_upper_ticks": 4, "theta40_L": 1.}},
            "lambda40": {"values": {"lambda40": .001}}}}})
    result = score_iceberg_like_replenishment(artifacts, ScoreParameters(theta_wall_seconds=2., theta_events=100., contract_version=2))
    assert (result.scores > 0).all()
    assert result.horizon_anchors.eq(orders.submit_ts.max()).all()


def test_f40_refill_at_cutoff_cannot_change_already_observed_match_support():
    from algobench.formal_f40_stages import match_f40_sources
    from algobench.formal_structural_calibration import build_f40_trade_episodes

    orders = lifecycle_case()
    cutoff = orders.submit_ts.max()
    parameters = StructuralCalibrationParameters(theta_wall_seconds=2., theta_events=100.,
        f40_episode_wall_seconds=.3, f40_episode_event_gap=10, f40_search_wall_seconds=3.11,
        f40_search_event_gap=100, f40_price_upper_ticks=4, lambda40=.001)

    def matched(frame, endpoint):
        visible = frame.loc[frame.submit_ts.lt(endpoint)]
        episodes, _, _ = build_f40_trade_episodes(visible, canonical_events=None,
            episode_wall_seconds=.3, episode_event_gap=10)
        matches, _ = match_f40_sources(episodes, visible, parameters, raw_units_per_tick=1.)
        return matches

    early = matched(orders, cutoff)
    more = matched(orders, cutoff+pd.Timedelta(milliseconds=1))
    assert 300 not in set(early.replacement_order_id)
    assert 300 in set(more.replacement_order_id)
    changed = orders.copy(deep=True)
    changed.loc[changed.order_id.eq(300), "submit_price_tick"] += 100
    pd.testing.assert_frame_equal(early, matched(changed.sample(frac=1, random_state=7), cutoff))


@pytest.mark.parametrize("theta_length", [.001, 1., 17.3])
def test_path_scores_keep_component_edge_order_with_one_lifecycle_lookup(monkeypatch, theta_length):
    rng = np.random.default_rng(402)
    lengths = rng.integers(1, 9, size=300)
    nodes = [np.arange(int(length)+1, dtype=np.int64) + (i-150)*20
        for i, length in enumerate(lengths)]
    sources = np.concatenate([path[:-1] for path in nodes])
    targets = np.concatenate([path[1:] for path in nodes])
    component = np.repeat(np.arange(len(lengths)), lengths)
    weights = rng.uniform(.01, 1., len(sources))
    permutation = rng.permutation(len(sources))
    episodes = pd.DataFrame({"episode_id": np.arange(len(sources)), "order_id": sources})
    matches = pd.DataFrame({"episode_id": permutation, "replacement_order_id": targets[permutation],
        "W": weights[permutation]})
    order_ids = np.concatenate(nodes)[::-1]
    expected = np.zeros(len(order_ids))
    rows = []
    encountered = component[permutation]
    for group in dict.fromkeys(encountered):
        positions = np.flatnonzero(encountered == group)
        original = permutation[positions]
        value = float(np.exp(np.mean(np.log(weights[original]))) * -np.expm1(-len(positions)/theta_length))
        expected[np.isin(order_ids, nodes[group])] = value
        rows.extend(dict(path_id=int(nodes[group].min()), source_order_id=int(sources[i]),
            replacement_order_id=int(targets[i]), W=float(weights[i]), path_score=value) for i in original)
    original_get_indexer = pd.Index.get_indexer
    calls = []
    def get_indexer(index, target, *args, **kwargs):
        if np.array_equal(index.to_numpy(), order_ids):
            calls.append(len(target))
        return original_get_indexer(index, target, *args, **kwargs)
    monkeypatch.setattr(pd.Index, "get_indexer", get_indexer)
    actual, evidence = score_f40_paths(matches, episodes, order_ids, theta_length=theta_length)
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
    pd.testing.assert_frame_equal(evidence, pd.DataFrame(rows), check_exact=True)
    assert calls == [sum(len(path) for path in nodes)]


def test_path_scores_reject_missing_lifecycle_members():
    matches = pd.DataFrame({"episode_id": [0], "replacement_order_id": [12], "W": [.8]})
    episodes = pd.DataFrame({"episode_id": [0], "order_id": [10]})
    with pytest.raises(ValueError, match="absent lifecycle order"):
        score_f40_paths(matches, episodes, np.array([10]), theta_length=1.)


def test_compact_source_roundtrip_and_tamper_rejection(tmp_path):
    path, receipt = write_source(tmp_path)
    orders, trades, tick = read_f40_source(path, receipt)
    assert len(orders) == 4 and len(trades) == 6 and tick == 1.
    assert orders.order_id.tolist() == [900, 700, 500, 300]
    with path.open("ab") as handle:
        handle.write(b"broken")
    with pytest.raises(ValueError, match="hash"):
        read_f40_source(path, receipt)


@pytest.mark.parametrize("compression", [None, "zstd"])
def test_daily_source_validation_decodes_counts_and_identity(tmp_path, compression):
    from algobench.formal_f40_stages import validate_f40_sources
    path, source = write_source(tmp_path / "local")
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [source], compression=compression)
    manifest = {"sources": [source], "archive": archive}
    target = tmp_path / "f40_sources.json"
    target.write_text(json.dumps(manifest))
    validate_f40_sources(target)
    manifest["sources"][0]["orders"] += 1
    target.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="row count"):
        validate_f40_sources(target)
    manifest["sources"][0]["orders"] -= 1
    manifest["sources"][0]["code"] = "999999"
    target.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="identity"):
        validate_f40_sources(target)


def test_anchor_pass_has_no_search_cap_dependency(tmp_path):
    path, receipt = write_source(tmp_path)
    params = asdict(StructuralCalibrationParameters(f40_episode_wall_seconds=.3, f40_search_wall_seconds=.01))
    _, _, runs, telemetry = collect_f40_stage((path, receipt, "anchor", params, 1.))
    np.testing.assert_allclose(runs["search_wall_seconds"].values, [.3, .5, .7])
    assert telemetry["candidates"] == 0


@pytest.mark.parametrize('fault', [None, 'archive', 'proof'])
def test_persistent_source_verification_reuses_content_proof_and_reads_complete_bytes(tmp_path, monkeypatch, fault):
    import algobench.formal_f40_stages as module
    import algobench.artifact_io as artifacts
    path, source = write_source(tmp_path/'sources')
    published = tmp_path/'publication'
    archive = archive_f40_sources(path.parent,published/'f40_sources.tar',[source],compression='zstd')
    manifest_path = published/'f40_sources.json'
    manifest_path.write_text(json.dumps(dict(sources=[source],archive=archive)))
    module.validate_f40_sources(manifest_path)
    proof_path = published/'f40_source_validation.json'
    if fault == 'proof':proof_path.write_text('{}')
    reads, decodes = [], []
    class Publication:
        def object_size(self, path):
            return path.stat().st_size
        def read_json(self, path, *, optional=False, with_sha256=False):
            data=path.read_bytes();value=json.loads(data)
            return (value,hashlib.sha256(data).hexdigest()) if with_sha256 else value
        def readback_sha256(self, path):
            reads.append(path)
            return '0'*64 if fault == 'archive' else hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(artifacts.ObjectPublication,'for_path',lambda path:Publication())
    validate = module._validate_f40_table
    def decode(table, expected):
        decodes.append(expected['code']);validate(table,expected)
    monkeypatch.setattr(module,'_validate_f40_table',decode)
    if fault == 'archive':
        with pytest.raises(ValueError,match='hash mismatch'):
            module.validate_f40_sources(manifest_path,read_only=True)
    else:
        module.validate_f40_sources(manifest_path,read_only=True)
        assert len(decodes) == (1 if fault == 'proof' else 0)
        assert len(reads) == (0 if fault == 'proof' else 1)


@pytest.mark.parametrize('corrupt', [False, True])
def test_archive_validation_decodes_bounded_parallel_members_before_receipt(tmp_path, monkeypatch, corrupt):
    import threading
    import algobench.formal_f40_stages as module
    source_root = tmp_path/'local'
    _, first = write_source(source_root)
    replay = SimpleNamespace(lifecycle=lifecycle_case(), canonical_events=None,
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1.))
    second = write_f40_source(source_root/'000002.parquet', replay, date='2026-04-22', code='000002')
    archive = archive_f40_sources(source_root, tmp_path/'facts.tar', [first, second], compression='zstd')
    if corrupt:
        second['orders'] += 1
    manifest = tmp_path/'f40_sources.json'
    manifest.write_text(json.dumps(dict(sources=[first, second], archive=archive)))
    entered = threading.Barrier(2)
    validate = module._validate_f40_table
    def check(table, expected):
        entered.wait(timeout=3)
        validate(table, expected)
    monkeypatch.setattr(module, '_validate_f40_table', check)
    if corrupt:
        with pytest.raises(ValueError, match='row count'):
            module.validate_f40_sources(manifest, validation_workers=2)
        assert not manifest.with_name('f40_source_validation.json').exists()
    else:
        module.validate_f40_sources(manifest, validation_workers=2)
        assert json.loads(manifest.with_name('f40_source_validation.json').read_text())['content_validated'] is True


def test_matching_tie_uses_time_before_numeric_order_id():
    start = pd.Timestamp("2026-04-22 09:30")
    episodes = pd.DataFrame({"episode_id": [1, 2], "order_id": [10, 11], "end_ts": [start, start], "end_seq": [2, 3]})
    orders = pd.DataFrame({"order_id": [900, 100], "submit_ts": [start+pd.Timedelta(seconds=1), start+pd.Timedelta(seconds=2)], "submit_seq": [4, 5]})
    candidates = pd.DataFrame({"episode_id": [1, 1, 2, 2], "replacement_order_id": [900, 100, 900, 100], "W": .8, "episode_end_seq": [2, 2, 3, 3], "replacement_submit_seq": [4, 5, 4, 5]})
    matched = match_f40_candidates(candidates, episodes, orders, penalty=.1)
    assert list(zip(matched.episode_id, matched.replacement_order_id)) == [(1, 900), (2, 100)]
    shuffled = match_f40_candidates(candidates.sample(frac=1, random_state=2), episodes.iloc[::-1], orders.iloc[::-1], penalty=.1)
    pd.testing.assert_frame_equal(matched, shuffled)


def test_branching_order_component_does_not_become_a_path():
    episodes = pd.DataFrame({"episode_id": [1, 2], "order_id": [10, 10]})
    matches = pd.DataFrame({"episode_id": [1, 2], "replacement_order_id": [20, 30], "W": [.9, .8]})
    scores, evidence = score_f40_paths(matches, episodes, np.array([10, 20, 30]), theta_length=1.)
    assert not scores.any() and evidence.empty


@pytest.mark.parametrize("compression", [None, "zstd"])
def test_single_matching_calibration_freezes_scale_and_reuses_verified_stages(tmp_path, monkeypatch, compression):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    sys.path.insert(0, str(scripts))
    import calibrate_open5m_f40_stages as stages_module
    from calibrate_open5m_f40_stages import calibrate_f40_stages
    from contextlib import contextmanager
    active = []
    entries = []
    executor = stages_module.ProcessPoolExecutor
    quantiles = stages_module.equal_date_quantiles

    @contextmanager
    def stage_pool(**kwargs):
        entries.append(kwargs)
        with executor(**kwargs) as pool:
            active.append(pool)
            yield pool
        active.clear()

    def quantiles_after_workers_exit(runs, probabilities, **kwargs):
        assert not active
        return quantiles(runs, probabilities, **kwargs)

    monkeypatch.setattr(stages_module, "ProcessPoolExecutor", stage_pool)
    monkeypatch.setattr(stages_module, "equal_date_quantiles", quantiles_after_workers_exit)
    day = "2026-04-22"
    root = tmp_path / "daily_supports" / f"date={day}"
    _, source = write_source(root / "f40_sources")
    manifest = {"date": day, "business_revision": "rev", "universe_hash": "u", "expected_stock_days": 1, "no_evidence_codes": [], "sources": [source]}
    manifest["archive"] = archive_f40_sources(root / "f40_sources", root / "facts.tar", [source], compression=compression)
    manifest_path = root / "f40_sources.json"
    manifest_path.write_text(json.dumps(manifest))
    (root / "receipt.json").write_text(json.dumps({"universe_hash": "u", "f40_sources_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest()}))
    result = calibrate_f40_stages(output_root=tmp_path, dates=[day], revision="rev", dates_sha256="dates", workers=1)
    assert len(result["rounds"]) == 1
    assert result["theta40_L"] == result["rounds"][0]["theta40_L_output"]
    assert [row["stage"] for row in result["stages"]] == ["episode", "anchor", "cost", "match_1"]
    assert len(entries) == 4
    again = calibrate_f40_stages(output_root=tmp_path, dates=[day], revision="rev", dates_sha256="dates", workers=1)
    assert again == result
    assert len(entries) == 8


@pytest.mark.parametrize("compression", [None, "zstd"])
def test_daily_archive_preserves_source_hash_and_rejects_modified_archive(tmp_path, compression):
    path, receipt = write_source(tmp_path / "local")
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [receipt], compression=compression)
    assert not path.parent.exists()
    manifest = {"sources": [receipt], "archive": archive}
    with local_f40_sources(tmp_path / "manifest.json", manifest) as local:
        orders, _, _ = read_f40_source(local / receipt["file"], receipt)
        assert len(orders) == 4
    with (tmp_path / "facts.tar").open("ab") as handle:
        handle.write(b"broken")
    with pytest.raises(ValueError, match="archive hash"):
        with local_f40_sources(tmp_path / "manifest.json", manifest):
            pass


def test_full_period_stage_quantiles_fit_the_support_input_budget(tmp_path, monkeypatch):
    from contextlib import contextmanager
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import calibrate_open5m_f40_stages as stages_module
    import algobench.formal_calibration_quantiles as quantiles_module

    dates = ["2026-06-26", "2026-06-29", "2026-06-30"]
    manifests = {}
    for day in dates:
        path = tmp_path / f"{day}.json"
        source = {"business_revision": "source"}
        path.write_text(json.dumps(source))
        manifests[day] = path, source

    @contextmanager
    def pool(*args, **kwargs):
        yield None

    def day_stage(*, day, stage, **kwargs):
        if stage == "cost":
            values = (np.arange(100, dtype=np.float64) + dates.index(day) * 100 + 1) / 1000
            support = quantiles_module.WeightedSupportRun(values, np.full(100, .01), 100)
            combined = {"lambda40": support}
        else:
            names = {"episode": ("episode_wall_seconds", "episode_event_gate"),
                     "anchor": ("search_wall_seconds", "search_event_gate", "price_upper_ticks"),
                     "match_1": ("theta40_L",)}[stage]
            support = quantiles_module.WeightedSupportRun(np.array([1.]), np.array([1.]), 1)
            combined = {name: support for name in names}
        return combined, {"date": day, "stage": stage}

    monkeypatch.setattr(stages_module, "_load_sources", lambda *args: manifests)
    monkeypatch.setattr(stages_module, "_matching_pool", pool)
    monkeypatch.setattr(stages_module, "_day_stage", day_stage)
    expected = stages_module.calibrate_f40_stages(output_root=tmp_path / "baseline", dates=dates,
        revision="run", dates_sha256="dates", workers=1, input_cache_bytes=0)
    monkeypatch.setattr(quantiles_module, "_REDUCTION_ARRAY_BUDGET", 8000)
    actual = stages_module.calibrate_f40_stages(output_root=tmp_path / "bounded", dates=dates,
        revision="run", dates_sha256="dates", workers=1, input_cache_bytes=0)
    assert actual["parameters"] == expected["parameters"]
    assert [row["quantiles"] for row in actual["stages"]] == [row["quantiles"] for row in expected["stages"]]


def test_archive_reads_release_completed_file_cache_and_preserve_facts(tmp_path, monkeypatch):
    import os
    import algobench.formal_f40_stages as module
    released = []
    synced = set()
    real_fsync = os.fsync

    def sync(fd):
        if os.name == "posix":
            real_fsync(fd)
        else:
            os.fstat(fd)
        synced.add(fd)

    def advise(fd, offset, length, advice):
        assert fd in synced
        assert (offset, length, advice) == (0, 0, 4)
        released.append(os.fstat(fd).st_size)

    monkeypatch.setattr(module.os, "fsync", sync)
    monkeypatch.setattr(module.os, "posix_fadvise", advise, raising=False)
    monkeypatch.setattr(module.os, "POSIX_FADV_DONTNEED", 4, raising=False)
    path, receipt = write_source(tmp_path / "local")
    expected = path.read_bytes()
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [receipt])
    manifest = {"sources": [receipt], "archive": archive}
    assert released
    released.clear()
    with local_f40_sources(tmp_path / "manifest.json", manifest) as local:
        assert (local / receipt["file"]).read_bytes() == expected
        assert len(released) == 1
    assert released == [archive["bytes"]]
    assert hashlib.sha256((tmp_path / "facts.tar").read_bytes()).hexdigest() == archive["sha256"]


def test_reduced_cost_support_and_positive_matching_equal_complete_candidates():
    rng = np.random.default_rng(728)
    start = pd.Timestamp("2026-04-22 09:30")
    episodes = pd.DataFrame({"episode_id": np.arange(50), "order_id": np.arange(50)+1000, "side": "B",
        "end_ts": start+pd.to_timedelta(np.arange(50)*.05, unit="s"), "end_seq": np.arange(50)*5+1,
        "price_tick": rng.integers(100, 105, 50)*100., "consumed_qty": rng.integers(1, 10, 50)*100.})
    orders = pd.DataFrame({"order_id": np.arange(80), "ord_type": "L", "side": "B", "submit_ts": start+pd.to_timedelta(np.arange(80)*.05+.001, unit="s"),
        "submit_seq": np.arange(80)*5+2, "submit_price_tick": rng.integers(100, 105, 80)*100., "submit_qty": rng.integers(1, 10, 80)*100.})
    params = StructuralCalibrationParameters(f40_price_upper_ticks=2, f40_search_wall_seconds=1.)
    full, _ = build_f40_candidates(episodes, orders, params, raw_units_per_tick=100.)
    best, _ = build_f40_candidates(episodes, orders, params, raw_units_per_tick=100., best_only=True)
    np.testing.assert_array_equal(best_positive_per_anchor(full, anchor="episode_id", value="W"), best_positive_per_anchor(best, anchor="episode_id", value="W"))
    compact, _ = build_f40_candidates(episodes, orders, params, raw_units_per_tick=100., minimum_weight=.05)
    assert compact.attrs["full_candidate_count"] == len(full) and len(compact) < len(full)
    pd.testing.assert_frame_equal(match_f40_candidates(full, episodes, orders, penalty=.05), match_f40_candidates(compact, episodes, orders, penalty=.05))


def test_interleaved_dates_preserve_frozen_parameters_and_exact_supports(tmp_path):
    from calibrate_open5m_f40_stages import calibrate_f40_stages
    source = tmp_path / "source"
    dates = ["2026-04-21", "2026-04-22"]
    for day in dates:
        root = source / "daily_supports" / f"date={day}"
        orders = lifecycle_case()
        shift = pd.Timestamp(day) - pd.Timestamp("2026-04-22")
        orders["submit_ts"] += shift
        for trades in orders.trade_events:
            for trade in trades:
                trade["ts"] += shift
        replay = SimpleNamespace(lifecycle=orders, canonical_events=None, quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1.))
        receipt = write_f40_source(root / "f40_sources/000001.parquet", replay, date=day, code="000001")
        manifest = {"date": day, "business_revision": "source", "universe_hash": "u", "expected_stock_days": 1, "no_evidence_codes": [], "sources": [receipt]}
        path = root / "f40_sources.json"
        path.write_text(json.dumps(manifest))
        (root / "receipt.json").write_text(json.dumps({"business_revision": "source", "universe_hash": "u", "f40_sources_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}))
    outputs = []
    for concurrency in (1, 2):
        root = tmp_path / str(concurrency)
        outputs.append(calibrate_f40_stages(output_root=root, dates=dates, revision="run", dates_sha256="dates", workers=2,
            source_root=source, source_revision="source", day_concurrency=concurrency))
    assert outputs[0]["parameters"] == outputs[1]["parameters"]
    assert outputs[0]["theta40_L"] == outputs[1]["theta40_L"]
    for day in dates:
        for stage in ("episode", "anchor", "cost", "match_1"):
            with np.load(tmp_path / "1/f40_stages" / stage / f"date={day}/supports.npz") as a, np.load(tmp_path / "2/f40_stages" / stage / f"date={day}/supports.npz") as b:
                for name in a.files:
                    np.testing.assert_array_equal(a[name], b[name])


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("sparse", [False, True])
def test_sidewise_source_matching_equals_complete_candidate_graph(seed, sparse, monkeypatch):
    import algobench.formal_f40_stages as module
    if sparse:
        import algobench.formal_structural_calibration as structural
        monkeypatch.setattr(structural, "_DENSE_MATCHING_MAX_NODES", 1)
        monkeypatch.setattr(structural, "_DENSE_COMPONENT_MATCHING_MAX_NODES", 1)
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2026-04-22 09:30")
    episodes = pd.DataFrame({"episode_id": np.arange(48), "order_id": np.arange(48)+1000,
        "side": np.tile(["B", "S"], 24), "end_ts": start+pd.to_timedelta(np.arange(48)*.05, unit="s"),
        "end_seq": np.arange(48)*5+1, "price_tick": rng.integers(100, 103, 48)*100.,
        "consumed_qty": np.full(48, 100.)})
    orders = pd.DataFrame({"order_id": np.arange(80)+2000, "ord_type": "L", "side": np.tile(["S", "B"], 40),
        "submit_ts": start+pd.to_timedelta(np.arange(80)*.05+.001, unit="s"),
        "submit_seq": np.arange(80)*5+2, "submit_price_tick": rng.integers(100, 103, 80)*100.,
        "submit_qty": np.full(80, 100.)})
    parameters = StructuralCalibrationParameters(f40_price_upper_ticks=3, f40_search_wall_seconds=2., lambda40=.001)
    complete, _ = build_f40_candidates(episodes, orders, parameters, raw_units_per_tick=100., minimum_weight=parameters.lambda40)
    expected = match_f40_candidates(complete, episodes, orders, penalty=parameters.lambda40)
    original_builder = module.build_f40_candidates
    visited = []

    def one_side(episode_part, order_part, *args, **kwargs):
        assert episode_part.side.nunique() == 1
        assert order_part.side.nunique() == 1
        visited.append(episode_part.side.iloc[0])
        return original_builder(episode_part, order_part, *args, **kwargs)

    monkeypatch.setattr(module, "build_f40_candidates", one_side)
    actual, counts = module.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=100.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    np.testing.assert_array_equal(actual.W.to_numpy().view(np.uint64), expected.W.to_numpy().view(np.uint64))
    assert actual.to_json(orient="split", double_precision=15) == expected.to_json(orient="split", double_precision=15)
    assert {name: counts[name] for name in ("candidates", "retained_candidates")} == {"candidates": complete.attrs["full_candidate_count"], "retained_candidates": len(complete)}
    assert visited == ["B", "S"]


def test_matching_node_encoding_shares_candidate_payload(tmp_path, monkeypatch):
    import algobench.formal_f40_stages as module
    start = pd.Timestamp("2026-04-22 09:30")
    episodes = pd.DataFrame({"episode_id": [1, 2], "order_id": [10, 11], "end_ts": [start, start], "end_seq": [2, 3]})
    orders = pd.DataFrame({"order_id": [900, 100], "submit_ts": [start+pd.Timedelta(seconds=1), start+pd.Timedelta(seconds=2)], "submit_seq": [4, 5]})
    candidates = pd.DataFrame({"episode_id": [1, 1, 2, 2], "replacement_order_id": [900, 100, 900, 100],
        "W": [.8, .8, .8, .8], "episode_end_seq": [2, 2, 3, 3], "replacement_submit_seq": [4, 5, 4, 5]})
    candidates.attrs["unique_pairs"] = True
    before = candidates.copy(deep=True)
    solve = module._global_positive_matching_pairs

    def shared(coded, **kwargs):
        for name in ["W", "episode_end_seq", "replacement_submit_seq"]:
            assert np.shares_memory(coded[name].to_numpy(), candidates[name].to_numpy())
        return solve(coded, **kwargs)

    monkeypatch.setattr(module, "_global_positive_matching_pairs", shared)
    actual = module.match_f40_candidates(candidates, episodes, orders, penalty=.1)
    assert list(zip(actual.episode_id, actual.replacement_order_id)) == [(1, 900), (2, 100)]
    pd.testing.assert_frame_equal(candidates, before)
