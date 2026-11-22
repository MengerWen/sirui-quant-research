"""Serialized JSONL byte appends using only the standard library."""
from contextlib import contextmanager
import ctypes
from functools import lru_cache
import hashlib
import os
from pathlib import Path
from typing import Iterable


@lru_cache(maxsize=1)
def _native_writer():
    workspace = Path(__file__).resolve().parents[2]
    name = "sirui_jsonl.dll" if os.name == "nt" else "libsirui_jsonl.so"
    path = workspace.parent / ".local-output" / "native" / "bin" / name
    if not path.exists():
        return None
    library = ctypes.CDLL(str(path))
    library.sirui_jsonl_source.restype = ctypes.c_char_p
    source = workspace / "native" / "append_jsonl.cpp"
    if library.sirui_jsonl_source() != hashlib.sha256(source.read_bytes()).hexdigest().encode():
        raise ValueError("journal library differs from its registered source")
    writer = library.sirui_jsonl_append
    writer.argtypes = [ctypes.c_wchar_p if os.name == "nt" else ctypes.c_char_p,
                       ctypes.c_char_p, ctypes.c_size_t]
    writer.restype = ctypes.c_int
    return writer


def append_jsonl_bytes(
    path: Path,
    encoded: bytes,
    *,
    error_message: str,
) -> None:
    # O_APPEND is not reliably atomic for concurrent writers on every shared
    # filesystem used by production. Serialize seek+write through a sibling
    # lock file so completed JSONL never contains overlap gaps or NUL holes.
    writer = _native_writer()
    if writer is not None:
        name = str(path) if os.name == "nt" else os.fsencode(path)
        if not isinstance(encoded, bytes):
            encoded = memoryview(encoded).cast('B').tobytes()
        if ('\0' if isinstance(name, str) else b'\0') in name:
            raise ValueError('embedded null byte')
        error = writer(name, encoded, len(encoded))
        if error:
            raise OSError(error, error_message, path)
        return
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
