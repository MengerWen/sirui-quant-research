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
    write_factor_block_generation,
)


@pytest.mark.parametrize("limit,size,single", [(8, 0, True), (8, 8, True), (8, 9, False), (0, 1, False)])
def test_object_upload_uses_bounded_single_put(tmp_path, monkeypatch, limit, size, single):
    from types import SimpleNamespace
    from algobench import prescreen_runtime as runtime
    source = tmp_path / "source"
    source.write_bytes(b"x" * size)
    target = tmp_path / "mount" / "day" / "component"
    calls = []
    monkeypatch.setattr(runtime.os, "getuid", lambda: 1007, raising=False)
    monkeypatch.setattr(runtime.os, "getgid", lambda: 1008, raising=False)
    monkeypatch.setattr(runtime.subprocess, "run", lambda arguments, **options:
        calls.append((arguments, options)) or SimpleNamespace(returncode=0))
    publisher = runtime.ObjectPublication(str(tmp_path / "mount"), "company/bucket", single_put_max_bytes=limit)
    publisher.upload(source, target)
    arguments, options = calls[0]
    assert ("--disable-multipart" in arguments) is single
    assert arguments[-2:] == [str(source.absolute()), "company/bucket/day/component"]
    assert "uid=1007;gid=1008;mode=33152" in arguments
    assert options["stdout"] == options["stderr"] == runtime.subprocess.DEVNULL
    assert source.read_bytes() == b"x" * size


def test_native_controls_preserve_reader_contract_and_serializable_publication_settings(tmp_path, monkeypatch):
    from dataclasses import asdict
    from algobench.prescreen_runtime import ObjectPublication
    calls = []
    class Reader:
        def readback_sha256(self, path):
            calls.append(("hash", path))
            return "digest"
        def read_json(self, path, **options):
            calls.append(("json", path, options))
            return None if options["optional"] else ({"accepted": True}, "digest")
    publisher = ObjectPublication(str(tmp_path), "company/bucket", native_control_reads=True)
    monkeypatch.setattr(ObjectPublication, "_native_reader", lambda self: Reader())
    path = tmp_path / "record.json"
    assert publisher.readback_sha256(path) == "digest"
    assert publisher.read_json(path, with_sha256=True) == ({"accepted": True}, "digest")
    assert publisher.read_json(path, optional=True) is None
    assert calls == [("hash", path), ("json", path, dict(optional=False, with_sha256=True)),
                     ("json", path, dict(optional=True, with_sha256=False))]
    assert ObjectPublication(**asdict(publisher)) == publisher
    assert set(asdict(publisher)) == {"mount_root", "prefix", "executable", "single_put_max_bytes", "native_control_reads"}


def test_native_controls_reject_foreign_namespace_before_client_access(tmp_path):
    from algobench.prescreen_runtime import ObjectPublication
    publisher = ObjectPublication(str(tmp_path), "company/bucket", native_control_reads=True)
    with pytest.raises(ValueError, match="canonical server"):
        publisher.read_json(tmp_path / "record.json")
    with pytest.raises(ValueError, match="boolean"):
        ObjectPublication(str(tmp_path), "company/bucket", native_control_reads="true")


@pytest.mark.parametrize('suffix,content_type', [('.json', 'application/json'),
    ('.jsonl', 'application/x-ndjson'), ('.log', 'text/plain')])
