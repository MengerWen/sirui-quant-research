"""多单元共享模型执行池，沿用完整 OOF 的共同停止规则。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time

from .contracts import ContractError
from .szse344_runtime import NativePath, execution_resources, run_cohort


class CohortBudgetExpired(Exception):
    """有界运行结束；尚未共同停止的单元保持删失。"""


def run_cohort_queue(contract, jobs, *, workers=16, cohort_window=16,
                     path_factory=NativePath, dataset_cache=None, deadline=None,
                     retain_metrics=True, on_complete=None, observer=None):
    """成本测量和获批 Development 共用；回调负责各自的发布合同。

    原生初始化串行准入，推进任务共享一个执行池。每个单元仍由
    run_cohort 在全部折的同一检查点上判断停止，不跨单元比较结果。
    """
    execution_resources(1, workers)
    if not 1 <= cohort_window <= 16 or not jobs:
        raise ContractError('共同调度需要非空任务及1至16个在途单元')
    identifiers = [j['id'] for j in jobs]
    if len(set(identifiers)) != len(identifiers):
        raise ContractError('共同调度单元身份重复')
    initialization = threading.Lock()
    cancelled = threading.Event()
    results = {}

    def check_budget():
        if cancelled.is_set() or deadline is not None and time.monotonic() >= deadline:
            raise CohortBudgetExpired('共同调度的总墙钟预算结束')

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='model') as models:
        def one(job):
            started = time.monotonic()
            paths = []
            counters = []
            initializing = False

            def release_initialization():
                nonlocal initializing
                if initializing:
                    initializing = False
                    initialization.release()

            class ScheduledPath:
                def __init__(self, *args, **kwargs):
                    check_budget()
                    index = len(paths)
                    count = dict(rounds=0, round_seconds=0., completed_iteration=0)
                    counters.append(count)

                    def observe(phase, seconds):
                        if phase == 'round':
                            count['rounds'] += 1
                            count['round_seconds'] += seconds
                        if observer is not None:
                            observer(job['id'], index, phase, seconds)
                        check_budget()

                    # DatasetCache 的绑定、字段重绑和 LRU 发布为同一个临界区。
                    check_budget()
                    self.native = models.submit(path_factory, *args, observer=observe, **kwargs).result()
                    paths.append(self)
                    if len(paths) == len(job['folds'])*len(job['unit']['candidates']):
                        release_initialization()

                def advance(self, iteration):
                    check_budget()
                    value = models.submit(self.native.advance, iteration).result()
                    counters[paths.index(self)]['completed_iteration'] = iteration
                    return value

                def __getattr__(self, key):
                    return getattr(self.native, key)

            result = None
            try:
                check_budget()
                initialization.acquire()
                initializing = True
                check_budget()
                full, states = run_cohort(contract, job['unit'], job['folds'], job['block_for'],
                    manifest_hash=job['manifest_hash'], threads=1,
                    workers=min(workers, len(job['folds'])*len(job['unit']['candidates'])),
                    path_factory=ScheduledPath, subsets=job.get('subsets'), dataset_cache=dataset_cache)
                result = full if retain_metrics else {k: full[k] for k in
                    ('unit_id', 'stopped_iteration', 'stop_reason')}
                result = dict(result, status=full['status'] if retain_metrics else 'completed', censored=False)
            except CohortBudgetExpired:
                release_initialization()
                result = dict(unit_id=job['unit']['unit_id'], status='wall_limit', censored=True,
                    stopped_iteration=None, stop_reason='total_wall_limit')
                states = None
            except BaseException:
                release_initialization()
                cancelled.set()
                for path in paths:
                    if hasattr(path.native, 'close'):
                        path.native.close()
                raise
            try:
                release_initialization()
                if result is not None:
                    result.update(id=job['id'], wall_seconds=time.monotonic()-started,
                        started_monotonic=started, finished_monotonic=time.monotonic(),
                        path_progress=[dict(r) for r in counters],
                        model_rounds=sum(r['rounds'] for r in counters),
                        last_common_completed_iteration=min((r['completed_iteration'] for r in counters), default=0))
                    if len(paths) != len(job['folds'])*len(job['unit']['candidates']):
                        result['last_common_completed_iteration'] = 0
                    if on_complete is not None:
                        on_complete(job, result, states)
                    return result
            finally:
                for path in paths:
                    if hasattr(path.native, 'close'):
                        path.native.close()

        with ThreadPoolExecutor(max_workers=cohort_window, thread_name_prefix='cohort') as cohorts:
            futures = {cohorts.submit(one, job): job['id'] for job in jobs}
            for future in as_completed(futures):
                results[futures[future]] = future.result()
    return [results[key] for key in identifiers]
