"""Filesystem and revision helpers shared by prescreen packages and entry points."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import shutil
import stat
import re
from dataclasses import dataclass
from time import perf_counter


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


@dataclass(frozen=True)
class ObjectPublication:
    mount_root: str
    prefix: str
    executable: str = "mc"

    def __post_init__(self):
        if not Path(self.mount_root).is_absolute() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", self.prefix):
            raise ValueError("object publication requires an absolute mount and alias/bucket prefix")

    def target(self, path):
        path = Path(path)
        relative = (path.parent.resolve() / path.name).relative_to(Path(self.mount_root).resolve())
        if not relative.parts:
            raise ValueError("object publication requires a file below the mount")
        return self.prefix + "/" + relative.as_posix()

    def readback_sha256(self, path):
        digest = hashlib.sha256()
        # stderr is discarded here: a client error can include configured
        # endpoint credentials; callers receive only the exit status and path.
        with subprocess.Popen([self.executable, "cat", self.target(path)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            for block in iter(lambda: process.stdout.read(1024*1024), b""):
                digest.update(block)
            if process.wait():
                raise RuntimeError(f"object publication readback failed: {path}")
        return digest.hexdigest()

    def read_bytes(self, path):
        """读取小型提交文件，不依赖 FUSE 正负缓存。"""
        with subprocess.Popen([self.executable, "cat", self.target(path)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            payload = process.stdout.read(16 * 1024**2 + 1)
            if len(payload) > 16 * 1024**2:
                process.kill()
                raise ValueError("object metadata exceeds the bounded read limit")
            if process.wait():
                raise RuntimeError(f"object metadata read failed: {path}")
        return payload

    def stat(self, path):
        probe = subprocess.run([self.executable, "stat", "--json", self.target(path)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            payload = json.loads(probe.stdout)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"object metadata response is invalid: {path}") from exc
        if probe.returncode == 0 and payload.get("status") == "success":
            return payload
        cause = payload.get("error", {}).get("cause", {})
        if cause.get("message") == "Object does not exist":
            return None
        raise RuntimeError(f"object existence could not be established: {path}")

    def exists(self, path):
        return self.stat(path) is not None

    def upload(self, source, target):
        attributes = f"uid={os.getuid()};gid={os.getgid()};mode={stat.S_IFREG | 0o600}"
        with Path(source).open("rb") as stream:
            result = subprocess.run([self.executable, "pipe", "--quiet", "--attr", attributes,
                self.target(target)], stdin=stream, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(f"object publication upload failed: {target}")

    def remove_verified(self, target, *, expected_sha256):
        """Delete one owned object after remote-byte verification and absence proof."""
        remote = self.target(target)
        if self.readback_sha256(target) != expected_sha256:
            raise ValueError(f"object deletion readback mismatch: {target}")
        removed = subprocess.run(
            [self.executable, "rm", "--force", remote],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if removed.returncode:
            raise RuntimeError(f"object deletion failed: {target}")
        self.assert_absent(target)

    def assert_absent(self, target):
        if self.exists(target):
            raise RuntimeError(f"object deletion is not yet visible: {target}")


def publish_file(source: Path, target: Path, *, expected_sha256=None, remove_source=False, prepare_parent=True, timings=None, object_publication=None) -> str:
    """复制已关闭的派生文件；校验目标成功后才可释放本地暂存。"""
    source, target = Path(source), Path(target)
    resolved_target = target.resolve() if object_publication is None else target.parent.resolve() / target.name
    if source.resolve() == resolved_target:
        raise ValueError('publication source and target must differ')
    started = perf_counter()
    digest = expected_sha256 if expected_sha256 is not None else sha256(source)
    hashed = perf_counter()
    if prepare_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    if object_publication is None:
        shutil.copyfile(source, target)
    else:
        object_publication.upload(source, target)
    copied = perf_counter()
    readback = sha256(target) if object_publication is None else object_publication.readback_sha256(target)
    if readback != digest:
        raise ValueError(f'publication readback mismatch: {target}')
    if timings is not None:
        timings.update(source_hash_seconds=hashed-started, copy_seconds=copied-hashed,
            readback_hash_seconds=perf_counter()-copied)
    if remove_source:
        source.unlink()
    return digest
