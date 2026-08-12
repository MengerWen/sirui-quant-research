"""Append-only, hash-chained experiment registry primitives."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator, Mapping

from .contracts import ContractError, canonical_json_bytes


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _append_registry_event_unlocked(path: Path, event: Mapping[str, Any]) -> str:
    required = {"study_id", "run_id", "stage", "result_sha256"}
    if required - set(event):
        raise ContractError(f"registry event missing {sorted(required - set(event))}")
    previous_hash = None
    if path.exists() and path.stat().st_size:
        previous = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        previous_hash = previous["event_sha256"]
    payload = dict(event)
    payload["previous_event_sha256"] = previous_hash
    payload["event_sha256"] = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return payload["event_sha256"]


def append_registry_event(path: Path, event: Mapping[str, Any], *, lock_path: Path | None = None) -> str:
    lock = lock_path or path.with_suffix(path.suffix + ".lock")
    with _exclusive_lock(lock):
        return _append_registry_event_unlocked(path, event)


def write_registry_snapshots(path: Path) -> tuple[Path, Path]:
    import pandas as pd

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    frame = pd.DataFrame(records)
    parquet = path.with_name("registry.parquet")
    markdown = path.with_name("registry.md")
    temp_parquet = parquet.with_name(f".{parquet.name}.{os.getpid()}.tmp")
    frame.to_parquet(temp_parquet, index=False)
    os.replace(temp_parquet, parquet)
    if records:
        columns = sorted({key for record in records for key in record})
        rows = ["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
        for record in records:
            values = [json.dumps(record.get(key), ensure_ascii=False, sort_keys=True).replace("|", "\\|") for key in columns]
            rows.append("| " + " | ".join(values) + " |")
        content = "\n".join(rows) + "\n"
    else:
        content = "# Empty registry\n"
    temporary = markdown.with_name(f".{markdown.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, markdown)
    return parquet, markdown


def validate_registry(path: Path) -> int:
    previous_hash = None
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        claimed = event.pop("event_sha256")
        if event.get("previous_event_sha256") != previous_hash:
            raise ContractError("registry hash chain is broken")
        actual = hashlib.sha256(canonical_json_bytes(event)).hexdigest()
        if actual != claimed:
            raise ContractError("registry event content hash is invalid")
        previous_hash = claimed
        count += 1
    return count
