"""只依赖标准库的持久控制文件写入。"""
from __future__ import annotations

import json
import os
from pathlib import Path


def durable_json(path, document):
    """fsync 文件和父目录后回读；调用方须选择持久文件系统。"""
    raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    durable_bytes(path, raw)


def durable_bytes(path, raw):
    """持久提交有界元数据载荷，并逐字节回读。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    with temporary.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    if os.name != "nt":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if path.read_bytes() != raw:
        raise ValueError("控制凭证持久回读不一致")
