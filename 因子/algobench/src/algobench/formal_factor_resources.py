"""Live scope resource evidence for factor-source acceptance."""
from pathlib import Path
import os
import threading
import time
import json


class SourceFailure(RuntimeError):
    def __init__(self, message, kind="global_contract"):
        super().__init__(message)
        self.failure_kind = kind


def validate_scope_resources(document):
    limit = 100 * 1024**3
    if (not document.get("scope", "").rsplit("/", 1)[-1].startswith("guard-") or
            document.get("memory_max_bytes") != limit or not 0 < document.get("cpu_cores", 0) <= 16 or
            not 0 < document.get("memory_peak_bytes", 0) <= limit or document.get("swap_current_bytes") != 0 or
            any(document.get("events", {}).get(key) != 0 for key in ("oom", "oom_kill", "max"))):
        raise SourceFailure("factor source lacks a valid 100G/16-core guard resource observation", "guard")
    return document


def observe_scope_resources():
    if os.name != "posix":
        raise SourceFailure("factor business sources require the company Linux guard", "guard")
    entries = [line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::")]
    if len(entries) != 1:
        raise SourceFailure("factor source requires one unified cgroup", "guard")
    scope = Path("/sys/fs/cgroup") / entries[0].lstrip("/")
    cpu_quota, cpu_period = scope.joinpath("cpu.max").read_text().split()
    if cpu_quota == "max":
        raise SourceFailure("factor guard requires an explicit CPU quota", "guard")
    events = dict((k, int(v)) for k, v in (line.split() for line in (scope / "memory.events.local").read_text().splitlines()))
    return validate_scope_resources(dict(scope=str(scope), memory_max_bytes=int((scope / "memory.max").read_text()),
        memory_peak_bytes=int((scope / "memory.peak").read_text()), swap_current_bytes=int((scope / "memory.swap.current").read_text()),
        cpu_cores=int(cpu_quota) / int(cpu_period), events=events))


def staging_bytes(root):
    total = 0
    for directory, children, files in os.walk(root, followlinks=False):
        for name in (*children, *files):
            path = Path(directory) / name
            try:
                if path.is_symlink(): raise SourceFailure("hot staging contains a symlink", "guard")
                if path.is_file(): total += path.stat().st_size
            except FileNotFoundError:
                pass  # Verified publication can release a file during observation.
    return total


class HotStagingMonitor:
    """Bound all source staging in the task scope, including worker writes."""
    def __init__(self, root, limit, *, terminate=None, interval=2.):
        self.root, self.limit = Path(root), int(limit)
        if not 0 < self.limit <= 8*1024**3: raise SourceFailure("hot staging byte limit differs", "guard")
        observation = observe_scope_resources()
        self.scope = Path(observation["scope"])
        self.terminate = terminate or self.kill_scope
        self.stop = threading.Event()
        self.peak, self.samples, self.violation = 0, 0, None
        self.interval = interval
        self.thread = threading.Thread(target=self.watch, name="model328-hot-staging", daemon=True)

    def kill_scope(self):
        # observe_scope_resources binds this path to the calling guard scope.
        self.scope.joinpath("cgroup.kill").write_text("1")

    def observe(self):
        size = staging_bytes(self.root)
        self.peak = max(self.peak, size)
        self.samples += 1
        if size > self.limit:
            self.violation = dict(failure_kind="guard", reason="hot_staging_byte_limit", bytes=size, limit_bytes=self.limit,
                                  scope=str(self.scope), epoch=time.time())
            self.root.mkdir(parents=True, exist_ok=True)
            self.root.joinpath("hot-staging-violation.json").write_text(json.dumps(self.violation))
            self.terminate()
        return size

    def watch(self):
        while not self.stop.is_set():
            try:
                self.observe()
            except Exception as error:
                self.violation = dict(failure_kind="guard", reason="hot_staging_observation_failed", error_type=type(error).__name__)
                self.terminate()
                return
            if self.violation or self.stop.wait(self.interval): return

    def start(self):
        self.observe()
        self.thread.start()
        return self

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3.)
        self.observe()
        return dict(hot_staging_peak_bytes=self.peak, hot_staging_limit_bytes=self.limit,
                    samples=self.samples, sampling_interval_seconds=self.interval, violation=self.violation)
