"""Live scope resource evidence for factor-source acceptance."""
from pathlib import Path
import os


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
