"""跨进程发布读锁与订单释放引用扫描写锁。"""
from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import stat


@contextmanager
def publication_reference_barrier(*, exclusive=False):
    configured = os.environ.get('SIRUI_OBJECT_REFERENCE_BARRIER', '')
    if not configured:
        yield
        return
    import fcntl
    path = Path(configured)
    if (not path.is_absolute() or path.parent.resolve() != path.parent
            or os.stat(path.parent, follow_symlinks=False).st_uid != os.getuid()):
        raise ValueError('publication reference barrier requires an owned canonical local directory')
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        identity = os.fstat(descriptor)
        if (not stat.S_ISREG(identity.st_mode) or identity.st_uid != os.getuid()
                or stat.S_IMODE(identity.st_mode) != 0o600 or identity.st_nlink != 1):
            raise ValueError('publication reference barrier identity differs')
        fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def publication_operation(function):
    @wraps(function)
    def synchronized(*args, **kwargs):
        with publication_reference_barrier():
            return function(*args, **kwargs)
    return synchronized
