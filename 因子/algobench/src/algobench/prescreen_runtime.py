"""Filesystem and revision helpers shared by prescreen packages and entry points."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import shutil


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: object, *, allow_nan=True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=allow_nan) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def git_revision(repo) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()


def publish_file(source: Path, target: Path, *, expected_sha256=None, remove_source=False, prepare_parent=True) -> str:
    """复制已关闭的派生文件；校验目标成功后才可释放本地暂存。"""
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve():
        raise ValueError('publication source and target must differ')
    digest = expected_sha256 if expected_sha256 is not None else sha256(source)
    if prepare_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    if sha256(target) != digest:
        raise ValueError(f'publication readback mismatch: {target}')
    if remove_source:
        source.unlink()
    return digest
