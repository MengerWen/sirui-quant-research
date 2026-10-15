"""清理 wenjie 已核验的七项 IDE 旧版本和安装包，保留运行记录与用户状态。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tarfile
import tempfile
import time
import zipfile

from cleanup_calibration_storage import digest, no_references, write_json

HOME = Path("/home/wenjie")
REPO = HOME / "src/sirui-quant-research"
EVIDENCE = HOME / "hdd-store/outputs/sirui/system-disk-cleanup"
SERVER = HOME / ".vscode-server/cli/servers"
EXT = HOME / ".vscode-server/extensions"
CACHE = HOME / ".vscode-server/data/CachedExtensionVSIXs"
TARGETS = (
    SERVER / "Stable-07f806f999227108933c2e30515b26eecc1fda74",
    SERVER / "Stable-2a59476c9bfcb90b3ddc372c36762471b7dfad1c",
    SERVER / "Stable-7baac39ec3ca969dab74ac12c097f6a486e46593",
    EXT / "openai.chatgpt-26.1002.51308-linux-x64",
    EXT / "openai.codex-audio-26.1002.51308",
    CACHE / "openai.chatgpt-26.1007.21434-linux-x64",
    CACHE / "openai.codex-audio-26.1007.21434",
)
KEEP_SERVERS = (
    SERVER / "Stable-6d62b1d5dace93a33b3a6d3eca1317bd5e15bcb1",
    SERVER / "Stable-16507d91be0dc1ce4f94c04d4d0430210b8685d9",
)
KEEP_EXT = (
    EXT / "openai.chatgpt-26.1007.21434-linux-x64",
    EXT / "openai.codex-audio-26.1007.21434",
)
PROTECTED = (
    *KEEP_SERVERS, *KEEP_EXT, HOME / ".vscode-server/data/User",
    HOME / ".codex", HOME / ".cache", HOME / "src", HOME / ".gitdirs",
    HOME / ".ssh", HOME / ".config",
)


def utc():
    return datetime.now(timezone.utc).isoformat()


def command(args, *, env=None):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=30, env=env).stdout.strip()


def cli_version(executable):
    # CLI startup creates launcher links even for --version; isolate that state.
    with tempfile.TemporaryDirectory(prefix="wenjie-ide-cli-check-") as temp:
        return command([str(executable), "--version"], env={**os.environ, "CODEX_HOME": temp})


def canonical(path, *, device=None):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError(f"路径不是无链接的绝对路径：{path}")
    info = path.lstat()
    if device is not None and (info.st_dev != device or info.st_uid != os.getuid()):
        raise ValueError(f"属主或文件系统不符：{path}")
    return info


def snapshot(root, *, hashes=False, strict=True):
    root = Path(root)
    info = canonical(root)
    device, rows, seen = info.st_dev, [], set()

    def visit(path):
        s = path.lstat()
        if s.st_dev != device:
            raise ValueError(f"拒绝跨文件系统：{path}")
        key = (s.st_dev, s.st_ino)
        kind = "d" if stat.S_ISDIR(s.st_mode) else "f" if stat.S_ISREG(s.st_mode) else "l" if stat.S_ISLNK(s.st_mode) else "o"
        if strict and (s.st_uid != os.getuid() or kind == "o" or (kind == "f" and s.st_nlink != 1)):
            raise ValueError(f"文件属主、类型或链接数不符：{path}")
        row = dict(path=str(path.relative_to(root)), kind=kind, bytes=s.st_size,
                   allocated_bytes=getattr(s, "st_blocks", 0) * 512 if key not in seen else 0,
                   uid=s.st_uid, nlink=s.st_nlink, mtime_ns=s.st_mtime_ns,
                   inode=s.st_ino, device=s.st_dev)
        seen.add(key)
        if kind == "l":
            row["target"] = os.readlink(path)
        elif kind == "f" and hashes:
            row["sha256"] = digest(path)
            after = path.lstat()
            fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_uid", "st_nlink", "st_mode")
            if any(getattr(after, k) != getattr(s, k) for k in fields):
                raise ValueError(f"哈希期间文件变化：{path}")
        rows.append(row)
        if kind == "d":
            for child in sorted(path.iterdir()):
                visit(child)

    visit(root)
    return rows


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def protected_state():
    return {str(p): fingerprint(snapshot(p, strict=False)) for p in PROTECTED}


def verify_vsix(cache, installed):
    cache, installed = Path(cache), Path(installed)
    with zipfile.ZipFile(cache) as bundle:
        entries = bundle.infolist()
        if len(entries) != len({r.filename for r in entries}):
            raise ValueError("安装包有重复成员")
        payload = [r for r in entries if r.filename.startswith("extension/") and not r.is_dir()]
        if not payload:
            raise ValueError("安装包没有扩展载荷")
        exact, metadata = 0, 0
        for entry in payload:
            rel = PurePosixPath(entry.filename.removeprefix("extension/"))
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("安装包成员越界")
            dest = installed.joinpath(*rel.parts)
            canonical(dest)
            with bundle.open(entry) as stream:
                wanted = hashlib.file_digest(stream, "sha256").hexdigest()
            if wanted == digest(dest):
                exact += 1
            elif rel.as_posix() == "package.json":
                a, b = json.loads(bundle.read(entry)), json.loads(dest.read_text())
                b.pop("__metadata", None)
                if a != b:
                    raise ValueError("扩展 package.json 载荷不符")
                metadata += 1
            else:
                raise ValueError(f"扩展安装载荷不符：{rel}")
    return dict(path=str(cache), sha256=digest(cache), payload_files=len(payload),
                identical_files=exact, installer_metadata_only=metadata)


def readiness():
    obsolete = json.loads((EXT / ".obsolete").read_text())
    registry = json.loads((EXT / "extensions.json").read_text())
    registered = {r["relativeLocation"] for r in registry}
    for p in TARGETS[3:5]:
        if obsolete.get(p.name) is not True or p.name in registered:
            raise ValueError("旧扩展仍在注册或未标记 obsolete")
    for p in KEEP_EXT:
        if p.name not in registered or obsolete.get(p.name):
            raise ValueError("当前扩展注册不符")
    lru = json.loads((SERVER / "lru.json").read_text())
    if lru[:2] != [p.name for p in KEEP_SERVERS]:
        raise ValueError("最新版本或回退版本已变化")
    versions = {}
    for p, expected in zip(KEEP_SERVERS, ("1.142.0", "1.141.2"), strict=True):
        for suffix in ("server/node", "server/package.json", "server/bin/code-server"):
            canonical(p / suffix)
        if json.loads((p / "server/package.json").read_text())["version"] != expected:
            raise ValueError("保留 Server 的版本不符")
        versions[str(p)] = command([str(p / "server/node"), "--version"])
    versions["codex"] = cli_version(KEEP_EXT[0] / "bin/linux-x86_64/codex")
    return versions


def guard(out):
    if os.name != "posix" or os.getuid() != 1005 or Path.home() != HOME:
        raise ValueError("仅允许 wenjie UID 1005 执行")
    if not (HOME / "hdd-store").is_mount():
        raise ValueError("hdd-store 未挂载")
    if out.parent != EVIDENCE or out.is_symlink() or out.resolve() != out:
        raise ValueError("审计目录不在固定位置")
    no_references(TARGETS, login_user="wenjie")


def archive_records(out):
    rows = []
    for root in TARGETS[:3]:
        for name in ("log.txt", "pid.txt"):
            p = root / name
            if p.exists():
                canonical(p, device=HOME.stat().st_dev)
                rows.append(dict(path=str(p), member=str(p.relative_to(HOME)),
                                 bytes=p.stat().st_size, sha256=digest(p)))
    archive = out / "server-records.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for row in rows:
            bundle.add(row["path"], arcname=row["member"], recursive=False)
    record = dict(path=str(archive), sha256=digest(archive), members=rows)
    verify_archive(record)
    write_json(out / "manifest.json", record)
    (out / "RESTORE.md").write_text(
        "先核对 manifest.json 中的整个包及成员 SHA-256。将 server-records.tar.gz 解包到新的独立目录；"
        "成员路径相对于原 /home/wenjie。只恢复日志和 PID 记录，不将历史 PID 用于进程控制。\n",
        encoding="utf-8")
    if json.loads((out / "manifest.json").read_text()) != record:
        raise ValueError("归档清单回读不符")
    return record


def verify_archive(record):
    if digest(record["path"]) != record["sha256"]:
        raise ValueError("日志恢复包哈希不符")
    with tarfile.open(record["path"], "r:gz") as bundle:
        expected = {r["member"]: r for r in record["members"]}
        members = bundle.getmembers()
        if len(members) != len(expected) or {m.name for m in members} != set(expected):
            raise ValueError("日志恢复包成员不符")
        for member in members:
            if not member.isfile() or member.size != expected[member.name]["bytes"]:
                raise ValueError("日志恢复包成员类型或大小不符")
            with bundle.extractfile(member) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected[member.name]["sha256"]:
                    raise ValueError("日志恢复包成员哈希不符")


def make_plan(out):
    guard(out)
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    versions = readiness()
    rows = {}
    for p in TARGETS:
        canonical(p, device=HOME.stat().st_dev)
        rows[str(p)] = snapshot(p, hashes=True)
    vsix = [verify_vsix(p, EXT / p.name) for p in TARGETS[5:]]
    record = dict(schema="wenjie-ide-cleanup-v1", created_utc=utc(),
                  repository_revision=command(["git", "-C", str(REPO), "rev-parse", "HEAD"]),
                  targets=rows, protected=protected_state(), readiness=versions,
                  vsix=vsix, archive=archive_records(out),
                  quota=command(["quota", "-w"]), elapsed_seconds=time.monotonic() - started)
    record["allocated_bytes"] = sum(r["allocated_bytes"] for rows in rows.values() for r in rows)
    write_json(out / "plan.json", record)
    if json.loads((out / "plan.json").read_text()) != record:
        raise ValueError("计划回读不符")
    print(json.dumps(dict(stage="planned", allocated_bytes=record["allocated_bytes"],
                          plan_sha256=digest(out / "plan.json"), elapsed_seconds=record["elapsed_seconds"])), flush=True)


def remove_target(path, expected):
    canonical(path, device=HOME.stat().st_dev)
    if snapshot(path, hashes=True) != expected:
        raise ValueError(f"删除前内容变化：{path}")
    no_references([path], login_user="wenjie")
    subprocess.run(["rm", "-r", "--one-file-system", "--preserve-root=all", "--", str(path)],
                   check=True, capture_output=True, text=True, timeout=60)
    if path.exists() or path.is_symlink():
        raise ValueError(f"删除后路径仍存在：{path}")


def apply(out, expected_sha):
    guard(out)
    plan_path = out / "plan.json"
    if digest(plan_path) != expected_sha:
        raise ValueError("计划 SHA-256 不符")
    plan = json.loads(plan_path.read_text())
    if set(plan["targets"]) != {str(p) for p in TARGETS}:
        raise ValueError("计划包含白名单外目标")
    if plan["repository_revision"] != command(["git", "-C", str(REPO), "rev-parse", "HEAD"]):
        raise ValueError("运行代码版本变化")
    readiness()
    if protected_state() != plan["protected"]:
        raise ValueError("保留材料在计划后发生变化")
    verify_archive(plan["archive"])
    for p in TARGETS:
        canonical(p, device=HOME.stat().st_dev)
        if snapshot(p, hashes=True) != plan["targets"][str(p)]:
            raise ValueError(f"清单或内容变化：{p}")
    receipt = dict(started_utc=utc(), complete=False, removed=[], quota_before=command(["quota", "-w"]),
                   plan_sha256=expected_sha, repository_revision=plan["repository_revision"])
    write_json(out / "receipt.json", receipt)
    try:
        for p in TARGETS:
            readiness()
            remove_target(p, plan["targets"][str(p)])
            receipt["removed"].append(dict(path=str(p), allocated_bytes=sum(
                r["allocated_bytes"] for r in plan["targets"][str(p)])))
            write_json(out / "receipt.json", receipt)
            print(json.dumps(dict(stage="removed", path=str(p))), flush=True)
        receipt["protected_unchanged"] = protected_state() == plan["protected"]
        receipt["readiness"] = readiness()
        verify_archive(plan["archive"])
        if not receipt["protected_unchanged"]:
            raise ValueError("保留材料核对不符")
        receipt["complete"] = True
    finally:
        receipt["finished_utc"] = utc()
        receipt["quota_after"] = command(["quota", "-w"])
        receipt["removed_allocated_bytes"] = sum(r["allocated_bytes"] for r in receipt["removed"])
        write_json(out / "receipt.json", receipt)
    if json.loads((out / "receipt.json").read_text()) != receipt:
        raise ValueError("收据回读不符")
    print(json.dumps(receipt, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "apply"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    if args.mode == "plan":
        make_plan(args.out)
    else:
        if not args.plan_sha256:
            parser.error("apply 需要 --plan-sha256")
        apply(args.out, args.plan_sha256)


if __name__ == "__main__":
    main()
