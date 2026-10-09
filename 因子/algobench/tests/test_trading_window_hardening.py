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


def test_control_check_failure_is_recorded_without_stopping_the_guard(tmp_path, monkeypatch, capsys):
    backup, _, calls = setup_backup(tmp_path, "2026-10-09T08:57:00+08:00", ("freeze_started", "freeze_requested"))
    def unwritable(log, record):
        raise OSError("injected journal failure")
    monkeypatch.setattr(guard, "append_event", unwritable)
    backup.tick()
    backup.tick()
    assert backup.status["check_failures"] == 2
    assert backup.status["last_check_error"] == "OSError: injected journal failure"
    assert capsys.readouterr().err.count("TRADING CONTROL CHECK FAILED") == 1
    monkeypatch.setattr(guard, "append_event", helper.append_event)
    backup.tick()
    assert helper.read_events(backup.log)[-1]["event"] == "thaw_observed"
    assert not calls and guard._trading_manifest(backup.args, {})["backup"]["check_failures"] == 2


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


@pytest.mark.parametrize("requested,observed", [("0", True), ("1", False)])
def test_observed_thaw_uses_request_state_during_incomplete_freeze(tmp_path, requested, observed):
    backup, _, calls = setup_backup(tmp_path, "2026-10-09T08:57:00+08:00",
                                    ("freeze_started", "freeze_requested", "freeze_incomplete"))
    (backup.scope / "cgroup.freeze").write_text(requested)
    (backup.scope / "cgroup.events").write_text("frozen 0\n")
    backup.tick()
    kinds = [event["event"] for event in helper.read_events(backup.log)]
    assert ("thaw_observed" in kinds) is observed
    assert not calls
    if observed:
        assert helper.read_events(backup.log)[-1]["source"] == "guard"
        assert helper.read_events(backup.log)[-1]["drain"] == {"seen": [], "terminated": [], "killed": []}
        backup.tick()
        assert [event["event"] for event in helper.read_events(backup.log)].count("thaw_observed") == 1


def test_observed_thaw_closes_prior_day_request_on_closed_day(tmp_path):
    backup, clock, calls = setup_backup(tmp_path, "2026-10-09T08:57:00+08:00", ("freeze_requested",))
    clock[0] += timedelta(days=1)
    backup.tick()
    assert helper.read_events(backup.log)[-1]["event"] == "thaw_observed"
    assert not calls


@pytest.mark.parametrize("planned,grace,cap", [(None, None, 3600), (100, None, 1000), (100, 3, 103)])
def test_unclosed_pause_cap_and_late_end_preserve_advancing_clock(tmp_path, planned, grace, cap):
    import sirui_trading_window as window
    log = tmp_path / "events.jsonl"
    event = {"event": "freeze_requested", "epoch": 10}
    if planned is not None:
        event["planned_thaw_at"] = datetime.fromtimestamp(planned, window.BEIJING).isoformat()
    if grace is not None:
        event["pause_grace_seconds"] = grace
    helper.append_event(log, event)
    expected = 3610 if planned is None else cap
    assert window.pause_intervals([log], end=50) == [(10, 50)]
    assert window.pause_intervals([log], end=5000) == [(10, expected)]
    helper.append_event(log, {"event": "thaw_observed", "epoch": 6000})
    assert window.pause_intervals([log], end=6001) == [(10, expected)]
    assert window.pause_intervals([log], end=6001, bounded=False) == [(10, 6000)]


def test_unclosed_pause_does_not_absorb_next_day_pause(tmp_path):
    import sirui_trading_window as window
    log = tmp_path / "events.jsonl"
    def at(text):
        return datetime.fromisoformat(f"{text}+08:00")
    for day, end_event in (("2026-10-12", None), ("2026-10-13", "thaw")):
        helper.append_event(log, {"event": "freeze_requested", "epoch": at(f"{day}T08:55:00").timestamp(),
                                  "planned_thaw_at": at(f"{day}T09:35:00").isoformat(), "pause_grace_seconds": 900})
        if end_event:
            helper.append_event(log, {"event": end_event, "epoch": at(f"{day}T09:35:00").timestamp()})
    expected = [(at(f"{day}T08:55:00").timestamp(), at(f"{day}T{stop}").timestamp())
                for day, stop in (("2026-10-12", "09:50:00"), ("2026-10-13", "09:35:00"))]
    assert window.pause_intervals([log], end=at("2026-10-13T12:00:00").timestamp()) == expected


