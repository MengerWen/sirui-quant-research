if(NOT IS_ABSOLUTE "${ORACLE_PYTHON}" OR NOT IS_ABSOLUTE "${GUARD}")
    message(FATAL_ERROR "The frozen comparison needs absolute Python and sirui_guard executable paths")
endif()
get_filename_component(REPO "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)
set(REFERENCE [=[
import contextlib
from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

root, guard_exe = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / "scripts"))
os.environ["SIRUI_TRADING_WINDOW_ENGINE"] = "python"
import run_guarded as oracle
import _trading_window as helper
import sirui_trading_window as trading

env = {**os.environ, "PATH": "", "SIRUI_TRADING_WINDOW_ENGINE": "python"}

def guard(*argv, expected=0):
    outcome = subprocess.run([str(guard_exe), *argv], cwd=root, env=env,
                             capture_output=True, encoding="utf-8", timeout=10)
    assert outcome.returncode == expected, (argv, outcome.returncode, outcome.stderr)
    return json.loads(outcome.stdout) if outcome.stdout else None

def await_file(path, process):
    deadline = time.monotonic() + 5
    while not path.is_file():
        assert process.poll() is None and time.monotonic() < deadline, path
        time.sleep(0.01)

def sentinel_run(work, implementation, start):
    work.mkdir()
    ready, gate, release, code, timing, entered, proceed = (
        work / name for name in ("ready", "start", "release", "exit-code", "timing", "entered", "proceed"))
    journal, ancestor = work / "guard.jsonl", work / "ancestor.jsonl"
    command = ["/bin/sh", "-c", 'read score < /proc/self/oom_score_adj; [ "$score" = 1000 ] || exit 91; '
               ': > "$1"; while [ ! -e "$2" ]; do /bin/sleep 0.02; done; exit 17',
               "sentinel-probe", str(entered), str(proceed)]
    argv = [*implementation, "--ready-file", str(ready), "--start-file", str(gate),
            "--release-file", str(release), "--exit-code-file", str(code),
            "--command-timing-file", str(timing), "--guard-pid", str(os.getpid()),
            "--start-timeout", "5" if start else "0.1", "--timeout", "5", "--", *command]
    with subprocess.Popen(argv, env={**env, "SIRUI_TRADING_EVENT_LOGS": json.dumps([str(journal), str(ancestor)])}) as process:
        try:
            await_file(ready, process)
            assert not entered.exists(), "ready must leave the child behind the gate"
            if not start:
                assert process.wait(timeout=5) == 125 and code.read_text().strip() == "125"
                assert not entered.exists() and not timing.exists()
                return None
            gate.touch()
            await_file(entered, process)
            begin = time.time()
            for path, events in ((journal, (("freeze_requested", 0), ("frozen", 0.1), ("thaw", 0.3))),
                                 (ancestor, (("freeze_requested", 0.2), ("thaw_observed", 0.4)))):
                for event, relative in events:
                    helper.append_event(path, {"event": event, "epoch": begin + relative})
            time.sleep(0.45)
            proceed.touch()
            await_file(code, process)
            assert process.poll() is None and code.read_text().strip() == "17"
            receipt = json.loads(timing.read_text(encoding="utf-8"))
            assert receipt.pop("command") == command
            assert receipt["start_epoch"] <= begin and receipt["end_epoch"] >= begin + 0.4
            pauses = trading.pause_intervals([journal, ancestor], end=receipt["end_epoch"])
            assert pauses == [(begin, begin + 0.4)], pauses
            raw, active = receipt["raw_wall_seconds"], receipt["active_wall_seconds"]
            assert raw > active >= 0 and abs(raw - active - 0.4) < 0.1, receipt
            release.touch()
            assert process.wait(timeout=5) == 17
        finally:
            if process.poll() is None:
                proceed.touch()
                release.touch()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
    return receipt.keys(), receipt["schema_version"], receipt["exit_code"], receipt["boundary"]

def compare_missing_scope(work):
    tools = work / "no-python-tools"
    tools.mkdir()
    control = tools / "systemctl"
    control.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$CONTROL_CALLS"\n', encoding="utf-8")
    control.chmod(0o700)
    unit = "guard-test-missing.scope"
    for verb in ("freeze", "thaw"):
        native_log, python_log, calls = (work / (verb + suffix) for suffix in (".native", ".python", ".trace"))
        variables = {"PATH": str(tools), "CONTROL_CALLS": str(calls)}
        with patch.dict(os.environ, variables), contextlib.redirect_stdout(io.StringIO()):
            assert helper.run_action(verb, unit, python_log) == 0
        python_calls = calls.read_text(encoding="utf-8")
        calls.write_text("", encoding="utf-8")
        result = subprocess.run([str(guard_exe), verb, "--unit", unit, "--log", str(native_log)],
                                env={**env, **variables}, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert calls.read_text(encoding="utf-8") == python_calls
        native_events, python_events = helper.read_events(native_log), helper.read_events(python_log)
        assert [json.loads(line) for line in result.stdout.splitlines()] == native_events
        assert [item["event"] for item in native_events] == (
            ["freeze_started", "scope_missing"] if verb == "freeze" else ["scope_missing"])
        for records in (native_events, python_events):
            for event in records:
                assert abs(datetime.fromisoformat(event.pop("actual_at")).timestamp() - event.pop("epoch")) < 1e-5
                assert event.pop("elapsed_seconds") >= 0
                # Freeze/thaw today may cross Beijing midnight between the two processes.
                for key in ("planned_at", "planned_thaw_at"):
                    event[key] = datetime.fromisoformat(event[key]).timetz()
        assert native_events == python_events, (native_events, python_events)

with tempfile.TemporaryDirectory(prefix="sirui-guard-oracle-") as raw:
    work = Path(raw)
    env["SIRUI_GUARD_RUNTIME_ROOT"] = str(work)
    env["SIRUI_SCRATCH_ROOT"] = str(work / "scratch")

    windows = (
        ("2026-11-24T08:49:59.999999+08:00", 0),
        ("2026-11-24T08:49:00+08:00", 59.99),
        ("2026-11-24T08:49:00+08:00", 60),
        ("2026-11-24T00:50:00+00:00", 0),
        ("2026-11-24T09:34:59.999999+08:00", 0),
        ("2026-11-24T09:35:00+08:00", 0),
        ("2026-11-22T09:00:00+08:00", 0),
        ("2026-10-01T09:01:00+08:00", 0),
        ("2039-04-01T09:01:00+08:00", 0),
    )
    for text, budget in windows:
        moment = datetime.fromisoformat(text)
        out = guard("window", "--at", text, "--query-budget-seconds", str(budget))
        wait = trading.seconds_until_allowed(moment, query_budget_seconds=budget)
        day = moment.astimezone(trading.BEIJING).date()
        day_status = 0 if not trading.is_trading_day(day) else (1 if str(day.year) in trading.calendar() else 2)
        assert out["wait_seconds"] == wait and out["status"] == day_status, (text, budget, out, wait)

    lock_path = work / "scratch" / "locks" / "interop.lock"
    held = oracle._acquire_lock(lock_path)
    try:
        assert guard("lock-status", "--lock-name", "interop", expected=3)["state"] == "busy"
    finally:
        held.close()
    assert guard("lock-status", "--lock-name", "interop")["state"] == "available"

    common = ["--name", "a3-oracle", "--memory-max", "100G", "--memory-high", "90G",
              "--memory-swap-max", "0", "--cpu-quota", "1600%", "--manifest-out", str(work / "pointer")]
    command = ["business command", "space and punctuation ; $", "lower", "--child-name"]
    parser = oracle._build_parser()
    args = parser.parse_args(common + ["--trading-window", "off", "--", *command])
    plan = guard(*common, "--trading-window", "off", "--dry-run", "--", *command)
    calls = []
    class BeforeSpawn(Exception):
        pass
    def capture(argv, **kwargs):
        calls.append(argv)
        raise BeforeSpawn
    with patch.dict(os.environ, {"SIRUI_GUARD_RUNTIME_ROOT": raw}, clear=False):
        with patch.object(oracle, "_spawn", capture):
            with contextlib.suppress(BeforeSpawn):
                oracle._run_systemd(args, command, work, work)
    frozen = calls.pop()
    observed = plan["scope_argv"]
    def normalized_scope(call):
        divider = call.index("--")
        prefix = call[:divider]
        prefix[3] = "--unit=<unit>"
        sentinel = call[divider + 3:]
        end = sentinel.index("--")
        pairs = dict(zip(sentinel[:end:2], sentinel[1:end:2]))
        for flag, value in pairs.items():
            if flag.endswith("-file"):
                pairs[flag] = Path(value).name
        pairs["--guard-pid"] = "<pid>"
        return prefix, pairs, sentinel[end + 1:]
    assert normalized_scope(frozen) == normalized_scope(observed)
    assert plan["timer_argv"] == [] and not (work / "pointer").exists()

    configs = (
        [],
        ["--trading-test-window", "2026-11-24T08:45:01+08:00", "2026-11-24T08:48:12+08:00",
         "--trading-test-drain-seconds", "0", "--trading-test-pause-grace-seconds", "4",
         "--trading-test-skip-timer", "freeze"],
    )
    def accept(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    for config in configs:
        args = parser.parse_args(common + config + ["--", *command])
        plan = guard(*common, *config, "--dry-run", "--", *command)
        calls.clear()
        with patch.object(oracle.subprocess, "run", accept), patch.object(oracle, "_trading_remaining", lambda args: 0):
            oracle._schedule_trading_timers(args, plan["scope_unit"], Path(plan["event_log"]))
        def normalized_timer(call, helper_words):
            end = call.index("--")
            action = call[end + 1 + helper_words:]
            pairs = dict(zip(action[1::2], action[2::2]))
            for key in ("--test-drain-seconds", "--test-pause-grace-seconds"):
                if key in pairs:
                    pairs[key] = float(pairs[key])
            return call[:end], action[0], pairs
        assert [normalized_timer(call, 3) for call in calls] == [
            normalized_timer(call, 1) for call in plan["timer_argv"]]

    validation = (["--memory-swap-max", "1"], ["--memory-high", "101G"], ["--name", "../bad"],
                  ["--lock-name", "../bad"], ["--watchdog-timeout", "1"], ["--cpu-quota", "0%"])
    for tail in validation:
        with contextlib.redirect_stderr(open(os.devnull, "w")):
            try:
                oracle.main([*common, *tail, "--trading-window", "off", "--", "never-exec"])
            except SystemExit as error:
                assert error.code == 2
            else:
                raise AssertionError(tail)
        guard(*common, *tail, "--dry-run", "--", "never-exec", expected=2)
    assert not (work / "pointer").exists()

    if sys.platform.startswith("linux"):
        compare_missing_scope(work)
        python = [sys.executable, "-I", "-B", str(root / "scripts" / "_guard_sentinel.py")]
        native = [str(guard_exe), "sentinel"]
        for start in (False, True):
            expected = sentinel_run(work / ("python-sentinel-" + str(start)), python, start)
            actual = sentinel_run(work / ("native-sentinel-" + str(start)), native, start)
            assert actual == expected
        print("PASS frozen Linux oracle: freeze/thaw missing-scope events and timer cleanup, sentinel gate, timeout, exit, release, OOM preference and merged pause timing")

print("PASS frozen oracle: 9 calendar/budget cases, legacy shared lock busy/released, scope and sentinel argv, standard and overridden timer argv, 6 rejected option cases")
]=])

execute_process(COMMAND "${ORACLE_PYTHON}" -I -B -X utf8 -c "${REFERENCE}" "${REPO}" "${GUARD}"
    RESULT_VARIABLE status)
if(NOT status EQUAL 0)
    message(FATAL_ERROR "Frozen Python contract comparison failed (${status})")
endif()
