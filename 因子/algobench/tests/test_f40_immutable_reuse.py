import hashlib
import json
import multiprocessing
import os
from functools import partial
from pathlib import Path
import sys

import pytest

from test_formal_f40_stages import write_source


@pytest.mark.parametrize("start_method", ("spawn", "forkserver"))
def test_each_stage_worker_receives_its_live_memory_lock(tmp_path, monkeypatch, start_method):
    if start_method not in multiprocessing.get_all_start_methods():
        pytest.skip("process start method is unavailable on this platform")
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import calibrate_open5m_f40_stages as module
    monkeypatch.setenv("SIRUI_F40_TEMP_ROOT", str(tmp_path))
    monkeypatch.setenv("SIRUI_F40_MATCH_LOCK", "outside-stage")
    monkeypatch.setattr(module, "ProcessPoolExecutor", partial(
        module.ProcessPoolExecutor, mp_context=multiprocessing.get_context(start_method)))
    observed = []
    for _ in range(2):
        with module._matching_pool(1) as pool:
            lock = pool.submit(os.getenv, "SIRUI_F40_MATCH_LOCK").result(timeout=30)
            assert lock == os.environ["SIRUI_F40_MATCH_LOCK"]
            assert Path(lock).parent.is_dir()
            observed.append(lock)
        assert not Path(lock).parent.exists()
        assert os.environ["SIRUI_F40_MATCH_LOCK"] == "outside-stage"
    assert observed[0] != observed[1]


def test_immutable_stage_reuse_preserves_source_and_rejects_tampering(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import calibrate_open5m_f40_stages as module
    from algobench.formal_f40_stages import archive_f40_sources

    source_root, output = tmp_path / "source", tmp_path / "output"
    day = "2026-04-22"
    root = source_root / "daily_supports" / f"date={day}"
    _, row = write_source(root / "f40_sources")
    manifest = {"date": day, "business_revision": "source", "universe_hash": "u", "expected_stock_days": 1,
        "no_evidence_codes": [], "sources": [row]}
    manifest["archive"] = archive_f40_sources(root / "f40_sources", root / "facts.tar", [row])
    path = root / "f40_sources.json"
    path.write_text(json.dumps(manifest))
    (root / "receipt.json").write_text(json.dumps({"business_revision": "source", "universe_hash": "u", "f40_sources_sha256": module.file_sha256(path)}))
    original = module.calibrate_f40_stages(output_root=source_root, dates=[day], revision="source", dates_sha256="dates", workers=1)
    before = {str(p.relative_to(source_root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in source_root.rglob("*") if p.is_file()}

    def unexpected(*args, **kwargs):
        raise AssertionError("verified immutable stages must be reused")

    monkeypatch.setattr(module, "_bounded_map", unexpected)
    reused = module.calibrate_f40_stages(output_root=output, source_root=source_root, reuse_root=source_root,
        dates=[day], revision="new", dates_sha256="dates", workers=1)
    assert reused["parameters"] == original["parameters"]
    assert reused["theta40_L"] == original["theta40_L"]
    assert reused["stages"] == original["stages"]
    assert len(list((output / "f40_reuse").glob("*.json"))) == 4
    assert not list(output.rglob("*.tar")) and not list(output.rglob("*.npz"))
    after = {str(p.relative_to(source_root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in source_root.rglob("*") if p.is_file()}
    assert after == before
    with (source_root / "f40_stages/match_1" / f"date={day}/supports.npz").open("ab") as handle:
        handle.write(b"changed")
    with pytest.raises(ValueError, match="immutable F40 stage failed validation"):
        module.calibrate_f40_stages(output_root=tmp_path / "tampered", source_root=source_root, reuse_root=source_root,
            dates=[day], revision="new", dates_sha256="dates", workers=1)


def test_read_only_source_validation_does_not_publish_receipt(tmp_path):
    from algobench.formal_f40_stages import validate_f40_sources, archive_f40_sources
    path, row = write_source(tmp_path / "local")
    manifest = {"sources": [row], "archive": archive_f40_sources(path.parent, tmp_path / "facts.tar", [row])}
    target = tmp_path / "f40_sources.json"
    target.write_text(json.dumps(manifest))
    validate_f40_sources(target, read_only=True)
    assert not (tmp_path / "f40_source_validation.json").exists()


def test_bounded_validated_input_cache_reuses_bytes_and_protects_active_entries(tmp_path):
    from algobench.formal_f40_stages import ValidatedF40SourceCache, local_f40_sources, archive_f40_sources, read_f40_source
    path, row = write_source(tmp_path / "source")
    manifest = {"sources": [row], "archive": archive_f40_sources(path.parent, tmp_path / "facts.tar", [row])}
    source = tmp_path / "source.json"
    cache = ValidatedF40SourceCache(tmp_path / "cache", row["bytes"])
    with local_f40_sources(source, manifest, cache=cache) as first:
        expected = read_f40_source(first/row["file"], row)
        with local_f40_sources(source, manifest, cache=cache) as second:
            assert first == second
            cache.trim_to(0)
            assert first.is_dir()
        actual = read_f40_source(first/row["file"], row)
        for a, b in zip(actual[:2], expected[:2]):
            import pandas as pd
            pd.testing.assert_frame_equal(a, b, check_exact=True)
    assert cache.telemetry()["hits"] == 1 and cache.telemetry()["misses"] == 1
    with (first/row["file"]).open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(ValueError, match="source hash"):
        read_f40_source(first/row["file"], row)
    cache.trim_to(0)
    assert not first.exists() and cache.bytes == 0


def test_selected_manifest_binds_immutable_source_paths_and_hashes(tmp_path):
    from test_open5m_selected_date_calibration import _load, _publish_day, SELECTED_RUNNER_PATH, BUILDER_PATH
    selected = _load(SELECTED_RUNNER_PATH, "immutable_selected_runner")
    builder = _load(BUILDER_PATH, "immutable_selected_builder")
    source, output = tmp_path / "source", tmp_path / "output"
    day = "2026-04-22"
    row = _publish_day(source, day, .4, "e"*64)
    row.update(immutable_source_root=str(source.resolve()), source_business_revision="a"*40,
        compatible_for_business_revision="f"*40)
    manifest = selected._write_manifest(output_root=output, dates=[day], selected_dates_sha256="d"*64, rows_by_date={day: row})
    _, validated = builder.validate_daily_manifest(output, expected_dates=[day], expected_revision="f"*40, expected_dates_sha256="d"*64)
    assert validated[0]["pack_path"] == Path(row["path"])
    assert not (output / "daily_supports" / f"date={day}").exists()
    manifest["immutable_source_root"] = str(tmp_path / "different")
    (output / "daily_supports/manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="immutable daily source differs"):
        builder.validate_daily_manifest(output, expected_dates=[day], expected_revision="f"*40, expected_dates_sha256="d"*64)
