from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import run_guarded as guard
import _trading_window as helper


def setup_backup(tmp_path, text="2026-10-09T08:52:00+08:00", events=()):
    args = guard._build_parser().parse_args(["--name", "test", "--memory-max", "1G", "--manifest-out", "pointer"])
    scope = tmp_path / "scope"
    scope.mkdir()
    (scope / "cgroup.freeze").write_text("0\n")
    (scope / "cgroup.events").write_text("frozen 0\n")
    log = tmp_path / "events.jsonl"
    clock = [datetime.fromisoformat(text)]
    for kind in events:
        helper.append_event(log, {"event": kind, "epoch": clock[0].timestamp()})
    calls = []
    class Worker:
        def is_alive(self):
            return False
    def launch(callback):
        callback()
        return Worker()
    backup = guard.TradingBackup(args, "guard-test.scope", scope, log, now=lambda: clock[0],
                                 action=lambda *a, **k: calls.append((a, k)), launch=launch)
    return backup, clock, calls


@pytest.mark.parametrize("text,events,count", [
    ("2026-10-09T08:51:59+08:00", (), 0),
    ("2026-10-09T08:52:00+08:00", (), 1),
    ("2026-10-09T08:56:59+08:00", ("freeze_started",), 0),
    ("2026-10-09T08:57:00+08:00", ("freeze_started",), 1),
    ("2026-10-09T08:57:00+08:00", ("freeze_started", "freeze_requested"), 0),
    ("2026-10-09T08:57:00+08:00", ("freeze_requested", "thaw"), 0),
    ("2026-10-10T08:57:00+08:00", (), 0),
    ("2026-10-01T08:57:00+08:00", (), 0),
    ("2026-10-09T09:35:00+08:00", (), 0),
])
def test_freeze_backup_checkpoints(tmp_path, text, events, count):
    backup, _, calls = setup_backup(tmp_path, text, events)
    backup.tick()
    assert len(calls) == count
    if calls:
        assert calls[0][0][0] == "freeze" and calls[0][1]["source"] == "guard_backup"


@pytest.mark.parametrize("text,events,count", [
    ("2026-10-09T09:35:59+08:00", ("freeze_requested",), 0),
    ("2026-10-09T09:36:00+08:00", ("freeze_requested",), 1),
    ("2026-10-09T09:36:00+08:00", (), 0),
])
def test_thaw_backup_requires_own_pending_request(tmp_path, text, events, count):
    backup, _, calls = setup_backup(tmp_path, text, events)
    (backup.scope / "cgroup.freeze").write_text("1\n")
    backup.tick()
    assert len(calls) == count
    if calls:
        assert calls[0][0][0] == "thaw"


def test_backup_failure_retries_after_thirty_seconds(tmp_path):
    backup, clock, calls = setup_backup(tmp_path)
    def failure(*a, **k):
        calls.append(a)
        raise OSError("injected control failure")
    backup.action = failure
    backup.tick()
    clock[0] += timedelta(seconds=29)
    backup.tick()
    assert len(calls) == 1
    clock[0] += timedelta(seconds=1)
    backup.tick()
    assert len(calls) == 2 and len(backup.status["errors"]) == 2


def test_thaw_can_cancel_a_pending_backup_freezer(tmp_path):
    backup, _, calls = setup_backup(tmp_path, "2026-10-09T09:36:00+08:00", ("freeze_requested",))
    class Busy:
        def is_alive(self):
            return True
    backup.workers["freeze"] = Busy()
    (backup.scope / "cgroup.freeze").write_text("1\n")
    backup.tick()
    assert calls[0][0][0] == "thaw"


def test_helper_interpreter_rejects_hdd_store_and_records_path(tmp_path, monkeypatch):
    base = tmp_path / "hdd-store/python"
    base.parent.mkdir()
    base.write_text("python")
    backup, _, _ = setup_backup(tmp_path)
    monkeypatch.setattr(guard.sys, "_base_executable", str(base))
    with pytest.raises(guard.GuardError, match="outside hdd-store"):
        guard._trading_helper_python(backup.args)
    assert guard._trading_manifest(backup.args, {})["helper_python"] == str(base.resolve())


def test_test_window_records_relative_checkpoints_and_skipped_timer(tmp_path, monkeypatch):
    backup, clock, _ = setup_backup(tmp_path, "2026-10-09T20:00:00+08:00")
    backup.args.trading_test_window = (clock[0], clock[0]+timedelta(seconds=20))
    backup.args.trading_test_skip_timer = ["freeze"]
    calls = []
    class Completed:
        returncode = 0
        stderr = ""
    monkeypatch.setattr(guard.subprocess, "run", lambda argv, **k: calls.append(argv) or Completed())
    guard._schedule_trading_timers(backup.args, backup.unit, backup.log)
    backup.tick()
    assert len(calls) == 1 and "trading-thaw-guard-test" in " ".join(calls[0])
    manifest = guard._trading_manifest(backup.args, {})
    assert manifest["test_skipped_timers"] == ["freeze"]
    assert manifest["backup"]["checkpoints"]["missing_started"] == "2026-10-09T20:00:02+08:00"


def test_concurrent_freeze_journals_deduct_the_union(tmp_path):
    import sirui_trading_window as window
    log = tmp_path / "events.jsonl"
    for kind, stamp in (("freeze_started", 1), ("freeze_requested", 2),
                        ("freeze_requested", 3), ("frozen", 4), ("frozen", 5), ("thaw", 10)):
        helper.append_event(log, {"event": kind, "epoch": stamp})
    assert window.pause_intervals([log], end=20) == [(2, 10)]