def test_concurrent_helpers_share_a_single_pause_and_plan(tmp_path):
    import concurrent.futures
    import sirui_trading_window as window
    backup, clock, _ = setup_backup(tmp_path, "2026-10-09T08:50:00+08:00")
    (backup.scope / "cgroup.events").write_text("frozen 1\n")
    def freeze(source):
        return helper.run_action("freeze", backup.unit, backup.log, now=lambda: clock[0],
                                 source=source, resolve=lambda unit: backup.scope, mysql=lambda scope: {})
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        assert list(pool.map(freeze, ("helper", "guard_backup"))) == [0, 0]
    events = helper.read_events(backup.log)
    assert len(events) == 6 and {event["source"] for event in events} == {"helper", "guard_backup"}
    assert all(event["planned_thaw_at"] == "2026-10-09T09:35:00+08:00" for event in events)
    clock[0] += timedelta(seconds=60)
    helper.append_event(backup.log, {"event": "thaw", "epoch": clock[0].timestamp()})
    assert window.pause_intervals([backup.log], end=clock[0].timestamp()) == [(clock[0].timestamp()-60, clock[0].timestamp())]


def test_confirmed_freeze_after_close_does_not_reopen_manifest_pause(tmp_path):
    import sirui_trading_window as window
    log = tmp_path / "events.jsonl"
    for kind, stamp in (("freeze_requested", 1), ("frozen", 2), ("thaw", 10), ("frozen", 11)):
        helper.append_event(log, {"event": kind, "epoch": stamp})
    assert window.pause_intervals([log], end=20, start_event="frozen", bounded=False) == [(2, 10)]


def test_backup_test_thaw_plan_and_cap_are_forwarded(tmp_path):
    backup, clock, calls = setup_backup(tmp_path, "2026-10-09T20:00:00+08:00")
    backup.args.trading_test_window = (clock[0]-timedelta(seconds=2), clock[0]+timedelta(seconds=20))
    backup.args.trading_test_pause_grace_seconds = 3
    backup.tick()
    assert calls[0][1]["planned_thaw_at"] == backup.args.trading_test_window[1]
    assert calls[0][1]["test_pause_grace_seconds"] == 3


def test_observation_tracks_each_day_of_a_long_lived_scope(tmp_path):
    backup, clock, _ = setup_backup(tmp_path, "2026-10-08T08:50:00+08:00", ("freeze_requested", "thaw"))
    clock[0] += timedelta(days=1)
    helper.append_event(backup.log, {"event": "freeze_requested", "epoch": clock[0].timestamp()})
    backup.tick()
    assert helper.read_events(backup.log)[-1]["event"] == "thaw_observed"


def test_synthetic_clock_probe_runs_and_emits_readable_samples(tmp_path):
    import subprocess
    from validate_trading_window_hardening import child_program
    path = tmp_path / "clock.jsonl"
    subprocess.run([sys.executable, "-c", child_program(path, 0.01)], check=True, timeout=10)
    sample = json.loads(path.read_text().splitlines()[0])
    assert sample.keys() == {"mono", "active"}
    assert sample["mono"] > 0 and sample["active"] > 0


def test_long_resource_poll_preserves_trading_checkpoint_latency(tmp_path):
    backup, moment, calls = setup_backup(tmp_path, "2026-10-09T08:51:59+08:00")
    elapsed = [0.0]
    def sleep(seconds):
        elapsed[0] += seconds
        moment[0] += timedelta(seconds=seconds)
    def freeze(*a, **k):
        calls.append(moment[0].isoformat())
        (backup.scope / "cgroup.events").write_text("frozen 1\n")
    backup.action = freeze
    backup.wait(60, clock=lambda: elapsed[0], sleep=sleep)
    assert calls == ["2026-10-09T08:52:00+08:00"]
    assert elapsed[0] == 60
