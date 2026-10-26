"""Account-wide SQL admission, shared by all research tasks on the host."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import threading
import time

DEFAULT_SQL_CONCURRENCY = 1
_LOCAL_LOCK = threading.Lock()
_OPEN_FDS: set[int] = set()


def _after_fork():
    # Close inherited descriptions without unlocking the parent's flock.
    for fd in tuple(_OPEN_FDS):
        os.close(fd)
    _OPEN_FDS.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def _account_path(suffix):
    return Path('/tmp') / f'sirui-doris-sql-{os.getuid()}{suffix}'


@contextmanager
def _open_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise ValueError('SQL admission file must be a regular account-owned file')
        _OPEN_FDS.add(fd)
        yield fd
    finally:
        _OPEN_FDS.discard(fd)
        os.close(fd)


def _validate_limit(limit):
    if type(limit) is not int or not 1 <= limit <= 16:
        raise ValueError('account SQL concurrency must be an integer within 1..16')
    return limit


def _read_limit():
    path = _account_path('.json')
    try:
        with path.open('r', encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if path.is_symlink() or info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise ValueError('SQL configuration must be a regular account-owned file')
            value = json.load(stream)
    except FileNotFoundError:
        return DEFAULT_SQL_CONCURRENCY
    if value.get('schema') != 'sirui-account-sql-v1' or value.get('uid') != os.getuid():
        raise ValueError('SQL configuration account or schema differs')
    return _validate_limit(value['limit'])


def account_sql_limit():
    if os.name != 'posix':
        return 1
    import fcntl
    with _open_lock(_account_path('.lock')) as fd:
        fcntl.flock(fd, fcntl.LOCK_SH)
        return _read_limit()


def configure_account_sql(limit):
    """Drain all current SQL before changing the one shared account setting."""
    _validate_limit(limit)
    if os.name != 'posix':
        raise RuntimeError('account SQL configuration requires the Linux server')
    import fcntl
    with _open_lock(_account_path('.lock')) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = _read_limit()
        value = dict(schema='sirui-account-sql-v1', uid=os.getuid(), limit=limit,
                     previous_limit=before, configured_at_unix=time.time())
        path = _account_path('.json')
        temporary = _account_path(f'.json.{os.getpid()}.{threading.get_ident()}.tmp')
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        return value


@contextmanager
def query_slot():
    """Hold a shared legacy gate plus one fixed account slot until SQL exits."""
    if os.name != 'posix':
        with _LOCAL_LOCK:
            yield
        return
    import fcntl
    while True:
        with _open_lock(_account_path('.lock')) as gate:
            fcntl.flock(gate, fcntl.LOCK_SH)
            for index in range(_read_limit()):
                with _open_lock(_account_path(f'.slot-{index}.lock')) as slot:
                    try:
                        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    yield
                    return
        # Release the shared gate while waiting so a configuration writer can drain.
        time.sleep(.01)
