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
