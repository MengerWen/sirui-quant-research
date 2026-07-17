from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
GUARD_SCRIPT = REPO_ROOT / "scripts" / "run_guarded.py"
SENTINEL_SCRIPT = REPO_ROOT / "scripts" / "_guard_sentinel.py"
GIB = 1024**3


def _load_guard():
    spec = importlib.util.spec_from_file_location("run_guarded", GUARD_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {GUARD_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def _load_sentinel():
    spec = importlib.util.spec_from_file_location(
        "guard_sentinel", SENTINEL_SCRIPT
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SENTINEL_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sentinel = _load_sentinel()


def _set_guard_roots(monkeypatch) -> None:
    base = REPO_ROOT / ".pytest_tmp" / "guard_tests"
    monkeypatch.setenv("SIRUI_SCRATCH_ROOT", str(base / "scratch"))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(base / "output"))


def _fake_cgroup(
    root: Path,
    *,
    high: int = 120 * GIB,
    maximum: int = 128 * GIB,
) -> Path:
    root.mkdir(parents=True)
    (root / "memory.high").write_text(f"{high}\n", encoding="utf-8")
    (root / "memory.max").write_text(f"{maximum}\n", encoding="utf-8")
    (root / "memory.current").write_text("1048576\n", encoding="utf-8")
    (root / "memory.events").write_text(
        "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n",
        encoding="utf-8",
    )
    (root / "memory.events.local").write_text(
        "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n",
        encoding="utf-8",
    )
    return root


def _outcome(
    *,
    exit_code: int = 0,
    killed: bool = False,
    scope_delta: dict[str, int] | None = None,
) -> dict[str, object]:
    zeros = dict(guard.ZERO_EVENTS)
    return {
        "mode": "systemd",
        "exit_code": exit_code,
        "sentinel_exit_code": exit_code,
        "killed_by_guard": killed,
        "scope_memory_peak_bytes": 123456,
        "peak_source": "memory.peak",
        "scope": {
            "events_source": "memory.events",
            "events_start": zeros,
            "events_end": zeros,
            "events_delta": scope_delta or zeros,
        },
        "parent_peak_bytes": 234567,
        "parent_events_start": zeros,
        "parent_events_end": zeros,
        "parent_events_delta": zeros,
        "psi_start": "some avg10=0.00",
        "psi_end": "some avg10=0.00",
        "internal_error": None,
    }


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--name", "../escape"),
        ("--name", "contains/slash"),
        ("--lock-name", r"contains\slash"),
        ("--lock-name", "x" * 65),
    ],
)
def test_guard_rejects_unsafe_name_arguments(option, value, tmp_path):
    arguments = [
        "--name",
        "safe",
        "--memory-max",
        "100G",
        "--manifest-out",
        str(tmp_path / "manifest.path"),
        option,
        value,
        "--",
        sys.executable,
        "-c",
        "pass",
    ]
    with pytest.raises(SystemExit) as caught:
        guard.main(arguments)
    assert caught.value.code == 2


def test_preflight_enforces_twenty_gib_headroom_and_small_test_quota(tmp_path):
    parent = _fake_cgroup(tmp_path / "parent")

    snapshot = guard._preflight_parent(parent, 100 * GIB)
    assert snapshot["high"] == 120 * GIB
    with pytest.raises(guard.GuardError, match="20 GiB"):
        guard._preflight_parent(parent, 101 * GIB)
    guard._preflight_parent(parent, 256 * 1024**2)


def test_parent_event_reader_uses_non_hierarchical_local_file(tmp_path):
    parent = _fake_cgroup(tmp_path / "parent")
    (parent / "memory.events").write_text(
        "low 0\nhigh 3\nmax 4\noom 2\noom_kill 1\n",
        encoding="utf-8",
    )

    assert guard._read_events(parent, local=True) == dict(guard.ZERO_EVENTS)
    assert guard._read_events(parent)["oom_kill"] == 1


def test_named_lock_is_nonblocking(tmp_path):
    path = tmp_path / "locks" / "heavy.lock"
    first = guard._acquire_lock(path)
    try:
        with pytest.raises(guard.LockBusyError):
            guard._acquire_lock(path)
    finally:
        first.close()


def test_probe_failure_is_fail_closed_without_fallback(
    tmp_path, monkeypatch
):
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: False)
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--name",
            "probe_failure",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(manifest_out),
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )

    assert returncode == 2
    assert not manifest_out.exists()


def test_normal_exit_writes_complete_manifest_and_pointer(
    tmp_path, monkeypatch
):
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)
    monkeypatch.setattr(
        guard,
        "_run_systemd",
        lambda args, command, parent, scratch: _outcome(exit_code=7),
    )
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--name",
            "normal_exit",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(manifest_out),
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ]
    )

    manifest_path = Path(manifest_out.read_text(encoding="utf-8").strip())
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert returncode == 7
    assert manifest["exit_code"] == 7
    assert manifest["sentinel_exit_code"] == 7
    assert manifest["argv"][-2:] == ["-c", "raise SystemExit(7)"]
    assert manifest["scope_memory_peak_bytes"] == 123456
    assert manifest["peak_source"] == "memory.peak"
    assert manifest["scope"]["events_source"] == "memory.events"
    assert (
        manifest["parent_slice"]["events_source"] == "memory.events.local"
    )
    assert set(manifest) >= {
        "git_revision",
        "hostname",
        "parent_slice",
        "psi_memory",
        "start_ts",
        "end_ts",
    }


