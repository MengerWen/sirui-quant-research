import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from algobench import formal_model328_runtime as module


def fixture(tmp_path, monkeypatch):
    cache = tmp_path / "site-packages"
    cache.mkdir()
    content = b"accepted dependency"
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
    (cache / "example.py").write_bytes(content)
    info = cache / "example-1.0.dist-info"
    info.mkdir()
    record = f"example.py,sha256={digest},{len(content)}\nexample-1.0.dist-info/RECORD,,\n".encode()
    (info / "RECORD").write_bytes(record)
    lock = tmp_path / "lock"
    lock.write_text("example==1.0\n")
    document = dict(destination=str(cache), content_verified=True, bytes=len(content), budget_bytes=2*1024**3,
        lock_sha256=hashlib.sha256(lock.read_bytes()).hexdigest(),
        packages=dict(example=dict(version="1.0", record_sha256=hashlib.sha256(record).hexdigest())))
    manifest = tmp_path / "runtime_cache.json"
    manifest.write_text(json.dumps(document))
    monkeypatch.setattr(module.importlib, "import_module", lambda name: SimpleNamespace(__file__=str(cache / "example.py")))
    return cache, lock, manifest, document


def test_runtime_identity_binds_actual_local_dependency_files(tmp_path, monkeypatch):
    cache, lock, manifest, _ = fixture(tmp_path, monkeypatch)
    identity = module.model_runtime_identity(manifest, lock)
    assert identity["runtime_cache_destination"] == str(cache.resolve())
    assert identity["package_versions"] == {"example": "1.0"}
    (cache / "example.py").write_bytes(b"changed")
    with pytest.raises(ValueError, match="dependency file changed"):
        module.model_runtime_identity(manifest, lock)


@pytest.mark.parametrize("fault", ["lock", "version", "receipt", "outside"])
def test_runtime_identity_rejects_dependency_drift(tmp_path, monkeypatch, fault):
    _, lock, manifest, document = fixture(tmp_path, monkeypatch)
    if fault == "lock": lock.write_text("example==2.0\n")
    elif fault == "version": document["packages"]["example"]["version"] = "2.0"
    elif fault == "receipt": document["content_verified"] = False
    else: monkeypatch.setattr(module.importlib, "import_module", lambda name: SimpleNamespace(__file__=str(tmp_path / "outside.py")))
    manifest.write_text(json.dumps(document))
    with pytest.raises(ValueError): module.model_runtime_identity(manifest, lock)
