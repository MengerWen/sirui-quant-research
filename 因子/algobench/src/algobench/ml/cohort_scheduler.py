"""多单元共享模型执行池，沿用完整 OOF 的共同停止规则。"""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
import multiprocessing
import os
import threading
import time
from types import FunctionType, SimpleNamespace

from .contracts import ContractError
from .szse344_runtime import NativePath, execution_resources, run_cohort
from .szse344_evaluation import evaluate_excess_checkpoint as evaluate_checkpoint


_evaluation_slots = None
_worker_evaluator = evaluate_checkpoint


def _evaluation_initializer(slots, evaluator=evaluate_checkpoint):
    global _evaluation_slots, _worker_evaluator
    _evaluation_slots = slots
    _worker_evaluator = evaluator


def _evaluate_in_process(args, kwargs):
    with _evaluation_slots:
        started, cpu = time.monotonic(), time.process_time()
        result = _worker_evaluator(*args, **kwargs)
        return result, os.getpid(), time.monotonic()-started, time.process_time()-cpu


class EvaluationWorkers:
    """只传评价字段；原函数、归约顺序和停止状态留在原调用链。"""
    def __init__(self, workers, slots, event=None, evaluator=evaluate_checkpoint, observer=None):
        if not 1 <= workers <= slots <= 16:
            raise ContractError('评价进程及共享CPU槽必须在16核预算内')
        self.context = multiprocessing.get_context('spawn')
        self.slots = self.context.BoundedSemaphore(slots)
        self.multi_slot_lock = threading.Lock()
        self.pool = ProcessPoolExecutor(max_workers=workers, mp_context=self.context,
            initializer=_evaluation_initializer, initargs=(self.slots, evaluator))
        self.worker_pids = set()
        self.event = event
        self.observer = observer

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.pool.shutdown(wait=True, cancel_futures=True)

    @contextmanager
    def native_slot(self, count=1):
        acquired = 0
        try:
            # 只串行多槽请求的取得，避免多个分箱工作各拿一部分槽后互等。
            with self.multi_slot_lock if count > 1 else nullcontext():
                for _ in range(count):
                    self.slots.acquire()
                    acquired += 1
            yield
        finally:
            for _ in range(acquired):
                self.slots.release()

    def evaluate(self, candidate, scores, blocks, **kwargs):
        # 特征不参加评价，避免每个检查点复制训练矩阵。
        views = [SimpleNamespace(trade_date=b.trade_date, size=b.size,
            stock_codes=b.stock_codes, raw_return=b.raw_return,
            no_long=b.no_long, no_short=b.no_short) for b in blocks]
        for block, view in zip(blocks, views, strict=True):
            if getattr(block, 'short_return', None) is not None:
                view.short_return, view.mid_return = block.short_return, block.mid_return
            if getattr(block, 'security_flags', None) is not None:
                view.security_flags = block.security_flags
        if kwargs.get('subsets'):
            dates = {str(b.trade_date) for b in blocks}
            kwargs['subsets'] = {name: {day: members for day, members in values.items() if day in dates}
                for name, values in kwargs['subsets'].items()}
        if self.event is not None:
            self.event('evaluation_queued')
        result, pid, wall, cpu = self.pool.submit(_evaluate_in_process,
            (candidate, scores, views), kwargs).result()
        self.worker_pids.add(pid)
        if self.event is not None:
            self.event('evaluation_process', pid=pid, wall=wall, cpu=cpu,
                       candidate_id=candidate.get('candidate_id'))
            self.event('evaluation_returned')
        if getattr(self, 'observer', None) is not None:
            self.observer(candidate, blocks, result)
        return result

    def cohort_runner(self, runner=run_cohort):
        # 复用原函数代码，仅替换其评价执行位置，不改科学模块或全局函数。
        bound = FunctionType(runner.__code__,
            {**runner.__globals__, 'evaluate_checkpoint': self.evaluate},
            runner.__name__, runner.__defaults__, runner.__closure__)
        bound.__kwdefaults__ = runner.__kwdefaults__
        return bound


class CohortBudgetExpired(Exception):
    """有界运行结束；尚未共同停止的单元保持删失。"""


def run_cohort_queue(contract, jobs, *, workers=16, cohort_window=16,
                     path_factory=NativePath, dataset_cache=None, deadline=None,
                     retain_metrics=True, on_complete=None, observer=None,
                     evaluation_workers=0, event=None, evaluation_function=evaluate_checkpoint,
                     evaluation_observer=None, bin_slots=1, fold_parallel=False, runner=run_cohort,
                     admit_job=None, initialization_slots=1):
    if not 1 <= bin_slots <= workers or bin_slots != 1 and evaluation_workers == 0:
        raise ContractError('并行分箱必须使用共享CPU槽')
    concurrent = initialization_slots > 1
    if (not 1 <= initialization_slots <= cohort_window
            or concurrent and (not evaluation_workers or not getattr(dataset_cache, 'transient', False)
                               or initialization_slots + bin_slots - 1 > workers)):
        raise ContractError('并行初始化要求有界在途数、独立评价和无共享写入的分箱')
    options = dict(workers=workers, cohort_window=cohort_window, path_factory=path_factory,
        dataset_cache=dataset_cache, deadline=deadline, retain_metrics=retain_metrics,
        on_complete=on_complete, observer=observer, event=event, fold_parallel=fold_parallel,
        runner=runner, admit_job=admit_job, initialization_slots=initialization_slots)
    if evaluation_workers == 0:
        if evaluation_function is not evaluate_checkpoint or evaluation_observer is not None:
            raise ContractError('自定义评价及观察回调需要独立评价进程')
        return _run_cohort_queue(contract, jobs, **options)
    with EvaluationWorkers(evaluation_workers, workers, event=event,
                           evaluator=evaluation_function, observer=evaluation_observer) as evaluation:
        base = path_factory

        class BudgetedPath:
            def __init__(self, *args, **kwargs):
                with evaluation.native_slot(1 if concurrent else bin_slots):
                    self.native = base(*args, **kwargs)

            def advance(self, iteration):
                with evaluation.native_slot():
                    return self.native.advance(iteration)

            def advance_rounds(self, iteration):
                with evaluation.native_slot():
                    return self.native.advance_rounds(iteration)

            def __getattr__(self, name):
                return getattr(self.native, name)

        options.update(path_factory=BudgetedPath, runner=evaluation.cohort_runner(runner))
        if not concurrent:
            return _run_cohort_queue(contract, jobs, **options)
        dataset_cache.claim_binning = lambda: evaluation.native_slot(bin_slots-1)
        try:
            return _run_cohort_queue(contract, jobs, **options)
        finally:
            dataset_cache.claim_binning = nullcontext


