"""Optional native calendar binding for the stdlib-only trading window."""

from ctypes import CDLL, POINTER, byref, c_char_p, c_double, c_int, c_int64, c_size_t, c_void_p
from datetime import date
from functools import lru_cache
import hashlib
import os
from pathlib import Path
from weakref import finalize


_UNIX_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


class NativeCalendar:
    def __init__(self, library, calendar_path):
        library.sirui_trading_calendar_create.argtypes = (c_char_p, c_size_t)
        library.sirui_trading_calendar_create.restype = c_void_p
        library.sirui_trading_calendar_destroy.argtypes = (c_void_p,)
        library.sirui_trading_calendar_destroy.restype = None
        library.sirui_trading_window_eval.argtypes = (c_void_p, c_int64, c_double, c_int64, c_int64, POINTER(c_double))
        library.sirui_trading_window_eval.restype = c_int
        raw = calendar_path.read_bytes()
        self._calendar = library.sirui_trading_calendar_create(raw, len(raw))
        if not self._calendar:
            raise ValueError(f"cannot load trading calendar {calendar_path}")
        self._library = library
        finalize(self, library.sirui_trading_calendar_destroy, self._calendar)

    def evaluate(self, day, local_microseconds, budget, start_seconds, end_seconds):
        epoch_microseconds = (day.toordinal() - _UNIX_EPOCH_ORDINAL) * 86_400_000_000 + local_microseconds
        wait = c_double()
        status = self._library.sirui_trading_window_eval(self._calendar, epoch_microseconds, budget,
            start_seconds, end_seconds, byref(wait))
        if status < 0:
            raise ValueError('native trading calendar or timestamp is invalid')
        return status, wait.value


@lru_cache(maxsize=4)
def native_calendar(calendar_path):
    mode = os.environ.get('SIRUI_TRADING_WINDOW_ENGINE', 'auto')
    if mode == 'python':
        return None
    if mode not in ('auto', 'native'):
        raise ValueError('SIRUI_TRADING_WINDOW_ENGINE must be auto, python or native')
    workspace = Path(__file__).resolve().parents[1]
    filename = 'trading_window.dll' if os.name == 'nt' else 'libtrading_window.so'
    configured = os.environ.get('SIRUI_TRADING_WINDOW_LIBRARY')
    path = Path(configured) if configured else workspace.parent / '.local-output/native/bin' / filename
    if not path.is_file() and not configured and mode == 'auto':
        return None
    library = CDLL(str(path.resolve(strict=True)))
    library.sirui_trading_window_source.restype = c_char_p
    digest = hashlib.sha256()
    for source in (workspace / 'native/trading_window.cpp', workspace / 'native/trading_window_core.hpp',
                   workspace.parent / 'third_party/nlohmann-json/json.hpp'):
        digest.update(source.read_bytes())
    if library.sirui_trading_window_source().decode('ascii') != digest.hexdigest():
        raise ValueError('native trading window source identity differs from the installed sources')
    return NativeCalendar(library, calendar_path)
