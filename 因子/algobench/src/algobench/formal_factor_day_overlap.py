"""Bounded source collection independent of canonical daily signing."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import threading
import time

from snapshot.day_pipeline import DayPipeline, DayResult


class CanonicalFactorPipeline(DayPipeline):
    """Let later source days pass a long tail while signing stays canonical."""

    def __init__(self, *, max_days=2, admission=None, unsigned_backlog=2):
        super().__init__(max_days=max_days, admission=admission)
        if type(unsigned_backlog) is not int or not 0 <= unsigned_backlog <= 64:
            raise ValueError('factor unsigned backlog must fit sixty-four durable source days')
        self.unsigned_backlog = unsigned_backlog
        self.peak_unsigned_days = 0

    def map(self, items, worker):
        pending, delivering = [], []
        state = dict(exhausted=False, finished=False, error=None)
        condition = self._condition

        def wake(_=None):
            with condition:
                condition.notify_all()

        def run(item, tail):
            result = DayResult(item, time.perf_counter())
            def signal():
                tail.set()
                wake()
            try:
                result.value = worker(item, signal)
            except BaseException as error:
                result.error = error
                with condition:
                    state['error'] = state['error'] or error
                self.stop(error)
            finally:
                signal()
            return result

        def produce():
            iterator, last_tail = iter(items), None
            try:
                with ThreadPoolExecutor(max_workers=self.max_days, thread_name_prefix='factor-source') as pool:
                    while True:
                        with condition:
                            if self._stopped():
                                return
                            active = sum(not future.done() for _, future, _ in pending)
                            unsigned = len(pending) + len(delivering)
                            if (active < self.max_days
                                    and unsigned < self.max_days + self.unsigned_backlog
                                    and (last_tail is None or last_tail.is_set())):
                                try:
                                    item = next(iterator)
                                except StopIteration:
                                    state['exhausted'] = True
                                    return
                                tail = threading.Event()
                                future = pool.submit(copy_context().run, run, item, tail)
                                pending.append((item, future, tail))
                                self.dispatched.append(item)
                                self.peak_days = max(self.peak_days, active + 1)
                                self.peak_unsigned_days = max(self.peak_unsigned_days, unsigned + 1)
                                last_tail = tail
                                future.add_done_callback(wake)
                                condition.notify_all()
                                continue
                            condition.wait(.01)
            except BaseException as error:
                with condition:
                    state['error'] = state['error'] or error
                self.stop(error)
            finally:
                with condition:
                    state['finished'] = True
                    condition.notify_all()

        producer = threading.Thread(target=copy_context().run, args=(produce,), name='factor-day-dispatch')
        producer.start()
        try:
            while True:
                with condition:
                    if state['error'] is not None:
                        raise state['error']
                    if pending and pending[0][1].done():
                        entry = pending.pop(0)
                        delivering.append(entry)
                    elif state['finished'] and not pending:
                        return
                    else:
                        condition.wait(.01)
                        continue
                result = entry[1].result()
                yield result
                with condition:
                    self.delivered.append(entry[0])
                    delivering.clear()
                    condition.notify_all()
        finally:
            self.stopped.set()
            wake()
            producer.join()
            for item, future, _ in [*delivering, *pending]:
                future.cancel()
                try:
                    result = future.result()
                    status = 'computed_unsigned' if result.error is None else 'failed_unsigned'
                except BaseException:
                    status = 'cancelled_unsigned'
                self.unaccepted.append(dict(item=self.item_identity(item), status=status))
