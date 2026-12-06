"""无人值守波次的只读物理体检。仅输出证据，不修改控制面或获取锁。"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
from itertools import combinations
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

BEIJING = timezone(timedelta(hours=8))
GIB = 1024 ** 3
DEFAULT_CONTROL = (Path(r"E:\MG\_TaskRuntime\sirui\_control") if os.name == "nt"
                   else Path("/mnt/e/MG/_TaskRuntime/sirui/_control"))
DEFAULT_HOLIDAYS = Path(__file__).resolve().parents[1] / "lv2_snapshot_workspace/src/trading_holidays.json"
SERVERS = ("sirui-server-wangly", "sirui-server-wenjie")
# 登记的 SSH 别名与历史资源键；控制面不得指定任意 SSH 目的地。
SERVER_ALIASES = {
    "sirui-server-wangly": SERVERS[0],
    "wangly": SERVERS[0],
    "wangly_compute_guard": SERVERS[0],
    "sirui-server-wenjie": SERVERS[1],
    "sirui-server": SERVERS[1],
    "wenjie": SERVERS[1],
    "wenjie_compute_guard": SERVERS[1],
}


def anomaly(anomalies, severity, code, target, message):
    anomalies.append(dict(severity=severity, code=code, target=str(target), message=message))


def beijing_timestamp(value):
    moment = datetime.fromisoformat(value)
    # 无时区的显式输入按北京时间解释，不依赖运行机器的时区。
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=BEIJING)
    return moment.astimezone(BEIJING)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 键重复：{key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"JSON 非有限数：{value}")


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"),
                      object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError("JSON 根节点必须为对象")
    return data


def trading_freeze(now, holidays_path, anomalies):
    day = now.date()
    weekend = day.weekday() >= 5
    holiday = False
    loaded = False
    try:
        years = read_object(holidays_path)["years"]
        if not isinstance(years, dict):
            raise ValueError("years 必须为对象")
        if str(day.year) not in years:
            anomaly(anomalies, "warning", "HOLIDAYS_YEAR_MISSING", holidays_path,
                    f"日历未覆盖 {day.year} 年；工作日按交易日处理")
        else:
            ranges = years[str(day.year)]["closed_ranges"]
            if not isinstance(ranges, list):
                raise ValueError("closed_ranges 必须为数组")
            closed = []
            for pair in ranges:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("休市区间必须为两个 ISO 日期")
                start, end = map(date.fromisoformat, pair)
                if start > end or start.year != day.year or end.year != day.year:
                    raise ValueError("休市区间顺序或年份无效")
                closed.append((start, end))
            holiday = any(start <= day <= end for start, end in closed)
            loaded = True
    except (OSError, ValueError, TypeError, KeyError) as exc:
        anomaly(anomalies, "warning", "HOLIDAYS_UNAVAILABLE", holidays_path,
                f"日历不可用；工作日按交易日处理：{exc}")
    trading = not weekend and not holiday
    frozen = trading and time(8, 50) <= now.time() <= time(9, 40)
    return dict(date=day.isoformat(), is_weekend=weekend, is_holiday=holiday,
                is_trading_day=trading, in_freeze_window_0850_0940=frozen,
                exempt_20m_silence_kill=frozen, holidays_path=str(holidays_path),
                holidays_loaded=loaded)


def drive_path(drive):
    if os.name == "nt":
        return Path(f"{drive}:\\")
    # Linux/WSL 用 Windows 挂载点；也允许显式 POSIX 挂载路径。
    if drive.startswith("/"):
        return Path(drive)
    path = Path(f"/mnt/{drive.lower()}")
    if not path.is_mount():
        raise OSError(f"{path} 未挂载，不能将宿主根盘当作目标盘")
    return path


def check_disks(drives, anomalies):
    disks = {}
    for drive in drives:
        try:
            path = drive_path(drive)
            usage = shutil.disk_usage(path)
            if usage.total <= 0 or not 0 <= usage.free <= usage.total:
                raise ValueError("磁盘容量读数无效")
            free_pct = 100 * usage.free / usage.total
            if usage.free < 10 * GIB:
                status = "red"
            elif drive == "E" and (usage.free < 120 * GIB or 5 * usage.free < usage.total):
                status = "yellow"
            else:
                status = "green"
            disks[drive] = dict(free_gib=round(usage.free / GIB, 3),
                                total_gib=round(usage.total / GIB, 3),
                                free_pct=round(free_pct, 3), status=status)
            if status != "green":
                anomaly(anomalies, "critical" if status == "red" else "warning",
                        f"DISK_{status.upper()}", drive,
                        f"可用 {disks[drive]['free_gib']} GiB ({disks[drive]['free_pct']}%)")
        except (OSError, ValueError) as exc:
            disks[drive] = dict(free_gib=None, total_gib=None, free_pct=None, status="red")
            anomaly(anomalies, "critical", "DISK_UNAVAILABLE", drive, f"容量不可核验：{exc}")
    return disks


def control_object(path, anomalies):
    try:
        return read_object(path)
    except (OSError, ValueError) as exc:
        anomaly(anomalies, "critical", "CONTROL_JSON_INVALID", path, f"控制面不可核验：{exc}")
        return None


def running_tasks(manifest, path, anomalies):
    if manifest is None:
        return []
    tasks = manifest.get("tasks")
    if not isinstance(tasks, list):
        anomaly(anomalies, "critical", "CONTROL_SCHEMA_INVALID", path, "tasks 必须为数组")
        return []
    running = []
    for task in tasks:
        if not isinstance(task, dict):
            anomaly(anomalies, "critical", "CONTROL_SCHEMA_INVALID", path, "任务条目必须为对象")
            continue
        if task.get("status") != "running":
            continue
        if not isinstance(task.get("thread_id"), str) or not task["thread_id"]:
            anomaly(anomalies, "warning", "RUNNING_TASK_MISSING_THREAD", path,
                    f"running 任务 {task.get('task_id')} 缺少 thread_id")
            continue
        running.append({key: task.get(key) for key in ("task_id", "thread_id", "title", "branch")})
    return running


def audit_leases(document, path, now, anomalies):
    if document is None:
        return []
    resources = document.get("resources")
    if not isinstance(resources, dict):
        anomaly(anomalies, "critical", "CONTROL_SCHEMA_INVALID", path, "resources 必须为对象")
        return []
    audit = []
    for resource, config in sorted(resources.items()):
        if not isinstance(config, dict) or not isinstance(config.get("active_leases"), list):
            anomaly(anomalies, "critical", "CONTROL_SCHEMA_INVALID", path,
                    f"{resource} 的 active_leases 必须为数组")
            continue
        server = SERVER_ALIASES.get(resource)
        exclusive = server is not None or config.get("guard_mode") == "shared_guard_mutex"
        if exclusive and server is None:
            anomaly(anomalies, "critical", "LEASE_RESOURCE_UNREGISTERED", resource,
                    "未登记的服务器互斥资源，无法确认物理身份")
        for lease in config["active_leases"]:
            if not isinstance(lease, dict):
                anomaly(anomalies, "critical", "CONTROL_SCHEMA_INVALID", path,
                        f"{resource} 的租约条目必须为对象")
                continue
            expiry = lease.get("expires_at")
            task_id = lease.get("task_id")
            owner = lease.get("owner_thread_id")
            target = f"{path}:{resource}:{task_id}"
            expired = None
            # 轻量本地只读任务按活性释放，控制面允许不登记 TTL。
            no_ttl_local = not exclusive and config.get("guard_mode") == "lightweight_local" and expiry is None
            if not no_ttl_local:
                try:
                    expired = beijing_timestamp(expiry) <= now
                except (ValueError, TypeError, OverflowError):
                    anomaly(anomalies, "warning", "LEASE_TTL_INVALID", target,
                            "TTL 无法解析，保留租约并核查")
            if expired:
                anomaly(anomalies, "warning", "LEASE_TTL_EXPIRED", target,
                        "TTL 已到期；仍为活跃租约，核查物理锁与进程后方可回收")
            if not isinstance(owner, str) or not owner or not isinstance(task_id, str) or not task_id:
                anomaly(anomalies, "critical", "LEASE_IDENTITY_INVALID", target,
                        "租约身份不完整，不能据此放行资源")
            audit.append(dict(source_file=str(path), resource=resource, task_id=task_id,
                              owner_thread_id=owner, expires_at=expiry, ttl_expired=expired,
                              fencing_required=exclusive or (not no_ttl_local and expired is not False)))
    return audit


def lease_conflicts(audit, anomalies):
    by_server = {}
    for lease in audit:
        server = SERVER_ALIASES.get(lease["resource"])
        if server is not None:
            by_server.setdefault(server, []).append(lease)
    for server, leases in sorted(by_server.items()):
        for first, second in combinations(leases, 2):
            same_owner = bool(first["owner_thread_id"]) and first["owner_thread_id"] == second["owner_thread_id"]
            mirror = any(isinstance(item["task_id"], str) and item["task_id"].startswith("EXTERNAL:")
                         for item in (first, second))
            if same_owner and mirror and first["source_file"] != second["source_file"]:
                continue
            anomaly(anomalies, "critical", "LEASE_CONFLICT", server,
                    f"并发互斥租约：{first['source_file']}:{first['task_id']} 与 "
                    f"{second['source_file']}:{second['task_id']}")


def check_control(control_dir, now, anomalies):
    manifest_path = control_dir / "run_manifest.json"
    manifest = control_object(manifest_path, anomalies)
    summary = {key: (manifest or {}).get(key) for key in (
        "wave", "wave_status", "orchestrator_thread_id", "watchdog_task_id")}
    tasks = running_tasks(manifest, manifest_path, anomalies)
    audit = []
    directories = [control_dir]
    try:
        directories.extend(sorted(p for p in control_dir.iterdir()
                                  if not p.name.startswith("_archive") and p.is_dir()
                                  and ((p / "leases.json").exists() or (p / "run_manifest.json").exists())))
    except OSError as exc:
        anomaly(anomalies, "critical", "CONTROL_SCAN_FAILED", control_dir, f"子目录扫描失败：{exc}")
    for directory in directories:
        lease_path = directory / "leases.json"
        document = control_object(lease_path, anomalies)
        wave_manifest = manifest
        if directory != control_dir:
            sub_manifest = directory / "run_manifest.json"
            wave_manifest = control_object(sub_manifest, anomalies) if sub_manifest.exists() else None
            tasks.extend(running_tasks(wave_manifest, sub_manifest, anomalies))
        if document is not None and wave_manifest is not None:
            for key in ("wave", "wave_status"):
                if key in document and key in wave_manifest and document[key] != wave_manifest[key]:
                    anomaly(anomalies, "warning", "CONTROL_WAVE_MISMATCH", lease_path,
                            f"{key} 与同目录 manifest 不一致")
        audit.extend(audit_leases(document, lease_path, now, anomalies))
    lease_conflicts(audit, anomalies)
    # 同一线程仅需 Watchdog 回读一次，根 manifest 优先。
    unique_tasks = {}
    for task in tasks:
        unique_tasks.setdefault(task["thread_id"], task)
    return dict(**summary, running_tasks=list(unique_tasks.values()), lease_audit=audit)


# 经 SSH stdin 执行固定只读探针，不创建文件、不尝试 flock。
# 用设备号和 inode 匹配 /proc/locks，避免 lslocks 无法还原路径时误判空闲。
REMOTE_PROBE = r"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

uid = os.getuid()
paths = [
    Path(f"/run/user/{uid}/sirui-locks/heavy_task.lock"),
    Path.home() / "hdd-store/scratch/sirui/locks/heavy_task.lock",
]

def identities():
    result = set()
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"锁路径不是普通文件：{path}")
        result.add((os.major(info.st_dev), os.minor(info.st_dev), info.st_ino))
    return result

def held_locks():
    result = set()
    for row in Path("/proc/locks").read_text().splitlines():
        fields = row.split()
        if fields[1] == "->":
            del fields[1]
        major, minor, inode = fields[5].split(":")
        result.add((int(major, 16), int(minor, 16), int(inode)))
    return result

before = identities()
held_before = held_locks()
processes = subprocess.check_output(
    ["ps", "-u", str(uid), "-ww", "-o", "pid=,args="], text=True)
pids = []
for row in processes.splitlines():
    columns = row.strip().split(None, 1)
    if len(columns) != 2 or not columns[0].isdigit():
        raise ValueError("ps 返回无法核验的进程记录")
    pid, args = columns
    if re.search(r"(?<![\w-])run_guarded(?:\.py)?(?![\w.-])", args):
        pids.append(pid)
quota = subprocess.check_output(["quota", "-w"], text=True)
held_after = held_locks()
after = identities()
if before != after:
    raise ValueError("探测期间锁文件身份变化")
print(json.dumps({"lock_held": bool(before & (held_before | held_after)),
                  "active_guard_pids": sorted(set(pids), key=int), "quota": quota}))
"""