def _run_cohort_queue(contract, jobs, *, workers=16, cohort_window=16,
                     path_factory=NativePath, dataset_cache=None, deadline=None,
                     retain_metrics=True, on_complete=None, observer=None,
                     runner=run_cohort, event=None, fold_parallel=False, admit_job=None, initialization_slots=1):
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
    initialization = threading.BoundedSemaphore(initialization_slots)
    admission = threading.Condition()
    order = {uid: i for i, uid in enumerate(identifiers)}
    next_job = 0
    cancelled = threading.Event()
    results = {}

    def emit(kind, **fields):
        if event is not None:
            event(kind, **fields)

    def check_budget():
        if cancelled.is_set():
            raise CohortBudgetExpired('共同调度已取消')
        if deadline is not None and (deadline() if callable(deadline) else time.monotonic() >= deadline):
            raise CohortBudgetExpired('共同调度的总墙钟预算结束')

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='model') as models:
        def one(job):
            nonlocal next_job
            started = time.monotonic()
            thread_cpu = time.thread_time()
            paths = []
            counters = []
            initializing = False
            emit('cohort_start', id=job['id'])

            def release_initialization():
                nonlocal initializing
                if initializing:
                    initializing = False
                    initialization.release()
                    emit('initialization_released', id=job['id'])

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
                    emit('model_initialization_queued', id=job['id'], path=index)
                    self.native = models.submit(path_factory, *args, observer=observe, **kwargs).result()
                    self.closed = False
                    paths.append(self)
                    emit('model_initialized', id=job['id'], path=index)
                    if len(paths) == len(job['folds'])*len(job['unit']['candidates']):
                        release_initialization()

                def advance(self, iteration):
                    check_budget()
                    emit('advance_queued', id=job['id'], path=paths.index(self), iteration=iteration)
                    value = models.submit(self.native.advance, iteration).result()
                    counters[paths.index(self)]['completed_iteration'] = iteration
                    emit('advance_completed', id=job['id'], path=paths.index(self), iteration=iteration)
                    return value

                def advance_rounds(self, iteration):
                    check_budget()
                    models.submit(self.native.advance_rounds, iteration).result()

                def close(self):
                    if not self.closed:
                        self.closed = True
                        if hasattr(self.native, 'close'):
                            self.native.close()

                def __getattr__(self, key):
                    return getattr(self.native, key)

            result = None
            try:
                check_budget()
                emit('initialization_wait', id=job['id'])
                if admit_job is None:
                    initialization.acquire()
                    initializing = True
                else:
                    with admission:
                        while order[job['id']] != next_job:
                            check_budget()
                            admission.wait(.5)
                        initialization.acquire()
                        initializing = True
                        next_job += 1
                        admission.notify_all()
                        check_budget()
                        if not admit_job(job):
                            release_initialization()
                            emit('cohort_skipped', id=job['id'])
                            return dict(id=job['id'], status='not_selected')
                emit('initialization_acquired', id=job['id'])
                check_budget()
                full, states = runner(contract, job['unit'], job['folds'], job['block_for'],
                    manifest_hash=job['manifest_hash'], threads=1,
                    workers=min(workers, len(job['folds'])*len(job['unit']['candidates'])),
                    path_factory=ScheduledPath, subsets=job.get('subsets'), dataset_cache=dataset_cache,
                    **({'fold_parallel': True} if fold_parallel else {}),
                    **{key: job[key] for key in ('stopping_rule', 'through', 'prefix', 'fixed_rounds', 'seed') if key in job})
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
                    path.close()
                raise
            try:
                release_initialization()
                if result is not None:
                    result.update(id=job['id'], wall_seconds=time.monotonic()-started,
                        cohort_thread_cpu_seconds=time.thread_time()-thread_cpu,
                        started_monotonic=started, finished_monotonic=time.monotonic(),
                        path_progress=[dict(r) for r in counters],
                        model_rounds=sum(r['rounds'] for r in counters),
                        last_common_completed_iteration=min((r['completed_iteration'] for r in counters), default=0))
                    if len(paths) != len(job['folds'])*len(job['unit']['candidates']):
                        result['last_common_completed_iteration'] = 0
                    if on_complete is not None:
                        on_complete(job, result, states)
                    emit('cohort_complete', id=job['id'], censored=result['censored'])
                    return result
            except BaseException:
                cancelled.set()
                raise
            finally:
                for path in paths:
                    path.close()

        with ThreadPoolExecutor(max_workers=cohort_window, thread_name_prefix='cohort') as cohorts:
            futures = {cohorts.submit(one, job): job['id'] for job in jobs}
            for future in as_completed(futures):
                results[futures[future]] = future.result()
    return [results[key] for key in identifiers]
