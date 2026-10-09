"""Read this account's Git checkout, guard scopes, timers and process references."""

import base64
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import subprocess


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    return {"argv": list(args), "exit_code": result.returncode,
            "stdout": result.stdout.strip(), "stderr": result.stderr.strip()}


def read(path):
    try:
        return Path(path).read_text()
    except OSError as exc:
        return "ERROR: " + str(exc)


def redacted(args):
    result = []
    hide_next = False
    for arg in args:
        if hide_next:
            result.append("<redacted>")
            hide_next = False
        elif arg in ("--password", "--token", "--secret", "--api-key"):
            result.append(arg)
            hide_next = True
        elif arg.startswith(("--password=", "--token=", "--secret=", "--api-key=")):
            result.append(arg.split("=", 1)[0] + "=<redacted>")
        elif arg.startswith("-p") and len(arg) > 2 and arg[2:3] != "-" and "mysql" in args[0]:
            result.append("-p<redacted>")
        else:
            result.append(arg)
    return result


account = pwd.getpwuid(os.getuid()).pw_name
repo = Path("/home") / account / "src/sirui-quant-research"
uid = os.getuid()
zone = dt.timezone(dt.timedelta(hours=8))
result = {"observed_at": dt.datetime.now(zone).isoformat(), "account": account,
          "uid": uid, "repo": str(repo), "read_only": True}
result["git"] = {name: command("git", "-C", str(repo), *args) for name, args in {
    "branch": ("branch", "--show-current"), "head": ("rev-parse", "HEAD"),
    "status": ("status", "--porcelain=v1", "--untracked-files=all"),
    "ignored": ("status", "--short", "--ignored", "--untracked-files=normal"),
    "origin": ("remote", "get-url", "origin"),
    "worktrees": ("worktree", "list", "--porcelain"),
    "submodules": ("submodule", "status"),
}.items()}
unit_listing = command("systemctl", "--user", "list-units", "--all", "--no-pager",
                       "--no-legend", "--plain", "guard-*.scope", "trading-*")
result["unit_listing"] = unit_listing
result["timer_listing"] = command("systemctl", "--user", "list-timers", "--all",
                                    "--no-pager", "trading-*")
result["timer_files"] = command("systemctl", "--user", "list-unit-files", "--no-pager", "trading-*")
units = []
scope_pids = set()
for line in unit_listing["stdout"].splitlines():
    fields = line.split()
    if not fields or not fields[0].startswith(("guard-", "trading-")):
        continue
    unit = fields[0]
    show = command("systemctl", "--user", "show", unit, "--no-pager",
                   "--property=Id,LoadState,ActiveState,SubState,Description,ControlGroup,",
                   "--property=ActiveEnterTimestamp,InactiveEnterTimestamp,InvocationID,",
                   "--property=ExecStart,TimersCalendar,NextElapseUSecRealtime,LastTriggerUSec")
    props = dict(line.split("=", 1) for line in show["stdout"].splitlines() if "=" in line)
    item = {"unit": unit, "show": show, "properties": props}
    cg = props.get("ControlGroup", "")
    if cg:
        scope = Path("/sys/fs/cgroup") / cg.lstrip("/")
        item["cgroup_path"] = str(scope)
        item["cgroup_events"] = read(scope / "cgroup.events").strip()
        item["cgroup_freeze"] = read(scope / "cgroup.freeze").strip()
        item["cpu_stat"] = read(scope / "cpu.stat").strip()
        item["pids"] = []
        if scope.exists():
            for procs in scope.rglob("cgroup.procs"):
                for pid in read(procs).splitlines():
                    if pid.isdigit():
                        item["pids"].append(int(pid))
                        scope_pids.add(int(pid))
            item["pids"] = sorted(set(item["pids"]))
    units.append(item)
result["units"] = units
boot = int(next(line.split()[1] for line in read("/proc/stat").splitlines() if line.startswith("btime ")))
ticks = os.sysconf("SC_CLK_TCK")
excluded = set()
pid = os.getpid()
while pid > 1 and pid not in excluded:
    excluded.add(pid)
    try:
        pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        break
processes = []
unreadable = []
scanned = 0
for proc in Path("/proc").iterdir():
    if not proc.name.isdigit() or int(proc.name) in excluded:
        continue
    try:
        if proc.stat().st_uid != uid:
            continue
        scanned += 1
        pid = int(proc.name)
        argv = [part.decode("utf-8", "replace") for part in (proc / "cmdline").read_bytes().split(b"\0") if part]
        comm = (proc / "comm").read_text().strip()
        stat = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        item = {"pid": pid, "ppid": int(stat[1]), "state": stat[0], "comm": comm,
                "argv": redacted(argv),
                "started_at": dt.datetime.fromtimestamp(boot + int(stat[19]) / ticks, zone).isoformat(),
                "cgroup": (proc / "cgroup").read_text().strip()}
        refs = []
        failures = []
        try:
            item["cwd"] = os.readlink(proc / "cwd")
            if str(repo) in item["cwd"]:
                refs.append({"kind": "cwd", "path": item["cwd"]})
        except OSError as exc:
            failures.append({"kind": "cwd", "error": str(exc)})
        for arg in argv:
            if str(repo) in arg:
                refs.append({"kind": "argv", "path": arg})
        try:
            for line in (proc / "maps").read_text().splitlines():
                if str(repo) in line:
                    refs.append({"kind": "map", "path": line.split(maxsplit=5)[-1]})
        except OSError as exc:
            failures.append({"kind": "maps", "error": str(exc)})
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    path = os.readlink(fd)
                    if str(repo) in path:
                        refs.append({"kind": "fd", "path": path})
                except OSError as exc:
                    failures.append({"kind": "fd", "error": str(exc)})
        except OSError as exc:
            failures.append({"kind": "fd_directory", "error": str(exc)})
        if refs or pid in scope_pids or any("run_guarded.py" in arg for arg in argv):
            item["repo_references"] = refs
            item["unreadable"] = failures
            processes.append(item)
        elif failures:
            unreadable.append({"pid": pid, "comm": comm, "unreadable": failures})
    except (OSError, ValueError, IndexError) as exc:
        unreadable.append({"pid": int(proc.name), "error": str(exc)})
result["account_processes_scanned"] = scanned
result["relevant_processes"] = processes
result["other_unreadable_processes"] = unreadable
result["audit_excluded_pids"] = sorted(excluded)
result["completed_at"] = dt.datetime.now(zone).isoformat()
print(json.dumps(result, ensure_ascii=False, indent=2))
