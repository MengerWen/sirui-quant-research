#!/usr/bin/env python3
"""Seal and verify immutable result directories transferred between servers."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
from typing import Any, Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))


SCHEMA_VERSION = 1
MANIFEST_NAME = "TRANSFER_MANIFEST.json"
SOURCE_MARKER_NAME = "_SUCCESS"
TARGET_MARKER_NAME = "_IMPORT_VERIFIED"
RESERVED_ROOT_NAMES = frozenset(
    {MANIFEST_NAME, SOURCE_MARKER_NAME, TARGET_MARKER_NAME}
)


class ContractError(RuntimeError):
    """Raised when a result directory violates the transfer contract."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with temporary.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _validate_relative_path(raw_path: str) -> str:
    if not raw_path or "\\" in raw_path or "\x00" in raw_path:
        raise ContractError(f"invalid manifest path: {raw_path!r}")
    path = PurePosixPath(raw_path)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ContractError(f"unsafe manifest path: {raw_path!r}")
    normalized = path.as_posix()
    if normalized != raw_path:
        raise ContractError(f"non-canonical manifest path: {raw_path!r}")
    return normalized


def _scan_tree(
    root: Path,
    *,
    calculate_hashes: bool,
) -> tuple[list[str], list[dict[str, Any]], dict[str, tuple[int, int]]]:
    directories: list[str] = []
    files: list[dict[str, Any]] = []
    signatures: dict[str, tuple[int, int]] = {}

    def visit(directory: Path) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise ContractError(f"cannot read directory {directory}: {exc}") from exc

        for entry in entries:
            relative = Path(entry.path).relative_to(root).as_posix()
            if Path(relative).parent == Path(".") and entry.name in RESERVED_ROOT_NAMES:
                continue
            try:
                metadata = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise ContractError(f"cannot stat {relative!r}: {exc}") from exc
            mode = metadata.st_mode
            if stat.S_ISLNK(mode):
                raise ContractError(f"symbolic links are forbidden: {relative!r}")
            if stat.S_ISDIR(mode):
                directories.append(relative)
                visit(Path(entry.path))
                continue
            if not stat.S_ISREG(mode):
                raise ContractError(f"special files are forbidden: {relative!r}")

            item: dict[str, Any] = {"path": relative, "bytes": metadata.st_size}
            signatures[relative] = (metadata.st_size, metadata.st_mtime_ns)
            if calculate_hashes:
                item["sha256"] = _sha256_file(Path(entry.path))
                after = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(after.st_mode) or (
                    after.st_size,
                    after.st_mtime_ns,
                ) != signatures[relative]:
                    raise ContractError(f"file changed while hashing: {relative!r}")
            files.append(item)

    visit(root)
    directories.sort()
    files.sort(key=lambda item: item['path'])
    return directories, files, signatures


def _validate_identity(value: str, field: str) -> str:
    stripped = value.strip()
    if not stripped or any(character in stripped for character in "\r\n\x00"):
        raise ContractError(f"invalid {field}")
    return stripped


def _parallel_hashes(root, files, signatures, workers, progress):
    """Bound both readers and queued files; validate each file against the scan."""
    if not 1 <= workers <= 32:
        raise ContractError('hash_workers must be between 1 and 32')
    def one(item):
        path = root / item['path']
        try:
            digest = _sha256_file(path)
            after = path.stat(follow_symlinks=False)
        except OSError as exc:
            raise ContractError(f"cannot hash {item['path']!r}: {exc}") from exc
        if not stat.S_ISREG(after.st_mode) or (after.st_size, after.st_mtime_ns) != signatures[item['path']]:
            raise ContractError(f"file changed while hashing: {item['path']!r}")
        return item['path'], digest, item['bytes']
    total_bytes = sum(item['bytes'] for item in files)
    hashes = {}; completed_bytes = 0
    if progress: progress(0, len(files), 0, total_bytes)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(files), workers * 8):
            futures = [pool.submit(one, item) for item in files[start:start + workers * 8]]
            for future in as_completed(futures):
                path, digest, size = future.result()
                hashes[path] = digest; completed_bytes += size
                if progress: progress(len(hashes), len(files), completed_bytes, total_bytes)
    return hashes


