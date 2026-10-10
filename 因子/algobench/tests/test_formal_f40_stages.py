from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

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


def test_daily_source_validation_decodes_counts_and_identity(tmp_path):
    from algobench.formal_f40_stages import validate_f40_sources
    path, source = write_source(tmp_path / "local")
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [source])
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


def test_single_matching_calibration_freezes_scale_and_reuses_verified_stages(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    sys.path.insert(0, str(scripts))
    import calibrate_open5m_f40_stages as stages_module
    from calibrate_open5m_f40_stages import calibrate_f40_stages
    from contextlib import contextmanager
    active = []
    entries = []
    executor = stages_module.ProcessPoolExecutor
    merge = stages_module.merge_equal_dates

    @contextmanager
    def stage_pool(**kwargs):
        entries.append(kwargs)
        with executor(**kwargs) as pool:
            active.append(pool)
            yield pool
        active.clear()

    def merge_after_workers_exit(runs):
        assert not active
        return merge(runs)

    monkeypatch.setattr(stages_module, "ProcessPoolExecutor", stage_pool)
    monkeypatch.setattr(stages_module, "merge_equal_dates", merge_after_workers_exit)
    day = "2026-04-22"
    root = tmp_path / "daily_supports" / f"date={day}"
    _, source = write_source(root / "f40_sources")
    manifest = {"date": day, "business_revision": "rev", "universe_hash": "u", "expected_stock_days": 1, "no_evidence_codes": [], "sources": [source]}
    manifest["archive"] = archive_f40_sources(root / "f40_sources", root / "facts.tar", [source])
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


def test_daily_archive_preserves_source_hash_and_rejects_modified_archive(tmp_path):
    path, receipt = write_source(tmp_path / "local")
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [receipt])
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
        assert len(released) == 2
    assert released == [archive["bytes"], archive["bytes"]]
    assert hashlib.sha256((tmp_path / "facts.tar").read_bytes()).hexdigest() == archive["sha256"]


def test_publication_cache_retains_bytes_without_accepting_changed_archive(tmp_path, monkeypatch):
    import algobench.formal_f40_stages as module
    from algobench.ml.artifacts import atomic_write_json
    path, source = write_source(tmp_path / "sources")
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [source])
    manifest = tmp_path / "manifest.json"
    atomic_write_json(manifest, {"sources": [source], "archive": archive})
    def unexpected_sync(fd):
        raise AssertionError("publication validation must retain its file cache")
    monkeypatch.setattr(module.os, "fsync", unexpected_sync)
    # Read-only validation decodes every member without creating a new receipt.
    module.validate_f40_sources(manifest, read_only=True, release_cache=False)
    target = tmp_path / "facts.tar"
    with target.open("r+b") as handle:
        handle.write(b"changed")
    with pytest.raises(ValueError, match="archive hash"):
        module.validate_f40_sources(manifest, read_only=True, release_cache=False)


@pytest.mark.parametrize("damage", ["none", "part", "order", "missing", "path"])
def test_segmented_archive_preserves_complete_facts_and_rejects_bad_parts(tmp_path, damage):
    import algobench.formal_f40_stages as module
    path, source = write_source(tmp_path / "sources")
    expected = path.read_bytes()
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [source])
    original = (tmp_path / "facts.tar").read_bytes()
    parts = []
    for index, offset in enumerate(range(0, len(original), 4097)):
        data = original[offset:offset+4097]
        target = tmp_path / f"part-{index}"
        target.write_bytes(data)
        parts.append({"file": target.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    (tmp_path / "facts.tar").unlink()
    if damage == "part":
        with (tmp_path / parts[0]["file"]).open("r+b") as handle:
            handle.write(b"broken")
    elif damage == "order":
        parts.reverse()
    elif damage == "missing":
        parts.pop()
    elif damage == "path":
        parts[0]["file"] = "../part-0"
    manifest_path = tmp_path / "manifest.json"
    manifest = {"sources": [source], "archive": {**archive, "parts": parts}}
    manifest_path.write_text(json.dumps(manifest))
    if damage != "none":
        with pytest.raises(ValueError, match="archive"):
            module.validate_f40_sources(manifest_path)
        return
    module.validate_f40_sources(manifest_path)
    with module.f40_archive_reader(manifest_path, manifest["archive"]) as handle:
        assert handle.read() == original
    with local_f40_sources(manifest_path, manifest) as extracted:
        assert (extracted / source["file"]).read_bytes() == expected


def test_parallel_content_validation_requires_every_members_declared_row_counts(tmp_path):
    from algobench.formal_f40_stages import validate_f40_sources
    path, source = write_source(tmp_path / "sources")
    source["orders"] += 1
    archive = archive_f40_sources(path.parent, tmp_path / "facts.tar", [source])
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"sources": [source], "archive": archive}))
    with pytest.raises(ValueError, match="row count mismatch"):
        validate_f40_sources(manifest)
    assert not manifest.with_name("f40_source_validation.json").exists()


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
