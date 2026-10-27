"""Process CPU profiles for a complete diagnostic Python process tree."""
from __future__ import annotations

import atexit
import cProfile
import itertools
import json
import os
from pathlib import Path
import threading
import time

_main_profile = None
_sequence = itertools.count()
_installed = False
_main_saved = False


class _ForkHook:
    pass


_fork_hook = _ForkHook()


def _save(profile, label):
    profile.disable()
    root = Path(os.environ['SIRUI_FACTOR_PROFILE_ROOT'])
    stem = f'{os.getpid()}-{threading.get_ident()}-{next(_sequence)}-{label}'
    profile.dump_stats(str(root / (stem + '.pstats')))
    (root / (stem + '.json')).write_text(json.dumps(dict(
        pid=os.getpid(), ppid=os.getppid(), thread_id=threading.get_ident(),
        thread_name=threading.current_thread().name, label=label,
        timer='time.process_time', profiler='cProfile', path=stem + '.pstats',
        thread_attribution='shared process CPU timer; Python 3.13+ monitoring events',
        diagnostic_only=True)), encoding='utf-8')


def _save_main():
    global _main_saved
    if not _main_saved and _main_profile is not None:
        _main_saved = True
        _save(_main_profile, 'main')


def _start_main():
    global _main_profile, _main_saved, _sequence
    if _main_profile is not None:
        _main_profile.disable()
    _main_saved = False
    _sequence = itertools.count()
    _main_profile = cProfile.Profile(timer=time.process_time)
    _main_profile.enable()


def _after_fork(unused=None):
    _start_main()
    # multiprocessing workers exit through their finalizer registry, not atexit.
    from multiprocessing.util import Finalize
    Finalize(None, _save_main, exitpriority=-100)


def install():
    global _installed
    if _installed or not os.environ.get('SIRUI_FACTOR_PROFILE_ROOT'):
        return
    _installed = True
    root = Path(os.environ['SIRUI_FACTOR_PROFILE_ROOT'])
    if not root.is_dir():
        raise ValueError('diagnostic CPU profile directory is unavailable')
    atexit.register(_save_main)
    from multiprocessing.util import register_after_fork
    # multiprocessing clears inherited finalizers before invoking these hooks.
    register_after_fork(_fork_hook, _after_fork)
    if hasattr(os, 'register_at_fork'):
        os.register_at_fork(after_in_child=_start_main)
    _start_main()
