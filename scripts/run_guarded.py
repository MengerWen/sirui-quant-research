#!/usr/bin/env python3
"""Run one heavy command behind a fail-closed memory and concurrency guard."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Sequence
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lv2_snapshot_workspace/src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sirui_trading_window import (BEIJING, active_monotonic, calendar_expression,
                                  event_log_paths, now_beijing, pause_intervals,
                                  seconds_until_allowed, is_trading_day, window_bounds)
from _trading_window import timer_names, run_action, read_events, append_event


GIB = 1024**3
NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
CGROUP_ROOT = Path("/sys/fs/cgroup")
SENTINEL = Path(__file__).with_name("_guard_sentinel.py")
REPO_ROOT = Path(__file__).resolve().parents[1]
ZERO_EVENTS = {"low": 0, "high": 0, "max": 0, "oom": 0, "oom_kill": 0}
CPU_STAT_KEYS = (
    "usage_usec",
    "user_usec",
    "system_usec",
    "nr_periods",
    "nr_throttled",
    "throttled_usec",
)
IO_STAT_KEYS = ("rbytes", "wbytes", "rios", "wios", "dbytes", "dios")
PROC_IO_KEYS = ("read_bytes", "write_bytes", "syscr", "syscw")
RESOURCE_USAGE_KEYS = (
    "wall_seconds",
    "cpu_usage_seconds",
    "cpu_user_seconds",
    "cpu_system_seconds",
    "cpu_throttled_seconds",
    "average_effective_cores",
    "io_read_bytes",
    "io_write_bytes",
    "io_read_operations",
    "io_write_operations",
    "memory_peak_bytes",
    "memory_current_end_bytes",
    "swap_peak_bytes",
)
WATCHDOG_EXIT_CODE = 124
DEFAULT_WATCHDOG_TIMEOUT_SECONDS = 7200.0
DEFAULT_PROCESS_WAIT_SECONDS = 30.0
DEFAULT_PUMP_JOIN_SECONDS = 2.0
DEFAULT_SCOPE_STOP_SECONDS = 10.0
DEFAULT_SCOPE_KILL_SECONDS = 10.0
SYSTEMD_RELEASE_WAIT_SECONDS = 5.0

_ACTIVE_STOP: Callable[[], None] | None = None


class GuardError(RuntimeError):
    """A guard infrastructure failure."""


class LockBusyError(GuardError):
    """The named non-blocking lock is already held."""


class GuardSignal(BaseException):
    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


@dataclass
class GuardLock:
    handle: Any

    def close(self) -> None:
        self.handle.close()


@dataclass
class ManagedProcess:
    process: subprocess.Popen[bytes]
    threads: list[threading.Thread]
    log_handle: Any | None
    clock: Callable[[], float] = active_monotonic

    def wait(
        self,
        timeout: float | None = None,
        *,
        pump_join_timeout: float = DEFAULT_PUMP_JOIN_SECONDS,
    ) -> int:
        """Wait for the process and give inherited-pipe pumps a bounded grace."""

        deadline = None if timeout is None else self.clock() + timeout
        while True:
            try:
                returncode = self.process.wait(timeout=None if deadline is None else 0.1)
                break
            except subprocess.TimeoutExpired:
                if deadline is not None and self.clock() >= deadline:
                    raise
        deadline = self.clock() + max(0.0, pump_join_timeout)
        for thread in self.threads:
            remaining = max(0.0, deadline - self.clock())
            thread.join(timeout=remaining)
        if (
            self.log_handle is not None
            and not self.log_handle.closed
            and not any(thread.is_alive() for thread in self.threads)
        ):
            self.log_handle.close()
        return _normalise_returncode(returncode)


@dataclass
class ProgressWatchdog:
    """Track externally observable business progress for one guarded command."""

    timeout_seconds: float | None
    check_interval_seconds: float
    paths: tuple[Path, ...] = ()
    cpu_progress_min_usec: int | None = None
    clock: Callable[[], float] = active_monotonic
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _last_progress_monotonic: float = field(init=False)
    _last_progress_ts: str = field(init=False)
    _last_progress_source: str = field(init=False, default="guard_start")
    _next_path_check: float = field(init=False)
    _path_states: dict[Path, tuple[object, ...]] = field(init=False)
    _triggered: bool = field(init=False, default=False)
    _trigger_ts: str | None = field(init=False, default=None)
    _idle_seconds_at_trigger: float | None = field(init=False, default=None)
    _cpu_usage_baseline_usec: int | None = field(init=False, default=None)
    _next_cpu_check: float | None = field(init=False, default=None)
    _cpu_progress_marks: int = field(init=False, default=0)
    _last_cpu_delta_usec: int | None = field(init=False, default=None)
    _frozen: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        now = self.clock()
        self.paths = tuple(Path(path).expanduser() for path in self.paths)
        self._last_progress_monotonic = now
        self._last_progress_ts = _utc_now()
        self._next_path_check = now + self.check_interval_seconds
        self._path_states = {
            path: _watch_path_state(path)
            for path in self.paths
        }

    @property
    def enabled(self) -> bool:
        return self.timeout_seconds is not None

    def set_frozen(self, value: bool) -> None:
        if self._frozen and not value:
            self.mark("trading_window_thaw")
            self._cpu_usage_baseline_usec = None
            self._next_cpu_check = None
        self._frozen = value

    def mark(self, source: str) -> None:
        now = self.clock()
        with self._lock:
            if self._triggered:
                return
            self._last_progress_monotonic = now
            self._last_progress_ts = _utc_now()
            self._last_progress_source = str(source)

    def observe_cpu_usage(self, usage_usec: int | None) -> bool:
        """Treat opt-in cgroup CPU growth as real compute progress."""

        if (
            self._frozen
            or
            not self.enabled
            or self.cpu_progress_min_usec is None
            or usage_usec is None
        ):
            return False
        current = max(0, int(usage_usec))
        now = self.clock()
        with self._lock:
            baseline = self._cpu_usage_baseline_usec
            if baseline is None or current < baseline:
                self._cpu_usage_baseline_usec = current
                self._next_cpu_check = now + self.check_interval_seconds
                self._last_cpu_delta_usec = 0
                return False
            if self._next_cpu_check is not None and now < self._next_cpu_check:
                return False
            delta = current - baseline
            self._cpu_usage_baseline_usec = current
            self._next_cpu_check = now + self.check_interval_seconds
            self._last_cpu_delta_usec = delta
            if self._triggered or delta < self.cpu_progress_min_usec:
                return False
            self._cpu_progress_marks += 1
            self._last_progress_monotonic = now
            self._last_progress_ts = _utc_now()
            self._last_progress_source = "cgroup_cpu_usage"
            return True

    def poll(self) -> bool:
        if not self.enabled or self._frozen:
            return False
        now = self.clock()
        if now >= self._next_path_check:
            changed: list[Path] = []
            for path in self.paths:
                state = _watch_path_state(path)
                if state != self._path_states[path]:
                    changed.append(path)
                    self._path_states[path] = state
            self._next_path_check = now + self.check_interval_seconds
            if changed:
                self.mark(f"path:{changed[0]}")
                now = self.clock()
        with self._lock:
            idle_seconds = now - self._last_progress_monotonic
            if (
                not self._triggered
                and idle_seconds >= float(self.timeout_seconds)
            ):
                self._triggered = True
                self._trigger_ts = _utc_now()
                self._idle_seconds_at_trigger = idle_seconds
            return self._triggered

    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            idle_seconds = (
                self._idle_seconds_at_trigger
                if self._idle_seconds_at_trigger is not None
                else max(0.0, now - self._last_progress_monotonic)
            )
            return {
                "enabled": self.enabled,
                "timeout_seconds": self.timeout_seconds,
                "check_interval_seconds": self.check_interval_seconds,
                "paths": [str(path) for path in self.paths],
                "triggered": self._triggered,
                "termination_reason": (
                    "no_progress_watchdog" if self._triggered else None
                ),
                "last_progress_ts": self._last_progress_ts,
                "last_progress_source": self._last_progress_source,
                "trigger_ts": self._trigger_ts,
                "idle_seconds": idle_seconds,
                "cpu_progress": {
                    "enabled": self.cpu_progress_min_usec is not None,
                    "min_delta_usec": self.cpu_progress_min_usec,
                    "marks": self._cpu_progress_marks,
                    "last_observed_delta_usec": self._last_cpu_delta_usec,
                    "usage_baseline_usec": self._cpu_usage_baseline_usec,
                },
            }


def _name(value: str) -> str:
    if not NAME_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "must match [A-Za-z0-9_.-]{1,64}"
        )
    return value


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", type=_name, required=True)
    parser.add_argument("--memory-max", required=True)
    parser.add_argument("--memory-high")
    parser.add_argument("--memory-swap-max", default="0")
    parser.add_argument("--cpu-quota")
    parser.add_argument("--manifest-out", type=Path, required=True,
                        help="write the sole JSON receipt at this exact path")
    parser.add_argument("--manifest-pointer", action="store_true",
                        help="explicit legacy contract: write a receipt under the output root and a text pointer")
    parser.add_argument("--repo-root", type=Path, default=None,
                        help="checkout whose Git identity is recorded (default: this script's repository)")
    parser.add_argument("--poll-interval", type=_positive_float, default=0.5)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--lock-name", type=_name, default="heavy_task")
    parser.add_argument("--allow-fallback", action="store_true")
    parser.add_argument("--fallback-kill-gib", type=_positive_float, default=90.0)
    parser.add_argument("--trading-window", choices=("freeze", "off"), default="freeze")
    parser.add_argument("--trading-test-window", nargs=2, type=datetime.fromisoformat,
                        metavar=("FREEZE_ISO", "THAW_ISO"), help="test-only aware timestamps")
    parser.add_argument("--trading-test-drain-seconds", type=float, default=2.0)
    parser.add_argument("--trading-test-skip-timer", choices=("freeze", "thaw"),
                        action="append", default=[], help="test-only skipped timer actions")
    parser.add_argument("--trading-test-pause-grace-seconds", type=_positive_float,
                        help="test-only shortened unclosed-pause grace")
    parser.add_argument(
        "--watchdog-timeout",
        type=_positive_float,
        default=DEFAULT_WATCHDOG_TIMEOUT_SECONDS,
    )
    parser.add_argument(
        "--watchdog-check-interval",
        type=_positive_float,
        default=60.0,
    )
    parser.add_argument(
        "--watchdog-path",
        action="append",
        type=Path,
        default=[],
        help="file or directory whose metadata growth counts as progress",
    )
    parser.add_argument(
        "--watchdog-cpu-progress",
        action="store_true",
        help=(
            "count sustained cgroup CPU usage as progress for long-running "
            "CPU-bound tasks"
        ),
    )
    parser.add_argument(
        "--watchdog-cpu-min-delta-seconds",
        type=_positive_float,
        default=1.0,
        help="CPU seconds required before the watchdog records CPU progress",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def _validate_watchdog_args(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if args.watchdog_path and args.watchdog_timeout is None:
        parser.error("--watchdog-path requires --watchdog-timeout")
    if (
        args.watchdog_timeout is not None
        and args.watchdog_check_interval > args.watchdog_timeout
    ):
        parser.error(
            "--watchdog-check-interval may not exceed --watchdog-timeout"
        )


def _parse_size(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]*)([KMGT]?)", value.strip(), re.IGNORECASE)
    if match is None:
        raise ValueError("memory size must be a positive integer with K/M/G/T suffix")
    multiplier = {
        "": 1,
        "K": 1024,
        "M": 1024**2,
        "G": GIB,
        "T": 1024**4,
    }[match.group(2).upper()]
    return int(match.group(1)) * multiplier


def _normalise_returncode(returncode: int) -> int:
    return 128 + abs(returncode) if returncode < 0 else returncode


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def _read_limit(path: Path) -> int | None:
    value = _read_text(path)
    return None if value == "max" else int(value)


def _read_int(path: Path) -> int:
    return int(_read_text(path))


def _read_cpu_usage_usec(scope: Path) -> int | None:
    try:
        rows = (scope / "cpu.stat").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for row in rows:
        key, separator, value = row.partition(" ")
        if key == "usage_usec" and separator:
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def _parse_cpu_stat(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ValueError(f"invalid cpu.stat row: {raw_line!r}")
        key, raw_value = parts
        if key in CPU_STAT_KEYS:
            values[key] = int(raw_value)
    return values


def _parse_io_stat(text: str) -> dict[str, int]:
    totals = {key: 0 for key in IO_STAT_KEYS}
    for raw_line in text.splitlines():
        parts = raw_line.strip().split()
        if not parts:
            continue
        if ":" not in parts[0]:
            raise ValueError(f"invalid io.stat device row: {raw_line!r}")
        for token in parts[1:]:
            key, separator, raw_value = token.partition("=")
            if not separator:
                raise ValueError(f"invalid io.stat counter: {token!r}")
            if key in totals:
                totals[key] += int(raw_value)
    return totals


def _read_optional_stat(
    path: Path,
    parser: Callable[[str], dict[str, int]],
) -> dict[str, int] | None:
    try:
        return parser(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_cgroup_resource_snapshot(
    scope: Path,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    return {
        "monotonic": float(clock()),
        "cpu": _read_optional_stat(scope / "cpu.stat", _parse_cpu_stat),
        "io": _read_optional_stat(scope / "io.stat", _parse_io_stat),
        "memory_peak_bytes": _read_optional_int(scope / "memory.peak"),
        "memory_current_bytes": _read_optional_int(scope / "memory.current"),
        "swap_peak_bytes": _read_optional_int(scope / "memory.swap.peak"),
    }


def _counter_delta(
    start: dict[str, int] | None,
    end: dict[str, int] | None,
    key: str,
) -> int | None:
    if start is None or end is None or key not in start or key not in end:
        return None
    delta = int(end[key]) - int(start[key])
    return delta if delta >= 0 else None


def _resource_usage_delta(
    start: dict[str, Any],
    end: dict[str, Any],
) -> dict[str, Any]:
    wall_seconds = max(
        0.0,
        float(end["monotonic"]) - float(start["monotonic"]),
    )
    cpu = {
        key: _counter_delta(start.get("cpu"), end.get("cpu"), key)
        for key in CPU_STAT_KEYS
    }
    io = {
        key: _counter_delta(start.get("io"), end.get("io"), key)
        for key in IO_STAT_KEYS
    }

    def seconds(key: str) -> float | None:
        value = cpu[key]
        return None if value is None else value / 1_000_000.0

    cpu_usage_seconds = seconds("usage_usec")
    return {
        "wall_seconds": wall_seconds,
        "cpu_usage_seconds": cpu_usage_seconds,
        "cpu_user_seconds": seconds("user_usec"),
        "cpu_system_seconds": seconds("system_usec"),
        "cpu_throttled_seconds": seconds("throttled_usec"),
        "average_effective_cores": (
            cpu_usage_seconds / wall_seconds
            if cpu_usage_seconds is not None and wall_seconds > 0
            else None
        ),
        "io_read_bytes": io["rbytes"],
        "io_write_bytes": io["wbytes"],
        "io_read_operations": io["rios"],
        "io_write_operations": io["wios"],
        "memory_peak_bytes": end.get("memory_peak_bytes"),
        "memory_current_end_bytes": end.get("memory_current_bytes"),
        "swap_peak_bytes": end.get("swap_peak_bytes"),
    }


def _unavailable_resource_usage(
    *,
    wall_seconds: float | None = None,
    memory_peak_bytes: int | None = None,
    memory_current_end_bytes: int | None = None,
) -> dict[str, Any]:
    result = {key: None for key in RESOURCE_USAGE_KEYS}
    result.update(
        {
            "wall_seconds": wall_seconds,
            "memory_peak_bytes": memory_peak_bytes,
            "memory_current_end_bytes": memory_current_end_bytes,
        }
    )
    return result


def _parse_proc_io(text: str) -> dict[str, int]:
    values = {key: 0 for key in PROC_IO_KEYS}
    for raw_line in text.splitlines():
        key, separator, raw_value = raw_line.partition(":")
        if separator and key in values:
            values[key] = max(0, int(raw_value.strip()))
    return values


def _proc_start_time(pid: int) -> int | None:
    try:
        text = (Path("/proc") / str(pid) / "stat").read_text(
            encoding="utf-8"
        )
        closing = text.rfind(")")
        if closing < 0:
            return None
        fields_from_state = text[closing + 2 :].split()
        return int(fields_from_state[19])
    except (OSError, ValueError, IndexError):
        return None


def _read_scope_proc_io(
    scope: Path,
) -> dict[tuple[int, int], dict[str, int]]:
    try:
        pids = {
            int(value)
            for value in (scope / "cgroup.procs").read_text(
                encoding="utf-8"
            ).split()
        }
    except (OSError, ValueError):
        return {}
    samples: dict[tuple[int, int], dict[str, int]] = {}
    for pid in pids:
        start_time = _proc_start_time(pid)
        if start_time is None:
            continue
        try:
            values = _parse_proc_io(
                (Path("/proc") / str(pid) / "io").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, ValueError):
            continue
        samples[(pid, start_time)] = values
    return samples


@dataclass
class _ProcIoAccumulator:
    """Accumulate monotonic /proc I/O counters across process lifetimes."""

    _baseline: dict[tuple[int, int], dict[str, int]] = field(
        default_factory=dict
    )
    _maximum: dict[tuple[int, int], dict[str, int]] = field(
        default_factory=dict
    )

    def observe(
        self,
        samples: dict[tuple[int, int], dict[str, int]],
        *,
        establish_baseline: bool = False,
    ) -> None:
        for identity, raw_values in samples.items():
            values = {
                key: max(0, int(raw_values.get(key, 0)))
                for key in PROC_IO_KEYS
            }
            if identity not in self._baseline:
                self._baseline[identity] = (
                    dict(values)
                    if establish_baseline
                    else {key: 0 for key in PROC_IO_KEYS}
                )
                self._maximum[identity] = dict(values)
                continue
            maximum = self._maximum[identity]
            for key in PROC_IO_KEYS:
                maximum[key] = max(maximum[key], values[key])

    def totals(self) -> dict[str, int]:
        totals = {key: 0 for key in PROC_IO_KEYS}
        for identity, maximum in self._maximum.items():
            baseline = self._baseline[identity]
            for key in PROC_IO_KEYS:
                totals[key] += max(0, maximum[key] - baseline[key])
        return totals


def _complete_resource_usage(
    usage: dict[str, Any],
    *,
    proc_io: dict[str, int] | None,
    root_cpu_throttled_usec_delta: int | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    completed = dict(usage)
    evidence: dict[str, dict[str, Any]] = {}
    for key in RESOURCE_USAGE_KEYS:
        if completed.get(key) is not None:
            evidence[key] = {
                "status": "observed",
                "source": (
                    "guard_monotonic_clock"
                    if key == "wall_seconds"
                    else "cgroup_v2"
                ),
            }
        else:
            evidence[key] = {
                "status": "unavailable",
                "source": None,
            }

    proc_mapping = {
        "io_read_bytes": "read_bytes",
        "io_write_bytes": "write_bytes",
        "io_read_operations": "syscr",
        "io_write_operations": "syscw",
    }
    if proc_io is not None:
        for output_key, proc_key in proc_mapping.items():
            if completed.get(output_key) is None:
                completed[output_key] = max(0, int(proc_io.get(proc_key, 0)))
                evidence[output_key] = {
                    "status": "observed",
                    "source": "procfs_cgroup_processes",
                }

    if (
        completed.get("cpu_throttled_seconds") is None
        and root_cpu_throttled_usec_delta is not None
    ):
        completed["cpu_throttled_seconds"] = (
            max(0, int(root_cpu_throttled_usec_delta)) / 1_000_000.0
        )
        evidence["cpu_throttled_seconds"] = {
            "status": "observed_upper_bound",
            "source": "cgroup_v2_root_cpu.stat",
            "alternative": "root_cgroup_upper_bound",
        }
    elif completed.get("cpu_throttled_seconds") is None:
        evidence["cpu_throttled_seconds"] = {
            "status": "platform_counter_unavailable",
            "source": None,
            "alternative": "no_scope_or_root_cgroup_counter",
        }
    return completed, evidence


def _watch_path_state(path: Path) -> tuple[object, ...]:
    """Return a content-free recursive metadata fingerprint."""

    try:
        root = path.stat(follow_symlinks=False)
    except OSError:
        return ("missing",)
    if not path.is_dir():
        return (
            "file",
            int(root.st_size),
            int(root.st_mtime_ns),
            int(getattr(root, "st_ino", 0)),
        )

    file_count = 0
    total_size = 0
    mtime_sum = int(root.st_mtime_ns)
    newest_mtime = int(root.st_mtime_ns)
    inode_sum = int(getattr(root, "st_ino", 0))
    for directory, _subdirectories, filenames in os.walk(
        path,
        followlinks=False,
    ):
        base = Path(directory)
        for filename in filenames:
            try:
                current = (base / filename).stat(follow_symlinks=False)
            except OSError:
                continue
            file_count += 1
            total_size += int(current.st_size)
            mtime_sum += int(current.st_mtime_ns)
            newest_mtime = max(newest_mtime, int(current.st_mtime_ns))
            inode_sum += int(getattr(current, "st_ino", 0))
    return (
        "directory",
        file_count,
        total_size,
        mtime_sum,
        newest_mtime,
        inode_sum,
    )


def _read_events(
    cgroup: Path,
    *,
    local: bool = False,
) -> dict[str, int]:
    path = cgroup / ("memory.events.local" if local else "memory.events")
    if not path.is_file():
        raise GuardError(f"missing cgroup events file: {path}")
    values = dict(ZERO_EVENTS)
    for line in _read_text(path).splitlines():
        key, raw = line.split()
        values[key] = int(raw)
    return values


def _event_delta(
    start: dict[str, int],
    end: dict[str, int],
) -> dict[str, int]:
    return {
        key: int(end.get(key, 0)) - int(start.get(key, 0))
        for key in sorted(set(start) | set(end) | set(ZERO_EVENTS))
    }


def _scope_resource_termination_reason(
    start: dict[str, int],
    current: dict[str, int],
) -> str | None:
    delta = _event_delta(start, current)
    if int(delta.get("oom_kill", 0)) > 0 or int(delta.get("oom", 0)) > 0:
        return "cgroup_oom"
    if int(delta.get("max", 0)) > 0:
        return "memory_max_guard_cleanup"
    return None


def _discover_parent_slice() -> Path:
    cgroup_file = Path("/proc/self/cgroup")
    if not cgroup_file.is_file():
        raise GuardError("/proc/self/cgroup is unavailable")
    unified_path: str | None = None
    for line in _read_text(cgroup_file).splitlines():
        hierarchy, controllers, path = line.split(":", 2)
        if hierarchy == "0" and controllers == "":
            unified_path = path
            break
    if unified_path is None:
        raise GuardError("cgroup v2 unified hierarchy is required")
    parts = [part for part in Path(unified_path).parts if part not in ("/", "\\")]
    for index, part in enumerate(parts):
        if re.fullmatch(r"user-[0-9]+\.slice", part):
            parent = CGROUP_ROOT.joinpath(*parts[: index + 1])
            if parent.is_dir():
                return parent
            break
    raise GuardError("cannot resolve the current user slice cgroup")


def _preflight_parent(parent: Path, memory_max_bytes: int) -> dict[str, Any]:
    high = _read_limit(parent / "memory.high")
    maximum = _read_limit(parent / "memory.max")
    finite = [value for value in (high, maximum) if value is not None]
    if not finite:
        raise GuardError("user slice memory.high and memory.max are both unlimited")
    effective = min(finite)
    if memory_max_bytes < GIB:
        if memory_max_bytes > effective:
            raise GuardError("small test quota exceeds the user slice limit")
    elif memory_max_bytes > effective - 20 * GIB:
        raise GuardError(
            "memory-max must be at least 20 GiB below the effective user slice limit"
        )
    return {
        "path": str(parent),
        "high": "max" if high is None else high,
        "max": "max" if maximum is None else maximum,
        "current": _read_int(parent / "memory.current"),
    }


def _probe_systemd() -> bool:
    try:
        completed = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--scope",
                "-p",
                "MemoryMax=infinity",
                "-p",
                "MemorySwapMax=0",
                "-p",
                "OOMPolicy=continue",
                "--",
                "/bin/true",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def _acquire_lock(path: Path) -> GuardLock:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise LockBusyError(f"guard lock is busy: {path}") from exc
    return GuardLock(handle)


def _server_lock_paths(home: Path, runtime: Path, name: str) -> list[Path]:
    """One account-local heavy slot, with a bridge to old Python/native guards."""
    legacy = home / "hdd-store/scratch/sirui/locks"
    paths = [runtime / "sirui-locks/heavy_task.lock", legacy / "heavy_task.lock"]
    if name != "heavy_task":
        paths.append(legacy / f"{name}.lock")
    return paths


def _server_home() -> Path | None:
    if sys.platform != "linux":
        return None
    import pwd
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return home if home in (Path("/home/wenjie"), Path("/home/wangly")) else None


def _guard_lock_paths(scratch: Path, name: str) -> list[Path]:
    home = _server_home()
    if home is None:
        return [scratch / "locks" / f"{name}.lock"]
    # Ignore task-local XDG/SCRATCH overrides for the account-wide mutex.
    runtime = Path(f"/run/user/{os.getuid()}")
    info = runtime.stat()
    if not runtime.is_dir() or runtime.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise GuardError(f"unsafe account runtime directory: {runtime}")
    local = runtime / "sirui-locks"
    local.mkdir(mode=0o700, exist_ok=True)
    info = local.stat()
    if not local.is_dir() or local.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise GuardError(f"unsafe account lock directory: {local}")
    paths = _server_lock_paths(home, runtime, name)
    # For a caller carrying an old explicit scratch setting, also hold that
    # legacy lock through execution. Never replace the canonical account lock.
    legacy_override = scratch / "locks" / f"{name}.lock"
    if legacy_override not in paths:
        paths.append(legacy_override)
    return paths


def _acquire_guard_locks(paths: Sequence[Path]) -> list[GuardLock]:
    locks = []
    try:
        for path in paths:
            locks.append(_acquire_lock(path))
        return locks
    except BaseException:
        for lock in reversed(locks):
            lock.close()
        raise


def _pump(
    source: Any,
    target: Any,
    log_handle: Any,
    log_lock: threading.Lock,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    read_chunk = getattr(source, "read1", source.read)
    while True:
        chunk = read_chunk(64 * 1024)
        if not chunk:
            break
        target.write(chunk)
        target.flush()
        with log_lock:
            log_handle.write(chunk)
            log_handle.flush()
        if on_progress is not None:
            on_progress("guard_log")


def _spawn(
    argv: list[str],
    *,
    log_path: Path | None,
    start_new_session: bool = False,
    on_progress: Callable[[str], None] | None = None,
    env: dict[str, str] | None = None,
) -> ManagedProcess:
    if log_path is None:
        process = subprocess.Popen(argv, start_new_session=start_new_session, env=env)
        return ManagedProcess(process=process, threads=[], log_handle=None)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("xb")
    process = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=start_new_session,
        env=env,
    )
    if process.stdout is None or process.stderr is None:
        raise GuardError("failed to capture guarded process output")
    output = getattr(sys.stdout, "buffer", sys.stdout)
    error = getattr(sys.stderr, "buffer", sys.stderr)
    log_lock = threading.Lock()
    threads = [
        threading.Thread(
            target=_pump,
            args=(
                process.stdout,
                output,
                log_handle,
                log_lock,
                on_progress,
            ),
            daemon=True,
        ),
        threading.Thread(
            target=_pump,
            args=(
                process.stderr,
                error,
                log_handle,
                log_lock,
                on_progress,
            ),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    return ManagedProcess(process=process, threads=threads, log_handle=log_handle)


def _scope_cgroup(unit: str, process: subprocess.Popen[bytes]) -> Path:
    deadline = active_monotonic() + 10.0
    while active_monotonic() < deadline:
        completed = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                unit,
                "--property=ControlGroup",
                "--value",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        control_group = completed.stdout.strip()
        if completed.returncode == 0 and control_group:
            path = CGROUP_ROOT / control_group.lstrip("/")
            if path.is_dir():
                return path
        if process.poll() is not None:
            raise GuardError("systemd-run exited before the scope cgroup was discovered")
        time.sleep(0.05)
    raise GuardError(f"timed out locating cgroup for {unit}")


def _systemctl_stop(unit: str) -> None:
    try:
        subprocess.run(
            ["systemctl", "--user", "stop", unit],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _scope_is_empty(scope: Path) -> bool:
    procs = scope / "cgroup.procs"
    try:
        return not procs.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _wait_scope_empty(
    scope: Path,
    *,
    timeout: float,
    poll_interval: float,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if _scope_is_empty(scope):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(max(0.001, poll_interval), 0.1))


def _kill_scope(unit: str, scope: Path) -> None:
    cgroup_kill = scope / "cgroup.kill"
    try:
        cgroup_kill.write_text("1\n", encoding="utf-8")
        return
    except OSError:
        pass
    try:
        subprocess.run(
            [
                "systemctl",
                "--user",
                "kill",
                "--kill-whom=all",
                "--signal=KILL",
                unit,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _cleanup_scope(
    unit: str,
    scope: Path,
    *,
    stop_timeout: float = DEFAULT_SCOPE_STOP_SECONDS,
    kill_timeout: float = DEFAULT_SCOPE_KILL_SECONDS,
    poll_interval: float = 0.1,
) -> dict[str, Any]:
    started = time.monotonic()
    was_frozen = _is_scope_frozen(scope)
    if was_frozen:
        _kill_scope(unit, scope)
    _systemctl_stop(unit)
    empty = _wait_scope_empty(
        scope,
        timeout=stop_timeout,
        poll_interval=poll_interval,
    )
    escalated = was_frozen or not empty
    if not empty:
        _kill_scope(unit, scope)
        empty = _wait_scope_empty(
            scope,
            timeout=kill_timeout,
            poll_interval=poll_interval,
        )
    return {
        "scope_cleanup_by_guard": True,
        "scope_kill_escalated": escalated,
        "scope_empty_after_cleanup": empty,
        "cleanup_elapsed_seconds": time.monotonic() - started,
    }


def _reset_failed(unit: str) -> None:
    try:
        state = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                unit,
                "--property=ActiveState",
                "--value",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if state.stdout.strip() == "failed":
        try:
            subprocess.run(
                ["systemctl", "--user", "reset-failed", unit],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def _read_optional_int(path: Path) -> int | None:
    try:
        return _read_int(path)
    except (OSError, ValueError):
        return None


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".atomic-{uuid.uuid4().hex[:12]}.tmp"
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _wait_managed_bounded(
    managed: ManagedProcess,
    *,
    timeout: float = DEFAULT_PROCESS_WAIT_SECONDS,
) -> tuple[int | None, str | None]:
    try:
        return (
            managed.wait(
                timeout=timeout,
                pump_join_timeout=DEFAULT_PUMP_JOIN_SECONDS,
            ),
            None,
        )
    except subprocess.TimeoutExpired:
        error = f"systemd-run did not exit within {timeout:.1f}s"
        try:
            managed.process.kill()
        except OSError:
            pass
        try:
            returncode = managed.wait(
                timeout=2.0,
                pump_join_timeout=DEFAULT_PUMP_JOIN_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return None, f"{error}; client SIGKILL wait also timed out"
        return returncode, error


def _scope_snapshot(
    scope: Path,
    parent: Path,
    *,
    resource_start: dict[str, Any],
    scope_events_start: dict[str, int],
    parent_events_start: dict[str, int],
    scope_sampled_peak: int,
    parent_sampled_peak: int,
    proc_io: dict[str, int],
    root_cpu_start: dict[str, int] | None,
) -> dict[str, Any]:
    resource_end = _read_cgroup_resource_snapshot(scope)
    scope_memory_peak = _read_optional_int(scope / "memory.peak")
    peak_source = "memory.peak"
    if scope_memory_peak is None:
        scope_memory_peak = scope_sampled_peak
        peak_source = "sampled"
    resource_usage = _resource_usage_delta(resource_start, resource_end)
    resource_usage["memory_peak_bytes"] = scope_memory_peak
    root_cpu_end = _read_optional_stat(
        CGROUP_ROOT / "cpu.stat",
        _parse_cpu_stat,
    )
    resource_usage, resource_evidence = _complete_resource_usage(
        resource_usage,
        proc_io=proc_io,
        root_cpu_throttled_usec_delta=_counter_delta(
            root_cpu_start,
            root_cpu_end,
            "throttled_usec",
        ),
    )
    scope_events_end = _read_events(scope)
    parent_events_end = _read_events(parent, local=True)
    parent_current = _read_optional_int(parent / "memory.current")
    if parent_current is not None:
        parent_sampled_peak = max(parent_sampled_peak, parent_current)
    return {
        "scope_memory_peak_bytes": scope_memory_peak,
        "peak_source": peak_source,
        "resource_usage": resource_usage,
        "resource_evidence": resource_evidence,
        "scope_events_end": scope_events_end,
        "parent_events_end": parent_events_end,
        "parent_sampled_peak": parent_sampled_peak,
        "psi_end": _read_psi(),
        "scope": {
            "events_source": "memory.events",
            "events_start": scope_events_start,
            "events_end": scope_events_end,
            "events_delta": _event_delta(
                scope_events_start,
                scope_events_end,
            ),
        },
        "parent_events_delta": _event_delta(
            parent_events_start,
            parent_events_end,
        ),
    }


def _is_scope_frozen(scope: Path) -> bool:
    try:
        return "frozen 1" in (scope / "cgroup.events").read_text().splitlines()
    except FileNotFoundError:
        return False


def _trading_remaining(args, moment=None):
    if getattr(args, "trading_window", "off") != "freeze":
        return 0.0
    moment = moment or now_beijing()
    override = getattr(args, "trading_test_window", None)
    if override:
        start, end = override
        return (end-moment).total_seconds() if start <= moment < end else 0.0
    return seconds_until_allowed(moment)


def _wait_trading_start(args, *, now=now_beijing, sleep=time.sleep):
    began = now()
    announced = False
    try:
        while (remaining := _trading_remaining(args, now())) > 0:
            if not announced:
                print(f"guard waiting for trading window to end ({remaining:.0f}s)", file=sys.stderr, flush=True)
                announced = True
            sleep(min(remaining, 30.0))
    finally:
        args._trading_start_wait_seconds = getattr(args, "_trading_start_wait_seconds", 0.0) + max(0.0, (now()-began).total_seconds())


def _stop_trading_timers(unit):
    for suffix in (".timer", ".service"):
        try:
            subprocess.run(["systemctl", "--user", "stop", *(name+suffix for name in timer_names(unit))],
                           capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    _systemctl_stop(f"trading-immediate-{unit.removesuffix('.scope')}.service")


def _trading_journal_path(unit, runtime_root):
    if os.name == "posix" and not os.environ.get("SIRUI_GUARD_RUNTIME_ROOT"):
        base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "sirui-trading-events"
    else:
        base = runtime_root / "trading-events"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{unit}.jsonl"


def _schedule_trading_timers(args, unit, log):
    override = getattr(args, "trading_test_window", None)
    helper = Path(__file__).with_name("_trading_window.py")
    interpreter = _trading_helper_python(args)
    for index, (action, name) in enumerate(zip(("freeze", "thaw"), timer_names(unit))):
        if action in getattr(args, "trading_test_skip_timer", ()):
            continue
        calendar = (override[index].astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S") + " Asia/Shanghai"
                    if override else calendar_expression(action))
        test = ([] if not override else ["--test-planned-at", override[index].isoformat(),
                                        "--test-drain-seconds", str(args.trading_test_drain_seconds),
                                        "--test-planned-thaw-at", override[1].isoformat()])
        if getattr(args, "trading_test_pause_grace_seconds", None) is not None:
            test += ["--test-pause-grace-seconds", str(args.trading_test_pause_grace_seconds)]
        argv = ["systemd-run", "--user", "--collect", f"--unit={name}", f"--on-calendar={calendar}",
                "--timer-property=AccuracySec=1s", "--timer-property=RandomizedDelaySec=0",
                "--", interpreter, "-I", str(helper), action, "--unit", unit, "--log", str(log), *test]
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)
        if completed.returncode != 0:
            raise GuardError(f"cannot schedule {name}: {completed.stderr.strip()}")
    if not override and _trading_remaining(args) > 0:
        # Scope creation can straddle the boundary after the pre-launch wait.
        completed = subprocess.run(["systemd-run", "--user", "--collect",
                                   f"--unit=trading-immediate-{unit.removesuffix('.scope')}",
                                   "--", interpreter, "-I", str(helper), "freeze", "--unit", unit,
                                   "--log", str(log)], capture_output=True, text=True, timeout=15)
        if completed.returncode != 0:
            raise GuardError("cannot freeze a scope created at the window boundary")


def _trading_helper_python(args):
    candidate = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    args._trading_helper_python = str(candidate)
    if "hdd-store" in candidate.parts or not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise GuardError(f"trading helper base interpreter must be available outside hdd-store: {candidate}")
    return str(candidate)


def _trading_state(events, day):
    state = {"started": False, "requested": False, "open": False, "ended": False}
    cycle_day = None
    for event in events:
        try:
            event_day = datetime.fromtimestamp(float(event["epoch"]), BEIJING).date()
            if day is not None and event_day != day:
                continue
            kind = event["event"]
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if day is None and kind in {"freeze_started", "freeze_requested", "frozen"} and event_day != cycle_day:
            state.update(started=False, requested=False, open=False, ended=False)
            cycle_day = event_day
        if kind == "freeze_started":
            state["started"] = True
        elif kind in {"freeze_requested", "frozen"}:
            state["requested"] = True
            if not state["ended"]:
                state["open"] = True
        elif kind in {"thaw", "thaw_observed", "freeze_cancelled", "scope_missing"} and state["open"]:
            state["ended"], state["open"] = True, False
    return state


class TradingBackup:
    """Keep scope control responsive while the shared helper drains or freezes."""
    def __init__(self, args, unit, scope, log, *, now=now_beijing, action=run_action,
                 launch=None):
        self.args, self.unit, self.scope, self.log = args, unit, scope, log
        self.now, self.action = now, action
        self.launch = launch or self._thread
        self.workers = {}
        self.armed = False
        self.next_retry = {}
        self.closed = False
        self.status = {"attempts": [], "errors": [], "checkpoints": None,
                       "retry_seconds": 2 if args.trading_test_window else 30,
                       "check_failures": 0, "last_check_error": None}
        args._trading_backup = self.status

    @staticmethod
    def _thread(callback):
        worker = threading.Thread(target=callback, name="trading-window-backup", daemon=True)
        worker.start()
        return worker

    def checkpoints(self, moment):
        start, end = self.args.trading_test_window or window_bounds(moment)
        test = bool(self.args.trading_test_window)
        return start, end, start + timedelta(seconds=2 if test else 120), start + timedelta(seconds=4 if test else 420), end + timedelta(seconds=2 if test else 60)

    def tick(self):
        """Run one control check; its own I/O failures must not abort the guarded command."""
        if self.closed:
            return
        try:
            self._tick()
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self.status["check_failures"] += 1
            if error != self.status["last_check_error"]:
                print(f"TRADING CONTROL CHECK FAILED: {error}; guard continues", file=sys.stderr, flush=True)
            self.status["last_check_error"] = error

    def _tick(self):
        moment = self.now().astimezone(BEIJING)
        start, end, missing, stalled, thaw = self.checkpoints(moment)
        self.status["checkpoints"] = {"missing_started": missing.isoformat(),
                                      "missing_requested": stalled.isoformat(), "thaw": thaw.isoformat()}
        events = read_events(self.log)
        state = _trading_state(events, moment.date())
        try:
            requested = (self.scope / "cgroup.freeze").read_text().strip() == "1"
        except FileNotFoundError:
            return
        if _trading_state(events, None)["open"] and not requested:
            append_event(self.log, {"event": "thaw_observed", "source": "guard", "unit": self.unit,
                                   "epoch": moment.timestamp(), "actual_at": moment.isoformat(),
                                   "test_override": bool(self.args.trading_test_window)})
            state["open"], state["ended"] = False, True
        if not self.args.trading_test_window and not is_trading_day(moment.date()):
            return
        if moment >= thaw and state["open"] and requested and self._eligible("thaw", moment):
            self._launch("thaw", moment, "scheduled thaw did not complete")
        elif start <= moment < end and not state["ended"] and not _is_scope_frozen(self.scope) and self._eligible("freeze", moment):
            if self.armed or (moment >= missing and not state["started"]) or (moment >= stalled and not state["requested"]):
                self.armed = True
                self._launch("freeze", moment, "freeze helper missing or stalled")

    def _eligible(self, action, moment):
        worker = self.workers.get(action)
        return not (worker and worker.is_alive()) and moment >= self.next_retry.get(action, moment)

    def _launch(self, action, moment, reason):
        self.next_retry[action] = moment + timedelta(seconds=self.status["retry_seconds"])
        attempt = {"action": action, "at": moment.isoformat(), "reason": reason, "status": "running"}
        self.status["attempts"].append(attempt)
        print(f"TRADING BACKUP {action}: {reason}", file=sys.stderr, flush=True)
        append_event(self.log, {"event": "guard_backup_attempt", "action": action,
                               "unit": self.unit, "source": "guard_backup", "epoch": moment.timestamp(),
                               "test_override": bool(self.args.trading_test_window), **attempt})
        def execute():
            try:
                override = self.args.trading_test_window
                self.action(action, self.unit, self.log, now=self.now, source="guard_backup",
                            resolve=lambda unit: self.scope,
                            planned_at=override[action == "thaw"] if override else None,
                            test_drain_seconds=self.args.trading_test_drain_seconds if override else None,
                            planned_thaw_at=override[1] if override else None,
                            test_pause_grace_seconds=getattr(self.args, "trading_test_pause_grace_seconds", None))
                attempt["status"] = "completed"
            except Exception as exc:
                attempt["status"] = "failed"
                detail = {"action": action, "at": self.now().isoformat(), "error": str(exc)}
                self.status["errors"].append(detail)
                self.next_retry[action] = self.now() + timedelta(seconds=self.status["retry_seconds"])
                append_event(self.log, {"event": "guard_backup_failed", "unit": self.unit,
                                       "source": "guard_backup", "epoch": self.now().timestamp(),
                                       "test_override": bool(self.args.trading_test_window), **detail})
                print(f"TRADING BACKUP FAILED: {detail}; retry in {self.status['retry_seconds']}s", file=sys.stderr, flush=True)
        self.workers[action] = self.launch(execute)

    def close(self):
        self.closed = True

    def wait(self, interval, *, clock=time.monotonic, sleep=time.sleep):
        until = clock() + interval
        while (remaining := until-clock()) > 0:
            sleep(min(1.0, remaining))
            if clock() < until:
                self.tick()


def _trading_manifest(args, manifest):
    log = getattr(args, "_trading_log", None)
    events = []
    if log and log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    intervals = pause_intervals([str(log)] if log else [], start_event="frozen", bounded=False) or manifest.get("fallback_pause_intervals", [])
    total = sum(stop-start for start, stop in intervals)
    return {"policy": args.trading_window,
            "helper_python": getattr(args, "_trading_helper_python", None),
            "backup": getattr(args, "_trading_backup", None),
            "test_skipped_timers": getattr(args, "trading_test_skip_timer", []),
            "test_pause_grace_seconds": getattr(args, "trading_test_pause_grace_seconds", None),
            "test_override": [value.isoformat() for value in args.trading_test_window] if args.trading_test_window else None,
            "start_wait_seconds": getattr(args, "_trading_start_wait_seconds", 0.0),
            "freeze_intervals": [{"start_epoch": start, "end_epoch": stop, "seconds": stop-start}
                                 for start, stop in intervals],
            "frozen_seconds": total,
            "active_wall_seconds": max(0.0, float(manifest.get("resource_usage", {}).get("wall_seconds") or 0)-total),
            "helper_event_log": str(log) if log else None, "helper_events": events}


def _run_systemd(
    args: argparse.Namespace,
    command: list[str],
    parent: Path,
    scratch: Path,
) -> dict[str, Any]:
    global _ACTIVE_STOP

    _wait_trading_start(args)

    run_id = uuid.uuid4().hex
    watchdog = ProgressWatchdog(
        timeout_seconds=getattr(args, "watchdog_timeout", None),
        check_interval_seconds=getattr(
            args,
            "watchdog_check_interval",
            60.0,
        ),
        paths=tuple(getattr(args, "watchdog_path", ()) or ()),
        cpu_progress_min_usec=(
            int(
                float(
                    getattr(
                        args,
                        "watchdog_cpu_min_delta_seconds",
                        1.0,
                    )
                )
                * 1_000_000
            )
            if getattr(args, "watchdog_cpu_progress", False)
            else None
        ),
    )
    unit = f"guard-{args.name}-{run_id[:8]}.scope"
    runtime_root = os.environ.get("SIRUI_GUARD_RUNTIME_ROOT")
    temporary_root = (
        Path(runtime_root).expanduser().resolve()
        if runtime_root
        else scratch / "guard-tmp"
    )
    temporary_root.mkdir(parents=True, exist_ok=True)
    trading_log = _trading_journal_path(unit, temporary_root)
    args._trading_log = trading_log
    paths = [*event_log_paths(), str(trading_log)]
    watchdog.clock = lambda: active_monotonic(paths)
    watchdog.mark("guard_start")
    child_env = {**os.environ, "SIRUI_TRADING_EVENT_LOGS": json.dumps(paths)}
    with tempfile.TemporaryDirectory(prefix=f"{unit}-", dir=temporary_root) as raw:
        temporary = Path(raw)
        exit_code_file = temporary / "exit-code"
        ready_file = temporary / "ready"
        start_file = temporary / "start"
        release_file = temporary / "release"
        command_timing_file = temporary / "command-timing.json"
        sentinel_argv = [
            sys.executable,
            str(SENTINEL),
            "--exit-code-file",
            str(exit_code_file),
            "--ready-file",
            str(ready_file),
            "--start-file",
            str(start_file),
            "--release-file",
            str(release_file),
            "--command-timing-file",
            str(command_timing_file),
            "--timeout",
            "600",
            "--guard-pid",
            str(os.getpid()),
            "--",
            *command,
        ]
        systemd_argv = [
            "systemd-run",
            "--user",
            "--scope",
            f"--unit={unit}",
            *([] if getattr(args, "cpu_quota", None) is None else ["-p", f"CPUQuota={args.cpu_quota}"]),
            *([] if getattr(args, "memory_high", None) is None else ["-p", f"MemoryHigh={args.memory_high}"]),
            "-p",
            f"MemoryMax={args.memory_max}",
            "-p",
            f"MemorySwapMax={getattr(args, 'memory_swap_max', '0')}",
            "-p",
            "OOMPolicy=continue",
            "--",
            *sentinel_argv,
        ]
        managed = _spawn(
            systemd_argv,
            log_path=args.log,
            on_progress=watchdog.mark if watchdog.enabled else None,
            env=child_env,
        )
        scope: Path | None = None
        managed.clock = lambda: active_monotonic(paths)
        _ACTIVE_STOP = lambda: _systemctl_stop(unit)
        backup = None
        try:
            scope = _scope_cgroup(unit, managed.process)
            ready_deadline = active_monotonic() + 10.0
            while not ready_file.is_file():
                if managed.process.poll() is not None:
                    raise GuardError(
                        "systemd-run exited before the sentinel became ready"
                    )
                if active_monotonic() >= ready_deadline:
                    raise GuardError("timed out waiting for sentinel readiness")
                time.sleep(0.01)
            scope_events_start = _read_events(scope)
            parent_events_start = _read_events(parent, local=True)
            psi_start = _read_psi()
            scope_sampled_peak = _read_int(scope / "memory.current")
            parent_sampled_peak = _read_int(parent / "memory.current")
            resource_start = _read_cgroup_resource_snapshot(scope)
            root_cpu_start = _read_optional_stat(
                CGROUP_ROOT / "cpu.stat",
                _parse_cpu_stat,
            )
            proc_io_accumulator = _ProcIoAccumulator()
            proc_io_accumulator.observe(
                _read_scope_proc_io(scope),
                establish_baseline=True,
            )
            if getattr(args, "trading_window", "off") == "freeze":
                _schedule_trading_timers(args, unit, trading_log)
                backup = TradingBackup(args, unit, scope, trading_log)
            _atomic_write_text(start_file, "")
            watchdog.mark("command_started")
            watchdog.observe_cpu_usage(_read_cpu_usage_usec(scope))
            termination_reason: str | None = None
            previous_high_delta = 0
            consecutive_high_growth = 0
            while True:
                if backup is not None:
                    backup.tick()
                watchdog.set_frozen(_is_scope_frozen(scope))
                scope_events_current = _read_events(scope)
                termination_reason = _scope_resource_termination_reason(
                    scope_events_start,
                    scope_events_current,
                )
                high_delta = _event_delta(
                    scope_events_start, scope_events_current,
                ).get("high", 0)
                if high_delta > previous_high_delta:
                    consecutive_high_growth += 1
                else:
                    consecutive_high_growth = 0
                previous_high_delta = high_delta
                if consecutive_high_growth >= 3:
                    termination_reason = "memory_high_sustained"
                scope_sampled_peak = max(
                    scope_sampled_peak,
                    _read_int(scope / "memory.current"),
                )
                parent_sampled_peak = max(
                    parent_sampled_peak,
                    _read_int(parent / "memory.current"),
                )
                proc_io_accumulator.observe(_read_scope_proc_io(scope))
                if termination_reason is not None:
                    break
                if exit_code_file.is_file():
                    break
                if managed.process.poll() is not None:
                    raise GuardError(
                        "systemd-run exited before sentinel recorded the command status"
                    )
                watchdog.observe_cpu_usage(_read_cpu_usage_usec(scope))
                if watchdog.poll():
                    termination_reason = "no_progress_watchdog"
                    break
                if backup is None:
                    time.sleep(args.poll_interval)
                else:
                    backup.wait(args.poll_interval)

            proc_io_accumulator.observe(_read_scope_proc_io(scope))
            snapshot = _scope_snapshot(
                scope,
                parent,
                resource_start=resource_start,
                scope_events_start=scope_events_start,
                parent_events_start=parent_events_start,
                scope_sampled_peak=scope_sampled_peak,
                parent_sampled_peak=parent_sampled_peak,
                proc_io=proc_io_accumulator.totals(),
                root_cpu_start=root_cpu_start,
            )
            resource_reason = _scope_resource_termination_reason(
                scope_events_start,
                snapshot["scope_events_end"],
            )
            if resource_reason is not None:
                termination_reason = resource_reason

            if termination_reason in {
                "cgroup_oom",
                "memory_max_guard_cleanup",
                "memory_high_sustained",
                "no_progress_watchdog",
            }:
                cleanup = _cleanup_scope(
                    unit,
                    scope,
                    poll_interval=args.poll_interval,
                )
                _systemd_exit_code, wait_error = _wait_managed_bounded(
                    managed
                )
                _reset_failed(unit)
                internal_error = wait_error
                if not cleanup["scope_empty_after_cleanup"]:
                    internal_error = (
                        f"{internal_error}; " if internal_error else ""
                    ) + "scope was not empty after bounded cleanup"
                sentinel_exit_code = (
                    int(_read_text(exit_code_file))
                    if exit_code_file.is_file()
                    else None
                )
                is_kernel_oom = termination_reason == "cgroup_oom"
                exit_code = (
                    WATCHDOG_EXIT_CODE
                    if termination_reason == "no_progress_watchdog"
                    else 137
                )
                return {
                    "mode": "systemd",
                    "exit_code": exit_code,
                    "sentinel_exit_code": sentinel_exit_code,
                    "killed_by_guard": not is_kernel_oom,
                    "scope_memory_peak_bytes": snapshot[
                        "scope_memory_peak_bytes"
                    ],
                    "peak_source": snapshot["peak_source"],
                    "resource_usage": snapshot["resource_usage"],
                    "resource_evidence": snapshot["resource_evidence"],
                    "scope": snapshot["scope"],
                    "parent_peak_bytes": snapshot[
                        "parent_sampled_peak"
                    ],
                    "parent_events_start": parent_events_start,
                    "parent_events_end": snapshot[
                        "parent_events_end"
                    ],
                    "parent_events_delta": snapshot[
                        "parent_events_delta"
                    ],
                    "psi_start": psi_start,
                    "psi_end": snapshot["psi_end"],
                    "internal_error": internal_error,
                    "termination_reason": termination_reason,
                    "watchdog": watchdog.snapshot(),
                    "scope_unit": unit,
                    **cleanup,
                }

            sentinel_exit_code = int(_read_text(exit_code_file))
            _atomic_write_text(release_file, "")
            systemd_exit_code, wait_error = _wait_managed_bounded(
                managed,
                timeout=SYSTEMD_RELEASE_WAIT_SECONDS,
            )
            cleanup = {
                "scope_cleanup_by_guard": False,
                "scope_kill_escalated": False,
                "scope_empty_after_cleanup": None,
                "cleanup_elapsed_seconds": 0.0,
            }
            if wait_error is not None:
                cleanup = _cleanup_scope(
                    unit,
                    scope,
                    poll_interval=args.poll_interval,
                )
            _reset_failed(unit)
            internal_error = wait_error
            if (
                cleanup["scope_cleanup_by_guard"]
                and not cleanup["scope_empty_after_cleanup"]
            ):
                internal_error = (
                    f"{internal_error}; " if internal_error else ""
                ) + "scope was not empty after bounded cleanup"
            if (
                systemd_exit_code is not None
                and systemd_exit_code != sentinel_exit_code
            ):
                internal_error = (
                    f"{internal_error}; " if internal_error else ""
                ) + (
                    "systemd-run and sentinel exit codes disagree: "
                    f"{systemd_exit_code} != {sentinel_exit_code}"
                )
            exit_code = (
                sentinel_exit_code
                if systemd_exit_code is None
                else systemd_exit_code
            )
            return {
                "mode": "systemd",
                "exit_code": exit_code,
                "sentinel_exit_code": sentinel_exit_code,
                "killed_by_guard": False,
                "business_command_timing": (json.loads(command_timing_file.read_text())
                                            if command_timing_file.is_file() else None),
                "scope_memory_peak_bytes": snapshot[
                    "scope_memory_peak_bytes"
                ],
                "peak_source": snapshot["peak_source"],
                "resource_usage": snapshot["resource_usage"],
                "resource_evidence": snapshot["resource_evidence"],
                "scope": snapshot["scope"],
                "parent_peak_bytes": snapshot["parent_sampled_peak"],
                "parent_events_start": parent_events_start,
                "parent_events_end": snapshot["parent_events_end"],
                "parent_events_delta": snapshot["parent_events_delta"],
                "psi_start": psi_start,
                "psi_end": snapshot["psi_end"],
                "internal_error": internal_error,
                "termination_reason": (
                    "command_nonzero_exit" if exit_code != 0 else None
                ),
                "watchdog": watchdog.snapshot(),
                "scope_unit": unit,
                **cleanup,
            }
        except BaseException:
            if scope is None:
                _systemctl_stop(unit)
            else:
                _cleanup_scope(
                    unit,
                    scope,
                    poll_interval=args.poll_interval,
                )
            _wait_managed_bounded(managed)
            _reset_failed(unit)
            raise
        finally:
            if backup is not None:
                backup.close()
            _stop_trading_timers(unit)
            _ACTIVE_STOP = None


def _read_psi() -> str:
    path = Path("/proc/pressure/memory")
    return _read_text(path) if path.is_file() else ""


def _process_rss_bytes(pid: int) -> int:
    path = Path("/proc") / str(pid) / "status"
    if not path.is_file():
        return 0
    for line in _read_text(path).splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return 0


def _stop_process_group(pid: int) -> None:
    if os.name == "nt":
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return


def _wait_fallback_bounded(managed: ManagedProcess) -> int:
    try:
        return managed.wait(
            timeout=DEFAULT_PROCESS_WAIT_SECONDS,
            pump_join_timeout=DEFAULT_PUMP_JOIN_SECONDS,
        )
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(managed.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            managed.process.kill()
        return managed.wait(
            timeout=2.0,
            pump_join_timeout=DEFAULT_PUMP_JOIN_SECONDS,
        )


def _run_fallback(
    args: argparse.Namespace,
    command: list[str],
    parent: Path,
    scratch: Path,
) -> dict[str, Any]:
    global _ACTIVE_STOP

    if getattr(args, "trading_window", "off") == "freeze" and os.name != "posix":
        raise GuardError("trading-window freeze requires POSIX process groups in fallback mode; refusing to start")
    _wait_trading_start(args)
    trading_log = scratch / "trading-events" / f"fallback-{uuid.uuid4().hex}.jsonl"
    args._trading_log = trading_log
    paths = [*event_log_paths(), str(trading_log)]
    child_env = {**os.environ, "SIRUI_TRADING_EVENT_LOGS": json.dumps(paths)}

    parent_events_start = _read_events(parent, local=True)
    psi_start = _read_psi()
    parent_peak = _read_int(parent / "memory.current")
    watchdog = ProgressWatchdog(
        timeout_seconds=getattr(args, "watchdog_timeout", None),
        check_interval_seconds=getattr(
            args,
            "watchdog_check_interval",
            60.0,
        ),
        paths=tuple(getattr(args, "watchdog_path", ()) or ()),
    )
    managed = _spawn(
        command,
        log_path=args.log,
        start_new_session=True,
        on_progress=watchdog.mark if watchdog.enabled else None,
        env=child_env,
    )
    watchdog.clock = lambda: active_monotonic(paths)
    command_started_monotonic = time.monotonic()
    _ACTIVE_STOP = lambda: _stop_process_group(managed.process.pid)
    watchdog.mark("command_started")
    killed = False
    termination_reason = None
    peak_rss = 0
    kill_at = int(args.fallback_kill_gib * GIB)
    frozen = False
    pause_started = None
    fallback_pauses = []
    try:
        while managed.process.poll() is None:
            should_freeze = _trading_remaining(args) > 0
            if should_freeze != frozen:
                trading_log.parent.mkdir(parents=True, exist_ok=True)
                moment = now_beijing()
                with trading_log.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"event": "freeze_requested" if should_freeze else "thaw",
                                             "epoch": moment.timestamp(), "actual_at": moment.isoformat(),
                                             "mechanism": "posix_process_group"}) + "\n")
                os.killpg(managed.process.pid, signal.SIGSTOP if should_freeze else signal.SIGCONT)
                watchdog.set_frozen(should_freeze)
                if should_freeze:
                    pause_started = time.time()
                    with trading_log.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"event": "frozen", "epoch": pause_started}) + "\n")
                else:
                    fallback_pauses.append((pause_started, time.time()))
                frozen = should_freeze
            peak_rss = max(peak_rss, _process_rss_bytes(managed.process.pid))
            parent_peak = max(parent_peak, _read_int(parent / "memory.current"))
            if peak_rss > kill_at:
                killed = True
                termination_reason = "fallback_memory_limit"
                _stop_process_group(managed.process.pid)
                deadline = time.monotonic() + 30.0
                while managed.process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                if managed.process.poll() is None:
                    os.killpg(managed.process.pid, signal.SIGKILL)
                break
            if watchdog.poll():
                killed = True
                termination_reason = "no_progress_watchdog"
                _stop_process_group(managed.process.pid)
                deadline = time.monotonic() + 30.0
                while (
                    managed.process.poll() is None
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.1)
                if managed.process.poll() is None:
                    os.killpg(managed.process.pid, signal.SIGKILL)
                break
            time.sleep(args.poll_interval)
        child_exit_code = _wait_fallback_bounded(managed)
        if termination_reason == "no_progress_watchdog":
            child_exit_code = WATCHDOG_EXIT_CODE
        elif killed:
            child_exit_code = 137
        parent_events_end = _read_events(parent, local=True)
        parent_peak = max(parent_peak, _read_int(parent / "memory.current"))
        wall_seconds = max(
            0.0,
            time.monotonic() - command_started_monotonic,
        )
        return {
            "mode": "fallback",
            "exit_code": child_exit_code,
            "sentinel_exit_code": None,
            "killed_by_guard": killed,
            "scope_memory_peak_bytes": peak_rss,
            "peak_source": "sampled",
            "resource_usage": _unavailable_resource_usage(
                wall_seconds=wall_seconds,
                memory_peak_bytes=peak_rss,
            ),
            "scope": {
                "events_source": "unavailable:fallback",
                "events_start": dict(ZERO_EVENTS),
                "events_end": dict(ZERO_EVENTS),
                "events_delta": dict(ZERO_EVENTS),
            },
            "parent_peak_bytes": parent_peak,
            "parent_events_start": parent_events_start,
            "parent_events_end": parent_events_end,
            "parent_events_delta": _event_delta(
                parent_events_start, parent_events_end
            ),
            "psi_start": psi_start,
            "psi_end": _read_psi(),
            "internal_error": None,
            "termination_reason": termination_reason,
            "watchdog": watchdog.snapshot(),
            "fallback_pause_intervals": fallback_pauses,
        }
    except BaseException:
        _stop_process_group(managed.process.pid)
        _wait_fallback_bounded(managed)
        raise
    finally:
        _ACTIVE_STOP = None


def _git_revision(repo_root: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _manifest_base(
    args: argparse.Namespace,
    command: list[str],
    parent_snapshot: dict[str, Any],
    start_ts: str,
) -> dict[str, Any]:
    repo_root = (args.repo_root or REPO_ROOT).resolve()
    return {
        "name": args.name,
        "argv": command,
        "lock_name": args.lock_name,
        "repo_root": str(repo_root),
        "git_revision": _git_revision(repo_root),
        "hostname": socket.gethostname(),
        "mode": None,
        "start_ts": start_ts,
        "end_ts": None,
        "exit_code": None,
        "sentinel_exit_code": None,
        "killed_by_guard": False,
        "termination_reason": None,
        "scope_cleanup_by_guard": False,
        "scope_kill_escalated": False,
        "scope_empty_after_cleanup": None,
        "cleanup_elapsed_seconds": 0.0,
        "scope_unit": None,
        "cpu_quota": getattr(args, "cpu_quota", None),
        "memory_high": getattr(args, "memory_high", None),
        "memory_max": args.memory_max,
        "memory_swap_max": getattr(args, "memory_swap_max", "0"),
        "scope_memory_peak_bytes": 0,
        "peak_source": None,
        "resource_usage": _unavailable_resource_usage(),
        "resource_evidence": {
            key: {"status": "unavailable", "source": None}
            for key in RESOURCE_USAGE_KEYS
        },
        "scope": {
            "events_source": "memory.events",
            "events_start": dict(ZERO_EVENTS),
            "events_end": dict(ZERO_EVENTS),
            "events_delta": dict(ZERO_EVENTS),
        },
        "parent_slice": {
            "path": parent_snapshot["path"],
            "high": parent_snapshot["high"],
            "max": parent_snapshot["max"],
            "peak_bytes": parent_snapshot["current"],
            "events_source": "memory.events.local",
            "events_start": dict(ZERO_EVENTS),
            "events_end": dict(ZERO_EVENTS),
            "events_delta": dict(ZERO_EVENTS),
        },
        "psi_memory": {"start": _read_psi(), "end": ""},
        "watchdog": {
            "enabled": args.watchdog_timeout is not None,
            "timeout_seconds": args.watchdog_timeout,
            "check_interval_seconds": args.watchdog_check_interval,
            "paths": [str(path) for path in args.watchdog_path],
            "triggered": False,
            "termination_reason": None,
            "last_progress_ts": None,
            "last_progress_source": None,
            "trigger_ts": None,
            "idle_seconds": 0.0,
        },
    }


def _merge_outcome(manifest: dict[str, Any], outcome: dict[str, Any]) -> None:
    manifest.update(
        {
            "mode": outcome["mode"],
            "exit_code": outcome["exit_code"],
            "sentinel_exit_code": outcome["sentinel_exit_code"],
            "business_command_timing": outcome.get("business_command_timing"),
            "killed_by_guard": outcome["killed_by_guard"],
            "scope_memory_peak_bytes": outcome["scope_memory_peak_bytes"],
            "peak_source": outcome["peak_source"],
            "resource_usage": outcome.get(
                "resource_usage",
                _unavailable_resource_usage(
                    memory_peak_bytes=outcome.get(
                        "scope_memory_peak_bytes"
                    )
                ),
            ),
            "resource_evidence": outcome.get(
                "resource_evidence",
                {
                    key: {"status": "unavailable", "source": None}
                    for key in RESOURCE_USAGE_KEYS
                },
            ),
            "scope": outcome["scope"],
            "guard_error": outcome.get("internal_error"),
            "termination_reason": outcome.get("termination_reason"),
            "scope_cleanup_by_guard": outcome.get(
                "scope_cleanup_by_guard",
                False,
            ),
            "scope_kill_escalated": outcome.get(
                "scope_kill_escalated",
                False,
            ),
            "scope_empty_after_cleanup": outcome.get(
                "scope_empty_after_cleanup"
            ),
            "cleanup_elapsed_seconds": outcome.get(
                "cleanup_elapsed_seconds",
                0.0,
            ),
            "scope_unit": outcome.get("scope_unit"),
        }
    )
    if outcome.get("watchdog") is not None:
        manifest["watchdog"] = outcome["watchdog"]
    if outcome.get("fallback_pause_intervals") is not None:
        manifest["fallback_pause_intervals"] = outcome["fallback_pause_intervals"]
    manifest["parent_slice"].update(
        {
            "peak_bytes": outcome["parent_peak_bytes"],
            "events_start": outcome["parent_events_start"],
            "events_end": outcome["parent_events_end"],
            "events_delta": outcome["parent_events_delta"],
        }
    )
    manifest["psi_memory"] = {
        "start": outcome["psi_start"],
        "end": outcome["psi_end"],
    }


def _resource_violation(manifest: dict[str, Any]) -> bool:
    scope = manifest["scope"]["events_delta"]
    parent = manifest["parent_slice"]["events_delta"]
    return (
        int(scope.get("oom_kill", 0)) > 0
        or int(scope.get("high", 0)) > 0
        or int(scope.get("max", 0)) > 0
        or int(scope.get("oom", 0)) > 0
        or int(parent.get("oom_kill", 0)) > 0
    )


def _atomic_write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    if os.path.lexists(path):
        raise GuardError(f"refusing to overwrite guard manifest: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".atomic-{uuid.uuid4().hex[:12]}.tmp"
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _publish_manifest(
    manifest_path: Path,
    manifest_out: Path,
    manifest: dict[str, Any],
) -> None:
    if manifest_path.resolve() == manifest_out.resolve():
        _atomic_write_manifest(manifest_out, manifest)
        print(f"GUARD_MANIFEST={manifest_out.resolve()}", file=sys.stderr)
        return
    _atomic_write_manifest(manifest_path, manifest)
    if os.path.lexists(manifest_out):
        raise GuardError(f"refusing to overwrite --manifest-out: {manifest_out}")
    _atomic_write_text(manifest_out, f"{manifest_path.resolve()}\n")
    print(f"GUARD_MANIFEST={manifest_path.resolve()}", file=sys.stderr)


def _signal_handler(signum: int, _frame: Any) -> None:
    if _ACTIVE_STOP is not None:
        _ACTIVE_STOP()
    raise GuardSignal(signum)


def _install_signal_handlers() -> dict[int, Any]:
    previous: dict[int, Any] = {}
    for signum in (
        signal.SIGINT,
        signal.SIGTERM,
        getattr(signal, "SIGHUP", None),
    ):
        if signum is None:
            continue
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, _signal_handler)
    return previous


def _restore_signal_handlers(previous: dict[int, Any]) -> None:
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _validate_watchdog_args(parser, args)
    if args.trading_window == "freeze" and os.name != "posix":
        print("trading-window freeze requires POSIX; refusing to start on this platform", file=sys.stderr)
        return 2
    if args.trading_test_window:
        if args.trading_window != "freeze" or any(value.tzinfo is None for value in args.trading_test_window):
            parser.error("--trading-test-window requires freeze mode and timezone-aware timestamps")
        if args.trading_test_window[1] <= args.trading_test_window[0] or args.trading_test_drain_seconds < 0:
            parser.error("invalid test freeze/thaw window or drain duration")
    elif args.trading_test_skip_timer or args.trading_test_pause_grace_seconds is not None:
        parser.error("trading test timer/grace options require --trading-test-window")
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        parser.error("a command is required after --")
    try:
        memory_max_bytes = _parse_size(args.memory_max)
        memory_high_bytes = (
            None if args.memory_high is None else _parse_size(args.memory_high)
        )
        memory_swap_max_bytes = (
            0 if args.memory_swap_max == "0" else _parse_size(args.memory_swap_max)
        )
    except ValueError as exc:
        parser.error(str(exc))
    if memory_high_bytes is not None and memory_high_bytes > memory_max_bytes:
        parser.error("--memory-high cannot exceed --memory-max")
    if memory_swap_max_bytes != 0:
        parser.error("--memory-swap-max must be zero for this project")
    if args.cpu_quota is not None and re.fullmatch(r"[1-9][0-9]*%", args.cpu_quota) is None:
        parser.error("--cpu-quota must be a positive whole-number percentage")
    if os.path.lexists(args.manifest_out):
        parser.error("--manifest-out already exists")
    if args.log is not None and args.log.exists():
        parser.error("--log already exists")

    try:
        parent = _discover_parent_slice()
        parent_snapshot = _preflight_parent(parent, memory_max_bytes)
    except (OSError, ValueError, GuardError) as exc:
        print(f"guard preflight failed: {exc}", file=sys.stderr)
        return 2

    home = _server_home()
    scratch_default = home / "hdd-store/scratch/sirui" if home else REPO_ROOT / ".local-output/scratch"
    output_default = home / "hdd-store/outputs/sirui" if home else REPO_ROOT / ".local-output/outputs"
    scratch = Path(os.environ.get("SIRUI_SCRATCH_ROOT", scratch_default))
    output = Path(os.environ.get("SIRUI_OUTPUT_ROOT", output_default))
    if home:
        os.environ.setdefault("SIRUI_SCRATCH_ROOT", str(scratch))
        os.environ.setdefault("SIRUI_OUTPUT_ROOT", str(output))
        if args.cpu_quota is not None and int(args.cpu_quota[:-1]) > 1600:
            parser.error("--cpu-quota cannot exceed the 16-core account quota")
    if args.repo_root is not None:
        target = args.repo_root.resolve()
        if not (target / ".git").exists() or not _git_revision(target):
            parser.error("--repo-root must identify a Git checkout with a readable HEAD")
    try:
        lock_paths = _guard_lock_paths(scratch, args.lock_name)
        guard_locks = _acquire_guard_locks(lock_paths)
    except LockBusyError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (OSError, GuardError) as exc:
        print(f"guard lock preflight failed: {exc}", file=sys.stderr)
        return 2

    try:
        mode = "pending"
        unique = uuid.uuid4().hex
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        manifest_path = (
            output
            / "algobench"
            / "reports"
            / "guard"
            / f"{args.name}_{stamp}_{unique}.json"
        ) if args.manifest_pointer else args.manifest_out
        start_ts = _utc_now()
        manifest = _manifest_base(args, command, parent_snapshot, start_ts)
        manifest["lock_paths"] = [str(path) for path in lock_paths]
        previous_handlers = _install_signal_handlers()
        try:
            if args.trading_window == "freeze":
                _trading_helper_python(args)
            _wait_trading_start(args)
            systemd_available = _probe_systemd()
            if not systemd_available and not args.allow_fallback:
                print(
                    "systemd scope probe failed; refusing to run without --allow-fallback",
                    file=sys.stderr,
                )
                return 2
            mode = "systemd" if systemd_available else "fallback"
            if mode == "systemd":
                outcome = _run_systemd(args, command, parent, scratch)
            else:
                outcome = _run_fallback(args, command, parent, scratch)
            _merge_outcome(manifest, outcome)
            if outcome.get("internal_error") or _resource_violation(manifest):
                guard_exit_code = 4
            else:
                guard_exit_code = int(outcome["exit_code"])
        except GuardSignal as exc:
            guard_exit_code = 128 + exc.signum
            manifest["exit_code"] = guard_exit_code
            manifest["guard_error"] = f"received signal {exc.signum}"
            manifest["mode"] = mode
            manifest["termination_reason"] = "guard_signal"
        except (OSError, ValueError, GuardError, subprocess.SubprocessError) as exc:
            guard_exit_code = 4
            manifest["exit_code"] = 4
            manifest["guard_error"] = str(exc)
            manifest["mode"] = mode
            manifest["termination_reason"] = "guard_infrastructure_error"
        finally:
            _restore_signal_handlers(previous_handlers)
        manifest["end_ts"] = _utc_now()
        manifest["trading_window"] = _trading_manifest(args, manifest)
        try:
            _publish_manifest(manifest_path, args.manifest_out, manifest)
        except (OSError, GuardError) as exc:
            print(f"failed to publish guard manifest: {exc}", file=sys.stderr)
            return 4
        return guard_exit_code
    finally:
        for guard_lock in reversed(guard_locks):
            guard_lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
