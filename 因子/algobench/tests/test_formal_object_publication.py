import hashlib
from pathlib import Path
import shutil
import subprocess
import io

import pytest

from algobench.prescreen_runtime import ObjectPublication, publish_file


@pytest.mark.parametrize("fault", [None, "hash", "limit", "readback"])
def test_bounded_object_stage_keeps_only_complete_verified_bytes(tmp_path, monkeypatch, fault):
    data = bytes(range(256)) * 5000
    class Process:
        def __init__(self, argv, **kwargs):
            assert argv == ["mc", "cat", "company/bucket/object.parquet"]
            assert kwargs["stderr"] == subprocess.DEVNULL
            self.stdout = io.BytesIO(data)
        def __enter__(self): return self
        def __exit__(self, *args): self.stdout.close()
        def wait(self): return 1 if fault == "readback" else 0
        def kill(self): pass
    monkeypatch.setattr(subprocess, "Popen", Process)
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    destination = tmp_path / "hot/new.parquet"
    digest = "0"*64 if fault == "hash" else hashlib.sha256(data).hexdigest()
    limit = len(data)-1 if fault == "limit" else len(data)
    if fault:
        with pytest.raises((ValueError, RuntimeError)):
            publisher.stage_verified(tmp_path / "object.parquet", destination,
                                     expected_sha256=digest, maximum_bytes=limit)
        assert not destination.exists()
    else:
        assert publisher.stage_verified(tmp_path / "object.parquet", destination,
                                       expected_sha256=digest, maximum_bytes=limit) == len(data)
        assert destination.read_bytes() == data
        with pytest.raises(ValueError, match="new bounded destination"):
            publisher.stage_verified(tmp_path / "object.parquet", destination,
                                     expected_sha256=digest, maximum_bytes=limit)


@pytest.mark.parametrize("listing_code,listing_output,missing", [
    (0, b"", True), (1, b"", False), (0, b'{"status":"success"}', False),
])
def test_optional_object_read_uses_exact_key_absence_evidence(tmp_path, monkeypatch,
                                                            listing_code, listing_output, missing):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv[1])
        if argv[1] == "cat": return subprocess.CompletedProcess(argv, 1, b"")
        if argv[1] == "stat":
            return subprocess.CompletedProcess(argv, 1, b'{"status":"error","error":{"cause":{"error":{}}}}')
        assert argv == ["mc", "ls", "--json", "company/bucket/missing.json"]
        return subprocess.CompletedProcess(argv, listing_code, listing_output)
    monkeypatch.setattr(subprocess, "run", run)
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    if missing:
        assert publisher.read_json(tmp_path / "missing.json", optional=True) is None
    else:
        with pytest.raises(RuntimeError, match="readback failed"):
            publisher.read_json(tmp_path / "missing.json", optional=True)
    assert calls == ["cat", "stat", "ls"]


def test_object_publication_maps_only_owned_mount_descendants(tmp_path):
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    assert publisher.target(tmp_path / "outputs/day.parquet") == "company/bucket/outputs/day.parquet"
    for target in (tmp_path, tmp_path.parent / "outside"):
        with pytest.raises(ValueError):
            publisher.target(target)
    for prefix in ("https://user:password@host", "alias/bucket/../elsewhere", "alias", "/bucket"):
        with pytest.raises(ValueError):
            ObjectPublication(str(tmp_path), prefix)


@pytest.mark.parametrize("corrupt", [False, True])
def test_object_publication_requires_complete_remote_readback_before_release(tmp_path, corrupt):
    source, target = tmp_path / "source", tmp_path / "durable/target"
    source.write_bytes(bytes(range(256))*100)
    calls = []
    class Publisher:
        def upload(self, source, target):
            calls.append("upload")
            shutil.copyfile(source, target)
        def readback_sha256(self, target):
            calls.append("readback")
            data = target.read_bytes()
            return hashlib.sha256(data[:-1] if corrupt else data).hexdigest()
    timings = {}
    if corrupt:
        with pytest.raises(ValueError, match="readback mismatch"):
            publish_file(source, target, object_publication=Publisher(), remove_source=True)
        assert source.is_file()
    else:
        digest = publish_file(source, target, object_publication=Publisher(), remove_source=True, timings=timings)
        assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
        assert not source.exists()
        assert set(timings) == {"source_hash_seconds", "copy_seconds", "readback_hash_seconds"}
    assert calls == ["upload", "readback"]


def test_mapping_preflight_binds_client_and_existing_reference(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import algobench.formal_raw_bank_startup as startup
    mount = tmp_path / "mount"
    mount.mkdir()
    reference = mount / "accepted.json"
    reference.write_text('{"source":"accepted"}')
    executable = tmp_path / "mc"
    executable.write_bytes(b"test-client")
    publisher = ObjectPublication(str(mount), "company/bucket", str(executable))
    monkeypatch.setattr(startup, "object_publication_settings", lambda args: publisher)
    monkeypatch.setattr(startup, "rqdata_batch_manifest_path", lambda root: reference)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: hashlib.sha256(Path(path).read_bytes()).hexdigest())
    cfg = SimpleNamespace(output_root=mount)
    args = SimpleNamespace(output_root=mount / "new")
    result = startup.object_publication_identity(cfg, args)
    assert result["remote_mapping_verified"]
    assert result["mapping_reference"] == startup.file_identity(reference)
    assert result["client"] == startup.file_identity(executable)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: "0"*64)
    with pytest.raises(ValueError, match="mount mapping"):
        startup.object_publication_identity(cfg, args)
