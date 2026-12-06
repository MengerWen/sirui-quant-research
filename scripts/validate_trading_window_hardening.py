#!/usr/bin/env python3
"""Validate guard backup and clock recovery using only new synthetic test scopes."""
from datetime import timedelta
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
from sirui_trading_window import now_beijing, seconds_until_allowed
from _trading_window import read_events
from run_guarded import _stop_trading_timers
from validate_trading_window_integration import run, units_for, scope_path, cpu_usage, wait_until


def child_program(clock_log, cpu_seconds=18):
    return f"""import json, sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'lv2_snapshot_workspace/src')!r})
from sirui_trading_window import active_monotonic
path = Path({str(clock_log)!r})
stop = time.process_time() + {cpu_seconds!r}
last = 0
while time.process_time() < stop:
    if time.monotonic() - last > 0.15:
        last = time.monotonic()
        with path.open('a') as stream:
            stream.write(json.dumps({{'mono': last, 'active': active_monotonic()}}) + '\\n')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if seconds_until_allowed():
        parser.error("hardening tests are prohibited during the actual trading window")
    args.output.mkdir(parents=True, exist_ok=False)
    evidence = {"code_sha": run(["git", "rev-parse", "HEAD"])["stdout"].strip(),
                "account": os.environ["USER"], "started_at": now_beijing().isoformat(), "cases": []}
    for case in ("missing_freeze", "missing_thaw", "manual_thaw", "orphan_pause_cap"):
        name = f"twfh-{case}-{uuid.uuid4().hex[:8]}"
        pointer = args.output / f"{case}.pointer"
        clock_log = args.output / f"{case}.clock.jsonl"
        freeze = now_beijing() + timedelta(seconds=5)
        thaw = freeze + timedelta(seconds=7 if case == "orphan_pause_cap" else 15)
        child = child_program(clock_log)
        argv = [sys.executable, "scripts/run_guarded.py", "--name", name, "--memory-max", "128M",
                "--lock-name", name, "--manifest-pointer", "--manifest-out", str(pointer), "--poll-interval", "0.1",
                "--watchdog-timeout", "8", "--watchdog-check-interval", "1", "--watchdog-cpu-progress",
                "--watchdog-cpu-min-delta-seconds", "0.1", "--trading-test-window", freeze.isoformat(), thaw.isoformat()]
        if case in ("missing_freeze", "missing_thaw", "orphan_pause_cap"):
            argv += ["--trading-test-skip-timer", "freeze" if case == "missing_freeze" else "thaw"]
        if case == "orphan_pause_cap":
            argv += ["--trading-test-pause-grace-seconds", "3"]
        argv += ["--", sys.executable, "-c", child]
        record = {"case": case, "command": argv, "freeze_at": freeze.isoformat(), "thaw_at": thaw.isoformat()}
        unit = None
        with (args.output / f"{case}.log").open("w") as log:
            process = subprocess.Popen(argv, cwd=ROOT, stdout=log, stderr=log)
            try:
                wait_until(lambda: bool(units_for(name)))
                unit = units_for(name)[0]
                scope = scope_path(unit)
                journal = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "sirui-trading-events" / f"{unit}.jsonl"
                record.update(unit=unit, journal=str(journal), guard_pid=process.pid)
                if case == "manual_thaw":
                    service = f"trading-freeze-{unit.removesuffix('.scope')}.service"
                    def service_registered():
                        record["exec_start"] = run(["systemctl", "--user", "show", service, "-p", "ExecStart"])
                        return bool(record["exec_start"]["stdout"].strip())
                    wait_until(service_registered, 10)
                    assert "/usr/bin/python3.14 -I" in record["exec_start"]["stdout"]
                wait_until(lambda: scope.exists() and "frozen 1" in (scope / "cgroup.events").read_text(), 30)
                before = cpu_usage(scope)
                time.sleep(2)
                after = cpu_usage(scope)
                record.update(cpu_before=before, cpu_after=after)
                assert before == after
                if case in ("manual_thaw", "orphan_pause_cap"):
                    if case == "orphan_pause_cap":
                        process.kill()
                        record["guard_exit_code"] = process.wait(timeout=5)
                    record["manual_thaw"] = run(["systemctl", "--user", "thaw", unit])
                    assert record["manual_thaw"]["exit_code"] == 0
                    if case == "manual_thaw":
                        wait_until(lambda: any(e["event"] == "thaw_observed" for e in read_events(journal)), 5)
                        first = read_events(clock_log)[-1]
                        time.sleep(1)
                        second = read_events(clock_log)[-1]
                        record["active_after_manual_thaw_delta"] = second["active"]-first["active"]
                        assert record["active_after_manual_thaw_delta"] > 0.5
                        assert (scope / "cgroup.freeze").read_text().strip() == "0"
                    else:
                        wait_until(lambda: now_beijing() >= thaw+timedelta(seconds=4), 20)
                        samples = read_events(clock_log)
                        a, b = samples[-1], samples[-4]
                        record["active_after_cap_delta"] = a["active"]-b["active"]
                        assert record["active_after_cap_delta"] > 0.2
                        assert not any(e["event"] in ("thaw", "thaw_observed") for e in read_events(journal))
                if case != "orphan_pause_cap":
                    record["guard_exit_code"] = process.wait(timeout=60)
                    assert record["guard_exit_code"] == 0
                    record["manifest_path"] = pointer.read_text().strip()
                    record["manifest"] = json.loads(Path(record["manifest_path"]).read_text())
                else:
                    wait_until(lambda: not scope.exists(), 35)
                record["events"] = read_events(journal)
                record["clock_samples"] = read_events(clock_log)
                if case.startswith("missing_"):
                    expected = "freeze_requested" if case == "missing_freeze" else "thaw"
                    assert any(e["event"] == expected and e["source"] == "guard_backup" for e in record["events"])
                record["passed"] = True
            except BaseException as exc:
                record.update(passed=False, error=repr(exc))
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=30)
                if unit:
                    _stop_trading_timers(unit)
                    record["cleanup_scope"] = run(["systemctl", "--user", "stop", unit])
                    record["remaining_timers"] = run(["systemctl", "--user", "list-timers", "--all", "--no-legend", f"trading-*-{unit.removesuffix('.scope')}.timer"])
                    assert not record["remaining_timers"]["stdout"].strip()
                evidence["cases"].append(record)
                (args.output / "hardening.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n")
    evidence.update(passed=True, finished_at=now_beijing().isoformat())
    (args.output / "hardening.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps({"passed": True, "evidence": str(args.output / "hardening.json")}))


if __name__ == "__main__":
    main()
