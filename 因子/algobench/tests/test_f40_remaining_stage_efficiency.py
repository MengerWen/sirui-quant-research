from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from algobench import formal_f40_stages as stages
from test_formal_f40_stages import lifecycle_case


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
    def counted(path):
        with original(path) as handle:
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
