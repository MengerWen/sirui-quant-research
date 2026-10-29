"""Measure explicit SSE function boundaries without a Python tracing profiler."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import importlib
import json
from pathlib import Path
import threading
import time

import _bootstrap
import run_sse_public340_calibration as job


class BoundaryTimer:
    """Attribute nested calls to exclusive thread CPU, retaining inclusive totals."""

    def __init__(self):
        self.local = threading.local()

    def wrap(self, name, function):
        @wraps(function)
        def measured(*args, **kwargs):
            state = getattr(self.local, 'state', None)
            if state is None:
                return function(*args, **kwargs)
            frame = [time.thread_time(), 0.]
            state['stack'].append(frame)
            try:
                return function(*args, **kwargs)
            finally:
                elapsed = time.thread_time() - frame[0]
                state['stack'].pop()
                if state['stack']:
                    state['stack'][-1][1] += elapsed
                row = state['functions'].setdefault(name, dict(calls=0, cpu_seconds=0., exclusive_cpu_seconds=0.))
                row['calls'] += 1
                row['cpu_seconds'] += elapsed
                row['exclusive_cpu_seconds'] += elapsed - frame[1]
        return measured

    @contextmanager
    def capture(self):
        previous = getattr(self.local, 'state', None)
        if previous is not None:
            raise RuntimeError('SSE boundary captures cannot overlap in one thread')
        state = dict(stack=[], functions={})
        self.local.state = state
        try:
            yield state['functions']
        finally:
            self.local.state = previous


TARGETS = {
    'algobench.sse_public_adapter': ('build_public_input', '_numeric_public_order_facts', '_certified_source_block'),
    'algobench.sse_phase': ('reconstruct_eligible',),
    'algobench.event_prestate_accel': ('build_certified_sse_prestate',),
    'algobench.formal_lifecycle_accel': ('clean_lifecycle',),
    'algobench.sse_visible_input': ('assert_public_input', 'summarize_public_input'),
    'algobench.formal_sse_inputs': ('stock_event_stream', 'batch_stock_row_identities', 'normalized_stock_rows'),
    'algobench.sse_channel_sequence': ('build_channel_index',),
    'algobench.formal_structural_calibration': (
        'collect_structural_calibration_observations', 'f16_priority_raw_observations',
        'simple_path_bottlenecks', 'p03_depletions', 'two_sided_best_depth', 'complete_v32',
        'build_f16_priority_primitives'),
    'algobench.formal_public_marketability_calibration': ('collect_public_marketability',),
    'snapshot.events': ('build_event_stream',),
}


def install(timer):
    for module_name, names in TARGETS.items():
        module = importlib.import_module(module_name)
        for name in names:
            function = getattr(module, name)
            setattr(module, name, timer.wrap(module_name + '.' + name, function))
    # These aliases are imported by the coordinator before diagnostics are enabled.
    for name in ('collect_kernels', 'collect_structural', 'monitor_censoring'):
        setattr(job, name, timer.wrap('run_sse_public340_calibration.' + name, getattr(job, name)))


def main(argv=None):
    args = job.parse_args(argv)
    if not args.profile_daily_only:
        raise ValueError('boundary diagnosis requires exactly one timing-only date and --profile-daily-only')
    timer = BoundaryTimer()
    install(timer)

    def measured_call(kind, function, *values):
        with timer.capture() as functions:
            start = time.thread_time()
            result = function(*values)
            elapsed = time.thread_time() - start
        if kind == 'stock':
            result['boundary_cpu'] = dict(thread_cpu_seconds=elapsed, functions=functions)
        else:
            path = Path(job.STATE['function_profile_root']) / ('boundaries-' + kind + '-' + str(values[0]) + '.json')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(thread_cpu_seconds=elapsed, functions=functions)) + '\n')
        return result

    job.profile_worker_call = measured_call
    return job.main(argv)


if __name__ == '__main__':
    main()
