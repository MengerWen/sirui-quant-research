#!/usr/bin/env python3
"""Drain mysql clients and freeze/thaw an explicitly named guard scope."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lv2_snapshot_workspace/src"))
from sirui_trading_window import (BEIJING, FREEZE_WARNING_TIME, MYSQL_DRAIN_END,
                                  QUIET_WINDOW, is_trading_day, now_beijing)

KILL_SIGNAL = getattr(signal, "SIGKILL", 9)


def read_events(log):
    try:
        lines = Path(log).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def append_event(log, record):
    actual = datetime.fromtimestamp(float(record["epoch"]), BEIJING).isoformat()
    record = {"action": None, "source": "helper", "planned_at": actual, "actual_at": actual,
              "drain": {"seen": [], "terminated": [], "killed": []}, "elapsed_seconds": 0.0,
              "freeze_seconds": None, "test_override": False, **record}
    log.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        if os.write(fd, raw) != len(raw):
            raise OSError("incomplete trading-event write")
    finally:
        os.close(fd)


def timer_names(unit):
    return tuple(f"trading-{action}-{unit.removesuffix('.scope')}" for action in ("freeze", "thaw"))


def stop_timers(unit):
    subprocess.run(["systemctl", "--user", "stop", *(name + ".timer" for name in timer_names(unit))],
                   capture_output=True, timeout=10, check=False)


def scope_path(unit):
    info = subprocess.run(["systemctl", "--user", "show", unit, "--property=ControlGroup", "--value"],
                          capture_output=True, text=True, timeout=10, check=False)
    cg = info.stdout.strip()
    if not cg:
        return None
    return Path("/sys/fs/cgroup") / cg.lstrip("/")


def scope_mysql(scope, proc_root=Path("/proc")):
    found = {}
    for file in scope.rglob("cgroup.procs"):
        try:
            pids = file.read_text().split()
        except FileNotFoundError:
            continue
        for pid in pids:
            try:
                proc = proc_root / pid
                if (proc / "comm").read_text().strip() == "mysql":
                    # PID start ticks prevent signalling an unrelated reused PID.
                    found[int(pid)] = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
            except (FileNotFoundError, ProcessLookupError):
                continue
    return found


def frozen(scope, value):
    return f"frozen {value}" in (scope / "cgroup.events").read_text().splitlines()


def run_action(action, unit, log, *, planned_at=None, test_drain_seconds=None,
               now=now_beijing, sleep=time.sleep, resolve=scope_path,
               mysql=scope_mysql, send_signal=os.kill, cleanup=stop_timers, source="helper",
               planned_thaw_at=None, test_pause_grace_seconds=None):
    started = now()
    plan = planned_at or started.replace(hour=QUIET_WINDOW[action == "thaw"].hour,
                                         minute=QUIET_WINDOW[action == "thaw"].minute,
                                         second=0, microsecond=0)
    thaw_plan = planned_thaw_at or started.replace(hour=QUIET_WINDOW[1].hour,
                                                   minute=QUIET_WINDOW[1].minute, second=0, microsecond=0)
    scope = None
    drained = {"seen": [], "terminated": [], "killed": []}
    requested = None

    def emit(event, **extra):
        moment = now()
        record = {"event": event, "action": action, "unit": unit,
                  "planned_at": plan.isoformat(), "actual_at": moment.isoformat(),
                  "epoch": moment.timestamp(), "drain": drained,
                  "elapsed_seconds": (moment-started).total_seconds(),
                  "freeze_seconds": None if requested is None else (moment-requested).total_seconds(),
                  "test_override": test_drain_seconds is not None or planned_at is not None,
                  "source": source,
                  "planned_thaw_at": thaw_plan.isoformat(),
                  "pause_grace_seconds": 900 if test_pause_grace_seconds is None else test_pause_grace_seconds,
                  **extra}
        append_event(log, record)
        print(json.dumps(record, ensure_ascii=False), flush=True)

    def missing():
        emit("scope_missing")
        cleanup(unit)
        return 0

    if action == "freeze":
        emit("freeze_started")
    scope = resolve(unit)
    if scope is None or not scope.exists():
        return missing()
    if action == "freeze" and test_drain_seconds is None and not is_trading_day(started.date()):
        emit("non_trading_day")
        return 0
    if action == "freeze" and test_drain_seconds is None and started.time() >= QUIET_WINDOW[1]:
        emit("window_elapsed")
        return 0
    try:
        if action == "freeze":
            drain_end = (started + timedelta(seconds=test_drain_seconds) if test_drain_seconds is not None
                         else started.replace(hour=MYSQL_DRAIN_END.hour, minute=MYSQL_DRAIN_END.minute,
                                              second=0, microsecond=0))
            warning_at = (drain_end + timedelta(seconds=3) if test_drain_seconds is not None
                          else started.replace(hour=FREEZE_WARNING_TIME.hour, minute=FREEZE_WARNING_TIME.minute,
                                               second=0, microsecond=0))
            seen = set()
            while clients := mysql(scope):
                seen.update(clients)
                drained["seen"] = sorted(seen)
                if now() >= drain_end:
                    for pid, identity in clients.items():
                        if mysql(scope).get(pid) == identity:
                            try:
                                send_signal(pid, signal.SIGTERM)
                                drained["terminated"].append(pid)
                            except ProcessLookupError:
                                pass
                    sleep(5)
                    for pid, identity in clients.items():
                        if mysql(scope).get(pid) == identity:
                            try:
                                send_signal(pid, KILL_SIGNAL)
                                drained["killed"].append(pid)
                            except ProcessLookupError:
                                pass
                    break
                sleep(0.1)
                if not scope.exists():
                    return missing()
            if now() >= thaw_plan:
                emit("window_elapsed")
                return 0
            requested = now()
            (scope / "cgroup.freeze").write_text("1\n")
            emit("freeze_requested")
            warned = False
            while not frozen(scope, 1):
                if (scope / "cgroup.freeze").read_text().strip() == "0":
                    emit("freeze_cancelled")
                    return 0
                if not warned and now() >= warning_at:
                    emit("freeze_incomplete")
                    warned = True
                sleep(0.1)
            emit("frozen")
        else:
            (scope / "cgroup.freeze").write_text("0\n")
            while not frozen(scope, 0):
                sleep(0.1)
            emit("thaw")
            # A guard killed while frozen cannot clean its timers. Catch a
            # command/sentinel that finishes immediately after this thaw.
            until = now() + timedelta(seconds=10)
            while now() < until:
                if not scope.exists():
                    return missing()
                sleep(0.2)
        return 0
    except FileNotFoundError:
        return missing()
    except BaseException as exc:
        emit("action_error", error=str(exc))
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "thaw"))
    parser.add_argument("--unit", required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--test-planned-at", type=datetime.fromisoformat)
    parser.add_argument("--test-drain-seconds", type=float)
    parser.add_argument("--test-planned-thaw-at", type=datetime.fromisoformat)
    parser.add_argument("--test-pause-grace-seconds", type=float)
    args = parser.parse_args(argv)
    if not args.unit.startswith("guard-") or not args.unit.endswith(".scope") or "/" in args.unit:
        parser.error("target must be a guard-*.scope unit")
    if args.test_drain_seconds is not None and args.test_drain_seconds < 0:
        parser.error("test drain seconds must be non-negative")
    if args.test_pause_grace_seconds is not None and args.test_pause_grace_seconds < 0:
        parser.error("test pause grace must be non-negative")
    return run_action(args.action, args.unit, args.log, planned_at=args.test_planned_at,
                      test_drain_seconds=args.test_drain_seconds, planned_thaw_at=args.test_planned_thaw_at,
                      test_pause_grace_seconds=args.test_pause_grace_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
