from __future__ import annotations

import argparse
from io import BytesIO
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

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


def test_single_manifest_receipt_at_requested_path(tmp_path):
    manifest = tmp_path / "receipt.json"
    guard._publish_manifest(manifest, manifest, {"name": "regression"})
    assert json.loads(manifest.read_text(encoding="utf-8")) == {"name": "regression"}
    assert list(tmp_path.iterdir()) == [manifest]


def test_repo_root_explicitly_records_checkout(tmp_path):
    root = tmp_path / "alternate"
    args = guard._build_parser().parse_args([
        "--name", "test", "--memory-max", "1G", "--manifest-out", str(tmp_path / "receipt"),
        "--repo-root", str(root), "--", "true",
    ])
    assert args.repo_root == root


def test_server_lock_paths_share_account_local_mutex_and_legacy_bridge(tmp_path):
    home = tmp_path / "wenjie"
    runtime = tmp_path / "run" / "user" / "1005"
    paths = guard._server_lock_paths(home, runtime, "different_name")
    assert paths[0] == runtime / "sirui-locks/heavy_task.lock"
    assert home / "hdd-store/scratch/sirui/locks/heavy_task.lock" in paths
    assert guard._server_lock_paths(home, runtime, "heavy_task")[0] == paths[0]


def test_legacy_busy_refuses_admission_and_releases_local_lock(tmp_path):
    paths = guard._server_lock_paths(tmp_path / "wenjie", tmp_path / "run", "heavy_task")
    old = guard._acquire_lock(paths[1])
    try:
        with pytest.raises(guard.LockBusyError):
            guard._acquire_guard_locks(paths)
        # A failed transition must not strand the new account-wide slot.
        guard._acquire_lock(paths[0]).close()
    finally:
        old.close()
    occupied = guard._acquire_guard_locks(paths)
    try:
        with pytest.raises(guard.LockBusyError):
            guard._acquire_lock(paths[1])
        with pytest.raises(guard.LockBusyError):
            guard._acquire_lock(paths[0])
    finally:
        for lock in reversed(occupied):
            lock.close()


def test_explicit_checkout_revision_and_unsourced_output_root(tmp_path, monkeypatch):
    target = tmp_path / "checkout"
    target.mkdir()
    subprocess.run(["git", "-C", str(target), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(target), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                    "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "test"], check=True)
    revision = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)
    monkeypatch.setattr(guard, "_run_systemd", lambda *unused: _outcome())
    home = tmp_path / "wenjie"
    monkeypatch.setattr(guard, "_server_home", lambda: home)
    monkeypatch.setattr(guard, "_guard_lock_paths", lambda *unused: [tmp_path / "local.lock"])
    monkeypatch.delenv("SIRUI_OUTPUT_ROOT", raising=False)
    monkeypatch.delenv("SIRUI_SCRATCH_ROOT", raising=False)
    receipt = tmp_path / "receipt.json"
    assert guard.main(["--trading-window", "off", "--name", "test", "--memory-max", "100G",
                       "--repo-root", str(target), "--manifest-out", str(receipt),
                       "--", "true"]) == 0
    actual = json.loads(receipt.read_text(encoding="utf-8"))
    assert actual["git_revision"] == revision
    assert Path(actual["repo_root"]) == target.resolve()
    assert Path(os.environ["SIRUI_OUTPUT_ROOT"]) == home / "hdd-store/outputs/sirui"
    assert not (home / "hdd-store/outputs/sirui").exists()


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
    (root / "memory.peak").write_text("1048576\n", encoding="utf-8")
    (root / "cpu.stat").write_text(
        "usage_usec 0\n"
        "user_usec 0\n"
        "system_usec 0\n"
        "nr_periods 0\n"
        "nr_throttled 0\n"
        "throttled_usec 0\n",
        encoding="utf-8",
    )
    (root / "io.stat").write_text(
        "8:0 rbytes=0 wbytes=0 rios=0 wios=0 dbytes=0 dios=0\n",
        encoding="utf-8",
    )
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
    watchdog: dict[str, object] | None = None,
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
        "resource_usage": {
            "wall_seconds": 12.5,
            "cpu_usage_seconds": 25.0,
            "cpu_user_seconds": 20.0,
            "cpu_system_seconds": 5.0,
            "cpu_throttled_seconds": 0.25,
            "average_effective_cores": 2.0,
            "io_read_bytes": 1024,
            "io_write_bytes": 2048,
            "io_read_operations": 3,
            "io_write_operations": 4,
            "memory_peak_bytes": 123456,
            "memory_current_end_bytes": 1024,
        },
        "internal_error": None,
        "termination_reason": (
            "no_progress_watchdog"
            if watchdog and watchdog.get("triggered")
            else None
        ),
        "watchdog": watchdog,
    }


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def test_watchdog_requires_timeout_at_least_its_check_interval(tmp_path) -> None:
    parser = guard._build_parser()
    with pytest.raises(SystemExit):
        args = parser.parse_args(
            [
                "--name",
                "invalid_watchdog",
                "--memory-max",
                "100G",
                "--manifest-out",
                str(tmp_path / "manifest.path"),
                "--watchdog-timeout",
                "30",
                "--watchdog-check-interval",
                "60",
                "--",
                sys.executable,
                "-c",
                "pass",
            ]
        )
        guard._validate_watchdog_args(parser, args)


