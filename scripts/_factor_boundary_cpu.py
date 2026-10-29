"""诊断专用的函数边界线程 CPU 计时，不安装逐调用 profiler。"""
from __future__ import annotations

import atexit
from functools import wraps
import inspect
import json
import os
from pathlib import Path
import sys
import threading
import time

_local = threading.local()
_rows = {}
_installed = False
_saved = False
_lock = threading.Lock()


def timed(function, name):
    def invoke(call):
        stack = getattr(_local, 'stack', None)
        if stack is None:
            stack = _local.stack = []
        frame = [time.thread_time(), 0.0]
        stack.append(frame)
        try:
            return call()
        finally:
            cpu = time.thread_time() - frame[0]
            stack.pop()
            with _lock:
                row = _rows.setdefault(name, dict(cpu_seconds=0., exclusive_cpu_seconds=0., calls=0))
                row['cpu_seconds'] += cpu
                row['exclusive_cpu_seconds'] += max(0., cpu-frame[1])
                row['calls'] += 1
            if stack:
                stack[-1][1] += cpu

    if inspect.isgeneratorfunction(function):
        @wraps(function)
        def generator(*args, **kwargs):
            iterator = function(*args, **kwargs)
            while True:
                try:
                    value = invoke(lambda: next(iterator))
                except StopIteration:
                    return
                yield value
        return generator

    @wraps(function)
    def wrapper(*args, **kwargs):
        return invoke(lambda: function(*args, **kwargs))
    return wrapper


def _save():
    global _saved
    if _saved:
        return
    _saved = True
    root = os.environ.get('SIRUI_FACTOR_BOUNDARY_CPU_ROOT')
    if root:
        Path(root, f'{os.getpid()}.json').write_text(json.dumps(dict(
            schema_version='factor-boundary-thread-cpu-v1', pid=os.getpid(),
            process_cpu_seconds=time.process_time(), diagnostic_only=True,
            timer='time.thread_time', functions=_rows)), encoding='utf-8')


def _after_fork(unused=None):
    global _rows, _local, _saved, _lock
    _rows, _local, _saved, _lock = {}, threading.local(), False, threading.Lock()
    from multiprocessing.util import Finalize
    Finalize(None, _save, exitpriority=-100)


class _ForkHook:
    pass


_hook = _ForkHook()


def install():
    global _installed
    if _installed or not os.environ.get('SIRUI_FACTOR_BOUNDARY_CPU_ROOT'):
        return
    _installed = True
    from algobench import formal_engine as engine, formal_chains as chains
    from algobench import formal_exactness as exactness, formal_contexts as contexts
    from algobench import formal_impacts as impacts
    from algobench import formal_scorers as scorers
    from snapshot.replay.szse import ReplayPlan

    targets = []
    for owner, names in (
        (engine._StockDayExecution, ('run', '_prepare_execution', '_build_artifacts',
            '_prepare_scorers', '_score_specifications', '_aggregate_scoring_matrix',
            '_reduce_outputs', '_assemble_result')),
        (engine._SharedArtifactBuild, ('_prepare_events', '_build_graph', '_capture_exactness', '_assemble_artifacts')),
        (chains, ('build_order_chains', 'build_aggressive_clusters')),
        (contexts, ('build_order_context_matrix', '_frontloaded_vectors')),
        (impacts, ('build_market_impacts',)),
        (exactness, ('frame_exactness_identities', '_hashable_series')),
        (engine, ('build_event_prestate', 'build_formal_event_replay', '_produce_pair_candidate_source')),
        (scorers, tuple(name for name, value in vars(scorers).items()
            if name.startswith('score_') and inspect.isfunction(value) and value.__module__ == scorers.__name__)),
    ):
        for name in names:
            original = getattr(owner, name)
            label = f'{original.__module__}.{original.__qualname__}'
            targets.append((owner, name, original, timed(original, label)))
    original = ReplayPlan.from_tables.__func__
    ReplayPlan.from_tables = classmethod(timed(original, 'snapshot.replay.szse.ReplayPlan.from_tables'))
    # 模块间的直接导入引用同一个 wrapper，嵌套 CPU 只计一次。
    for owner, name, original, replacement in targets:
        setattr(owner, name, replacement)
        if inspect.ismodule(owner):
            for module in tuple(sys.modules.values()):
                if module is None or not getattr(module, '__name__', '').startswith(('algobench.', 'snapshot.')):
                    continue
                for key, value in tuple(vars(module).items()):
                    if value is original:
                        setattr(module, key, replacement)
    atexit.register(_save)
    from multiprocessing.util import register_after_fork
    register_after_fork(_hook, _after_fork)
    if hasattr(os, 'register_at_fork'):
        os.register_at_fork(after_in_child=_after_fork)
