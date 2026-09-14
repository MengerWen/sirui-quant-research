#!/usr/bin/env python3
"""将任务目录封存到对象存储，并校验恢复副本后按清单释放原件。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json
from algobench.prescreen_runtime import ObjectPublication, publish_file


def tree_inventory(source):
    source = Path(source).resolve(strict=True)
    rows = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"snapshot does not accept symlinks: {path}")
        if path.is_file():
            identity = file_identity(path)
            rows.append({"relative_path": path.relative_to(source).as_posix(),
                         "bytes": path.stat().st_size, "sha256": identity["file_sha256"]})
    return rows


def verify_tree(root, rows):
    root = Path(root).resolve()
    for row in rows:
        path = (root / row["relative_path"]).resolve()
        if not path.is_relative_to(root) or path == root:
            raise ValueError("snapshot path escapes its root")
        if path.stat().st_size != row["bytes"] or file_identity(path)["file_sha256"] != row["sha256"]:
            raise ValueError(f"snapshot content differs: {path}")


def restore_archive(archive, destination, rows):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    expected = {row["relative_path"] for row in rows}
    with tarfile.open(archive, "r:") as bundle:
        members = bundle.getmembers()
        if len(members) != len(expected) or {member.name for member in members} != expected:
            raise ValueError("snapshot archive membership differs")
        if any(not member.isfile() for member in members):
            raise ValueError("snapshot archive contains a non-file")
        bundle.extractall(destination, filter="data")
    verify_tree(destination, rows)


def checkpoint(source, work, destination, publication, *, remove_source=False):
    source, work, destination = Path(source).resolve(), Path(work).resolve(), Path(destination)
    if source == work or work.is_relative_to(source) or source.is_relative_to(work):
        raise ValueError("snapshot source and work roots must be disjoint")
    work.mkdir(parents=True, exist_ok=True)
    rows = tree_inventory(source)
    if not rows:
        raise ValueError("snapshot source has no files")
    generation = uuid.uuid4().hex
    local = work / generation
    local.mkdir()
    remote = destination / generation
    archive = local / "files.tar"
    with tarfile.open(archive, "w:") as bundle:
        for row in rows:
            bundle.add(source / row["relative_path"], arcname=row["relative_path"], recursive=False)
    verify_tree(source, rows)
    archive_sha = file_identity(archive)["file_sha256"]
    publish_file(archive, remote / archive.name, expected_sha256=archive_sha,
                 object_publication=publication, prepare_parent=False)
    readback = local / "readback.tar"
    with readback.open("wb") as stream:
        subprocess.run([publication.executable, "cat", publication.target(remote / archive.name)],
                       stdout=stream, check=True)
    if file_identity(readback)["file_sha256"] != archive_sha:
        raise ValueError("snapshot archive remote readback differs")
    restored = local / "restored"
    restore_archive(readback, restored, rows)
    receipt = {"schema_version": "old-factor-storage-snapshot-v1", "source_root": str(source),
               "generation": generation, "archive": str(remote / archive.name),
               "archive_sha256": archive_sha, "files": rows, "file_count": len(rows),
               "bytes": sum(row["bytes"] for row in rows), "created_unix": time.time(),
               "restore_verified": True}
    commit = local / "commit.json"
    atomic_write_json(commit, receipt)
    publish_file(commit, remote / commit.name, expected_sha256=file_identity(commit)["file_sha256"],
                 object_publication=publication, prepare_parent=False)
    if remove_source:
        # 仅逐文件释放已经完成远端回读、解包校验的快照成员。
        verify_tree(source, rows)
        for row in rows:
            path = source / row["relative_path"]
            if file_identity(path)["file_sha256"] != row["sha256"]:
                raise ValueError("source changed during snapshot release")
            path.unlink()
        release = local / "source_release.json"
        atomic_write_json(release, {"commit_sha256": file_identity(commit)["file_sha256"],
                                   "released_files": len(rows), "released_bytes": receipt["bytes"]})
        publish_file(release, remote / release.name,
                     expected_sha256=file_identity(release)["file_sha256"],
                     object_publication=publication, prepare_parent=False)
    return {"commit": str(remote / commit.name), "restored_root": str(restored),
            "file_count": len(rows), "bytes": receipt["bytes"], "source_removed": remove_source}


def restore_remote(commit_path, work, publication, expected_commit_sha256):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=False)
    commit_path = Path(commit_path)
    local_commit = work / "commit.json"
    with local_commit.open("wb") as stream:
        subprocess.run([publication.executable, "cat", publication.target(commit_path)], stdout=stream, check=True)
    if file_identity(local_commit)["file_sha256"] != expected_commit_sha256:
        raise ValueError("remote snapshot commit differs from the sealed identity")
    receipt = json.loads(local_commit.read_text(encoding="utf-8"))
    archive_path = Path(receipt["archive"])
    if archive_path.parent != commit_path.parent or archive_path.name != "files.tar":
        raise ValueError("snapshot archive is outside its committed generation")
    archive = work / "files.tar"
    with archive.open("wb") as stream:
        subprocess.run([publication.executable, "cat", publication.target(archive_path)], stdout=stream, check=True)
    if file_identity(archive)["file_sha256"] != receipt["archive_sha256"]:
        raise ValueError("remote snapshot archive identity differs")
    restored = work / "restored"
    restore_archive(archive, restored, receipt["files"])
    return {"commit": str(commit_path), "restored_root": str(restored),
            "file_count": len(receipt["files"]), "bytes": receipt["bytes"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--restore-commit", type=Path)
    parser.add_argument("--expected-commit-sha256")
    parser.add_argument("--object-publication-mount", required=True)
    parser.add_argument("--object-publication-prefix", required=True)
    parser.add_argument("--remove-source", action="store_true")
    args = parser.parse_args()
    publication = ObjectPublication(args.object_publication_mount, args.object_publication_prefix)
    if args.restore_commit:
        if not args.expected_commit_sha256 or args.source or args.destination or args.remove_source:
            parser.error("restore requires a sealed commit hash and excludes source migration arguments")
        result = restore_remote(args.restore_commit, args.work, publication, args.expected_commit_sha256)
    else:
        if not args.source or not args.destination:
            parser.error("migration requires source and destination")
        result = checkpoint(args.source, args.work, args.destination, publication, remove_source=args.remove_source)
    atomic_write_json(args.work / "checkpoint_result.json", result)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