def test_watchdog_defaults_to_two_hours(tmp_path) -> None:
    args = guard._build_parser().parse_args(
        [
            "--name",
            "default_watchdog",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(tmp_path / "manifest.path"),
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )

    assert args.watchdog_timeout == 7200.0
    assert args.watchdog_check_interval == 60.0
    assert args.watchdog_cpu_progress is False
    assert args.watchdog_cpu_min_delta_seconds == 1.0


def test_watchdog_tracks_log_and_watched_path_progress(tmp_path) -> None:
    clock = _Clock()
    progress = tmp_path / "query_telemetry.jsonl"
    watchdog = guard.ProgressWatchdog(
        timeout_seconds=10.0,
        check_interval_seconds=1.0,
        paths=(progress,),
        clock=clock,
    )

    clock.value = 5.0
    progress.write_text("{}\n", encoding="utf-8")
    assert watchdog.poll() is False
    assert watchdog.snapshot()["last_progress_source"] == f"path:{progress}"

    clock.value = 12.0
    watchdog.mark("guard_log")
    assert watchdog.poll() is False
    assert watchdog.snapshot()["last_progress_source"] == "guard_log"

    clock.value = 21.9
    assert watchdog.poll() is False
    clock.value = 22.0
    assert watchdog.poll() is True
    snapshot = watchdog.snapshot()
    assert snapshot["triggered"] is True
    assert snapshot["termination_reason"] == "no_progress_watchdog"
    assert snapshot["idle_seconds"] == pytest.approx(10.0)


def test_watchdog_tracks_opt_in_cgroup_cpu_progress() -> None:
    clock = _Clock()
    watchdog = guard.ProgressWatchdog(
        timeout_seconds=10.0,
        check_interval_seconds=10.0,
        cpu_progress_min_usec=1_000_000,
        clock=clock,
    )

    assert watchdog.observe_cpu_usage(10_000_000) is False
    clock.value = 9.0
    assert watchdog.observe_cpu_usage(10_900_000) is False
    clock.value = 10.0
    assert watchdog.observe_cpu_usage(11_000_000) is True
    snapshot = watchdog.snapshot()
    assert snapshot["last_progress_source"] == "cgroup_cpu_usage"
    assert snapshot["cpu_progress"] == {
        "enabled": True,
        "min_delta_usec": 1_000_000,
        "marks": 1,
        "last_observed_delta_usec": 1_000_000,
        "usage_baseline_usec": 11_000_000,
    }
    clock.value = 19.9
    assert watchdog.poll() is False
    clock.value = 20.0
    assert watchdog.poll() is True


def test_read_cpu_usage_usec(tmp_path) -> None:
    (tmp_path / "cpu.stat").write_text(
        "usage_usec 123456\nuser_usec 120000\nsystem_usec 3456\n",
        encoding="utf-8",
    )

    assert guard._read_cpu_usage_usec(tmp_path) == 123456


def test_cgroup_cpu_and_io_stats_are_parsed_and_differenced() -> None:
    cpu_start = guard._parse_cpu_stat(
        "usage_usec 1000000\n"
        "user_usec 700000\n"
        "system_usec 300000\n"
        "nr_periods 10\n"
        "nr_throttled 2\n"
        "throttled_usec 100000\n"
    )
    cpu_end = guard._parse_cpu_stat(
        "usage_usec 9000000\n"
        "user_usec 6200000\n"
        "system_usec 2800000\n"
        "nr_periods 30\n"
        "nr_throttled 5\n"
        "throttled_usec 350000\n"
    )
    io_start = guard._parse_io_stat(
        "8:0 rbytes=100 wbytes=200 rios=2 wios=3 dbytes=0 dios=0\n"
        "8:16 rbytes=50 wbytes=75 rios=1 wios=2 dbytes=0 dios=0\n"
    )
    io_end = guard._parse_io_stat(
        "8:0 rbytes=1100 wbytes=2200 rios=12 wios=23 dbytes=4 dios=1\n"
        "8:16 rbytes=550 wbytes=775 rios=6 wios=7 dbytes=6 dios=2\n"
    )

    usage = guard._resource_usage_delta(
        {
            "monotonic": 20.0,
            "cpu": cpu_start,
            "io": io_start,
            "memory_peak_bytes": 1000,
            "memory_current_bytes": 900,
            "swap_peak_bytes": 100,
        },
        {
            "monotonic": 24.0,
            "cpu": cpu_end,
            "io": io_end,
            "memory_peak_bytes": 5000,
            "memory_current_bytes": 1200,
            "swap_peak_bytes": 300,
        },
    )

    assert usage == {
        "wall_seconds": pytest.approx(4.0),
        "cpu_usage_seconds": pytest.approx(8.0),
        "cpu_user_seconds": pytest.approx(5.5),
        "cpu_system_seconds": pytest.approx(2.5),
        "cpu_throttled_seconds": pytest.approx(0.25),
        "average_effective_cores": pytest.approx(2.0),
        "io_read_bytes": 1500,
        "io_write_bytes": 2700,
        "io_read_operations": 15,
        "io_write_operations": 25,
        "memory_peak_bytes": 5000,
        "memory_current_end_bytes": 1200,
        "swap_peak_bytes": 300,
    }


def test_missing_cgroup_resource_files_produce_null_metrics(tmp_path) -> None:
    snapshot = guard._read_cgroup_resource_snapshot(
        tmp_path,
        clock=lambda: 10.0,
    )
    usage = guard._resource_usage_delta(snapshot, snapshot)

    assert usage["wall_seconds"] == pytest.approx(0.0)
    assert usage["cpu_usage_seconds"] is None
    assert usage["average_effective_cores"] is None
    assert usage["io_read_bytes"] is None
    assert usage["memory_peak_bytes"] is None
    assert usage["memory_current_end_bytes"] is None
    assert usage["swap_peak_bytes"] is None


def test_proc_io_fallback_completes_missing_cgroup_io_and_provenance() -> None:
    usage = {
        "wall_seconds": 4.0,
        "cpu_usage_seconds": 8.0,
        "cpu_user_seconds": 6.0,
        "cpu_system_seconds": 2.0,
        "cpu_throttled_seconds": None,
        "average_effective_cores": 2.0,
        "io_read_bytes": None,
        "io_write_bytes": None,
        "io_read_operations": None,
        "io_write_operations": None,
        "memory_peak_bytes": 5000,
        "memory_current_end_bytes": 1000,
        "swap_peak_bytes": 0,
    }

    completed, evidence = guard._complete_resource_usage(
        usage,
        proc_io={
            "read_bytes": 123,
            "write_bytes": 456,
            "syscr": 7,
            "syscw": 8,
        },
        root_cpu_throttled_usec_delta=0,
    )

    assert completed["io_read_bytes"] == 123
    assert completed["io_write_bytes"] == 456
    assert completed["io_read_operations"] == 7
    assert completed["io_write_operations"] == 8
    assert completed["cpu_throttled_seconds"] == 0.0
    assert evidence["io_read_bytes"]["source"] == "procfs_cgroup_processes"
    assert evidence["cpu_throttled_seconds"]["status"] == "observed_upper_bound"
    assert evidence["cpu_throttled_seconds"]["alternative"] == (
        "root_cgroup_upper_bound"
    )


def test_proc_io_accumulator_preserves_exited_process_counters() -> None:
    accumulator = guard._ProcIoAccumulator()
    accumulator.observe(
        {
            (10, 100): {
                "read_bytes": 100,
                "write_bytes": 200,
                "syscr": 2,
                "syscw": 3,
            }
        },
        establish_baseline=True,
    )
    accumulator.observe(
        {
            (10, 100): {
                "read_bytes": 150,
                "write_bytes": 260,
                "syscr": 4,
                "syscw": 6,
            },
            (11, 200): {
                "read_bytes": 20,
                "write_bytes": 30,
                "syscr": 1,
                "syscw": 1,
            },
        }
    )
    accumulator.observe({})

    assert accumulator.totals() == {
        "read_bytes": 70,
        "write_bytes": 90,
        "syscr": 3,
        "syscw": 4,
    }


def test_pump_marks_guard_log_progress() -> None:
    sources: list[str] = []
    source = BytesIO(b"progress\n")
    target = BytesIO()
    log = BytesIO()

    guard._pump(
        source,
        target,
        log,
        threading.Lock(),
        sources.append,
    )

    assert target.getvalue() == b"progress\n"
    assert log.getvalue() == b"progress\n"
    assert sources == ["guard_log"]


def test_managed_process_wait_bounds_pump_thread_join() -> None:
    release = threading.Event()
    pump = threading.Thread(target=release.wait, daemon=True)
    pump.start()

    class ExitedProcess:
        stdout = None
        stderr = None

        @staticmethod
        def wait(timeout=None):
            assert 0 < timeout <= 0.2
            return 0

    log = BytesIO()
    managed = guard.ManagedProcess(
        process=ExitedProcess(),
        threads=[pump],
        log_handle=log,
    )
    started = time.monotonic()

    assert managed.wait(timeout=0.2, pump_join_timeout=0.02) == 0
    assert time.monotonic() - started < 0.2
    assert pump.is_alive()
    assert not log.closed

    release.set()
    pump.join(timeout=1)
    assert managed.wait(timeout=0.2, pump_join_timeout=0.02) == 0
    assert log.closed


@pytest.mark.skipif(os.name == "nt", reason="POSIX inherited pipe integration")
def test_orphan_holding_pipe_does_not_block_managed_wait(tmp_path) -> None:
    pid_file = tmp_path / "worker.pid"
    log_file = tmp_path / "guard.log"
    command = [
        sys.executable,
        "-c",
        (
            "import pathlib, subprocess, sys; "
            "child=subprocess.Popen("
            "[sys.executable, '-c', 'import time; time.sleep(30)'], "
            "stdout=sys.stdout, stderr=sys.stderr); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))"
        ),
    ]
    managed = guard._spawn(command, log_path=log_file, start_new_session=True)
    started = time.monotonic()
    try:
        assert managed.wait(timeout=3, pump_join_timeout=0.1) == 0
        assert time.monotonic() - started < 2
        worker_pid = int(pid_file.read_text(encoding="utf-8"))
        assert Path("/proc").joinpath(str(worker_pid)).exists()
    finally:
        if pid_file.exists():
            worker_pid = int(pid_file.read_text(encoding="utf-8"))
            try:
                os.kill(worker_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        ({"max": 1, "oom": 1, "oom_kill": 1}, "cgroup_oom"),
        ({"max": 1, "oom": 1, "oom_kill": 0}, "cgroup_oom"),
        ({"max": 1, "oom": 0, "oom_kill": 0}, "memory_max_guard_cleanup"),
        ({"max": 0, "oom": 0, "oom_kill": 0}, None),
    ],
)
def test_scope_resource_event_classification(delta, expected) -> None:
    current = {
        **guard.ZERO_EVENTS,
        **delta,
    }

    assert guard._scope_resource_termination_reason(
        dict(guard.ZERO_EVENTS),
        current,
    ) == expected