@pytest.mark.parametrize('bucket',['wenjie','wangly'])
def test_native_control_publication_preserves_bytes_and_owned_object_metadata(tmp_path, monkeypatch, suffix, content_type,bucket):
    import io
    import stat
    from contextlib import contextmanager
    import algobench.artifact_io as module
    monkeypatch.setattr(module.os, "getuid", lambda: 123, raising=False)
    monkeypatch.setattr(module.os, "getgid", lambda: 456, raising=False)
    calls = []

    class Objects:
        @contextmanager
        def request(self, method, path, **kwargs):
            calls.append((method, path, kwargs))
            yield io.BytesIO(b"")

    publication = module.ObjectPublication(str(tmp_path), "alias/"+bucket, native_control_reads=True)
    reader = module._ObjectControlReader(publication, Objects())
    monkeypatch.setattr(module.ObjectPublication, "_native_reader", lambda self: reader)
    monkeypatch.setattr(module.subprocess, 'run', lambda *a, **k: pytest.fail('有界控制文件复用原生PUT'))
    source = tmp_path / ('local'+suffix)
    source.write_bytes(b'{"value":123}\n')
    target = tmp_path / ('outputs/sirui/day/receipt'+suffix)
    publication.upload(source, target)
    method, path, kwargs = calls.pop()
    assert (method, path, kwargs["data"]) == ("PUT", '/'+bucket+'/outputs/sirui/day/receipt'+suffix, source.read_bytes())
    assert kwargs["headers"] == {"Content-Type": content_type, "x-amz-meta-uid": "123",
        "x-amz-meta-gid": "456", "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
    source.write_bytes(b"x" * (4 * 1024**2 + 1))
    with pytest.raises(ValueError, match="four MiB"):
        reader.upload_control_file(source, target)
    assert not calls


def test_native_parquet_upload_respects_single_put_limit(tmp_path, monkeypatch):
    import io
    import stat
    from contextlib import contextmanager
    from types import SimpleNamespace
    import algobench.artifact_io as module

    monkeypatch.setattr(module.os, "getuid", lambda: 123, raising=False)
    monkeypatch.setattr(module.os, "getgid", lambda: 456, raising=False)
    native_calls, cli_calls = [], []

    class Objects:
        @contextmanager
        def request(self, method, path, **kwargs):
            native_calls.append((method, path, kwargs))
            yield io.BytesIO(b"")

    monkeypatch.setattr(module.ObjectPublication, "_native_reader",
        lambda self: module._ObjectControlReader(self, Objects()))
    def cli(argv, **kwargs):
        cli_calls.append(argv)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(module.subprocess, "run", cli)
    source = tmp_path / "local.parquet"
    target = tmp_path / "accepted/day.parquet"
    bound = 12
    source.write_bytes(b"PAR1testPAR1")
    class NativeParquetPublication(module.ObjectPublication):
        native_parquet_uploads = True

    default = module.ObjectPublication(str(tmp_path), "alias/wangly", native_control_reads=True)
    enabled = NativeParquetPublication(str(tmp_path), "alias/wangly", single_put_max_bytes=bound, native_control_reads=True)
    default.upload(source, target)
    assert len(cli_calls) == 1 and not native_calls
    enabled.upload(source, target)
    method, path, values = native_calls.pop()
    assert (method, path, values["data"]) == ("PUT", "/wangly/accepted/day.parquet", source.read_bytes())
    assert values["headers"] == {"Content-Type": "application/vnd.apache.parquet", "x-amz-meta-uid": "123",
        "x-amz-meta-gid": "456", "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
    source.write_bytes(b"x" * (bound + 1))
    enabled.upload(source, target)
    assert len(cli_calls) == 2 and "--disable-multipart" not in cli_calls[-1] and not native_calls
    with pytest.raises(ValueError, match="single PUT limit"):
        enabled._native_reader().upload_parquet_file(source, target)


@pytest.mark.parametrize("failure", [None, "partial", "truncated", "changed"])
def test_bounded_native_readback_checks_content_and_current_object(tmp_path, failure):
    import hashlib
    import io
    from contextlib import contextmanager
    from algobench.artifact_io import ObjectPublication, _ObjectControlReader

    key = "accepted/receipt.json"
    raw = b'{"ready":true}'
    calls = []

    class Objects:
        @contextmanager
        def request(self, method, path):
            calls.append((method, path))
            response = io.BytesIO(raw[:-1] if failure == "truncated" else raw)
            response.headers = {"Content-Length": str(len(raw)), "ETag": '"first"', "Last-Modified": "today"}
            response.status = 206 if failure == "partial" else 200
            yield response

        def head(self, object_key):
            calls.append(("HEAD", object_key))
            etag = '"changed"' if failure == "changed" else '"first"'
            return dict(key=object_key, bytes=len(raw), etag=etag, modified="today", uid=None, mode=None)

    class ExperimentalPublication(ObjectPublication):
        native_readback_max_bytes = 64

    publication = ExperimentalPublication(str(tmp_path), "alias/wangly")
    reader = _ObjectControlReader(publication, Objects())
    target = tmp_path / key
    if failure:
        with pytest.raises(ValueError, match="complete object response|size or object identity"):
            reader.readback_sha256(target)
        return
    digest = hashlib.sha256(raw).hexdigest()
    assert reader.readback_sha256(target) == digest
    assert reader.read_json(target, with_sha256=True) == ({"ready": True}, digest)
    assert calls == [("GET", "/wangly/" + key), ("HEAD", key), ("HEAD", key)]


def test_native_control_reader_uses_publication_mapping_for_all_bound_inputs(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from algobench.prescreen_runtime import ObjectPublication, _ObjectControlReader
    class StorageError(Exception):
        def __init__(self, status):
            self.status = status
    class Objects:
        def head(self, key):
            if key.endswith("missing.json"):
                raise StorageError(404)
            if key.endswith("denied.json"):
                raise StorageError(403)
            return {"key": key, "bytes": 123, "etag": "fixed"}
        def hash(self, identity):
            return "sha:" + identity["key"]
    monkeypatch.setitem(sys.modules, "cleanup_precheck_prediction_exports", SimpleNamespace(
        read_document=lambda objects, identity,**kwargs: ({"key": identity["key"]}, "digest")))
    monkeypatch.setitem(sys.modules, "cleanup_wangly_s3", SimpleNamespace(StorageError=StorageError))
    publication = ObjectPublication(str(tmp_path), "sirui-wangly/wangly")
    reader = _ObjectControlReader(publication, Objects())
    for relative in ("outputs/sirui/published/szse-model328-factor-bank/day/receipt.json",
                     "outputs/sirui/published/structural-calibration-grouped-v1/calibration/parameters.json"):
        path = tmp_path / relative
        assert reader.readback_sha256(path) == "digest"
        assert reader.read_json(path, with_sha256=True) == ({"key": relative}, "digest")
    assert reader.read_json(tmp_path / "missing.json", optional=True) is None
    with pytest.raises(StorageError) as error:
        reader.read_json(tmp_path / "denied.json", optional=True)
    assert error.value.status == 403
    with pytest.raises(ValueError):
        reader.read_json(tmp_path.parent / "foreign.json")


@pytest.mark.parametrize("limit", [-1, True, 5 * 1024**3 + 1, 1.5])
def test_object_upload_rejects_invalid_single_put_limit(tmp_path, limit):
    from algobench.prescreen_runtime import ObjectPublication
    with pytest.raises(ValueError, match="single PUT"):
        ObjectPublication(str(tmp_path), "company/bucket", single_put_max_bytes=limit)


@pytest.mark.parametrize("fail_readback", [False, True])
def test_factor_blocks_publish_verified_objects_without_mount_access(tmp_path, monkeypatch, fail_readback):
    import hashlib
    import io
    import numpy as np
    import pandas as pd
    from algobench.prescreen_runtime import ObjectPublication

    panel = pd.DataFrame(dict(date=["2025-11-18"] * 3, code=["000001", "000002", "000003"],
        f1=[0., -0., np.nan], f2=[1., .125, -1.], f3=[np.nan, .75, 0.]))
    arguments = dict(factor_columns=["f1", "f2", "f3"], registry_hash="registry",
        window_hash="window", denominator_schema_hash="denominator", context_schema_hash="context", block_columns=2)
    baseline = write_factor_block_generation(tmp_path / "local", panel, **arguments)
    local_manifest = json.loads(baseline.read_bytes())
    baseline_bytes = {name: path.read_bytes() for name, path in resolve_artifact_components(baseline.parent).items()}
    mount, staging = tmp_path / "mount", tmp_path / "staging"
    publisher = ObjectPublication(str(mount), "company/bucket")
    root = mount / "factor-blocks"
    manifest_key = publisher.target(root / "manifest.json")
    previous = b'{"previous":"generation"}'
    objects = {manifest_key: previous} if fail_readback else {}
    monkeypatch.setattr(ObjectPublication, "upload", lambda self, source, target:
        objects.__setitem__(self.target(target), source.read_bytes()))
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, target:
        "0" * 64 if fail_readback else hashlib.sha256(objects[self.target(target)]).hexdigest())
    monkeypatch.setattr(ObjectPublication, "read_json", lambda self, target:
        json.loads(objects[self.target(target)]))
    for name in ("resolve", "mkdir", "stat", "is_file"):
        original = getattr(Path, name)
        def local_only(path, *args, _original=original, **kwargs):
            if path == mount or mount in path.parents:
                raise AssertionError("factor blocks require object publication")
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(Path, name, local_only)
    if fail_readback:
        with pytest.raises(ValueError, match="readback mismatch"):
            write_factor_block_generation(root, panel, **arguments,
                object_publication=publisher, staging_root=staging)
        assert objects[manifest_key] == previous
        assert len(list(staging.rglob("*.parquet"))) == 1
        return
    manifest = write_factor_block_generation(root, panel, **arguments,
        object_publication=publisher, staging_root=staging)
    committed = publisher.read_json(manifest)
    assert committed["components"] == local_manifest["components"]
    assert {k: v for k, v in committed["metadata"].items() if k != "component_file_sha256"} == local_manifest["metadata"]
    components = resolve_artifact_components(root, object_publication=publisher)
    for index, (name, path) in enumerate(components.items()):
        raw = objects[publisher.target(path)]
        assert raw == baseline_bytes[name]
        assert committed["metadata"]["component_file_sha256"][name] == hashlib.sha256(raw).hexdigest()
        pd.testing.assert_frame_equal(pd.read_parquet(io.BytesIO(raw)),
            panel[["date", "code", *arguments["factor_columns"][index*2:index*2+2]]], check_exact=True)
    assert not list(staging.rglob("*.parquet"))
    assert not list(staging.rglob("*.json"))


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
