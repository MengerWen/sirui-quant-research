"""体检输入、边界、只读语义和远端探测的离线验收。"""
import json
import os
from pathlib import Path
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wave_healthcheck as hc


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def moment(value="2026-12-07T09:00:00+08:00"):
    return hc.beijing_timestamp(value)


@pytest.fixture
def holidays(tmp_path):
    return write_json(tmp_path / "trading_holidays.json", {
        "years": {"2026": {"sources": ["announcement"],
                           "closed_ranges": [["2026-10-01", "2026-10-07"]]}}
    })


@pytest.mark.parametrize(("value", "weekend", "holiday", "trading", "freeze"), [
    ("2026-12-07T08:49:00+08:00", False, False, True, False),
    ("2026-12-07T08:50:00+08:00", False, False, True, True),
    ("2026-12-07T09:40:00+08:00", False, False, True, True),
    ("2026-12-07T09:40:00.000001+08:00", False, False, True, False),
    ("2026-12-07T09:41:00+08:00", False, False, True, False),
    ("2026-12-06T09:00:00+08:00", True, False, False, False),
    ("2026-10-01T09:00:00+08:00", False, True, False, False),
    ("2026-10-07T09:00:00+08:00", False, True, False, False),
    ("2026-10-08T09:00:00+08:00", False, False, True, True),
    ("2026-10-03T09:00:00+08:00", True, True, False, False),
    ("2026-12-07T00:50:00Z", False, False, True, True),
    ("2026-12-07T08:50:00", False, False, True, True),
])
def test_trading_freeze(holidays, value, weekend, holiday, trading, freeze):
    anomalies = []
    actual = hc.trading_freeze(moment(value), holidays, anomalies)
    assert actual == {
        "date": moment(value).date().isoformat(),
        "is_weekend": weekend, "is_holiday": holiday, "is_trading_day": trading,
        "in_freeze_window_0850_0940": freeze, "exempt_20m_silence_kill": freeze,
        "holidays_path": str(holidays), "holidays_loaded": True,
    }
    assert anomalies == []


@pytest.mark.parametrize("content", [None, "{broken", "{}", "[]", '{"years":[]}',
    '{"years":{"2026":{"closed_ranges":[["2026-12-07","2026-01-01"]]}}}',
    '{"years":{"2026":{"closed_ranges":[[42,"2026-12-07"]]}}}'])
def test_bad_calendar_is_conservative(tmp_path, content):
    path = tmp_path / "holidays.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    anomalies = []
    actual = hc.trading_freeze(moment(), path, anomalies)
    assert actual["holidays_loaded"] is False
    assert actual["is_trading_day"] is True
    assert actual["exempt_20m_silence_kill"] is True
    assert anomalies[0]["code"] == "HOLIDAYS_UNAVAILABLE"
    assert not hc.trading_freeze(moment("2026-12-06T09:00:00"), path, [])["is_trading_day"]


def test_unknown_calendar_year(holidays):
    anomalies = []
    actual = hc.trading_freeze(moment("2027-01-04T09:00:00"), holidays, anomalies)
    assert actual["holidays_loaded"] is False
    assert actual["exempt_20m_silence_kill"] is True
    assert anomalies[0]["code"] == "HOLIDAYS_YEAR_MISSING"


@pytest.mark.parametrize(("drive", "free", "total", "status"), [
    ("C", 10 * hc.GIB - 1, 100 * hc.GIB, "red"),
    ("C", 10 * hc.GIB, 100 * hc.GIB, "green"),
    ("D", 10 * hc.GIB - 1, 100 * hc.GIB, "red"),
    ("D", 10 * hc.GIB, 100 * hc.GIB, "green"),
    ("E", 10 * hc.GIB - 1, 600 * hc.GIB, "red"),
    ("E", 10 * hc.GIB, 600 * hc.GIB, "yellow"),
    ("E", 120 * hc.GIB - 1, 500 * hc.GIB, "yellow"),
    ("E", 120 * hc.GIB, 600 * hc.GIB, "green"),
    ("E", 120 * hc.GIB, 600 * hc.GIB + 1, "yellow"),
    ("E", 121 * hc.GIB, 700 * hc.GIB, "yellow"),
    ("E", 150 * hc.GIB, 700 * hc.GIB, "green"),
])
def test_disks_exact_thresholds(monkeypatch, drive, free, total, status):
    monkeypatch.setattr(hc, "drive_path", Path)
    monkeypatch.setattr(hc.shutil, "disk_usage", lambda _: SimpleNamespace(total=total, used=total-free, free=free))
    anomalies = []
    actual = hc.check_disks([drive], anomalies)[drive]
    assert actual == dict(free_gib=round(free/hc.GIB, 3), total_gib=round(total/hc.GIB, 3),
                          free_pct=round(100*free/total, 3), status=status)
    assert [a["code"] for a in anomalies] == ([] if status == "green" else [f"DISK_{status.upper()}"])


