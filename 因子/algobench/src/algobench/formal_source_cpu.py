"""Attribute consumer process CPU without confusing overlapping date intervals."""
from dataclasses import dataclass, replace
import math
import os
import time


@dataclass(frozen=True)
class SourceCpuConsumer:
    handler: object

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, 'handler'), name)

    def __call__(self, item):
        started = time.process_time()
        result = self.handler(item)
        measurement = dict(pid=os.getpid(), process_cpu_seconds=time.process_time()-started)
        payload = result.payload
        if isinstance(payload, dict):
            payload = {**payload, 'source_worker_cpu': measurement}
        elif isinstance(payload, tuple) and len(payload) == 3 and isinstance(payload[2], dict):
            payload = (*payload[:2], {**payload[2], 'source_worker_cpu': measurement})
        else:
            raise TypeError('factor source CPU measurement requires a supported consumer output')
        return replace(result, payload=payload)


def worker_cpu_summary(day, tasks):
    by_consumer, pids, lifecycle, observed, skipped = {}, set(), [], 0, 0
    for task in tasks:
        if task.status == 'skipped_no_data':
            skipped += 1
            continue
        if task.status != 'done':
            raise ValueError('worker CPU accounting requires accepted source tasks')
        payload = task.payload
        metrics = payload if isinstance(payload, dict) else payload[2]
        measured = metrics['source_worker_cpu']
        cpu = measured['process_cpu_seconds']
        if not math.isfinite(cpu) or cpu < 0 or type(measured['pid']) is not int:
            raise ValueError('worker CPU measurement is invalid')
        by_consumer[task.consumer] = by_consumer.get(task.consumer, 0.) + cpu
        pids.add(measured['pid'])
        observed += 1
        if 'worker_lifecycle' in metrics:
            lifecycle.append(metrics['worker_lifecycle'])
    return dict(schema_version='factor-source-worker-cpu-v1', date=day,
        process_cpu_seconds=sum(by_consumer.values()), by_consumer=by_consumer,
        observed_tasks=observed, skipped_no_data_tasks=skipped, worker_pids=sorted(pids),
        workers_used=len(pids), new_worker_starts=sum(row['first_stock_for_worker'] for row in lifecycle),
        first_stocks_for_date=sum(row['first_stock_for_date'] for row in lifecycle),
        allocator_reclaim_attempts=sum(row['allocator_reclaim_attempted'] for row in lifecycle),
        allocator_reclaims=sum(row['allocator_reclaimed'] for row in lifecycle),
        boundary='consumer process CPU; scheduler IPC, parent work, audit processes and comparison remain in scope residual')
