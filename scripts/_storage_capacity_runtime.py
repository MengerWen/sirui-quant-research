"""连接公共 guard、账户配额读数与本地空间账本。"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import time

from sirui_storage_budget import (CapacityLedger, StoragePlan, StorageBudgetError,
                                   installed_policy, GIB)


def quota_snapshot(policy):
    from cleanup_wangly_s3 import Objects
    client = Objects(alias=policy["alias"], bucket=policy["account"], timeout=10)
    row = client.account()
    quota = row.get("details", {}).get("quota", {})
    if row.get("name") != policy["account"] or quota.get("quotatype") != "hard":
        raise StorageBudgetError("账户桶身份或硬配额无法确认")
    result = subprocess.run(["quota", "-w"], capture_output=True, text=True, timeout=10)
    entries = [line.split() for line in result.stdout.splitlines() if line.strip().startswith("/dev/")]
    if len(entries) != 1:
        raise StorageBudgetError("系统盘个人配额读数不唯一")
    try:
        used, limit = int(entries[0][1].rstrip("*")), int(entries[0][3])
        if limit <= 0 or used > limit:
            raise ValueError()
    except (ValueError, IndexError):
        raise StorageBudgetError("系统盘个人配额读数无效") from None
    return dict(used_bytes=row["size"], quota_bytes=quota["quota"],
                system_available_bytes=(limit-used)*1024,
                hot_available_bytes=shutil.disk_usage("/tmp").free,
                reserve_bytes=int(policy.get("reserve_bytes", 0)))


def process_start(pid):
    raw = (Path("/proc") / str(pid) / "stat").read_text()
    return raw.rsplit(")", 1)[1].split()[19]


class StorageRuntime:
    def __init__(self, policy, plan, *, sample=quota_snapshot):
        self.policy, self.plan, self.sample = policy, plan, sample
        self.ledger = CapacityLedger(policy["ledger"], policy["account"])
        self.token = None
        self.scope = None
        self.error = None
        self.next_check = time.monotonic()+30
        self.previous_token = os.environ.get("SIRUI_STORAGE_LEASE")
        self.previous_staging = os.environ.get("SIRUI_STORAGE_STAGING")
        self.ledger.refresh(**sample(policy))
        if plan is not None:
            self.token = self.ledger.reserve(plan, owner_pid=os.getpid(), process_start=process_start(os.getpid()))
            os.environ["SIRUI_STORAGE_LEASE"] = self.token
            self.staging = Path("/tmp") / f'{policy["account"]}-storage-{self.token}'
            self.staging.mkdir(mode=0o700)
            os.environ["SIRUI_STORAGE_STAGING"] = str(self.staging)
        else:
            os.environ.pop("SIRUI_STORAGE_LEASE", None)

    def check(self, *, force=False):
        if self.error:
            raise StorageBudgetError(self.error)
        if force or time.monotonic() >= self.next_check:
            try:
                self.ledger.refresh(**self.sample(self.policy))
                if self.token:
                    self.ledger.heartbeat(self.token, scope=None if self.scope is None else str(self.scope))
            except Exception as exc:
                self.error = f"运行期空间检查失败：{type(exc).__name__}: {exc}"
                raise StorageBudgetError(self.error) from None
            self.next_check = time.monotonic()+30

    def close(self):
        if self.token:
            try:
                occupied = (self.scope is not None and self.scope.exists() and any(
                    p.read_text().strip() for p in self.scope.rglob("cgroup.procs")))
            except OSError:
                occupied = True
            if not occupied:
                self.ledger.close(self.token)
        if self.previous_token is None:
            os.environ.pop("SIRUI_STORAGE_LEASE", None)
        else:
            os.environ["SIRUI_STORAGE_LEASE"] = self.previous_token
        if self.previous_staging is None:
            os.environ.pop("SIRUI_STORAGE_STAGING", None)
        else:
            os.environ["SIRUI_STORAGE_STAGING"] = self.previous_staging
        if self.token and self.staging.is_dir() and not any(self.staging.iterdir()):
            self.staging.rmdir()

    def evidence(self):
        try:
            snap = self.ledger.inspect()
        except StorageBudgetError:
            snap = {"sample_unavailable": True}
        return dict(enforced=True, read_only=self.plan is None, token=self.token,
                    plan=None if self.plan is None else self.plan.document,
                    error=self.error, **{k:v for k,v in snap.items() if k != "leases"})


def prepare_storage(args):
    policy = installed_policy()
    if policy is None:
        if getattr(args, "storage_plan", None) or getattr(args, "storage_read_only", False):
            raise StorageBudgetError("必须先安装并核对当前账户容量策略")
        return None
    path = getattr(args, "storage_plan", None) or os.environ.get("SIRUI_STORAGE_PLAN")
    readonly = getattr(args, "storage_read_only", False)
    if readonly and getattr(args, "storage_plan", None) is None:
        path = None
    if bool(path) == bool(readonly):
        raise StorageBudgetError("标准运行必须声明 --storage-plan 或 --storage-read-only")
    plan = None if readonly else StoragePlan(json.loads(Path(path).read_text(encoding="utf-8")))
    if plan is not None and plan.document["account"] != policy["account"]:
        raise StorageBudgetError("运行预算属于其他账户")
    if readonly:
        mount = PurePosixPath("/home") / policy["account"] / "hdd-store"
        for target in (args.log, args.manifest_out):
            raw = "" if target is None else Path(target).as_posix()
            absolute = raw if raw.startswith("/") else Path(target).absolute().as_posix() if target is not None else ""
            if target is not None and PurePosixPath(absolute).is_relative_to(mount):
                raise StorageBudgetError("只读任务的日志及 guard 指针须保存在系统盘")
    return StorageRuntime(policy, plan)
