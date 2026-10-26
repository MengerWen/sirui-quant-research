"""Live scope resource evidence for factor-source acceptance."""
from pathlib import Path
from contextlib import ExitStack
import os
import threading
import time
import json
import stat
import errno

_DIRECTORY_FDS_SUPPORTED = (os.scandir in os.supports_fd
    and os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY"))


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
    if _DIRECTORY_FDS_SUPPORTED:
        return _staging_bytes_by_directory_fd(root)
    total = 0
    pending = [os.fspath(root)]
    while pending:
        directory = pending.pop()
        try:
            mode = os.stat(directory, follow_symlinks=False).st_mode
            if stat.S_ISLNK(mode):
                raise SourceFailure("hot staging contains a symlink", "guard")
            if not stat.S_ISDIR(mode):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        metadata = os.stat(entry.path, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISLNK(metadata.st_mode):
                        raise SourceFailure("hot staging contains a symlink", "guard")
                    if stat.S_ISDIR(metadata.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(metadata.st_mode):
                        total += metadata.st_size
        except (FileNotFoundError, NotADirectoryError):
            pass  # Verified publication can release a file during observation.
    return total


def _open_staging_directory(path, *, dir_fd=None):
    try:
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise SourceFailure("hot staging contains a symlink", "guard") from error
        if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            raise
        try:
            metadata = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISLNK(metadata.st_mode):
            raise SourceFailure("hot staging contains a symlink", "guard") from error
        return None


def _staging_bytes_by_directory_fd(root):
    total, stack = 0, []
    def enter(fd):
        lifetime = ExitStack()
        lifetime.callback(os.close, fd)
        try:
            iterator = os.scandir(fd)
            lifetime.callback(iterator.close)
        except BaseException:
            lifetime.close()
            raise
        stack.append((fd, iterator, lifetime))
    def close_top():
        _, _, lifetime = stack.pop()
        lifetime.close()
    fd = _open_staging_directory(root)
    if fd is None:
        return 0
    try:
        enter(fd)
        while stack:
            parent_fd, iterator, _ = stack[-1]
            try:
                entry = next(iterator)
            except StopIteration:
                close_top()
                continue
            try:
                metadata = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(metadata.st_mode):
                raise SourceFailure("hot staging contains a symlink", "guard")
            if stat.S_ISDIR(metadata.st_mode):
                child_fd = _open_staging_directory(entry.name, dir_fd=parent_fd)
                if child_fd is not None:
                    enter(child_fd)
            elif stat.S_ISREG(metadata.st_mode):
                total += metadata.st_size
    finally:
        with ExitStack() as cleanup:
            for _, _, lifetime in stack:
                cleanup.callback(lifetime.close)
            stack.clear()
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
        return self.snapshot()

    def snapshot(self):
        return dict(hot_staging_peak_bytes=self.peak, hot_staging_limit_bytes=self.limit,
                    samples=self.samples, sampling_interval_seconds=self.interval, violation=self.violation)