def test_disk_unavailable(monkeypatch):
    monkeypatch.setattr(hc, "drive_path", Path)
    monkeypatch.setattr(hc.shutil, "disk_usage", Mock(side_effect=OSError("missing volume")))
    anomalies = []
    result = hc.check_disks(["E"], anomalies)["E"]
    assert result == dict(free_gib=None, total_gib=None, free_pct=None, status="red")
    assert anomalies[0]["code"] == "DISK_UNAVAILABLE"


def task(task_id, status="running", thread_id="t1"):
    return dict(task_id=task_id, status=status, thread_id=thread_id,
                title=f"工单 {task_id}", branch=f"wip/{task_id}")


def lease(task_id="F1", owner="t1", expires="2026-12-07T10:00:00+08:00"):
    return dict(task_id=task_id, owner_thread_id=owner, expires_at=expires)


def lease_doc(resources, wave="test"):
    return dict(wave=wave, wave_status="running", resources={
        key: dict(guard_mode="shared_guard_mutex" if key in hc.SERVER_ALIASES else "shared_compile_slots_8",
                  active_leases=leases, queue=["queued-only"])
        for key, leases in resources.items()})


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "_control"
    write_json(root / "run_manifest.json", dict(
        schema_version=1, wave="test", wave_status="running", orchestrator_thread_id="total",
        watchdog_task_id="watchdog", tasks=[
            task("F1"), task("done", "completed", "finished"),
            task("waiting", "pending_batch1", None),
        ]))
    write_json(root / "leases.json", lease_doc({"sirui-server-wangly": [lease()]}))
    return root


def test_control_manifest_and_lease_fields(control):
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)
    assert actual["wave"] == "test"
    assert actual["wave_status"] == "running"
    assert actual["orchestrator_thread_id"] == "total"
    assert actual["watchdog_task_id"] == "watchdog"
    assert actual["running_tasks"] == [dict(task_id="F1", thread_id="t1", title="工单 F1", branch="wip/F1")]
    assert actual["lease_audit"] == [dict(
        source_file=str(control / "leases.json"), resource="sirui-server-wangly",
        task_id="F1", owner_thread_id="t1", expires_at="2026-12-07T10:00:00+08:00",
        ttl_expired=False, fencing_required=True)]
    assert anomalies == []


@pytest.mark.parametrize("filename", ["run_manifest.json", "leases.json"])
def test_bad_control_json_reports_error_and_preserves_other_evidence(control, filename):
    (control / filename).write_text("{broken", encoding="utf-8")
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)
    assert "CONTROL_JSON_INVALID" in [a["code"] for a in anomalies]
    assert bool(actual["lease_audit"]) == (filename == "run_manifest.json")
    assert bool(actual["running_tasks"]) == (filename == "leases.json")


@pytest.mark.parametrize(("expiry", "expired", "code"), [
    ("2026-12-07T08:59:59+08:00", True, "LEASE_TTL_EXPIRED"),
    ("2026-12-07T01:00:00Z", True, "LEASE_TTL_EXPIRED"),
    ("2026-12-07T09:00:01+08:00", False, None),
    ("invalid", None, "LEASE_TTL_INVALID"),
    (None, None, "LEASE_TTL_INVALID"),
])
def test_ttl_does_not_release(control, expiry, expired, code):
    path = write_json(control / "leases.json", lease_doc({"sirui-server-wangly": [lease(expires=expiry)]}))
    original = path.read_bytes()
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)["lease_audit"]
    assert len(actual) == 1
    assert actual[0]["ttl_expired"] is expired
    assert actual[0]["fencing_required"] is True
    assert [a["code"] for a in anomalies] == ([code] if code else [])
    assert path.read_bytes() == original


