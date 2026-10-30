"""Prepare, verify and restore local archives without deleting source files."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import stat
import zipfile

from cleanup_calibration_storage import digest


def relative_name(value):
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or PureWindowsPath(value).drive
            or "\\" in value or ":" in value
            or any(p in ("", ".", "..") for p in value.split("/"))
            or ".git" in (p.casefold() for p in path.parts)):
        raise ValueError("Expected a relative path outside Git metadata")
    return path


def checked_path(root, name):
    root = Path(root)
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError("Source root must be its resolved absolute path")
    path = root.joinpath(*relative_name(name).parts)
    for current in (path, *path.parents):
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError(f"Linked source path is protected: {current}")
        if current == root:
            break
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_dev != root.stat().st_dev:
        raise ValueError("Source must be a regular file on its root filesystem")
    return path


def snapshot(root, name):
    path = checked_path(root, name)
    before = path.stat()
    sha = digest(path)
    after = path.stat()
    if any(getattr(before, f) != getattr(after, f)
           for f in ("st_size", "st_mtime_ns", "st_ino", "st_dev", "st_mode")):
        raise ValueError(f"Source changed during hashing: {name}")
    return dict(path=name, bytes=after.st_size, sha256=sha,
                mtime_ns=after.st_mtime_ns,
                mtime_utc_ticks=after.st_mtime_ns // 100 + 621355968000000000,
                device=after.st_dev, inode=after.st_ino,
                attributes=getattr(after, "st_file_attributes", 0))


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def verify(manifest_path):
    record = json.loads(Path(manifest_path).read_text(encoding="utf-8-sig"))
    payload = record["payload"]
    if payload["schema"] != "sirui-local-archive-v1":
        raise ValueError("Unknown archive schema")
    files = payload["files"]
    if len(files) != len({r["path"].casefold() for r in files}):
        raise ValueError("Duplicate destination paths")
    for row in files:
        relative_name(row["path"])
        if len(row["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in row["sha256"]):
            raise ValueError("Invalid content identity")
    package = Path(record["archive"])
    if digest(package) != record["archive_sha256"]:
        raise ValueError("Archive SHA-256 differs")
    objects = {"objects/" + r["sha256"]: r for r in files}
    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(objects) | {"manifest.json"}:
            raise ValueError("Archive member inventory differs")
        if json.loads(archive.read("manifest.json")) != payload:
            raise ValueError("External and embedded manifests differ")
        for name, row in objects.items():
            with archive.open(name) as stream:
                if (archive.getinfo(name).file_size != row["bytes"]
                        or hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]):
                    raise ValueError("Archived content differs")
    return record


def prepare(spec_path, package, manifest_path):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
    root = Path(spec["root"])
    names = sorted(spec["files"])
    if not names or len(names) != len({n.casefold() for n in names}):
        raise ValueError("Source inventory is empty or duplicated")
    package = Path(package).absolute()
    if package.is_relative_to(root):
        raise ValueError("Archive must be outside its source root")
    rows = [snapshot(root, name) for name in names]
    payload = dict(schema="sirui-local-archive-v1", root=str(root), purpose=spec["purpose"],
                   created_at=datetime.now(timezone.utc).isoformat(), files=rows)
    with zipfile.ZipFile(package, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        seen = set()
        for row in rows:
            if snapshot(root, row["path"]) != row:
                raise ValueError("Source changed after inventory")
            if row["sha256"] not in seen:
                archive.write(checked_path(root, row["path"]), "objects/" + row["sha256"])
                seen.add(row["sha256"])
        archive.writestr("manifest.json", json.dumps(payload, ensure_ascii=False, sort_keys=True))
    if any(snapshot(root, row["path"]) != row for row in rows):
        raise ValueError("Source changed during archive creation")
    record = dict(archive=str(package), archive_sha256=digest(package), archive_bytes=package.stat().st_size,
                  source_bytes=sum(r["bytes"] for r in rows), unique_objects=len(seen), payload=payload)
    write_json(manifest_path, record)
    verify(manifest_path)
    return record


def verify_sources(record):
    for row in record["payload"]["files"]:
        if snapshot(Path(record["payload"]["root"]), row["path"]) != row:
            raise ValueError(f"Source changed: {row['path']}")


def restore(manifest_path, destination):
    record = verify(manifest_path)
    destination = Path(destination).absolute()
    if destination.exists() or not destination.parent.is_dir() or destination.parent.resolve() != destination.parent:
        raise ValueError("Restore destination must be new with a resolved existing parent")
    destination.mkdir()
    with zipfile.ZipFile(record["archive"]) as archive:
        for row in record["payload"]["files"]:
            target = destination.joinpath(*relative_name(row["path"]).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open("objects/" + row["sha256"]) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, 8 * 1024**2)
            os.utime(target, ns=(row["mtime_ns"], row["mtime_ns"]))
            if digest(target) != row["sha256"]:
                raise ValueError("Restored content differs")
    return dict(files=len(record["payload"]["files"]), destination=str(destination))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "verify", "sources", "restore"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        if not args.spec or not args.archive:
            parser.error("prepare requires --spec and --archive")
        record = prepare(args.spec, args.archive, args.manifest)
        result = {k: v for k, v in record.items() if k != "payload"}
        result["files"] = len(record["payload"]["files"])
    elif args.mode == "restore":
        if not args.destination:
            parser.error("restore requires --destination")
        result = restore(args.manifest, args.destination)
    else:
        record = verify(args.manifest)
        if args.mode == "sources":
            verify_sources(record)
        result = dict(verified=True, sources_verified=args.mode == "sources", files=len(record["payload"]["files"]))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
