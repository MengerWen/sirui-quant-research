from __future__ import annotations

import json
import os
from dataclasses import asdict, fields
from pathlib import Path

import pytest

import algobench.formal_artifact_commit as formal_commit

from algobench.formal_artifact_commit import (
    ARTIFACT_COMMIT_PHASE_FIELDS,
    ArtifactCommitTelemetry,
    COMMIT_SCHEMA_VERSION_V1,
    ClosedArtifactComponent,
    begin_artifact_generation,
    close_artifact_component,
    list_uncommitted_generations,
    resolve_artifact_components,
)


class _ManualClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float = 1.0) -> None:
        self.value += seconds


def _component(generation, name: str = "data.parquet") -> ClosedArtifactComponent:
    path = generation.component_path(name)
    path.write_bytes(b"derived")
    return close_artifact_component(
        path,
        name="data",
        relative_path=name,
        row_count=3,
        logical_fingerprint="abc",
        schema_version="test_artifact_v1",
        footer_validator=lambda source: None,
        telemetry=generation.telemetry,
        clock=generation.clock,
    )


def test_generation_is_invisible_until_small_manifest_commit(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)
    component = _component(generation)

    with pytest.raises(FileNotFoundError, match="committed manifest"):
        resolve_artifact_components(tmp_path)
    manifest = generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={"date": "2024-01-02"},
    )

    assert manifest == tmp_path / "manifest.json"
    assert resolve_artifact_components(
        tmp_path,
        expected_artifact_schema="test_artifact_v1",
    ) == {"data": generation.generation_root / "data.parquet"}


def test_commit_telemetry_locates_exclusive_io_and_closes_outer_residual(
    tmp_path: Path,
    monkeypatch,
) -> None:
    assert tuple(field.name for field in fields(ArtifactCommitTelemetry)) == (
        "generation_begin_seconds",
        "component_path_prepare_seconds",
        "parent_prepare_seconds",
        "component_stat_seconds",
        "manifest_json_encode_seconds",
        "manifest_temp_write_seconds",
        "manifest_publish_seconds",
        "committed_marker_write_seconds",
        "resolve_after_commit_seconds",
        "footer_validation_seconds",
    )
    assert ARTIFACT_COMMIT_PHASE_FIELDS == tuple(
        field.name for field in fields(ArtifactCommitTelemetry)
    )
    clock = _ManualClock()
    telemetry = ArtifactCommitTelemetry()
    real_resolve = Path.resolve
    real_mkdir = Path.mkdir
    real_stat = Path.stat
    real_write_text = Path.write_text
    real_replace = os.replace
    real_dumps = json.dumps

    def delayed_resolve(path, *args, **kwargs):
        clock.advance()
        return real_resolve(path, *args, **kwargs)

    def delayed_mkdir(path, *args, **kwargs):
        clock.advance()
        return real_mkdir(path, *args, **kwargs)

    def delayed_stat(path, *args, **kwargs):
        clock.advance()
        return real_stat(path, *args, **kwargs)

    def delayed_write_text(path, *args, **kwargs):
        clock.advance()
        return real_write_text(path, *args, **kwargs)

    def delayed_replace(source, target):
        clock.advance()
        return real_replace(source, target)

    def delayed_dumps(*args, **kwargs):
        clock.advance()
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(Path, "resolve", delayed_resolve)
    monkeypatch.setattr(Path, "mkdir", delayed_mkdir)
    monkeypatch.setattr(Path, "stat", delayed_stat)
    monkeypatch.setattr(Path, "write_text", delayed_write_text)
    monkeypatch.setattr(os, "replace", delayed_replace)
    monkeypatch.setattr(formal_commit.json, "dumps", delayed_dumps)

    generation = begin_artifact_generation(
        tmp_path,
        telemetry=telemetry,
        clock=clock,
    )
    component = _component(generation)
    before = asdict(telemetry)
    started = clock()
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={"date": "2024-01-02"},
    )
    outer_seconds = clock() - started
    deltas = {
        name: float(getattr(telemetry, name)) - float(before[name])
        for name in ARTIFACT_COMMIT_PHASE_FIELDS
    }

    assert telemetry.generation_begin_seconds > 0.0
    assert telemetry.parent_prepare_seconds > 0.0
    for name in (
        "component_path_prepare_seconds",
    ):
        assert deltas[name] == 0.0
    for name in (
        "manifest_json_encode_seconds",
        "manifest_temp_write_seconds",
        "manifest_publish_seconds",
    ):
        assert deltas[name] > 0.0
    assert deltas["component_stat_seconds"] == 0.0
    assert deltas["footer_validation_seconds"] == 0.0
    assert deltas["committed_marker_write_seconds"] == 0.0
    assert deltas["resolve_after_commit_seconds"] == 0.0
    assert deltas["footer_validation_seconds"] == 0.0
    assert outer_seconds - sum(deltas.values()) == pytest.approx(0.0)


