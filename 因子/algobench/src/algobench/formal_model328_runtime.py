"""Verify the local, RECORD-bound company dependency cache actually in use."""
import base64
import csv
import hashlib
import importlib
import io
import json
from pathlib import Path, PurePosixPath

from .formal_raw_bank_startup import file_identity, python_runtime_identity


def model_runtime_identity(cache_manifest, lock, *, verify_files=True,
                           modules=("numpy", "pandas", "pyarrow", "numba", "llvmlite", "scipy", "psutil", "yaml")):
    result = python_runtime_identity()
    path, lock = Path(cache_manifest), Path(lock)
    document = json.loads(path.read_text(encoding="utf-8"))
    destination = Path(document["destination"]).resolve()
    if (not document.get("content_verified") or "hdd-store" in destination.parts or
            document.get("lock_sha256") != file_identity(lock)["file_sha256"] or
            not 0 < document.get("bytes", 0) <= document.get("budget_bytes", 0) <= 2 * 1024**3):
        raise ValueError("model328 dependency cache receipt/lock/location differs")
    versions = dict(line.split("==") for line in lock.read_text().splitlines() if line and not line.startswith("#"))
    for package, item in document["packages"].items():
        if versions.get(package) != item["version"]:
            raise ValueError("model328 dependency cache package version differs")
        record = f"{package.lower().replace('-', '_')}-{item['version']}.dist-info/RECORD"
        raw = destination.joinpath(record).read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["record_sha256"]:
            raise ValueError("model328 dependency cache RECORD differs")
        if verify_files:
            for name, digest, size in csv.reader(io.StringIO(raw.decode())):
                relative = PurePosixPath(name)
                if "__pycache__" in relative.parts or ".." in relative.parts:
                    continue
                if relative.is_absolute(): raise ValueError("dependency cache path is absolute")
                target = destination / relative
                if target.is_symlink() or destination not in target.resolve().parents:
                    raise ValueError("dependency cache file escapes its root")
                if not digest:
                    if name != record: raise ValueError("dependency cache file hash is missing")
                    continue
                content = target.read_bytes()
                observed = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
                if digest != "sha256=" + observed or len(content) != int(size):
                    raise ValueError("model328 cached dependency file changed")
    for module in modules:
        imported = importlib.import_module(module)
        if destination not in Path(imported.__file__).resolve().parents:
            raise ValueError("model328 imported dependency lies outside the verified cache")
    result["runtime_cache"] = file_identity(path)
    result["runtime_cache_destination"] = str(destination)
    result["package_versions"] = {key: value["version"] for key, value in document["packages"].items()}
    result["lock"] = file_identity(lock)
    return result
