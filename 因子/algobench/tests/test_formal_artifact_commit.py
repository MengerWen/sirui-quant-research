from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from algobench.formal_artifact_commit import (
    ArtifactComponent,
    begin_artifact_generation,
    list_uncommitted_generations,
    resolve_artifact_components,
)


def _component(generation, name: str = "data.parquet") -> ArtifactComponent:
    path = generation.component_path(name)
    path.write_bytes(b"derived")
    return ArtifactComponent(
        name="data",
        relative_path=name,
        row_count=3,
        byte_size=path.stat().st_size,
        logical_fingerprint="abc",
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
    missing = ArtifactComponent("data", "missing.parquet", 0, 0)

    with pytest.raises(FileNotFoundError):
        second.commit(
            artifact_schema_version="test_artifact_v1",
            components=[missing],
            metadata={},
        )

    assert resolve_artifact_components(tmp_path) == visible


def test_component_resolution_uses_bound_manifest_snapshot(tmp_path):
    first = begin_artifact_generation(tmp_path)
    first.commit(artifact_schema_version="test_artifact_v1", components=[_component(first)], metadata={})
    snapshot = json.loads((tmp_path / "manifest.json").read_text())
    second = begin_artifact_generation(tmp_path)
    second.commit(artifact_schema_version="test_artifact_v1", components=[_component(second)], metadata={})
    assert resolve_artifact_components(tmp_path) == {"data": second.generation_root / "data.parquet"}
    assert resolve_artifact_components(tmp_path, expected_artifact_schema="test_artifact_v1",
        manifest_snapshot=snapshot) == {"data": first.generation_root / "data.parquet"}
    with pytest.raises(ValueError, match="commit schema"):
        resolve_artifact_components(tmp_path, manifest_snapshot={**snapshot, "commit_schema_version": "invalid"})
    with pytest.raises(ValueError, match="without legacy components"):
        resolve_artifact_components(tmp_path, manifest_snapshot=snapshot, legacy_components={"data": "data.parquet"})


@pytest.mark.parametrize("new_object", [False, True])
def test_component_paths_are_relative_and_cannot_escape_root(tmp_path: Path, new_object) -> None:
    generation = begin_artifact_generation(tmp_path)

    with pytest.raises(ValueError, match="relative"):
        generation.component_path(str(tmp_path / "absolute.parquet"), new_object=new_object)
    with pytest.raises(ValueError, match="escape"):
        generation.component_path("../escape.parquet", new_object=new_object)


@pytest.mark.parametrize("fault", [None, "inventory", "hash", "size"])
def test_object_generation_commits_verified_bytes_without_generation_mount_metadata(tmp_path, monkeypatch, fault):
    import hashlib
    from algobench.prescreen_runtime import ObjectPublication, publish_file
    mount, staging = tmp_path / "mount", tmp_path / "staging"
    publisher = ObjectPublication(str(mount), "company/bucket")
    objects = {}
    monkeypatch.setattr(ObjectPublication, "upload", lambda self, source, target:
        objects.__setitem__(self.target(target), source.read_bytes()))
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, target:
        hashlib.sha256(objects[self.target(target)]).hexdigest())
    monkeypatch.setattr(ObjectPublication, "read_json", lambda self, target:
        json.loads(objects[self.target(target)]))
    for name in ("resolve", "mkdir", "stat", "is_file"):
        original = getattr(Path, name)
        def local_only(path, *args, _original=original, **kwargs):
            if path == mount or mount in path.parents:
                raise AssertionError("object generations must use the verified object namespace")
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(Path, name, local_only)
    generation = begin_artifact_generation(mount / "day", object_publication=publisher, staging_root=staging)
    target = generation.component_path("kind/bucket.parquet", new_object=True)
    source = tmp_path / "component.parquet"
    source.write_bytes(b"verified component")
    digest = publish_file(source, target, object_publication=publisher, prepare_parent=False)
    component = ArtifactComponent("kind", "kind/bucket.parquet", 3, source.stat().st_size)
    verified = {"kind": dict(sha256=digest, byte_size=component.byte_size)}
    if fault == "inventory": verified = {}
    if fault == "hash": verified["kind"]["sha256"] = "0" * 64
    if fault == "size": verified["kind"]["byte_size"] += 1
    arguments = dict(artifact_schema_version="object_artifact_v1", components=[component],
        metadata=dict(component_file_sha256={"kind": digest}), verified_components=verified)
    if fault:
        with pytest.raises(ValueError):
            generation.commit(**arguments)
        assert publisher.target(mount / "day/manifest.json") not in objects
    else:
        manifest = generation.commit(**arguments)
        assert resolve_artifact_components(mount / "day", expected_artifact_schema="object_artifact_v1",
            object_publication=publisher) == {"kind": target}
        assert publisher.read_json(manifest)["components"][0]["byte_size"] == component.byte_size
        assert not list(staging.rglob("*.json"))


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