def test_failed_new_commit_preserves_previous_generation_visibility(
    tmp_path: Path,
) -> None:
    first = begin_artifact_generation(tmp_path)
    first.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(first)],
        metadata={},
    )
    visible = resolve_artifact_components(tmp_path)
    second = begin_artifact_generation(tmp_path)
    missing = ClosedArtifactComponent(
        "data",
        "missing.parquet",
        0,
        0,
        schema_version="test_artifact_v1",
        footer_validated=False,
    )

    with pytest.raises(ValueError, match="footer"):
        second.commit(
            artifact_schema_version="test_artifact_v1",
            components=[missing],
            metadata={},
        )

    assert resolve_artifact_components(tmp_path) == visible


def test_component_paths_are_relative_and_cannot_escape_root(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)

    with pytest.raises(ValueError, match="relative"):
        generation.component_path(str(tmp_path / "absolute.parquet"))
    with pytest.raises(ValueError, match="escape"):
        generation.component_path("../escape.parquet")
    for invalid in ("nested//data.parquet", "nested\\data.parquet", "C:data.parquet"):
        with pytest.raises(ValueError):
            generation.component_path(invalid)


def test_manifest_schema_mismatch_fails_closed(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(generation)],
        metadata={},
    )
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    manifest["commit_schema_version"] = "unknown"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="commit schema"):
        resolve_artifact_components(tmp_path)


def test_legacy_direct_file_and_component_layout_remain_readable(
    tmp_path: Path,
) -> None:
    direct = tmp_path / "pair.parquet"
    direct.write_bytes(b"legacy")
    assert resolve_artifact_components(direct) == {"data": direct}
    legacy_root = tmp_path / "legacy-placebo"
    legacy_root.mkdir()
    (legacy_root / "anchors.parquet").write_bytes(b"anchors")
    (legacy_root / "orders.parquet").write_bytes(b"orders")
    assert resolve_artifact_components(
        legacy_root,
        legacy_components={
            "anchors": "anchors.parquet",
            "orders": "orders.parquet",
        },
    ) == {
        "anchors": legacy_root / "anchors.parquet",
        "orders": legacy_root / "orders.parquet",
    }


def test_commit_never_renames_a_large_component(tmp_path: Path, monkeypatch) -> None:
    generation = begin_artifact_generation(tmp_path)
    component = _component(generation)
    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def observed_replace(source, target):
        replaced.append((Path(source), Path(target)))
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", observed_replace)
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={},
    )

    assert replaced
    assert all(source != generation.component_path("data.parquet") for source, _ in replaced)
    assert replaced[-1][1] == tmp_path / "manifest.json"


def test_resume_resolution_is_stable_and_orphan_listing_is_read_only(
    tmp_path: Path,
) -> None:
    committed = begin_artifact_generation(tmp_path)
    committed.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(committed)],
        metadata={},
    )
    orphan = begin_artifact_generation(tmp_path)
    orphan_component = orphan.component_path("partial.parquet")
    orphan_component.write_bytes(b"partial")

    first = resolve_artifact_components(tmp_path)
    second = resolve_artifact_components(tmp_path)
    listed = list_uncommitted_generations(tmp_path)

    assert first == second
    assert orphan.generation_root in listed
    assert orphan_component.read_bytes() == b"partial"
    assert committed.generation_root not in listed


def test_v2_commit_trusts_close_receipt_without_stat_readback_or_marker(
    tmp_path: Path,
    monkeypatch,
) -> None:
    generation = begin_artifact_generation(tmp_path)
    component = _component(generation)
    stat_calls = 0
    component_path = generation.generation_root / component.relative_path
    real_stat = Path.stat

    def reject_stat(path, *args, **kwargs):
        nonlocal stat_calls
        if path == component_path:
            stat_calls += 1
            raise AssertionError(f"commit must not stat a closed component: {path}")
        return real_stat(path, *args, **kwargs)

    def reject_readback(root):
        raise AssertionError(f"commit must not read its published manifest: {root}")

    monkeypatch.setattr(Path, "stat", reject_stat)
    monkeypatch.setattr(formal_commit, "_read_manifest", reject_readback)

    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={},
    )

    assert stat_calls == 0
    monkeypatch.undo()
    assert not (generation.generation_root / ".committed").exists()


def test_v1_manifest_and_advisory_marker_remain_readable(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(generation)],
        metadata={},
    )
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["commit_schema_version"] = COMMIT_SCHEMA_VERSION_V1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (generation.generation_root / ".committed").write_text(
        generation.generation_id,
        encoding="utf-8",
    )

    assert resolve_artifact_components(tmp_path) == {
        "data": generation.generation_root / "data.parquet"
    }