def test_scope_event_violation_forces_guard_exit_four(tmp_path, monkeypatch):
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)
    violated = dict(guard.ZERO_EVENTS)
    violated["oom_kill"] = 1
    monkeypatch.setattr(
        guard,
        "_run_systemd",
        lambda args, command, parent, scratch: _outcome(scope_delta=violated),
    )
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--name",
            "oom_event",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(manifest_out),
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )

    manifest = json.loads(
        Path(manifest_out.read_text(encoding="utf-8").strip()).read_text(
            encoding="utf-8"
        )
    )
    assert returncode == 4
    assert manifest["scope"]["events_delta"]["oom_kill"] == 1


def test_sigterm_path_publishes_failure_manifest(tmp_path, monkeypatch):
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)

    def interrupted(args, command, parent, scratch):
        raise guard.GuardSignal(signal.SIGTERM)

    monkeypatch.setattr(guard, "_run_systemd", interrupted)
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--name",
            "signal",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(manifest_out),
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )

    manifest = json.loads(
        Path(manifest_out.read_text(encoding="utf-8").strip()).read_text(
            encoding="utf-8"
        )
    )
    assert returncode == 128 + signal.SIGTERM
    assert manifest["exit_code"] == 128 + signal.SIGTERM
    assert "received signal" in manifest["guard_error"]


def test_sentinel_records_exit_code_and_times_out(tmp_path):
    exit_code_file = tmp_path / "exit-code"
    ready_file = tmp_path / "ready"
    start_file = tmp_path / "start"
    release_file = tmp_path / "release"
    start_file.touch()
    started = time.monotonic()
    completed = subprocess.run(
        [
            sys.executable,
            str(SENTINEL_SCRIPT),
            "--exit-code-file",
            str(exit_code_file),
            "--ready-file",
            str(ready_file),
            "--start-file",
            str(start_file),
            "--release-file",
            str(release_file),
            "--timeout",
            "0.2",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ],
        check=False,
    )

    assert completed.returncode == 7
    assert ready_file.is_file()
    assert exit_code_file.read_text(encoding="utf-8").strip() == "7"
    assert time.monotonic() - started >= 0.18


def test_sentinel_waits_for_release_file(tmp_path):
    exit_code_file = tmp_path / "exit-code"
    ready_file = tmp_path / "ready"
    start_file = tmp_path / "start"
    release_file = tmp_path / "release"
    process = subprocess.Popen(
        [
            sys.executable,
            str(SENTINEL_SCRIPT),
            "--exit-code-file",
            str(exit_code_file),
            "--ready-file",
            str(ready_file),
            "--start-file",
            str(start_file),
            "--release-file",
            str(release_file),
            "--timeout",
            "5",
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )
    deadline = time.monotonic() + 3
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready_file.exists()
    assert not exit_code_file.exists()
    start_file.touch()
    while not exit_code_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert exit_code_file.exists()
    assert process.poll() is None
    release_file.touch()
    assert process.wait(timeout=3) == 0


@pytest.mark.skipif(os.name != "posix", reason="/proc oom_score_adj is POSIX-only")
def test_sentinel_prefers_the_guarded_child_as_oom_victim(tmp_path):
    output = tmp_path / "oom-score"
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; "
            f"Path({str(output)!r}).write_text("
            "Path('/proc/self/oom_score_adj').read_text())"
        ),
    ]
    completed = subprocess.run(
        sentinel._oom_preferred_command(command),
        check=False,
    )
    assert completed.returncode == 0
    assert output.read_text(encoding="utf-8").strip() == "1000"


def test_scope_discovery_checks_systemd_after_client_exit(tmp_path, monkeypatch):
    scope = tmp_path / "test.scope"
    scope.mkdir()
    monkeypatch.setattr(guard, "CGROUP_ROOT", tmp_path)
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="/test.scope\n",
        ),
    )

    class ExitedProcess:
        @staticmethod
        def poll():
            return 0

    assert guard._scope_cgroup("test.scope", ExitedProcess()) == scope


@pytest.mark.skipif(os.name == "nt", reason="fallback uses POSIX process groups")
def test_fallback_memory_bomb_is_killed_with_137(tmp_path):
    parent = _fake_cgroup(tmp_path / "parent")
    args = argparse.Namespace(
        log=None,
        poll_interval=0.01,
        fallback_kill_gib=0.01,
    )

    result = guard._run_fallback(
        args,
        [
            sys.executable,
            "-c",
            "import time; payload=bytearray(32*1024*1024); time.sleep(5)",
        ],
        parent,
        tmp_path,
    )

    assert result["exit_code"] == 137
    assert result["killed_by_guard"] is True