def quota_available(text):
    # quota -w 在登记服务器以 /dev/ 开头输出系统盘行，单位 KiB。
    rows = [line.split() for line in text.splitlines() if line.lstrip().startswith("/dev/")]
    if len(rows) != 1:
        raise ValueError("系统盘 quota 行缺失或不唯一")
    fields = rows[0]
    if len(fields) < 4:
        raise ValueError("系统盘 quota 列不完整")
    used, hard = int(fields[1].rstrip("*")), int(fields[3])
    if used < 0 or hard <= 0:
        raise ValueError("系统盘 quota 数值无效")
    return (hard - used) / (1024 ** 2)


def check_remote_server(server, timeout, anomalies):
    result = dict(probe_ok=False, lock_held=None, active_guard_pids=[],
                  quota_avail_gib=None, fenced_free=False, error=None)
    command = [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no", "-o", "ControlMaster=no", "-o", "ControlPath=none",
        "-o", "ClearAllForwardings=yes", "-o", f"ConnectTimeout={math.ceil(timeout)}",
        server, "env LC_ALL=C python3 -I -B -",
    ]
    try:
        completed = subprocess.run(command, input=REMOTE_PROBE, encoding="utf-8",
                                   capture_output=True, timeout=timeout, check=True)
        evidence = json.loads(completed.stdout, object_pairs_hook=unique_object,
                              parse_constant=reject_constant)
        if not isinstance(evidence, dict):
            raise ValueError("远端探针返回非对象 JSON")
        lock = evidence["lock_held"]
        pids = evidence["active_guard_pids"]
        if type(lock) is not bool or not isinstance(pids, list) or not all(
                isinstance(pid, str) and pid.isascii() and pid.isdecimal() and int(pid) > 0 for pid in pids):
            raise ValueError("锁或进程证据格式无效")
        available = quota_available(evidence["quota"])
        result.update(probe_ok=True, lock_held=lock, active_guard_pids=pids,
                      quota_avail_gib=round(available, 3), fenced_free=not lock and not pids)
        if available < 1.5:
            anomaly(anomalies, "critical" if available < 1 else "warning",
                    "REMOTE_QUOTA_LOW", server, f"ext4 剩余 {available:.3f} GiB")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        result["error"] = str(exc)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            result["error"] += f": {exc.stderr.strip()}"
        anomaly(anomalies, "critical", "REMOTE_FENCING_FAILED", server,
                f"远端证据不完整，不能放行：{result['error']}")
    return result


