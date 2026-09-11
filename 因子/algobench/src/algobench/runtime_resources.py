"""Shared cgroup observations and bounded stage admission for research workers."""
from pathlib import Path
import math
import os

GIB = 1024**3


def cgroup_ancestors(cgroup_root=Path('/sys/fs/cgroup'), proc_cgroup_path=Path('/proc/self/cgroup')):
    unified = next((line.split(':', 2)[2] for line in proc_cgroup_path.read_text(encoding='ascii').splitlines()
                    if line.startswith('0::')), None)
    if unified is None or not unified.startswith('/') or '..' in Path(unified).parts:
        raise ValueError('unified cgroup path is absent or invalid')
    current = cgroup_root / unified.lstrip('/')
    while current == cgroup_root or cgroup_root in current.parents:
        yield current
        if current == cgroup_root:
            break
        current = current.parent


def ancestor_memory_observations(cgroup_root=Path('/sys/fs/cgroup'), proc_cgroup_path=Path('/proc/self/cgroup')):
    observations = []
    for current in cgroup_ancestors(cgroup_root, proc_cgroup_path):
        current_path = current / 'memory.current'
        if not current_path.is_file():
            continue
        used = int(current_path.read_text(encoding='ascii').strip())
        for kind in ('high', 'max'):
            path = current / f'memory.{kind}'
            raw = path.read_text(encoding='ascii').strip() if path.is_file() else 'max'
            if raw != 'max':
                limit = int(raw)
                observations.append(dict(cgroup_path='/' if current == cgroup_root else '/' + current.relative_to(cgroup_root).as_posix(),
                    limit_kind=f'memory.{kind}', memory_current_bytes=used, memory_limit_bytes=limit,
                    headroom_bytes=max(0, limit - used)))
    return observations


def _cpu_set(text):
    result = set()
    for part in text.strip().split(','):
        if not part:
            continue
        bounds = part.split('-')
        result.update(range(int(bounds[0]), int(bounds[-1]) + 1))
    return result


def resource_snapshot(*, task_cpu_limit, cgroup_root=Path('/sys/fs/cgroup'),
                      proc_cgroup_path=Path('/proc/self/cgroup'), affinity=None):
    allowed = set(os.sched_getaffinity(0)) if affinity is None else set(affinity)
    if not allowed or not math.isfinite(task_cpu_limit) or task_cpu_limit <= 0:
        raise ValueError('effective CPU boundary unavailable')
    quotas, observations = [float(task_cpu_limit)], []
    for current in cgroup_ancestors(cgroup_root, proc_cgroup_path):
        record = {'path': str(current)}
        for name in ('cpu.max', 'cpu.stat', 'cpuset.cpus.effective', 'memory.current', 'memory.high', 'memory.max',
                     'memory.events', 'memory.stat', 'memory.peak', 'io.stat', 'cpu.pressure', 'memory.pressure', 'io.pressure'):
            path = current / name
            if path.is_file():
                record[name] = path.read_text(encoding='ascii').strip()
        if 'cpu.max' in record:
            quota, period = record['cpu.max'].split()
            if quota != 'max':
                quotas.append(int(quota) / int(period))
        if record.get('cpuset.cpus.effective'):
            allowed &= _cpu_set(record['cpuset.cpus.effective'])
        observations.append(record)
    capacity = min([float(len(allowed)), *quotas])
    if capacity <= 0:
        raise ValueError('CPU intersection is empty')
    return dict(effective_cpu_cores=capacity, affinity=sorted(allowed), ancestors=observations,
                memory=ancestor_memory_observations(cgroup_root, proc_cgroup_path))


class StageAdmission:
    def __init__(self, snapshot_reader, *, task_limit_bytes, reserve_bytes, per_worker_bytes, fixed_bytes=0):
        if not 0 < task_limit_bytes <= 90 * GIB or reserve_bytes < 0 or per_worker_bytes <= 0 or fixed_bytes < 0:
            raise ValueError('invalid stage admission budget')
        self.reader = snapshot_reader
        self.limit, self.reserve, self.per_worker, self.fixed = task_limit_bytes, reserve_bytes, per_worker_bytes, fixed_bytes
        self.events = []
        self.previous = None

    def __call__(self, requested):
        snapshot = self.reader()
        cpu = max(1, math.floor(snapshot['effective_cpu_cores']))
        memory = snapshot['memory']
        if not memory:
            raise ValueError('memory boundary unavailable')
        current = max((r['memory_current_bytes'] for r in memory if r['cgroup_path'] == memory[0]['cgroup_path']), default=0)
        remaining = min(self.limit - current, *(r['headroom_bytes'] - self.reserve for r in memory)) - self.fixed
        permitted = min(requested, cpu, max(0, remaining // self.per_worker))
        if self.previous is not None:
            permitted = min(permitted, self.previous)
        if permitted < 1:
            raise MemoryError('no safe worker slot; preserve progress')
        self.previous = permitted
        self.events.append(dict(requested=requested, admitted=permitted, available_bytes=remaining,
                                effective_cpu_cores=snapshot['effective_cpu_cores']))
        return permitted
