import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from algobench.prescreen_runtime import ObjectPublication, publish_file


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


def test_object_deletion_verifies_remote_bytes_and_proves_absence(tmp_path, monkeypatch):
    mount = tmp_path / "mount"
    target = mount / "days/2024-01-02/a.parquet"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"verified")
    publisher = ObjectPublication(str(mount), "company/bucket")
    expected = hashlib.sha256(target.read_bytes()).hexdigest()
    calls = []

    monkeypatch.setattr(
        ObjectPublication, "readback_sha256", lambda self, path: expected
    )

    def run(argv, **kwargs):
        calls.append(argv[1:])
        return SimpleNamespace(returncode=0 if argv[1] == "rm" else 1,
                               stdout=json.dumps({"status": "error", "error": {"cause": {"message": "Object does not exist"}}}))

    monkeypatch.setattr("algobench.prescreen_runtime.subprocess.run", run)
    publisher.remove_verified(target, expected_sha256=expected)
    assert calls == [
        ["rm", "--force", "company/bucket/days/2024-01-02/a.parquet"],
        ["stat", "--json", "company/bucket/days/2024-01-02/a.parquet"],
    ]


def test_object_deletion_refuses_hash_drift(tmp_path, monkeypatch):
    mount = tmp_path / "mount"
    target = mount / "days/a.parquet"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"changed")
    publisher = ObjectPublication(str(mount), "company/bucket")
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: "0" * 64)
    with pytest.raises(ValueError, match="readback mismatch"):
        publisher.remove_verified(target, expected_sha256="1" * 64)


def test_failed_metadata_request_is_not_proof_of_object_absence(tmp_path, monkeypatch):
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    monkeypatch.setattr("algobench.prescreen_runtime.subprocess.run", lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout=json.dumps({"status": "error", "error": {
                            "cause": {"message": "Access denied"}}})))
    with pytest.raises(RuntimeError, match="could not be established"):
        publisher.assert_absent(tmp_path / "result.json")