def parse_drives(value):
    drives = []
    for item in value.split(","):
        item = item.strip()
        letter = item.rstrip(":").upper()
        if len(letter) == 1 and letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = letter
        elif os.name != "nt" and item.startswith("/"):
            drive = item
        else:
            raise argparse.ArgumentTypeError(f"无效盘符：{item}")
        if drive not in drives:
            drives.append(drive)
    return drives


def positive_timeout(value):
    timeout = float(value)
    if not math.isfinite(timeout) or timeout <= 0:
        raise argparse.ArgumentTypeError("remote-timeout 必须为有限正数")
    return timeout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-dir", type=Path, default=DEFAULT_CONTROL)
    parser.add_argument("--holidays", type=Path, default=DEFAULT_HOLIDAYS)
    parser.add_argument("--drives", type=parse_drives, default="C,D,E")
    parser.add_argument("--now", type=beijing_timestamp, help="ISO-8601；无时区按北京时间")
    parser.add_argument("--check-remote", action="store_true")
    parser.add_argument("--remote-timeout", type=positive_timeout, default=10)
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else datetime.now(BEIJING)
    anomalies = []
    freeze = trading_freeze(now, args.holidays, anomalies)
    disks = check_disks(args.drives, anomalies)
    control = check_control(args.control_dir, now, anomalies)
    remote = {"enabled": args.check_remote, "servers": {}}
    if args.check_remote:
        for server in SERVERS:
            remote["servers"][server] = check_remote_server(server, args.remote_timeout, anomalies)
    report = dict(schema_version=1, checked_at_beijing=now.isoformat(), trading_freeze=freeze,
                  disks=disks, control_plane=control, remote_fencing=remote, anomalies=anomalies)
    # Windows 重定向与终端均输出 UTF-8；测试流可没有 reconfigure。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None,
                     separators=None if args.pretty else (",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
