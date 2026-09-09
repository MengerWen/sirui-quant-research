"""Inclusive wall and thread-CPU measurements for native result streams."""
from time import monotonic, thread_time


def stamp():
    return monotonic(), thread_time()


def record_since(sink, name, started, rows=0):
    sink.record_timing(name, monotonic() - started[0], thread_time() - started[1], rows)


def timed_blocks(iterator, sink, name):
    if sink is None or not hasattr(sink, 'record_timing'):
        yield from iterator
        return
    while True:
        started = stamp()
        try:
            block = next(iterator)
        except StopIteration:
            record_since(sink, name + '.native', started)
            return
        rows = len(block[0])
        record_since(sink, name + '.native', started, rows)
        started = stamp()
        try:
            yield block
        finally:
            record_since(sink, name + '.prepare_and_emit', started, rows)