def test_scope_cleanup_stops_then_escalates_to_scope_wide_kill(
    tmp_path,
    monkeypatch,
) -> None:
    calls: list[str] = []
    states = iter([False, False, False, True])
    monkeypatch.setattr(
        guard,
        "_systemctl_stop",
        lambda unit: calls.append(f"stop:{unit}"),
    )
    monkeypatch.setattr(
        guard,
        "_scope_is_empty",
        lambda _scope: next(states),
    )
    monkeypatch.setattr(
        guard,
        "_kill_scope",
        lambda unit, scope: calls.append(f"kill:{unit}:{scope.name}"),
    )

    cleanup = guard._cleanup_scope(
        "guard-test.scope",
        tmp_path / "guard-test.scope",
        stop_timeout=0.0,
        kill_timeout=1.0,
        poll_interval=0.001,
    )

    assert calls == [
        "stop:guard-test.scope",
        "kill:guard-test.scope:guard-test.scope",
    ]
    assert cleanup["scope_cleanup_by_guard"] is True
    assert cleanup["scope_kill_escalated"] is True
    assert cleanup["scope_empty_after_cleanup"] is True
    assert cleanup["cleanup_elapsed_seconds"] >= 0


def test_systemd_wait_loop_detects_oom_before_sentinel_and_cleans_scope(
    tmp_path,
    monkeypatch,
) -> None:
    parent = _fake_cgroup(tmp_path / "parent")
    scope = _fake_cgroup(tmp_path / "scope")
    (scope / "memory.peak").write_text(str(512 * 1024**2), encoding="utf-8")

    class RunningProcess:
        @staticmethod
        def poll():
            return None

    class FakeManaged:
        process = RunningProcess()

    runtime_root = tmp_path / "guard-runtime"
    observed_ready_roots = []

    def fake_spawn(argv, **_kwargs):
        ready = Path(argv[argv.index("--ready-file") + 1])
        observed_ready_roots.append(ready.parent.parent)
        ready.touch()
        return FakeManaged()

    original_atomic_write = guard._atomic_write_text

    def trigger_oom_after_start(path, text):
        original_atomic_write(path, text)
        if path.name == "start":
            (scope / "memory.events").write_text(
                "low 0\nhigh 0\nmax 2\noom 2\noom_kill 1\n",
                encoding="utf-8",
            )

    cleanup = {
        "scope_cleanup_by_guard": True,
        "scope_kill_escalated": True,
        "scope_empty_after_cleanup": True,
        "cleanup_elapsed_seconds": 0.1,
    }
    monkeypatch.setattr(guard, "_spawn", fake_spawn)
    monkeypatch.setattr(guard, "_scope_cgroup", lambda unit, process: scope)
    monkeypatch.setattr(guard, "_atomic_write_text", trigger_oom_after_start)
    monkeypatch.setattr(
        guard,
        "_cleanup_scope",
        lambda unit, path, **kwargs: cleanup,
    )
    monkeypatch.setattr(
        guard,
        "_wait_managed_bounded",
        lambda managed, **kwargs: (137, None),
    )
    monkeypatch.setattr(guard, "_reset_failed", lambda unit: None)
    monkeypatch.setattr(guard, "_read_psi", lambda: "some avg10=0.00")
    monkeypatch.setenv("SIRUI_GUARD_RUNTIME_ROOT", str(runtime_root))
    args = argparse.Namespace(
        name="mock_oom",
        memory_max="512M",
        log=None,
        poll_interval=0.001,
        watchdog_timeout=60.0,
        watchdog_check_interval=1.0,
        watchdog_path=[],
    )

    outcome = guard._run_systemd(
        args,
        [sys.executable, "-c", "pass"],
        parent,
        tmp_path,
    )

    assert outcome["exit_code"] == 137
    assert outcome["sentinel_exit_code"] is None
    assert outcome["killed_by_guard"] is False
    assert outcome["termination_reason"] == "cgroup_oom"
    assert outcome["scope"]["events_delta"]["oom_kill"] == 1
    assert outcome["scope_cleanup_by_guard"] is True
    assert outcome["scope_empty_after_cleanup"] is True
    assert outcome["scope_unit"].startswith("guard-mock_oom-")
    assert observed_ready_roots == [runtime_root.resolve()]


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
            "--trading-window",
            "off",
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


