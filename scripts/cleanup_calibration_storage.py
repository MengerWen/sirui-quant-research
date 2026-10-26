"""Audit exact duplicate calibration files and archive terminal hot directories."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tarfile


PROTECTED = (
    "best-pressure-702325e9-20261010T1245Z",
    "final-canary-01c81273-20261010T0920Z",
    "normal-60s-702325e9-20261010T1130Z",
    "normal-60s-53d56dfe-20261010T1200Z",
)
HOT_PROTECTED = (
    "wangly-normal-60s-f010bbbc-20261010T1035Z",
    "wangly-structural-normal-3184ee9f-20261010",
)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024**2), b""):
            h.update(block)
    return h.hexdigest()


def checked_stat(path, root):
    path, root = Path(path), Path(root)
    if not path.is_absolute() or not path.is_relative_to(root):
        raise ValueError("target outside explicit root")
    for p in [path, *path.parents]:
        if p.is_symlink():
            raise ValueError("symlink in target path")
    s, r = path.lstat(), root.lstat()
    if s.st_uid != os.getuid() or s.st_dev != r.st_dev:
        raise ValueError("target owner or filesystem changed")
    if not stat.S_ISREG(s.st_mode):
        raise ValueError("target is not a regular file")
    return {"bytes": s.st_size, "mtime_ns": s.st_mtime_ns,
            "uid": s.st_uid, "dev": s.st_dev, "allocated_bytes": getattr(s, "st_blocks", 0) * 512}


class UnverifiedProcessReferences(ValueError):
    def __init__(self, *, matches, unreadable):
        self.matches, self.unreadable = tuple(matches), tuple(unreadable)
        super().__init__(f"unverified process references: matches={list(self.matches)}, unreadable={list(self.unreadable)}")


def no_references(paths, *, login_user="wangly", ignored_command_pids=(), command_paths=()):
    paths = [str(p) for p in paths]
    command_paths = [str(p) for p in command_paths]
    ignored_commands = {int(pid) for pid in ignored_command_pids}
    errors, matches = [], []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        cmd = ""
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            values = [] if int(proc.name) in ignored_commands else [cmd]
            values.append((proc / "maps").read_text())
            for p in [proc / "cwd", proc / "exe", *list((proc / "fd").iterdir())]:
                try:
                    values.append(os.readlink(p))
                except FileNotFoundError:
                    pass
            if (any(path in value for path in paths for value in values)
                    or int(proc.name) not in ignored_commands and any(path in cmd for path in command_paths)):
                matches.append(proc.name)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # Login and user-manager processes are nondumpable on this host.
            # Their exact roles are checked independently from the readable status.
            try:
                status = (proc / "status").read_text()
                comm = (proc / "comm").read_text().strip()
                cgroup = (proc / "cgroup").read_text()
            except (FileNotFoundError, ProcessLookupError):
                continue
            manager = (comm == "systemd" and cmd.startswith("/usr/lib/systemd/systemd --user ")
                       and "init.scope" in cgroup and "PPid:\t1\n" in status)
            pam = comm == "(sd-pam)" and cmd.strip() == "(sd-pam)" and "init.scope" in cgroup
            session = cmd.strip().removeprefix(f"sshd-session: {login_user}@")
            ssh = (comm == "sshd-session" and cmd.strip().startswith(f"sshd-session: {login_user}@")
                   and (session == "notty" or (session.startswith("pts/") and session[4:].isdigit())))
            if not (manager or pam or ssh) or any(path in cmd for path in (*paths, *command_paths)):
                errors.append(proc.name)
    if errors or matches:
        raise UnverifiedProcessReferences(matches=matches, unreadable=errors)


def terminal_benchmark_proof(roots):
    base = Path('/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1')
    if any(Path(root).parent != base or Path(root).name not in PROTECTED for root in roots):
        raise ValueError('terminal benchmark pruning outside explicit retained benchmarks')
    from cleanup_completed_calibration_hot import terminal_proof
    return terminal_proof()


def make_plan(inventory, out, minimum_bytes=8 * 1024**2, terminal_benchmarks=False):
    base = Path("/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1")
    groups = {}
    rows = json.loads(Path(inventory).read_text())
    proof = terminal_benchmark_proof(r['root'] for r in rows) if terminal_benchmarks else None
    protected = () if terminal_benchmarks else PROTECTED
    for run in rows:
        root = Path(run["root"])
        if root.parent != base or "20261010" not in root.name:
            raise ValueError("inventory outside dated calibration scope")
        for row in run["files"]:
            if row["bytes"] < minimum_bytes:
                continue
            p = Path(row["path"])
            s = checked_stat(p, root)
            if any(s[k] != row[k] for k in ("bytes", "mtime_ns", "uid", "dev")):
                raise ValueError("inventory changed")
            groups.setdefault(s["bytes"], []).append({"path": str(p), "root": str(root), **s})
    candidates = [r for group in groups.values() if len(group) > 1 for r in group]
    def hash_row(row):
        row["sha256"] = digest(row["path"])
        print("hashed", row["path"], flush=True)
        return row
    with ThreadPoolExecutor(max_workers=4) as pool:
        hashed = list(pool.map(hash_row, candidates))
    identities = {}
    for row in hashed:
        identities.setdefault(row["sha256"], []).append(row)
    deletions = []
    for group in identities.values():
        group.sort(key=lambda r: (Path(r["root"]).name not in protected, r["path"]))
        source = group[0]
        for target in group[1:]:
            if Path(target["root"]).name in protected:
                continue
            deletions.append({"target": target, "retained": source, "removed": False})
    plan = {"created_utc": datetime.now(timezone.utc).isoformat(), "protected_runs": protected,
            "inventory_runs": len(rows), "hashed_files": len(hashed), "deletions": deletions,
            "logical_bytes": sum(r["target"]["bytes"] for r in deletions)}
    if proof is not None:
        plan['terminal_benchmark_proof'] = proof
    write_json(out, plan)
    print(json.dumps({"planned_files": len(deletions), "logical_bytes": plan["logical_bytes"]}), flush=True)


def verify_row(row):
    s = checked_stat(row["path"], row["root"])
    if any(s[k] != row[k] for k in ("bytes", "mtime_ns", "uid", "dev")) or digest(row["path"]) != row["sha256"]:
        raise ValueError("planned file changed")


def apply_plan(plan_path, receipt_path):
    plan = json.loads(Path(plan_path).read_text())
    base = Path("/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1")
    entries = plan["deletions"]
    protected = PROTECTED
    if 'terminal_benchmark_proof' in plan:
        roots = [row['root'] for e in entries for row in (e['target'], e['retained'])]
        if terminal_benchmark_proof(roots) != plan['terminal_benchmark_proof']:
            raise ValueError('formal acceptance identity changed')
        protected = ()
    for e in entries:
        for row in (e["target"], e["retained"]):
            if Path(row["root"]).parent != base or "20261010" not in Path(row["root"]).name:
                raise ValueError("plan outside dated calibration scope")
        if Path(e["target"]["root"]).name in protected or e["target"]["sha256"] != e["retained"]["sha256"]:
            raise ValueError("protected target or unequal counterpart")
    no_references(e["target"]["path"] for e in entries)
    unique = {r["path"]: r for e in entries for r in (e["target"], e["retained"])}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(verify_row, unique.values()))
    for root in sorted({e["target"]["root"] for e in entries}):
        index_path = Path(root) / "PRUNED_DUPLICATE_FILES.json"
        previous = json.loads(index_path.read_text())["restore"] if index_path.exists() else []
        additions = [{"relative": str(Path(e["target"]["path"]).relative_to(root)),
                      "retained_path": e["retained"]["path"], "sha256": e["target"]["sha256"],
                      "bytes": e["target"]["bytes"]} for e in entries if e["target"]["root"] == root]
        restore = {r["relative"]: r for r in previous + additions}
        write_json(index_path, {
            "status": "restore exact files before using original publication receipts",
            "restore": list(restore.values())})
    write_json(receipt_path, plan)
    try:
        for e in entries:
            no_references([e["target"]["path"]])
            verify_row(e["target"])
            Path(e["target"]["path"]).unlink()
            e["removed"] = not Path(e["target"]["path"]).exists()
            write_json(receipt_path, plan)
            print("removed", e["target"]["path"], flush=True)
    finally:
        plan["complete"] = all(e["removed"] for e in entries)
        plan["removed_logical_bytes"] = sum(e["target"]["bytes"] for e in entries if e["removed"])
        write_json(receipt_path, plan)
    for row in {e["retained"]["path"]: e["retained"] for e in entries}.values():
        verify_row(row)


def pytest_link(path, root):
    path, root = Path(path), Path(root)
    s = path.lstat()
    target = os.readlink(path)
    if (path.relative_to(root).parts[0] != "pytest" or not path.name.endswith("current")
            or not Path(target).is_absolute() or not Path(target).is_relative_to(root)
            or s.st_uid != os.getuid() or s.st_dev != root.lstat().st_dev):
        raise ValueError("unexpected hot-directory symlink")
    return {"path": str(path), "target": target, "mtime_ns": s.st_mtime_ns, "uid": s.st_uid, "dev": s.st_dev}


def archive_hot(inventory, archive_root):
    archive_root = Path(archive_root)
    if archive_root.parent != Path("/home/wangly/hdd-store/outputs/sirui/cleanup-archives") or archive_root.exists():
        raise ValueError("archive requires a fresh cleanup-archives directory")
    inventory = json.loads(Path(inventory).read_text())
    roots = [Path(r["path"]) for r in inventory if Path(r["path"]).name not in HOT_PROTECTED]
    for root in roots:
        if root.parent != Path("/tmp") or not root.name.startswith("wangly-") or "20261010" not in root.name or root.is_symlink() or root.lstat().st_uid != os.getuid():
            raise ValueError("hot root outside explicit task scope")
    no_references(roots)
    rows, links = [], []
    for root in roots:
        for p in sorted(root.rglob("*")):
            if p.is_symlink():
                links.append(pytest_link(p, root))
                continue
            if p.is_file():
                rows.append({"path": str(p), "root": str(root), **checked_stat(p, root), "sha256": digest(p)})
    archive_root.mkdir(parents=True)
    archive = archive_root / "hot-files.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=1) as bundle:
        for row in rows:
            bundle.add(row["path"], arcname=str(Path(row["path"]).relative_to("/tmp")), recursive=False)
        for row in links:
            bundle.add(row["path"], arcname=str(Path(row["path"]).relative_to("/tmp")), recursive=False)
    package_sha = digest(archive)
    with tarfile.open(archive, "r:gz") as bundle:
        if len(bundle.getmembers()) != len(rows) + len(links):
            raise ValueError("archive member count changed")
        for row in rows:
            h = hashlib.sha256()
            source = bundle.extractfile(str(Path(row["path"]).relative_to("/tmp")))
            for block in iter(lambda: source.read(8 * 1024**2), b""):
                h.update(block)
            if h.hexdigest() != row["sha256"]:
                raise ValueError("archive member mismatch")
        for row in links:
            member = bundle.getmember(str(Path(row["path"]).relative_to("/tmp")))
            if not member.issym() or member.linkname != row["target"]:
                raise ValueError("archive link mismatch")
    record = {"roots": [str(p) for p in roots], "files": rows, "pytest_links": links, "archive_sha256": package_sha,
              "archive_bytes": archive.stat().st_size, "deleted_roots": [], "complete": False}
    write_json(archive_root / "manifest.json", record)
    (archive_root / "SHA256SUMS").write_text(package_sha + "  hot-files.tar.gz\n" + digest(archive_root / "manifest.json") + "  manifest.json\n")
    (archive_root / "RESTORE.md").write_text("# 计算临时文件归档\n\n先核对 SHA256SUMS，再把 hot-files.tar.gz 的普通文件解包到新建目录。manifest.json 保存原路径、大小和逐文件 SHA-256。恢复后核对每个文件，不覆盖运行目录。pytest_links 是测试目录的导航链接；核对目标并把原 /tmp 路径映射到新目录后再重建链接，不直接解包绝对链接。\n", encoding="utf-8")
    no_references(roots)
    for row in rows:
        verify_row(row)
    for row in links:
        path = Path(row["path"])
        root = next(root for root in roots if path.is_relative_to(root))
        if pytest_link(path, root) != row:
            raise ValueError("hot-directory link changed")
    for row in links:
        Path(row["path"]).unlink()
    for root in roots:
        current = {str(p) for p in root.rglob("*") if p.is_file()}
        if current != {r["path"] for r in rows if r["root"] == str(root)}:
            raise ValueError("hot directory content changed")
        if any(p.is_symlink() or p.lstat().st_uid != os.getuid() or p.lstat().st_dev != root.lstat().st_dev for p in root.rglob("*")):
            raise ValueError("hot directory boundary changed")
        no_references([root])
        shutil.rmtree(root)
        if root.exists():
            raise ValueError("hot directory still present")
        record["deleted_roots"].append(str(root))
        write_json(archive_root / "cleanup-receipt.json", record)
    record.update(complete=True, removed_logical_bytes=sum(r["bytes"] for r in rows),
                  removed_allocated_bytes=sum(r["allocated_bytes"] for r in rows))
    write_json(archive_root / "cleanup-receipt.json", record)
    print(json.dumps({k: v for k, v in record.items() if k not in {"files", "pytest_links"}}), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("plan", "apply", "archive-hot"))
    p.add_argument("--inventory", type=Path)
    p.add_argument("--plan", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--minimum-bytes", type=int, default=8 * 1024**2)
    p.add_argument('--terminal-benchmarks', action='store_true')
    a = p.parse_args()
    if a.mode == "plan":
        make_plan(a.inventory, a.out, a.minimum_bytes, a.terminal_benchmarks)
    elif a.mode == "apply":
        apply_plan(a.plan, a.out)
    else:
        archive_hot(a.inventory, a.out)
