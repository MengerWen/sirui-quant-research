"""流式校验的进程级干净页缓存策略，默认保持系统缓存。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

_DROP_READ_CACHE = False


def set_read_cache_policy(*, drop_cache: bool):
    global _DROP_READ_CACHE
    _DROP_READ_CACHE = drop_cache


def _release(handle):
    if hasattr(os, "posix_fadvise"):
        # 新写入文件也可能随即校验；同步后才可释放干净缓存。
        os.fsync(handle.fileno())
        os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def release_read_cache(path):
    if _DROP_READ_CACHE and hasattr(os, "posix_fadvise"):
        with Path(path).open("rb") as handle:
            _release(handle)


def sha256_file(path, *, chunk_bytes=1024*1024):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        try:
            for chunk in iter(lambda: handle.read(chunk_bytes), b""):
                digest.update(chunk)
        finally:
            if _DROP_READ_CACHE:
                _release(handle)
    return digest.hexdigest()
