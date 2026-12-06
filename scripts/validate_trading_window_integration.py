#!/usr/bin/env python3
"""Validate freezing only newly created, uniquely named test scopes."""
from datetime import timedelta
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
from sirui_trading_window import calendar_expression, now_beijing, seconds_until_allowed
from _trading_window import scope_path, timer_names


def run(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    return {"argv": argv, "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


def wait_until(predicate, seconds=30):
    end = time.monotonic() + seconds
    while not predicate():
        if seconds_until_allowed():
            raise RuntimeError("entered actual trading quiet window")
        if time.monotonic() > end:
            raise TimeoutError("integration condition did not become true")
        time.sleep(0.1)


def units_for(name):
    result = run(["systemctl", "--user", "list-units", "--all", "--no-legend", "--plain", f"guard-{name}-*.scope"])
    return [line.split()[0] for line in result["stdout"].splitlines() if line.strip()]


def cpu_usage(scope):
    return int(dict(line.split() for line in (scope / "cpu.stat").read_text().splitlines())["usage_usec"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if seconds_until_allowed():
        parser.error("integration tests are prohibited during the actual trading window")
    args.output.mkdir(parents=True, exist_ok=False)
    evidence = {"account": os.environ["USER"], "started_at": now_beijing().isoformat(),
                "code_sha": run(["git", "rev-parse", "HEAD"])["stdout"].strip(),
                "calendar": [run(["systemd-analyze", "calendar", "--iterations=2", calendar_expression(action)])
                             for action in ("freeze", "thaw")], "cases": []}
    for case in ("cpu", "mysql", "guard_sigkill", "stop", "kill", "nested"):
        name = f"twf-{case}-{uuid.uuid4().hex[:8]}"
        pointer = args.output / f"{case}.pointer"
        freeze = now_beijing() + timedelta(seconds=5)
        thaw = freeze + timedelta(seconds=15 if case == "mysql" else 10)
        seconds = 14 if case == "mysql" else 9 if case == "cpu" else 6 if case in ("guard_sigkill", "nested") else 60
        mysql_code = ("import ctypes,signal,time; ctypes.CDLL(None).prctl(15,b'mysql',0,0,0); "
                      "signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)")
        cpu_code = ("import subprocess,sys,time; " +
                    (f"client=subprocess.Popen([sys.executable,'-c',{mysql_code!r}]); " if case == "mysql" else "") +
                    f"end=time.process_time()+{seconds}; exec('while time.process_time()<end: pass'); " +
                    ("client.wait(); " if case == "mysql" else "") + "sys.exit(7)")
        argv = [sys.executable, "scripts/run_guarded.py", "--name", name, "--memory-max", "128M",
                "--manifest-pointer", "--manifest-out", str(pointer), "--lock-name", name, "--poll-interval", "0.1",
                "--watchdog-timeout", "8", "--watchdog-check-interval", "1", "--watchdog-cpu-progress",
                "--watchdog-cpu-min-delta-seconds", "0.1", "--trading-test-window", freeze.isoformat(), thaw.isoformat(),
                "--trading-test-drain-seconds", "1", "--", sys.executable, "-c", cpu_code]
        if case == "nested":
            inner = argv.copy()
            inner[inner.index("--name")+1] = name + "-inner"
            inner[inner.index("--lock-name")+1] = name + "-inner"
            inner[inner.index("--manifest-out")+1] = str(args.output / "nested-inner.pointer")
            argv = argv[:argv.index("--")] + ["--", *inner]
            argv[argv.index("--watchdog-timeout")+1] = "30"
        log = (args.output / f"{case}.log").open("w")
        process = subprocess.Popen(argv, stdout=log, stderr=log, cwd=ROOT)
        unit = None
        record = {"case": case, "command": argv, "guard_pid": process.pid}
        try:
            wait_until(lambda: bool(units_for(name)))
            unit = units_for(name)[0]
            scope = scope_path(unit)
            record.update(unit=unit, cgroup=str(scope), started_at=now_beijing().isoformat())
            wait_until(lambda: scope.exists() and "frozen 1" in (scope / "cgroup.events").read_text(), 40)
            before = cpu_usage(scope)
            time.sleep(2)
            after = cpu_usage(scope)
            record.update(frozen_cpu_before=before, frozen_cpu_after=after)
            assert before == after, "CPU grew in a frozen scope"
            if case == "guard_sigkill":
                process.kill()
                record["guard_exit_code"] = process.wait(timeout=5)
                wait_until(lambda: not scope.exists(), 35)
                wait_until(lambda: not run(["systemctl", "--user", "list-timers", "--all", "--no-legend",
                                            *[name+".timer" for name in timer_names(unit)]])["stdout"].strip(), 15)
            elif case in ("stop", "kill"):
                if case == "stop":
                    record["stop"] = run(["systemctl", "--user", "stop", unit])
                    assert record["stop"]["exit_code"] == 0
                else:
                    (scope / "cgroup.kill").write_text("1\n")
                wait_until(lambda: not scope.exists() or not (scope / "cgroup.procs").read_text().strip(), 10)
                record["guard_exit_code"] = process.wait(timeout=20)
            else:
                record["guard_exit_code"] = process.wait(timeout=50)
                assert record["guard_exit_code"] == 7
                manifest_path = Path(pointer.read_text().strip())
                manifest = json.loads(manifest_path.read_text())
                record["manifest"] = str(manifest_path)
                record["manifest_data"] = manifest
                assert manifest["trading_window"]["frozen_seconds"] >= 2
                if case == "mysql":
                    assert any(event["drain"]["killed"] for event in manifest["trading_window"]["helper_events"])
            record["remaining_timers"] = run(["systemctl", "--user", "list-timers", "--all", "--no-legend",
                                                *[name+".timer" for name in timer_names(unit)]])
            assert not record["remaining_timers"]["stdout"].strip()
            if case == "nested":
                inner = json.loads(Path((args.output / "nested-inner.pointer").read_text().strip()).read_text())
                assert inner["exit_code"] == 7 and inner["trading_window"]["frozen_seconds"] >= 2
                record["inner_manifest"] = inner
            record["passed"] = True
        except BaseException as exc:
            record["passed"] = False
            record["error"] = repr(exc)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=30)
            log.close()
            evidence["cases"].append(record)
            (args.output / "integration.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    evidence["finished_at"] = now_beijing().isoformat()
    evidence["passed"] = True
    (args.output / "integration.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"passed": True, "evidence": str(args.output / "integration.json")}))


if __name__ == "__main__":
    main()
