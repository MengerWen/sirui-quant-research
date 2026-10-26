"""One bounded CPU and memory ledger shared by schedulers and stock children."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import uuid


@dataclass(frozen=True)
class ResourceLease:
    ledger: 'ResourceLedger'
    token: str
    slots: int
    memory_bytes: int

    def release(self):
        self.ledger.release(self.token)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()


@dataclass(frozen=True)
class ResourceLedger:
    path: str
    workers: int
    memory_bytes: int

    def __post_init__(self):
        if (type(self.workers) is not int or not 1 <= self.workers <= 16
                or type(self.memory_bytes) is not int or self.memory_bytes < 1):
            raise ValueError('shared ledger requires at most sixteen CPUs and a positive memory budget')
        if 'hdd-store' in Path(self.path).parts:
            raise ValueError('shared resource ledger requires a local control path')

    @contextmanager
    def _state(self):
        root = Path(self.path)
        root.mkdir(parents=True, exist_ok=True)
        with (root/'lock').open('a+b') as handle:
            if os.name == 'nt':
                import msvcrt
                if handle.seek(0, 2) == 0:
                    handle.write(b'0'); handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                state_path = root/'state.json'
                if state_path.exists():
                    state = json.loads(state_path.read_text(encoding='utf-8'))
                    if (state['workers'], state['memory_budget_bytes']) != (self.workers, self.memory_bytes):
                        raise ValueError('shared ledger configuration differs from its active owner')
                else:
                    state = dict(workers=self.workers, memory_budget_bytes=self.memory_bytes,
                        leases={}, peak_slots=0, peak_reserved_bytes=0)
                yield state
                temporary = root/(uuid.uuid4().hex+'.tmp')
                temporary.write_text(json.dumps(state), encoding='utf-8')
                temporary.replace(state_path)
            finally:
                if os.name == 'nt':
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def acquire(self, slots, memory_bytes=0, *, label='', allow_fewer=False, headroom_bytes=None,
                admission_token=None):
        if (type(slots) is not int or not 1 <= slots <= self.workers
                or type(memory_bytes) is not int or memory_bytes < 0):
            raise ValueError('invalid shared resource reservation')
        with self._state() as state:
            pending = state.get('child_admission')
            if pending is not None and pending['token'] != admission_token:
                return None
            used_slots = sum(row['slots'] for row in state['leases'].values())
            used_memory = sum(row['memory_bytes'] for row in state['leases'].values())
            available_memory = self.memory_bytes - used_memory
            if headroom_bytes is not None:
                available_memory = min(available_memory, max(0, headroom_bytes))
            granted = min(slots, self.workers-used_slots)
            if allow_fewer:
                # memory_bytes is the reservation per child for a variable grant.
                if memory_bytes:
                    granted = min(granted, available_memory//memory_bytes)
                granted_memory = granted*memory_bytes
            else:
                if memory_bytes > available_memory:
                    granted = 0
                if granted != slots:
                    granted = 0
                granted_memory = memory_bytes
            if not granted:
                return None
            token = uuid.uuid4().hex
            state['leases'][token] = dict(pid=os.getpid(), slots=granted,
                memory_bytes=granted_memory, label=label)
            state['peak_slots'] = max(state['peak_slots'], used_slots+granted)
            state['peak_reserved_bytes'] = max(state['peak_reserved_bytes'], used_memory+granted_memory)
            return ResourceLease(self, token, granted, granted_memory)

    @contextmanager
    def child_admission(self):
        """Let one heavy stock drain free capacity while current leases keep running."""
        token = uuid.uuid4().hex
        with self._state() as state:
            admitted = state.get('child_admission') is None
            if admitted:
                state['child_admission'] = dict(token=token, pid=os.getpid())
        try:
            yield token if admitted else None
        finally:
            if admitted:
                with self._state() as state:
                    if state.get('child_admission', {}).get('token') != token:
                        raise ValueError('child admission ownership changed')
                    del state['child_admission']

    def release(self, token):
        with self._state() as state:
            if token not in state['leases']:
                raise ValueError('shared resource lease was already released or is unknown')
            del state['leases'][token]

    def snapshot(self):
        with self._state() as state:
            return {**state, 'active_slots':sum(row['slots'] for row in state['leases'].values()),
                'reserved_bytes':sum(row['memory_bytes'] for row in state['leases'].values())}


def scope_memory_headroom(*, reserve_bytes):
    """Read the actual enclosing cgroup; an unavailable limit admits no children."""
    if os.name != 'posix':
        return 0
    entries = Path('/proc/self/cgroup').read_text().splitlines()
    relative = next((row.split('::', 1)[1] for row in entries if row.startswith('0::')), None)
    if relative is None:
        return 0
    current = Path('/sys/fs/cgroup')/relative.lstrip('/')
    values = []
    while current != Path('/sys/fs'):
        limit = current/'memory.max'
        usage = current/'memory.current'
        if limit.is_file() and usage.is_file():
            maximum = limit.read_text().strip()
            if maximum != 'max':
                values.append(int(maximum)-int(usage.read_text()))
        current = current.parent
    return max(0, min(values)-reserve_bytes) if values else 0
