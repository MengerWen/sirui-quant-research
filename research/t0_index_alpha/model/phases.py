"""按串行调用边界采样，独立于模型身份和外层 guard 的全程计量。"""

import time

import pyarrow as pa
from threadpoolctl import ThreadpoolController

from scripts.run_guarded import (
    CPU_STAT_KEYS,
    _counter_delta,
    _parse_cpu_stat,
    _read_optional_stat,
)
from scripts.single_day_benchmark import discover_current_cgroup


class PhaseMeter:
    def __init__(self):
        self.scope = discover_current_cgroup()
        self.controller = ThreadpoolController()
        self.rows = []
        self.previous = None
        self.fold = None

    def mark(self, phase, **tags):
        cpu = None
        if self.scope is not None:
            cpu = _read_optional_stat(self.scope / "cpu.stat", _parse_cpu_stat)
        wall, process = time.monotonic_ns(), time.process_time_ns()
        if self.previous is not None:
            start, start_process, before = self.previous
            self.rows[-1].update(
                wall_ns=wall - start,
                process_cpu_ns=process - start_process,
                cpu_stat={key: _counter_delta(before, cpu, key) for key in CPU_STAT_KEYS},
            )
        if phase is None:
            self.previous = None
            return
        self.previous = wall, process, cpu
        pools = [
            {k: p.get(k) for k in ("prefix", "user_api", "internal_api", "num_threads")}
            for p in self.controller.info()
        ]
        self.rows.append(
            dict(
                phase=phase,
                fold=self.fold,
                pools=pools or None,
                arrow_cpu=pa.cpu_count(),
                arrow_io=pa.io_thread_count(),
                **tags,
            )
        )
