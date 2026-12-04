"""按已安装包的 RECORD 校验结构定标依赖，缓存到本地任务目录。"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath


PACKAGES = (
    "numpy", "pandas", "pyarrow", "numba", "llvmlite", "scipy", "psutil",
    "PyYAML", "python-dateutil", "pytz", "tzdata", "six", "packaging",
    "pytest", "iniconfig", "pluggy", "Pygments", "threadpoolctl", "joblib",
    "setuptools",
)


def package_record(record, data, *, prefix_assets):
    files = {}
    for name, digest, size in csv.reader(io.StringIO(data.decode("utf-8")), strict=True):
        relative = PurePosixPath(name)
        if not relative.parts or relative.is_absolute() or "\\" in name:
            raise ValueError("invalid installed package record path")
        if ".." in relative.parts:
            parents = 0
            while parents < len(relative.parts) and relative.parts[parents] == "..":
                parents += 1
            section = relative.parts[parents:parents + 1]
            if parents in (2, 3) and section == ("bin",):
                continue
            if not (prefix_assets and parents == 3 and section == ("share",)
                    and ".." not in relative.parts[parents:]):
                raise ValueError("installed package record escapes site-packages")
        if "__pycache__" in relative.parts:
            continue
        if name == record:
            digest = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            size = len(data)
        if not digest.startswith("sha256="):
            raise ValueError("runtime cache requires SHA-256 package records")
        row = (digest.removeprefix("sha256="), int(size))
        if name in files and files[name] != row:
            raise ValueError("installed package file identities conflict")
        files[name] = row
    return files


def matches_package_file(path, expected, size):
    if path.is_symlink():
        raise ValueError("runtime cache does not follow cached file symlinks")
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=") == expected


def cache_runtime(source: Path, destination: Path, lock: Path, *, budget_bytes=2 * 1024**3,
                  packages=None, read_bytes=None, resume=False, prefix_assets=False, workers=4,
                  failure_receipt=None, repair_packages=()):
    source, destination = source.resolve(), destination.resolve()
    if destination == source or source in destination.parents or "hdd-store" in destination.parts:
        raise ValueError("runtime cache requires a separate local task directory")
    if destination.exists() and not resume:
        raise FileExistsError("runtime cache destination already exists")
    packages = PACKAGES if packages is None else tuple(packages)
    if not packages or len(packages) != len(set(packages)):
        raise ValueError("runtime cache requires distinct package names")
    if type(workers) is not int or not 1 <= workers <= 16:
        raise ValueError("runtime cache workers must be between one and sixteen")

    def read(relative):
        path = source / relative
        if read_bytes is None:
            if path.is_symlink():
                raise ValueError("runtime cache does not follow installed file symlinks")
            return path.read_bytes()
        return read_bytes(relative)
    versions = {}
    for line in lock.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            versions[name.lower()] = version
    files = {}
    owners = {}
    records = {}
    for package in packages:
        version = versions[package.lower()]
        record = f"{package.lower().replace('-', '_')}-{version}.dist-info/RECORD"
        data = read(record)
        records[package] = {"version": version, "record_sha256": hashlib.sha256(data).hexdigest()}
        for name, row in package_record(record, data, prefix_assets=prefix_assets).items():
            if name in files and files[name] != row:
                raise ValueError("installed package file identities conflict")
            files[name] = row
            owners[name] = package
    total = sum(size for _, size in files.values())
    if total > budget_bytes:
        raise ValueError("runtime cache exceeds its byte budget")
    destination.mkdir(parents=True, exist_ok=resume)

    def copy_file(row):
        name, (expected, size) = row
        target = destination / name
        if target.exists() or target.is_symlink():
            if matches_package_file(target, expected, size):
                return
            if owners[name] not in repair_packages:
                raise ValueError(f"cached package file hash differs: {name}")
        content = read(name)
        digest = hashlib.sha256(content).digest()
        if len(content) != size or base64.urlsafe_b64encode(digest).decode().rstrip("=") != expected:
            raise ValueError(f"installed package file hash differs: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".runtime-part")
        temporary.write_bytes(content)
        if hashlib.sha256(temporary.read_bytes()).digest() != digest:
            raise ValueError(f"cached package file hash differs: {name}")
        temporary.replace(target)

    def copy_checked(row):
        try:
            copy_file(row)
        except Exception as error:
            if failure_receipt is None:
                raise
            return {"package": owners[row[0]], "path": row[0], "error_type": type(error).__name__,
                    "kind": "source_hash_mismatch" if str(error).startswith("installed package file hash differs:") else "read_or_cache_error",
                    "error": str(error)}

    with ThreadPoolExecutor(max_workers=workers) as executor:
        failures = [value for value in executor.map(copy_checked, files.items()) if value is not None]
    if failure_receipt is not None:
        Path(failure_receipt).write_text(json.dumps({"source": str(source), "destination": str(destination),
            "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(), "failures": failures,
            "files_checked": len(files), "expected_bytes": total}, indent=2), encoding="utf-8")
    if failures:
        raise ValueError(f"runtime source verification failed for {len(failures)} files; see {failure_receipt}")
    result = {"source": str(source), "destination": str(destination), "packages": records,
              "files": len(files), "bytes": total, "budget_bytes": budget_bytes,
              "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(), "content_verified": True}
    (destination.parent / "runtime_cache.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--lock", type=Path, default=Path(__file__).resolve().parents[1] / "requirements/server-py314.lock")
    args = parser.parse_args()
    print(json.dumps(cache_runtime(args.source, args.destination, args.lock)))


if __name__ == "__main__":
    main()