def publish(
    run_root: Path,
    *,
    producer: str,
    producer_host: str,
    git_revision: str,
    run_id: str | None = None,
    hash_workers: int = 1,
    progress: Callable[[int, int, int, int], None] | None = None,
) -> dict[str, Any]:
    root = run_root.resolve(strict=True)
    if not root.is_dir():
        raise ContractError(f"run root is not a directory: {root}")
    if (root / SOURCE_MARKER_NAME).exists():
        raise ContractError("source is already sealed; refusing to replace _SUCCESS")
    if (root / TARGET_MARKER_NAME).exists():
        raise ContractError(f"source contains reserved marker {TARGET_MARKER_NAME}")

    effective_run_id = _validate_identity(run_id or root.name, "run_id")
    if not 1 <= hash_workers <= 32:
        raise ContractError('hash_workers must be between 1 and 32')
    directories, files, signatures = _scan_tree(root, calculate_hashes=hash_workers == 1 and progress is None)
    if hash_workers != 1 or progress is not None:
        hashes = _parallel_hashes(root, files, signatures, hash_workers, progress)
        for item in files: item['sha256'] = hashes[item['path']]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_id": effective_run_id,
        "producer": _validate_identity(producer, "producer"),
        "producer_host": _validate_identity(producer_host, "producer_host"),
        "git_revision": _validate_identity(git_revision, "git_revision"),
        "generated_at_utc": _utc_now(),
        "directories": directories,
        "files": files,
    }

    final_directories, final_files, final_signatures = _scan_tree(
        root, calculate_hashes=False
    )
    if directories != final_directories:
        raise ContractError("directory tree changed while publishing")
    if [item["path"] for item in files] != [item["path"] for item in final_files]:
        raise ContractError("file tree changed while publishing")
    if signatures != final_signatures:
        raise ContractError("file metadata changed while publishing")

    manifest_bytes = _canonical_json(manifest)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    _atomic_write(root / MANIFEST_NAME, manifest_bytes)
    marker = {
        "schema_version": SCHEMA_VERSION,
        "run_id": effective_run_id,
        "manifest_sha256": manifest_sha256,
        "published_at_utc": _utc_now(),
    }
    _atomic_write(root / SOURCE_MARKER_NAME, _canonical_json(marker))
    return {
        "status": "published",
        "run_root": str(root),
        "file_count": len(files),
        "directory_count": len(directories),
        "total_bytes": sum(item["bytes"] for item in files),
        "manifest_sha256": manifest_sha256,
    }


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read valid JSON from {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise ContractError(f"{path.name} must contain a JSON object")
    return value


def _require_regular_control_file(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise ContractError(f"required control file is missing: {path.name}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ContractError(f"control file must be a regular file: {path.name}")


def _manifest_inventory(
    manifest: dict[str, Any],
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ContractError("unsupported manifest schema_version")
    raw_directories = manifest.get("directories")
    raw_files = manifest.get("files")
    if not isinstance(raw_directories, list) or not isinstance(raw_files, list):
        raise ContractError("manifest directories and files must be lists")
    for field in ("run_id", "producer", "producer_host", "git_revision"):
        value = manifest.get(field)
        if not isinstance(value, str):
            raise ContractError(f"manifest {field} must be a string")
        _validate_identity(value, field)

    directories: list[str] = []
    for raw_path in raw_directories:
        if not isinstance(raw_path, str):
            raise ContractError("manifest directory path must be a string")
        directories.append(_validate_relative_path(raw_path))
    # Version 1 supports canonical full-path or path-component ordering.
    def canonical_order(values):
        return values == sorted(values) or values == sorted(values, key=lambda path: tuple(path.split('/')))
    if len(directories) != len(set(directories)) or not canonical_order(directories):
        raise ContractError("manifest directories must be unique and canonically ordered")

    files: dict[str, dict[str, Any]] = {}
    ordered_file_paths: list[str] = []
    for item in raw_files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ContractError("invalid manifest file entry")
        path = _validate_relative_path(item["path"])
        size = item.get("bytes")
        digest = item.get("sha256")
        if not isinstance(size, int) or size < 0:
            raise ContractError(f"invalid byte count for {path!r}")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ContractError(f"invalid SHA-256 for {path!r}")
        try:
            int(digest, 16)
        except ValueError as exc:
            raise ContractError(f"invalid SHA-256 for {path!r}") from exc
        if path in files:
            raise ContractError(f"duplicate manifest file: {path!r}")
        files[path] = {"bytes": size, "sha256": digest}
        ordered_file_paths.append(path)
    if not canonical_order(ordered_file_paths):
        raise ContractError("manifest files must be canonically ordered")
    return sorted(directories), dict(sorted(files.items()))


def verify(
    run_root: Path,
    *,
    expected_producer: str | None = None,
    expected_host: str | None = None,
    expected_revision: str | None = None,
    expected_run_id: str | None = None,
    write_marker: bool = False,
    hash_workers: int = 1,
    progress: Callable[[int, int, int, int], None] | None = None,
) -> dict[str, Any]:
    root = run_root.resolve(strict=True)
    if not root.is_dir():
        raise ContractError(f"run root is not a directory: {root}")
    manifest_path = root / MANIFEST_NAME
    source_marker_path = root / SOURCE_MARKER_NAME
    _require_regular_control_file(manifest_path)
    _require_regular_control_file(source_marker_path)

    manifest_bytes = manifest_path.read_bytes()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    manifest = _load_json_object(manifest_path)
    source_marker = _load_json_object(source_marker_path)
    if source_marker.get("schema_version") != SCHEMA_VERSION:
        raise ContractError("unsupported _SUCCESS schema_version")
    if source_marker.get("manifest_sha256") != manifest_sha256:
        raise ContractError("_SUCCESS does not match the transferred manifest")
    if source_marker.get("run_id") != manifest.get("run_id"):
        raise ContractError("_SUCCESS run_id does not match the manifest")

    expectations = {
        "producer": expected_producer,
        "producer_host": expected_host,
        "git_revision": expected_revision,
        "run_id": expected_run_id,
    }
    for field, expected in expectations.items():
        if expected is not None and manifest.get(field) != expected:
            raise ContractError(
                f"unexpected {field}: expected {expected!r}, got {manifest.get(field)!r}"
            )

    expected_directories, expected_files = _manifest_inventory(manifest)
    from algobench.formal_artifact_retirement import require_historical_artifact
    for relative in expected_files:
        require_historical_artifact(root / relative)
    actual_directories, actual_file_items, signatures = _scan_tree(
        root, calculate_hashes=False
    )
    actual_files = {item["path"]: item for item in actual_file_items}
    if actual_directories != expected_directories:
        missing = sorted(set(expected_directories) - set(actual_directories))
        extra = sorted(set(actual_directories) - set(expected_directories))
        raise ContractError(f"directory inventory mismatch; missing={missing}, extra={extra}")
    if set(actual_files) != set(expected_files):
        missing = sorted(set(expected_files) - set(actual_files))
        extra = sorted(set(actual_files) - set(expected_files))
        raise ContractError(f"file inventory mismatch; missing={missing}, extra={extra}")

    for relative, expected in expected_files.items():
        actual = actual_files[relative]
        if actual["bytes"] != expected["bytes"]:
            raise ContractError(f"size mismatch: {relative!r}")
    hashes = _parallel_hashes(root, actual_file_items, signatures, hash_workers, progress)
    for relative, expected in expected_files.items():
        if hashes[relative] != expected["sha256"]:
            raise ContractError(f"SHA-256 mismatch: {relative!r}")
    final_directories, final_files, final_signatures = _scan_tree(root, calculate_hashes=False)
    if final_directories != actual_directories or [v['path'] for v in final_files] != list(actual_files) or final_signatures != signatures:
        raise ContractError('file tree or metadata changed while verifying')

    result = {
        "status": "verified",
        "run_root": str(root),
        "run_id": manifest["run_id"],
        "producer": manifest["producer"],
        "producer_host": manifest["producer_host"],
        "git_revision": manifest["git_revision"],
        "file_count": len(expected_files),
        "directory_count": len(expected_directories),
        "total_bytes": sum(item["bytes"] for item in expected_files.values()),
        "manifest_sha256": manifest_sha256,
    }
    if write_marker:
        marker = {
            "schema_version": SCHEMA_VERSION,
            "run_id": manifest["run_id"],
            "producer": manifest["producer"],
            "producer_host": manifest["producer_host"],
            "git_revision": manifest["git_revision"],
            "manifest_sha256": manifest_sha256,
            "verified_at_utc": _utc_now(),
        }
        existing_marker = root / TARGET_MARKER_NAME
        if existing_marker.exists():
            existing = _load_json_object(existing_marker)
            stable_fields = set(marker) - {"verified_at_utc"}
            if any(existing.get(field) != marker[field] for field in stable_fields):
                raise ContractError("existing _IMPORT_VERIFIED marker conflicts with manifest")
        else:
            _atomic_write(existing_marker, _canonical_json(marker))
        result["target_marker"] = str(existing_marker)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    publish_parser = subparsers.add_parser("publish", help="seal a completed run")
    publish_parser.add_argument("--run-root", required=True, type=Path)
    publish_parser.add_argument("--producer", required=True)
    publish_parser.add_argument("--producer-host", required=True)
    publish_parser.add_argument("--git-revision", required=True)
    publish_parser.add_argument("--run-id")
    publish_parser.add_argument("--direction", choices=("wangly-to-wenjie", "wenjie-to-wangly"))

    verify_parser = subparsers.add_parser("verify", help="verify a transferred run")
    verify_parser.add_argument("--run-root", required=True, type=Path)
    verify_parser.add_argument("--expected-producer")
    verify_parser.add_argument("--expected-host")
    verify_parser.add_argument("--expected-revision")
    verify_parser.add_argument("--expected-run-id")
    verify_parser.add_argument("--write-marker", action="store_true")
    verify_parser.add_argument("--direction", choices=("wangly-to-wenjie", "wenjie-to-wangly"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.direction:
            producer = args.direction.split("-to-")[0]
            supplied = args.producer if args.command == "publish" else args.expected_producer
            if supplied is not None and supplied != producer:
                raise ContractError("direction conflicts with producer")
            if args.command == "verify":
                args.expected_producer = producer
        if args.command == "publish":
            result = publish(
                args.run_root,
                producer=args.producer,
                producer_host=args.producer_host,
                git_revision=args.git_revision,
                run_id=args.run_id,
            )
        else:
            result = verify(
                args.run_root,
                expected_producer=args.expected_producer,
                expected_host=args.expected_host,
                expected_revision=args.expected_revision,
                expected_run_id=args.expected_run_id,
                write_marker=args.write_marker,
            )
    except ContractError as exc:
        print(f"result-transfer contract failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
