import importlib.util
from pathlib import Path
import shutil
import tarfile

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/checkpoint_old_factor_storage.py"
spec = importlib.util.spec_from_file_location("storage_checkpoint", SCRIPT)
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class LocalObjects:
    executable = "mc"

    def target(self, path):
        return str(path)

    def upload(self, source, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    def readback_sha256(self, path):
        return storage.file_identity(path)["file_sha256"]

    def remove_verified(self, path, *, expected_sha256):
        assert self.readback_sha256(path) == expected_sha256
        path.unlink()

    def assert_absent(self, path):
        assert not path.exists()

    def stat(self, path):
        return {"size": Path(path).stat().st_size} if Path(path).is_file() else None

    def exists(self, path):
        return self.stat(path) is not None

    def read_bytes(self, path):
        return Path(path).read_bytes()


def test_snapshot_restores_exact_bytes_and_releases_only_verified_source(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "receipt.json").write_bytes(b'{"date":"2024-04-08"}\r\n')
    (source / "stats.bin").write_bytes(bytes(range(256)))
    def readback(argv, *, stdout, check):
        stdout.write(Path(argv[-1]).read_bytes())
    monkeypatch.setattr(storage.subprocess, "run", readback)
    result = storage.checkpoint(source, tmp_path / "work", tmp_path / "remote", LocalObjects(),
                                remove_source=True)
    assert result["file_count"] == 2
    assert not list(source.iterdir())
    assert (Path(result["restored_root"]) / "stats.bin").read_bytes() == bytes(range(256))
    assert Path(result["commit"]).is_file()
    fresh = storage.restore_remote(result["commit"], tmp_path / "fresh", LocalObjects(),
                                   storage.file_identity(result["commit"])["file_sha256"])
    assert (Path(fresh["restored_root"]) / "stats.bin").read_bytes() == bytes(range(256))


def test_snapshot_publication_failure_preserves_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "unique").write_bytes(b"only recovery evidence")
    class Rejected(LocalObjects):
        def upload(self, source, target):
            raise RuntimeError("bucket quota")
    with pytest.raises(RuntimeError, match="bucket quota"):
        storage.checkpoint(source, tmp_path / "work", tmp_path / "remote", Rejected(),
                           remove_source=True)
    assert (source / "unique").read_bytes() == b"only recovery evidence"


def test_snapshot_rejects_archive_members_outside_manifest(tmp_path):
    archive = tmp_path / "bad.tar"
    with tarfile.open(archive, "w") as bundle:
        member = tarfile.TarInfo("../outside")
        bundle.addfile(member)
    with pytest.raises(ValueError):
        storage.restore_archive(archive, tmp_path / "restore", [])


def test_snapshot_rewrites_internal_directory_symlink_and_releases_source(tmp_path, monkeypatch):
    source = tmp_path / "source"
    target = source / "pytest" / "case0"
    target.mkdir(parents=True)
    (target / "result.json").write_bytes(b'{"passed":true}')
    current = source / "pytest" / "casecurrent"
    try:
        current.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")

    def readback(argv, *, stdout, check):
        stdout.write(Path(argv[-1]).read_bytes())

    monkeypatch.setattr(storage.subprocess, "run", readback)
    result = storage.checkpoint(source, tmp_path / "work", tmp_path / "remote", LocalObjects(),
                                remove_source=True)
    restored = Path(result["restored_root"])
    assert (restored / "pytest/casecurrent").is_symlink()
    assert (restored / "pytest/casecurrent/result.json").read_bytes() == b'{"passed":true}'
    assert not current.exists()


def test_snapshot_rejects_symlink_outside_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = source / "outside"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")
    with pytest.raises(ValueError, match="escapes its root"):
        storage.tree_inventory(source)