@pytest.mark.parametrize(("task_id", "owner", "conflict"), [
    ("EXTERNAL:F1", "t1", False),
    ("EXTERNAL:F1", "other", True),
    ("F2", "other", True),
    ("F2", "t1", True),
])
def test_cross_wave_conflicts_and_mirror(control, task_id, owner, conflict):
    child = control / "v4-break10"
    write_json(child / "leases.json", lease_doc({"wangly_compute_guard": [lease(task_id, owner)]}, wave="v4"))
    # 只扫描下一层，且忽略归档目录。
    write_json(control / "_archive_old" / "leases.json", lease_doc({"sirui-server-wangly": [lease("old", "old")]}))
    write_json(child / "nested" / "leases.json", lease_doc({"sirui-server-wangly": [lease("nested", "nested")]}))
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)
    assert len(actual["lease_audit"]) == 2
    assert any(a["code"] == "LEASE_CONFLICT" for a in anomalies) is conflict
    assert all(a["severity"] == "critical" for a in anomalies)


def test_child_running_tasks_and_nonexclusive_shared_slots(control):
    child = control / "v4-break10"
    write_json(child / "run_manifest.json", dict(wave="v4", wave_status="running",
               tasks=[task("F1-copy"), task("V4", thread_id="t2")]))
    write_json(child / "leases.json", lease_doc({"local_wsl": [lease("L1", "t3"), lease("L2", "t4")]}, wave="v4"))
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)
    assert [row["thread_id"] for row in actual["running_tasks"]] == ["t1", "t2"]
    assert len(actual["lease_audit"]) == 3
    assert all(not row["fencing_required"] for row in actual["lease_audit"] if row["resource"] == "local_wsl")
    assert anomalies == []


def test_control_schema_and_wave_mismatch(control):
    write_json(control / "run_manifest.json", dict(wave="test", wave_status="running", tasks=[None, task("bad", thread_id=None)]))
    write_json(control / "leases.json", dict(wave="other", wave_status="completed", resources={"bad": []}))
    anomalies = []
    hc.check_control(control, moment(), anomalies)
    assert {a["code"] for a in anomalies} == {"CONTROL_SCHEMA_INVALID", "RUNNING_TASK_MISSING_THREAD", "CONTROL_WAVE_MISMATCH"}


QUOTA = "Disk quotas for user wangly (uid 1000):\nFilesystem blocks quota limit grace files quota limit grace\n/dev/sda1 7000000 9000000 10000000 123 0 0\n"


def remote_reply(lock=False, pids=None, quota=QUOTA):
    return SimpleNamespace(stdout=json.dumps(dict(lock_held=lock, active_guard_pids=[] if pids is None else pids, quota=quota)))


@pytest.mark.parametrize(("lock", "pids", "free"), [
    (False, [], True),
    (True, [], False),
    (False, ["1234"], False),
    (True, ["1234", "99"], False),
])
def test_remote_fencing_success(monkeypatch, lock, pids, free):
    runner = Mock(return_value=remote_reply(lock, pids))
    monkeypatch.setattr(hc.subprocess, "run", runner)
    anomalies = []
    result = hc.check_remote_server("sirui-server-wangly", 2.5, anomalies)
    assert result == dict(probe_ok=True, lock_held=lock, active_guard_pids=pids,
                          quota_avail_gib=round(3000000/1024**2, 3), fenced_free=free, error=None)
    assert anomalies == []
    args, kwargs = runner.call_args
    assert args[0][-2:] == ["sirui-server-wangly", "env LC_ALL=C python3 -I -B -"]
    assert "BatchMode=yes" in args[0] and "StrictHostKeyChecking=yes" in args[0]
    assert kwargs["timeout"] == 2.5 and kwargs["check"] and kwargs["input"] == hc.REMOTE_PROBE
    assert "flock(" not in hc.REMOTE_PROBE and 'open("w' not in hc.REMOTE_PROBE


