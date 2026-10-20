import base64
import hashlib
import importlib.util
from pathlib import Path

import pytest


def module():
    path = Path(__file__).resolve().parents[3] / "scripts/cache_structural_calibration_runtime.py"
    spec = importlib.util.spec_from_file_location("structural_runtime_cache", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    result.PACKAGES = ("example",)
    return result


def fixture(tmp_path, *, corrupt=False, extra=""):
    source = tmp_path / "installed"
    (source / "example-1.0.dist-info").mkdir(parents=True)
    content = b"frozen package content"
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
    (source / "example.py").write_bytes(b"changed" if corrupt else content)
    (source / "example-1.0.dist-info/RECORD").write_text(
        f"example.py,sha256={digest},{len(content)}\nexample-1.0.dist-info/RECORD,,\n" + extra,
        encoding="utf-8",
    )
    lock = tmp_path / "lock.txt"
    lock.write_text("example==1.0\n")
    return source, tmp_path / "cache", lock


@pytest.mark.parametrize("console", ["../../bin/example", "../../../bin/example"])
def test_cache_verifies_installed_and_cached_bytes(tmp_path, console):
    source, cache, lock = fixture(tmp_path, extra=f"{console},,\n")
    result = module().cache_runtime(source, cache, lock)
    assert result["content_verified"] is True and result["files"] == 2
    assert (cache / "example.py").read_bytes() == (source / "example.py").read_bytes()
    assert not (tmp_path / "bin").exists()
    with pytest.raises(FileExistsError):
        module().cache_runtime(source, cache, lock)


def test_cache_rejects_corrupt_source(tmp_path):
    with pytest.raises(ValueError, match="hash differs"):
        module().cache_runtime(*fixture(tmp_path, corrupt=True))


@pytest.mark.parametrize("extra", ["../escape,sha256=x,1\n", "/absolute,sha256=x,1\n"])
def test_cache_rejects_escaping_record_paths(tmp_path, extra):
    source, cache, lock = fixture(tmp_path, extra=extra)
    with pytest.raises(ValueError, match="absolute path|escapes"):
        module().cache_runtime(source, cache, lock)
    assert not cache.exists()


def test_cache_admits_bytes_before_creating_destination(tmp_path):
    source, cache, lock = fixture(tmp_path)
    with pytest.raises(ValueError, match="byte budget"):
        module().cache_runtime(source, cache, lock, budget_bytes=1)
    assert not cache.exists()


def test_cache_selects_packages_and_reads_bounded_object_source(tmp_path):
    source, cache, lock = fixture(tmp_path)
    calls = []

    def read(name):
        calls.append(name)
        return (source / name).read_bytes()

    result = module().cache_runtime(source, cache, lock, packages=("example",), read_bytes=read)
    assert result["content_verified"] and set(result["packages"]) == {"example"}
    assert set(calls) == {"example-1.0.dist-info/RECORD", "example.py"}


def test_cache_resume_verifies_existing_files_without_refetch(tmp_path):
    source, cache, lock = fixture(tmp_path)
    first = module().cache_runtime(source, cache, lock)
    calls = []

    def read(name):
        calls.append(name)
        return (source / name).read_bytes()

    second = module().cache_runtime(source, cache, lock, resume=True, read_bytes=read)
    assert second == first and calls == ["example-1.0.dist-info/RECORD"]
    (cache / "example.py").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="cached package file hash differs"):
        module().cache_runtime(source, cache, lock, resume=True)


def test_full_environment_preserves_prefix_assets(tmp_path):
    source, _, lock = fixture(tmp_path)
    name = "../../../share/man/man1/example.1"
    content = b"manual"
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
    record = source / "example-1.0.dist-info/RECORD"
    record.write_text(record.read_text() + f"{name},sha256={digest},{len(content)}\n")
    destination = tmp_path / "environment/lib/python3.14/site-packages"

    def read(relative):
        return content if relative == name else (source / relative).read_bytes()

    module().cache_runtime(source, destination, lock, prefix_assets=True, read_bytes=read)
    assert (tmp_path / "environment/share/man/man1/example.1").read_bytes() == content


def test_prefix_asset_rejects_nested_escape(tmp_path):
    with pytest.raises(ValueError, match="escapes"):
        module().cache_runtime(*fixture(tmp_path, extra="../../../share/../../escape,sha256=x,1\n"),
                               prefix_assets=True)


def test_full_source_audit_records_corruption_without_accepting_bad_files(tmp_path):
    import json
    source, cache, lock = fixture(tmp_path, corrupt=True)
    receipt = tmp_path / "failures.json"
    with pytest.raises(ValueError, match="source verification failed"):
        module().cache_runtime(source, cache, lock, failure_receipt=receipt)
    value = json.loads(receipt.read_text())
    assert value["files_checked"] == 2
    assert [(x["package"], x["path"], x["kind"]) for x in value["failures"]] == [
        ("example", "example.py", "source_hash_mismatch")]
    assert not (cache / "example.py").exists()
    assert (cache / "example-1.0.dist-info/RECORD").is_file()
    assert not (cache.parent / "runtime_cache.json").exists()
