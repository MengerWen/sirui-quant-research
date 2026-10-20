"""Serialized JSONL byte appends using only the standard library."""
from contextlib import contextmanager
import os
from pathlib import Path
from typing import Iterable


def append_jsonl_bytes(
    path: Path,
    encoded: bytes,
    *,
    error_message: str,
) -> None:
    # O_APPEND is not reliably atomic for concurrent writers on every shared
    # filesystem used by production. Serialize seek+write through a sibling
    # lock file so completed JSONL never contains overlap gaps or NUL holes.
    with _exclusive_jsonl_lock(path):
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        descriptor = os.open(path, flags, 0o600)
        try:
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining = memoryview(encoded)
            while remaining:
                written = os.write(descriptor, remaining)
                if written <= 0:
                    raise OSError(error_message)
                remaining = remaining[written:]
        finally:
            os.close(descriptor)


@contextmanager
def _exclusive_jsonl_lock(path: Path) -> Iterable[None]:
    lock_path = path.with_name(f".{path.name}.lock")
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(lock_path, flags, 0o600)
    windows_lock = False
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            windows_lock = True
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            if windows_lock:
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
