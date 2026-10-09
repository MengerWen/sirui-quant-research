from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import signal
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
import _trading_window as helper
import run_guarded as guard
import sirui_trading_window as window


class Clock:
    def __init__(self, text="2026-10-09T08:50:00+08:00"):
        self.value = datetime.fromisoformat(text)
        self.on_sleep = lambda: None

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += timedelta(seconds=seconds)
        self.on_sleep()


def fake_scope(tmp_path):
    scope = tmp_path / "cgroup"
    scope.mkdir()
    (scope / "cgroup.freeze").write_text("0\n")
    (scope / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    return scope


def invoke(tmp_path, action="freeze", *, clock=None, **kwargs):
    clock = clock or Clock()
    scope = fake_scope(tmp_path)
    clock.on_sleep = lambda: (scope / "cgroup.events").write_text(
        "populated 1\nfrozen " + (scope / "cgroup.freeze").read_text())
    log = tmp_path / "events.jsonl"
    helper.run_action(action, "guard-test.scope", log, now=clock.now, sleep=clock.sleep,
                      resolve=lambda unit: scope, mysql=lambda scope: {}, cleanup=lambda unit: None, **kwargs)
    return scope, [json.loads(line) for line in log.read_text().splitlines()]


def test_freeze_and_idempotent_thaw(tmp_path):
    scope, events = invoke(tmp_path)
    assert (scope / "cgroup.freeze").read_text().strip() == "1"
    assert [event["event"] for event in events] == ["freeze_started", "freeze_requested", "frozen"]
    clock = Clock("2026-10-10T09:35:00+08:00")
    clock.on_sleep = lambda: (scope / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    for _ in range(2):
        helper.run_action("thaw", "guard-test.scope", tmp_path / "events.jsonl", now=clock.now,
                          sleep=clock.sleep, resolve=lambda unit: scope, cleanup=lambda unit: None)
    assert helper.frozen(scope, 0)


def test_closed_day_freeze_records_start_and_skip(tmp_path):
    scope, events = invoke(tmp_path, clock=Clock("2026-10-01T08:50:00+08:00"))
    assert [event["event"] for event in events] == ["freeze_started", "non_trading_day"]
    assert (scope / "cgroup.freeze").read_text().strip() == "0"


@pytest.mark.parametrize("kill", [False, True])
def test_mysql_drain_and_escalation(tmp_path, kill):
    clock = Clock()
    scope = fake_scope(tmp_path)
    clients = {42: "1234"}
    sent = []
    def sleep(seconds):
        clock.sleep(seconds)
        if not kill:
            clients.clear()
        (scope / "cgroup.events").write_text("populated 1\nfrozen " + (scope / "cgroup.freeze").read_text())
    def send(pid, signum):
        sent.append((pid, signum))
        if signum == helper.KILL_SIGNAL:
            clients.clear()
    log = tmp_path / "events.jsonl"
    helper.run_action("freeze", "guard-test.scope", log, now=clock.now, sleep=sleep,
                      resolve=lambda unit: scope, mysql=lambda scope: clients.copy(), send_signal=send,
                      test_drain_seconds=1, cleanup=lambda unit: None)
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert events[-1]["drain"]["seen"] == [42]
    assert sent == ([(42, signal.SIGTERM), (42, helper.KILL_SIGNAL)] if kill else [])
    assert helper.frozen(scope, 1)


def test_freeze_incomplete_keeps_waiting(tmp_path):
    scope = fake_scope(tmp_path)
    clock = Clock()
    def sleep(seconds):
        clock.value += timedelta(minutes=1)
        if clock.value.minute >= 59:
            (scope / "cgroup.events").write_text("populated 1\nfrozen 1\n")
    log = tmp_path / "events.jsonl"
    helper.run_action("freeze", "guard-test.scope", log, now=clock.now, sleep=sleep,
                      resolve=lambda unit: scope, mysql=lambda scope: {}, cleanup=lambda unit: None)
    assert [json.loads(line)["event"] for line in log.read_text().splitlines()] == [
        "freeze_started", "freeze_requested", "freeze_incomplete", "frozen"]


def test_missing_scope_cleans_only_its_timer_pair(tmp_path):
    cleaned = []
    helper.run_action("freeze", "guard-test.scope", tmp_path / "events.jsonl",
                      resolve=lambda unit: None, cleanup=cleaned.append)
    assert cleaned == ["guard-test.scope"]
    assert helper.timer_names(cleaned[0]) == ("trading-freeze-guard-test", "trading-thaw-guard-test")


def test_in_window_wait_finishes_before_spawn():
    clock = Clock("2026-10-09T09:34:59+08:00")
    args = guard._build_parser().parse_args(["--name", "test", "--memory-max", "1G",
                                           "--manifest-out", "pointer", "--", "true"])
    guard._wait_trading_start(args, now=clock.now, sleep=clock.sleep)
    assert clock.now().isoformat() == "2026-10-09T09:35:00+08:00"
    assert args._trading_start_wait_seconds == 1


def test_frozen_watchdog_ignores_idle_and_cpu_then_resumes():
    now = [0.0]
    watchdog = guard.ProgressWatchdog(10, 1, cpu_progress_min_usec=1, clock=lambda: now[0])
    watchdog.observe_cpu_usage(0)
    watchdog.set_frozen(True)
    now[0] = 2700
    assert not watchdog.poll()
    assert not watchdog.observe_cpu_usage(10_000)
    watchdog.set_frozen(False)
    assert watchdog.snapshot()["last_progress_source"] == "trading_window_thaw"
    now[0] += 9
    assert not watchdog.poll()
    now[0] += 1
    assert watchdog.poll()


def test_nested_pause_intervals_are_merged(tmp_path):
    files = []
    for index, (start, end) in enumerate(((10, 30), (20, 40))):
        path = tmp_path / str(index)
        path.write_text(json.dumps({"event": "freeze_requested", "epoch": start}) + "\n" +
                        json.dumps({"event": "thaw", "epoch": end}) + "\n")
        files.append(path)
    assert window.pause_intervals(files, end=50) == [(10, 40)]


def test_timer_commands_repeat_in_beijing_and_run_helper(monkeypatch, tmp_path):
    calls = []
    class Completed:
        returncode = 0
        stderr = ""
    monkeypatch.setattr(guard.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or Completed())
    monkeypatch.setattr(guard, "now_beijing", lambda: datetime.fromisoformat("2026-10-09T19:00:00+08:00"))
    args = guard._build_parser().parse_args(["--name", "test", "--memory-max", "1G", "--manifest-out", "pointer"])
    guard._schedule_trading_timers(args, "guard-test.scope", tmp_path / "events.jsonl")
    assert len(calls) == 2
    assert "--on-calendar=Mon..Fri 08:50:00 Asia/Shanghai" in calls[0]
    assert "--on-calendar=Mon..Fri 09:35:00 Asia/Shanghai" in calls[1]
    assert calls[0][calls[0].index("--") + 1] == str(Path(sys._base_executable).resolve())
    assert calls[0][calls[0].index("--") + 2] == "-I"


def test_fallback_freeze_rejects_non_posix_before_spawn(monkeypatch, tmp_path):
    from argparse import Namespace
    monkeypatch.setattr(guard.os, "name", "nt")
    with pytest.raises(guard.GuardError, match="refusing to start"):
        guard._run_fallback(Namespace(trading_window="freeze"), ["unused"], tmp_path, tmp_path)


def test_mysql_detection_reads_descendant_cgroups_and_comm(tmp_path):
    scope = fake_scope(tmp_path)
    child = scope / "child"
    child.mkdir()
    (scope / "cgroup.procs").write_text("11\n")
    (child / "cgroup.procs").write_text("12\n")
    proc = tmp_path / "proc"
    for pid, comm in ((11, "python"), (12, "mysql")):
        target = proc / str(pid)
        target.mkdir(parents=True)
        (target / "comm").write_text(comm)
        (target / "stat").write_text(f"{pid} ({comm}) " + " ".join(["1"] * 20))
    assert helper.scope_mysql(scope, proc) == {12: "1"}


def test_query_timer_uses_active_time_across_pause():
    import threading
    import time
    clock = [0.0]
    fired = threading.Event()
    timer = window.ActiveTimer(1, fired.set, clock=lambda: clock[0])
    timer.start()
    try:
        time.sleep(0.12)
        assert not fired.is_set()
        clock[0] = 1
        assert fired.wait(1)
    finally:
        timer.cancel()
        timer.join(1)


def test_frozen_scope_cleanup_kills_before_stop(tmp_path, monkeypatch):
    scope = fake_scope(tmp_path)
    (scope / "cgroup.events").write_text("populated 1\nfrozen 1\n")
    order = []
    monkeypatch.setattr(guard, "_kill_scope", lambda *a: order.append("kill"))
    monkeypatch.setattr(guard, "_systemctl_stop", lambda *a: order.append("stop"))
    monkeypatch.setattr(guard, "_wait_scope_empty", lambda *a, **k: True)
    assert guard._cleanup_scope("guard-test.scope", scope)["scope_kill_escalated"]
    assert order == ["kill", "stop"]


def test_explicit_local_journal_root_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_GUARD_RUNTIME_ROOT", str(tmp_path))
    assert guard._trading_journal_path("guard-test.scope", tmp_path) == tmp_path / "trading-events/guard-test.scope.jsonl"


@pytest.mark.skipif(os.name != "posix", reason="POSIX user runtime path")
def test_default_journal_uses_local_user_runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("SIRUI_GUARD_RUNTIME_ROOT", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "user-runtime"))
    assert guard._trading_journal_path("guard-test.scope", tmp_path / "scratch") == tmp_path / "user-runtime/sirui-trading-events/guard-test.scope.jsonl"
