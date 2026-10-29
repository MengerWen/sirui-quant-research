"""复用正式单股消费者，计量循环垃圾回收的成本。"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import gc
import os
import sysconfig
from pathlib import Path
import sys
import time

import _bootstrap


def measured_call(operation, report_path, *, suspend=False):
    from algobench.durable_control import durable_json

    enabled = gc.isenabled()
    rows = [dict(collections=0, cpu_seconds=0., wall_seconds=0., collected=0, uncollectable=0)
            for _ in range(3)]
    active = {}

    def observe(phase, info):
        generation = info['generation']
        if phase == 'start':
            active[generation] = time.process_time(), time.perf_counter()
        elif generation in active:
            cpu, wall = active.pop(generation)
            row = rows[generation]
            row['cpu_seconds'] += time.process_time() - cpu
            row['wall_seconds'] += time.perf_counter() - wall
            row['collections'] += 1
            row['collected'] += info['collected']
            row['uncollectable'] += info['uncollectable']

    if Path(report_path).exists():
        raise FileExistsError(report_path)
    if suspend:
        gc.disable()
    gc.callbacks.append(observe)
    started, cpu_started = time.perf_counter(), time.process_time()
    succeeded = False
    try:
        result = operation()
        succeeded = True
        return result
    finally:
        cpu, wall = time.process_time() - cpu_started, time.perf_counter() - started
        gc.callbacks.remove(observe)
        gc.enable() if enabled else gc.disable()
        durable_json(Path(report_path), dict(schema_version='szse-stock-gc-diagnostic-v1',
            succeeded=succeeded, suspended_during_call=suspend,
            python_executable=sys.executable,
            python_allocator_environment=os.environ.get('PYTHONMALLOC'),
            python_allocator_build=dict(zip(('pymalloc', 'mimalloc', 'gil_disabled'),
                sysconfig.get_config_vars('WITH_PYMALLOC', 'WITH_MIMALLOC', 'Py_GIL_DISABLED'))),
            enabled_before=enabled, enabled_after=gc.isenabled(),
            process_cpu_seconds=cpu, wall_seconds=wall, generations=rows,
            collection_cpu_seconds=sum(row['cpu_seconds'] for row in rows),
            timing_boundary='prepared stock consumer; includes explicit collections and callback overhead'))


@dataclass(frozen=True)
class ObservedConsumer:
    handler: object
    report_path: Path
    suspend: bool

    def __call__(self, item):
        self.handler.prepare_profile(item)
        return measured_call(lambda: self.handler(item), self.report_path, suspend=self.suspend)


def scheduler_factory(settings, *, suspend=False, **kwargs):
    from algobench.formal_raw_bank_startup import raw_bank_scheduler_factory

    scheduler = raw_bank_scheduler_factory()(settings, **kwargs)
    register = scheduler.register

    def observed_register(name, handler, *, depends_on_success_of=()):
        target = getattr(handler, 'profile_output', None)
        if target is not None:
            handler = ObservedConsumer(handler, Path(target).with_suffix('.gc.json'), suspend)
        return register(name, handler, depends_on_success_of=depends_on_success_of)

    scheduler.register = observed_register
    return scheduler


def main(argv=None):
    from functools import partial
    from run_open5m_raw_bank import main as run_stock

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--suspend-cyclic-gc', action='store_true')
    parser.add_argument('--diagnostic-stock', required=True)
    parser.add_argument('--date', required=True)
    args, rest = parser.parse_known_args(argv)
    return run_stock(['--diagnostic-stock', args.diagnostic_stock, '--date', args.date, *rest],
        scheduler_factory=partial(scheduler_factory, suspend=args.suspend_cyclic_gc))


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