@pytest.mark.parametrize("legacy", [False, True])
def test_normal_exit_writes_complete_manifest(
    tmp_path, monkeypatch, legacy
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
            "--trading-window",
            "off",
            "--name",
            "normal_exit",
            "--memory-max",
            "100G",
            *(["--manifest-pointer"] if legacy else []),
            "--manifest-out",
            str(manifest_out),
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ]
    )

    manifest_path = Path(manifest_out.read_text(encoding="utf-8").strip()) if legacy else manifest_out
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert returncode == 7
    assert manifest["exit_code"] == 7
    assert manifest["sentinel_exit_code"] == 7
    assert manifest["argv"][-2:] == ["-c", "raise SystemExit(7)"]
    assert manifest["scope_memory_peak_bytes"] == 123456
    assert manifest["peak_source"] == "memory.peak"
    assert manifest["resource_usage"]["wall_seconds"] == pytest.approx(12.5)
    assert manifest["resource_usage"]["average_effective_cores"] == pytest.approx(
        2.0
    )
    assert manifest["resource_usage"]["io_write_bytes"] == 2048
    assert manifest["scope"]["events_source"] == "memory.events"
    assert (
        manifest["parent_slice"]["events_source"] == "memory.events.local"
    )
    assert set(manifest) >= {
        "git_revision",
        "repo_root",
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
            "--trading-window",
            "off",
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

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert returncode == 4
    assert manifest["scope"]["events_delta"]["oom_kill"] == 1


def test_cgroup_oom_without_sentinel_code_publishes_cleanup_manifest(
    tmp_path,
    monkeypatch,
) -> None:
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)
    violated = dict(guard.ZERO_EVENTS)
    violated.update({"max": 4, "oom": 2, "oom_kill": 1})
    outcome = _outcome(exit_code=137, scope_delta=violated)
    outcome.update(
        {
            "sentinel_exit_code": None,
            "killed_by_guard": False,
            "termination_reason": "cgroup_oom",
            "scope_cleanup_by_guard": True,
            "scope_empty_after_cleanup": True,
            "scope_kill_escalated": True,
            "cleanup_elapsed_seconds": 0.25,
            "scope_unit": "guard-oom-test.scope",
        }
    )
    monkeypatch.setattr(
        guard,
        "_run_systemd",
        lambda args, command, parent, scratch: outcome,
    )
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--trading-window",
            "off",
            "--name",
            "oom_without_sentinel",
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

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert returncode == 4
    assert manifest["exit_code"] == 137
    assert manifest["sentinel_exit_code"] is None
    assert manifest["killed_by_guard"] is False
    assert manifest["termination_reason"] == "cgroup_oom"
    assert manifest["scope_cleanup_by_guard"] is True
    assert manifest["scope_empty_after_cleanup"] is True
    assert manifest["scope_kill_escalated"] is True
    assert manifest["cleanup_elapsed_seconds"] == pytest.approx(0.25)
    assert manifest["scope_unit"] == "guard-oom-test.scope"


