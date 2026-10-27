"""Share one stock's native replay with its following depth consumer."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from threading import Lock
import weakref

import numpy as np


_active = ContextVar('formal_depth_replay_capture', default=None)
_saved = None
_saved_lock = Lock()


def register_depth_after_main(scheduler, consumer):
    """Use public registration order so the native main replay precedes depth."""
    register = scheduler.register

    def register_following_main(name, handler, **options):
        result = register(name, handler, **options)
        current, seen = handler, set()
        while id(current) not in seen:
            seen.add(id(current))
            if getattr(current, 'share_depth_replay', False):
                scheduler.register = register
                register('depth24', consumer)
                break
            current = getattr(current, 'handler', None)
            if current is None:
                break
        return result

    scheduler.register = register_following_main


def _owned(array):
    result = np.array(array, copy=True)
    result.setflags(write=False)
    return result


def _axes(frame):
    kind = frame.etype.map({'order': 0, 'trade': 1, 'cancel': 2})
    side = frame.side.map({'B': 1, 'S': -1}).fillna(0)
    order_type = frame.ord_type.map({'L': 0, 'M': 1, 'U': 2}).fillna(-1)
    return (kind.to_numpy(np.int8), frame.ts.to_numpy(dtype='datetime64[ns]').view(np.int64),
        side.to_numpy(np.int8), order_type.to_numpy(np.int8),
        *(frame[name].to_numpy(np.int64, copy=False) for name in
          ('channel_no', 'seq', 'qty', 'price_tick', 'order_id', 'bid_id', 'ask_id')))


@dataclass
class SharedDepthReplay:
    code: str
    options: object
    plan: object
    axes: tuple
    prestate: object
    checkpoints: object
    used: bool = False

    @property
    def retained_array_bytes(self):
        return sum(array.nbytes for array in self.axes) + sum(
            getattr(value, field.name).nbytes for value in (self.prestate, self.checkpoints)
            for field in fields(value))

    def matches(self, frame, options):
        if options != self.options or 'code' not in frame or not frame.code.eq(self.code).all():
            return False
        try:
            arrays = _axes(frame)
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        return all(np.array_equal(left, right) for left, right in zip(self.axes, arrays, strict=True))

    def plan_for(self, frame, options):
        return self.plan if self.matches(frame, options) else None

    def replay_for(self, block, options):
        if self.used or not self.matches(block.frame, options):
            return None
        self.used = True
        return self.prestate, self.checkpoints


@dataclass
class _Capture:
    owner: object
    options: object
    entry: SharedDepthReplay | None = None


@contextmanager
def capture_depth_replay(item, options):
    """Keep at most one owned replay until the identical input is consumed."""
    global _saved
    with _saved_lock:
        _saved = None
    capture = _Capture(weakref.ref(item), options.resolve(is_sse=False))
    token = _active.set(capture)
    try:
        yield capture
    except BaseException:
        capture.entry = None
        raise
    finally:
        _active.reset(token)
        if capture.entry is not None:
            def expired(reference):
                global _saved
                with _saved_lock:
                    if _saved is not None and _saved[0] is reference:
                        _saved = None
            reference = weakref.ref(item, expired)
            with _saved_lock:
                _saved = reference, capture.entry


def depth_capture_requested(windows, events, options, *, top_n, trade_lookback_ms):
    from .replay_options import OBSERVABLE_REPLAY, CUTOFF_REPLAY
    capture = _active.get()
    if (capture is None or capture.entry is not None or top_n < 2 or events.empty
            or trade_lookback_ms != 1000 or options.version not in (OBSERVABLE_REPLAY, CUTOFF_REPLAY)):
        return False
    owner = capture.owner()
    if owner is None or str(owner.code).startswith('6') or options != capture.options:
        return False
    window = windows.window_spec
    return (str(events.code.iloc[0]) == str(owner.code) and str(events.ts.iloc[0].date()) == str(owner.date)
        and window.market in ('XSHE', 'mkt_szse', 'SZSE')
        and window.evidence_start.isoformat() == '09:30:00'
        and window.evidence_end_exclusive.isoformat() == '09:35:00'
        and events.channel_no.nunique() == 1)


def remember_depth_replay(events, options, plan, prestate, checkpoints):
    capture = _active.get()
    if capture is None or capture.entry is not None:
        raise RuntimeError('shared depth replay has no active capture')
    if plan is None or options != capture.options:
        raise ValueError('shared depth replay plan or options differ')
    owned_prestate = replace(prestate, **{field.name: _owned(getattr(prestate, field.name))
        for field in fields(prestate)})
    owned_checkpoints = replace(checkpoints, **{field.name: _owned(getattr(checkpoints, field.name))
        for field in fields(checkpoints)})
    capture.entry = SharedDepthReplay(str(events.code.iloc[0]), options, plan, tuple(_owned(values) for values in _axes(events)),
        owned_prestate, owned_checkpoints)


def consume_depth_replay(item, options):
    global _saved
    with _saved_lock:
        saved, _saved = _saved, None
    if (saved is None or saved[0]() is not item or str(item.code).startswith('6')
            or saved[1].options != options.resolve(is_sse=False)):
        return None
    return saved[1]
