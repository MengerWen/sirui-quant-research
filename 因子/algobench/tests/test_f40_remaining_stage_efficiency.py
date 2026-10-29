from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
import numpy as np
from pathlib import Path

from algobench import formal_f40_stages as stages
from test_formal_f40_stages import lifecycle_case


@pytest.mark.parametrize("stage", ["cost", "match_1"])
def test_expensive_stages_schedule_large_inputs_first_with_stable_exact_reduction(tmp_path, monkeypatch, stage):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import calibrate_open5m_f40_stages as calibration
    from algobench.formal_calibration_quantiles import reduce_stock_day, merge_equal_stock_days
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    rows = [{"code": code, "file": code+".parquet", "episodes": episodes, "orders": orders}
        for code, episodes, orders in (("000001", 1, 1), ("001391", 120, 500), ("002449", 2, 10))]
    source = {"date": "2026-04-22", "universe_hash": "x", "sources": rows, "no_evidence_codes": []}
    by_code = {row["code"]: reduce_stock_day(np.array([position+1., position+1., position+2.]))
        for position, row in enumerate(rows)}
    monkeypatch.setattr(calibration, "_prepared_day", lambda *args, **kwargs: (tmp_path / "manifest.json", source))

    @contextmanager
    def local(*args, **kwargs):
        yield tmp_path

    def collect(pool, tasks, worker):
        assert [task[1]["code"] for task in tasks] == ["001391", "002449", "000001"]
        for task in reversed(tasks):
            code = task[1]["code"]
            yield source["date"], code, {"lambda40": by_code[code]}, {"episodes": task[1]["episodes"]}

    monkeypatch.setattr(calibration, "local_f40_sources", local)
    monkeypatch.setattr(calibration, "_bounded_map", collect)
    actual, receipt = calibration._day_stage(root=tmp_path / "result", day=source["date"],
        source_path=tmp_path / "source.json", source=source, stage=stage,
        parameters=StructuralCalibrationParameters(), theta_length=1., pool=None,
        progress_path=tmp_path / "progress.json")
    expected = merge_equal_stock_days([by_code[code] for code in sorted(by_code)])
    for name in ("values", "weights"):
        np.testing.assert_array_equal(getattr(actual["lambda40"], name).view(np.uint64),
            getattr(expected, name).view(np.uint64))
    assert receipt["counts"]["episodes"] == 123


@pytest.mark.parametrize("seed", [0, 17, 2026])
@pytest.mark.parametrize("numpy_only", [False, True])
def test_best_candidate_scan_preserves_weight_bits_and_first_ties(seed, numpy_only, monkeypatch):
    from algobench.formal_f40_candidates import best_candidate_positions, prepare_f40_candidate_kernel
    if numpy_only:
        import importlib.util
        import sys
        from algobench import formal_f40_candidates as candidates
        spec = importlib.util.spec_from_file_location("f40_candidates_numpy", candidates.__file__)
        module = importlib.util.module_from_spec(spec)
        with monkeypatch.context() as patch:
            patch.setitem(sys.modules, "numba", None)
            spec.loader.exec_module(module)
        best_candidate_positions = module.best_candidate_positions
        prepare_f40_candidate_kernel = module.prepare_f40_candidate_kernel
    prepare_f40_candidate_kernel()
    rng = np.random.default_rng(seed)
    counts = rng.integers(1, 200, size=40)
    episodes = np.repeat(np.arange(len(counts), dtype=np.int64), counts)
    weights = rng.choice(np.array([0., -0., .1, .5, 1.]), size=len(episodes))
    boundaries = np.r_[0, np.cumsum(counts)[:-1]]
    weights[boundaries[::7]] = np.nan
    maxima = np.maximum.reduceat(weights, boundaries)
    best = np.flatnonzero(weights == np.repeat(maxima, counts))
    _, first = np.unique(episodes[best], return_index=True)
    expected = best[first]
    actual = best_candidate_positions(episodes, weights, len(counts))
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(weights[actual].view(np.uint64), weights[expected].view(np.uint64))
    tied = best_candidate_positions(np.repeat(np.arange(4, dtype=np.int64), 2),
        np.array([.9, .9, 0., -0., np.nan, 1., 0., .1]), 4)
    np.testing.assert_array_equal(tied, np.array([0, 2, 7]))
    assert len(best_candidate_positions(np.empty(0, dtype=np.int64), np.empty(0), 0)) == 0


def archived_source(root, code="000001"):
    path = root / "local" / (code + ".parquet")
    replay = SimpleNamespace(lifecycle=lifecycle_case(), canonical_events=None,
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1.))
    row = stages.write_f40_source(path, replay, date="2026-04-22", code=code)
    archive = stages.archive_f40_sources(path.parent, root / "facts.tar", [row])
    manifest = {"sources": [row], "archive": archive}
    return root / "sources.json", manifest


def test_archive_validation_and_extraction_share_one_complete_read(tmp_path, monkeypatch):
    source, manifest = archived_source(tmp_path / "source")
    original = stages._archive_reader
    read_bytes = 0

    class Reader:
        def __init__(self, handle):
            self.handle = handle

        def read(self, size=-1):
            nonlocal read_bytes
            data = self.handle.read(size)
            read_bytes += len(data)
            return data

        def readinto(self, buffer):
            nonlocal read_bytes
            count = self.handle.readinto(buffer)
            read_bytes += count
            return count

        def __getattr__(self, name):
            return getattr(self.handle, name)

    @contextmanager
    def counted(path, **kwargs):
        with original(path, **kwargs) as handle:
            yield Reader(handle)

    monkeypatch.setattr(stages, "_archive_reader", counted)
    with stages.local_f40_sources(source, manifest) as local:
        stages.read_f40_source(local / manifest["sources"][0]["file"], manifest["sources"][0])
    assert read_bytes == manifest["archive"]["bytes"]


def test_archive_consumption_checks_member_identity(tmp_path):
    source, manifest = archived_source(tmp_path / "source")
    manifest["sources"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="member hash"):
        with stages.local_f40_sources(source, manifest):
            pass


def test_distinct_inputs_can_load_into_the_bounded_cache_together(tmp_path, monkeypatch):
    sources = [archived_source(tmp_path / str(index), f"{index + 1:06d}") for index in range(2)]
    budget = sum(sum(row["bytes"] for row in manifest["sources"]) for _, manifest in sources)
    cache = stages.ValidatedF40SourceCache(tmp_path / "cache", budget)
    original = stages._extract_f40_archive
    barrier = Barrier(2)

    def extract(*args):
        barrier.wait(timeout=3)
        return original(*args)

    monkeypatch.setattr(stages, "_extract_f40_archive", extract)

    def consume(item):
        source, manifest = item
        with stages.local_f40_sources(source, manifest, cache=cache) as local:
            row = manifest["sources"][0]
            return stages.file_sha256(local / row["file"]) == row["sha256"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(consume, sources))
    assert cache.bytes <= budget
    assert cache.telemetry()["misses"] == 2