def test_parent_memory_high_is_recorded_but_not_a_resource_failure() -> None:
    manifest = _outcome()
    manifest["parent_slice"] = {
        "events_delta": {
            **guard.ZERO_EVENTS,
            "high": 9,
        }
    }

    assert guard._resource_violation(manifest) is False


def test_watchdog_termination_is_published_and_returns_nonzero(
    tmp_path, monkeypatch
) -> None:
    parent = _fake_cgroup(tmp_path / "parent")
    monkeypatch.setattr(guard, "_discover_parent_slice", lambda: parent)
    monkeypatch.setattr(guard, "_probe_systemd", lambda: True)
    watchdog = {
        "enabled": True,
        "timeout_seconds": 7200.0,
        "check_interval_seconds": 60.0,
        "paths": ["/tmp/query_telemetry.jsonl"],
        "triggered": True,
        "termination_reason": "no_progress_watchdog",
        "last_progress_ts": "2026-07-19T00:00:00Z",
        "last_progress_source": "guard_log",
        "trigger_ts": "2026-07-19T02:00:00Z",
        "idle_seconds": 7200.0,
    }
    monkeypatch.setattr(
        guard,
        "_run_systemd",
        lambda args, command, parent, scratch: _outcome(
            exit_code=124,
            killed=True,
            watchdog=watchdog,
        ),
    )
    _set_guard_roots(monkeypatch)
    manifest_out = tmp_path / "manifest.path"

    returncode = guard.main(
        [
            "--trading-window",
            "off",
            "--name",
            "watchdog",
            "--memory-max",
            "100G",
            "--manifest-out",
            str(manifest_out),
            "--watchdog-timeout",
            "7200",
            "--watchdog-path",
            str(tmp_path / "query_telemetry.jsonl"),
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
    )

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert returncode == 124
    assert manifest["exit_code"] == 124
    assert manifest["killed_by_guard"] is True
    assert manifest["termination_reason"] == "no_progress_watchdog"
    assert manifest["watchdog"]["triggered"] is True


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
            "--trading-window",
            "off",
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

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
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


def test_sentinel_clock_includes_child_exit_and_preserves_raw_freeze_time(tmp_path, monkeypatch):
    start, ready, release, exit_file, timing = [tmp_path / name for name in ("start", "ready", "release", "exit", "timing")]
    start.touch()
    release.touch()
    active = iter([1., 2., 302., 302.])
    raw = iter([10., 610.])
    epochs = iter([1000., 1600.])
    monkeypatch.setattr(sentinel, "active_monotonic", lambda: next(active))
    monkeypatch.setattr(sentinel.time, "monotonic", lambda: next(raw))
    monkeypatch.setattr(sentinel.time, "time", lambda: next(epochs))
    monkeypatch.setattr(sentinel.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    assert sentinel.main(["--start-file", str(start), "--ready-file", str(ready), "--release-file", str(release),
        "--exit-code-file", str(exit_file), "--command-timing-file", str(timing), "--", "business"]) == 0
    record = json.loads(timing.read_text())
    assert record["active_wall_seconds"] == 300.
    assert record["raw_wall_seconds"] == 600.
    assert record["exit_code"] == 0 and record["command"] == ["business"]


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


@pytest.mark.skipif(os.name == "nt", reason="fallback uses POSIX process groups")
def test_fallback_no_progress_watchdog_is_killed_with_124(tmp_path):
    parent = _fake_cgroup(tmp_path / "parent")
    args = argparse.Namespace(
        log=None,
        poll_interval=0.01,
        fallback_kill_gib=90.0,
        watchdog_timeout=0.1,
        watchdog_check_interval=0.05,
        watchdog_path=[],
    )

    result = guard._run_fallback(
        args,
        [sys.executable, "-c", "import time; time.sleep(5)"],
        parent,
        tmp_path,
    )

    assert result["exit_code"] == 124
    assert result["killed_by_guard"] is True
    assert result["termination_reason"] == "no_progress_watchdog"
    assert result["watchdog"]["triggered"] is True


def _fake_lstat(*, mode=0o100755, uid=1000, gid=1000):
    return os.stat_result((mode, 0, 0, 1, uid, gid, 4096, 0, 0, 0))


def test_sentinel_child_environ_preloads_safe_ptracer(tmp_path, monkeypatch):
    lib = tmp_path / ".local/share/chronon-profiler/libchronon_ptracer.so"
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "lstat", lambda p: _fake_lstat(mode=0o100755, uid=1000, gid=1000))

    env = sentinel._child_environ({}, home=tmp_path)
    assert env["LD_PRELOAD"] == str(lib)

    # Existing LD_PRELOAD entries are preserved without duplication.
    env2 = sentinel._child_environ({"LD_PRELOAD": f"/opt/a.so:{lib}"}, home=tmp_path)
    assert env2["LD_PRELOAD"] == f"/opt/a.so:{lib}"
    env3 = sentinel._child_environ({"LD_PRELOAD": "/opt/a.so"}, home=tmp_path)
    assert env3["LD_PRELOAD"] == f"/opt/a.so:{lib}"


def test_sentinel_child_environ_respects_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "lstat", lambda p: _fake_lstat())

    env = sentinel._child_environ({"SIRUI_GUARD_PTRACER": "0", "LD_PRELOAD": "/opt/a.so"}, home=tmp_path)
    assert env["LD_PRELOAD"] == "/opt/a.so"