@pytest.mark.parametrize("response", [
    subprocess.TimeoutExpired("ssh", 1),
    subprocess.CalledProcessError(255, "ssh", stderr="connection failed"),
    OSError("ssh missing"),
    SimpleNamespace(stdout=""),
    remote_reply(lock=None),
    remote_reply(pids="123"),
    remote_reply(pids=["not-a-pid"]),
    remote_reply(quota="quota unavailable"),
    remote_reply(quota=QUOTA + "/dev/sdb1 1 1000 2000\n"),
])
def test_remote_fencing_failure_is_closed(monkeypatch, response):
    if isinstance(response, Exception):
        runner = Mock(side_effect=response)
    else:
        runner = Mock(return_value=response)
    monkeypatch.setattr(hc.subprocess, "run", runner)
    anomalies = []
    result = hc.check_remote_server("sirui-server-wenjie", 1, anomalies)
    assert result["probe_ok"] is False and result["fenced_free"] is False
    assert result["error"]
    assert result["lock_held"] is None
    assert anomalies[0]["code"] == "REMOTE_FENCING_FAILED"
    assert anomalies[0]["severity"] == "critical"


@pytest.mark.parametrize("pretty", [False, True])
def test_cli_readonly_and_remote_opt_in(control, holidays, monkeypatch, capsys, pretty):
    monkeypatch.setattr(hc, "drive_path", Path)
    snapshot = {path: path.read_bytes() for path in control.rglob("*.json")}
    ssh = Mock(side_effect=AssertionError("默认不允许 SSH"))
    monkeypatch.setattr(hc.subprocess, "run", ssh)
    monkeypatch.setattr(hc.shutil, "disk_usage", lambda _: SimpleNamespace(total=600*hc.GIB, free=150*hc.GIB))
    args = ["--control-dir", str(control), "--holidays", str(holidays), "--now", "2026-12-07T01:00:00Z"]
    if pretty:
        args.append("--pretty")
    assert hc.main(args) == 0
    raw = capsys.readouterr().out
    actual = json.loads(raw)
    assert actual["schema_version"] == 1
    assert actual["checked_at_beijing"] == "2026-12-07T09:00:00+08:00"
    assert actual["trading_freeze"]["exempt_20m_silence_kill"] is True
    assert list(actual["disks"]) == ["C", "D", "E"]
    assert actual["remote_fencing"] == dict(enabled=False, servers={})
    assert actual["anomalies"] == []
    assert (len(raw.splitlines()) > 1) is pretty
    ssh.assert_not_called()
    assert {path: path.read_bytes() for path in control.rglob("*.json")} == snapshot


def test_cli_remote_anomalies_still_exit_zero(control, holidays, monkeypatch, capsys):
    monkeypatch.setattr(hc, "drive_path", Path)
    monkeypatch.setattr(hc.shutil, "disk_usage", lambda _: SimpleNamespace(total=600*hc.GIB, free=150*hc.GIB))
    ssh = Mock(side_effect=[remote_reply(), subprocess.TimeoutExpired("ssh", 4)])
    monkeypatch.setattr(hc.subprocess, "run", ssh)
    assert hc.main(["--control-dir", str(control), "--holidays", str(holidays),
                    "--now", "2026-12-07T09:00:00", "--check-remote", "--remote-timeout", "4"]) == 0
    actual = json.loads(capsys.readouterr().out)
    servers = actual["remote_fencing"]["servers"]
    assert actual["remote_fencing"]["enabled"] is True
    assert servers["sirui-server-wangly"]["fenced_free"] is True
    assert servers["sirui-server-wenjie"]["fenced_free"] is False
    assert actual["anomalies"][0]["code"] == "REMOTE_FENCING_FAILED"
    assert ssh.call_count == 2


@pytest.mark.parametrize("args", [
    ["--now", "not-a-time"], ["--drives", "C,,D"], ["--remote-timeout", "0"],
    ["--remote-timeout", "nan"], ["--remote-timeout", "inf"],
])
def test_cli_bad_args_nonzero(args):
    with pytest.raises(SystemExit) as exc:
        hc.main(args)
    assert exc.value.code != 0