@pytest.mark.parametrize(
    "bad_stat",
    [
        _fake_lstat(mode=0o120755, uid=1000, gid=1000),  # symlink
        _fake_lstat(mode=0o100777, uid=1000, gid=1000),  # world-writable
        _fake_lstat(mode=0o100775, uid=1000, gid=2000),  # group-writable foreign gid
        _fake_lstat(mode=0o100755, uid=2000, gid=1000),  # foreign uid
    ],
)
def test_sentinel_child_environ_rejects_unsafe_ptracer(tmp_path, monkeypatch, bad_stat):
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "lstat", lambda p: bad_stat)

    env = sentinel._child_environ({}, home=tmp_path)
    assert "LD_PRELOAD" not in env


def test_sentinel_child_environ_fails_open_on_missing_lib(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sentinel.os, "getgid", lambda: 1000, raising=False)

    def _raise_missing(_path):
        raise FileNotFoundError("missing")

    monkeypatch.setattr(sentinel.os, "lstat", _raise_missing)
    env = sentinel._child_environ({}, home=tmp_path)
    assert "LD_PRELOAD" not in env


def test_sentinel_child_environ_sets_passive_wait_and_16_core_soft_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "lstat", lambda _p: (_ for _ in ()).throw(FileNotFoundError()))

    env = sentinel._child_environ({}, home=tmp_path)
    assert env["OMP_WAIT_POLICY"] == "PASSIVE"
    assert "GOMP_SPINCOUNT" not in env
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        assert env[var] == "16"


def test_sentinel_child_environ_preserves_explicit_thread_settings_and_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel.sys, "platform", "linux")
    monkeypatch.setattr(sentinel.os, "lstat", lambda _p: (_ for _ in ()).throw(FileNotFoundError()))

    explicit = {
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "4",
        "OMP_WAIT_POLICY": "ACTIVE",
        "SIRUI_GUARD_PTRACER": "0",
    }
    env = sentinel._child_environ(explicit, home=tmp_path)
    assert env["OPENBLAS_NUM_THREADS"] == "1"
    assert env["OMP_NUM_THREADS"] == "4"
    assert env["OMP_WAIT_POLICY"] == "ACTIVE"
    assert env["MKL_NUM_THREADS"] == "16"
    assert "LD_PRELOAD" not in env

    env_off = sentinel._child_environ({"SIRUI_GUARD_THREAD_DEFAULTS": "0"}, home=tmp_path)
    assert "OMP_WAIT_POLICY" not in env_off
    assert "OMP_NUM_THREADS" not in env_off