@pytest.mark.parametrize("content", [
    '{"resources":{"sirui-server-wangly":{"active_leases":[]}},"resources":{}}',
    '{"resources":{},"wave":NaN}',
])
def test_nonstandard_control_json_cannot_silently_hide_leases(control, content):
    (control / "leases.json").write_text(content, encoding="utf-8")
    anomalies = []
    hc.check_control(control, moment(), anomalies)
    assert anomalies[0]["code"] == "CONTROL_JSON_INVALID"


@pytest.mark.parametrize(("lock_index", "rows", "processes", "held", "pids"), [
    (None, "", " 12 python3 -I -B -\n", False, []),
    (0, "1: FLOCK ADVISORY WRITE 123 00:05:99 0 EOF\n", " 12 python3 -I -B -\n", True, []),
    (1, "2: FLOCK ADVISORY WRITE 124 00:06:99 0 EOF\n", " 12 python3 -I -B -\n", True, []),
    (0, "1: FLOCK ADVISORY WRITE 123 00:06:99 0 EOF\n", " 12 python3 -I -B -\n", False, []),
    (None, "", " 12 python3 -I -B -\n 42 python scripts/run_guarded.py --name x\n 43 python -m scripts.run_guarded\n", False, ["42", "43"]),
])
def test_remote_probe_reads_both_lock_identities_without_acquiring(monkeypatch, capsys, lock_index, rows, processes, held, pids):
    lock_paths = [
        "/run/user/1000/sirui-locks/heavy_task.lock",
        "/home/test/hdd-store/scratch/sirui/locks/heavy_task.lock",
    ]

    class FakePath:
        def __init__(self, path):
            self.path = path

        @classmethod
        def home(cls):
            return cls("/home/test")

        def __truediv__(self, other):
            return FakePath(f"{self.path}/{other}")

        def stat(self):
            if lock_index is None or self.path != lock_paths[lock_index]:
                raise FileNotFoundError(self.path)
            return SimpleNamespace(st_dev=lock_index+5, st_ino=99, st_mode=0o100600)

        def read_text(self):
            assert self.path == "/proc/locks"
            return rows

    def read_command(command, **kwargs):
        if command[0] == "ps":
            assert command == ["ps", "-u", "1000", "-ww", "-o", "pid=,args="]
            return processes
        assert command == ["quota", "-w"]
        return QUOTA

    with monkeypatch.context() as m:
        m.setattr(os, "getuid", lambda: 1000, raising=False)
        m.setattr(os, "major", lambda dev: 0, raising=False)
        m.setattr(os, "minor", lambda dev: dev, raising=False)
        m.setattr(pathlib, "Path", FakePath)
        m.setattr(subprocess, "check_output", read_command)
        exec(compile(hc.REMOTE_PROBE, "<remote-probe>", "exec"), {})
    assert json.loads(capsys.readouterr().out) == dict(lock_held=held, active_guard_pids=pids, quota=QUOTA)


def test_linux_unmounted_drive_is_not_mistaken_for_root(monkeypatch):
    monkeypatch.setattr(hc, "os", SimpleNamespace(name="posix"))
    fake_path = Mock()
    fake_path.is_mount.return_value = False
    path_factory = Mock(return_value=fake_path)
    monkeypatch.setattr(hc, "Path", path_factory)
    usage = Mock()
    monkeypatch.setattr(hc.shutil, "disk_usage", usage)
    anomalies = []
    actual = hc.check_disks(["E"], anomalies)["E"]
    path_factory.assert_called_once_with("/mnt/e")
    usage.assert_not_called()
    assert actual["status"] == "red"
    assert anomalies[0]["code"] == "DISK_UNAVAILABLE"


def test_lightweight_local_lease_without_ttl_is_valid(control):
    row = dict(task_id="read", owner_thread_id="reader", started_at="2026-12-07T08:00:00+08:00")
    write_json(control / "leases.json", dict(wave="test", wave_status="running", resources={
        "local_readonly": dict(guard_mode="lightweight_local", active_leases=[row], queue=[]),
    }))
    anomalies = []
    actual = hc.check_control(control, moment(), anomalies)["lease_audit"]
    assert len(actual) == 1
    assert actual[0]["expires_at"] is None and actual[0]["ttl_expired"] is None
    assert actual[0]["fencing_required"] is False
    assert anomalies == []
