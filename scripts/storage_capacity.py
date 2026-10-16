"""安装、检查账户容量保护，并生成可审查的全期预算。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.durable_control import durable_json
from sirui_storage_budget import (StoragePlan, CapacityLedger, StorageBudgetError,
                                  installed_policy, POLICY_SCHEMA, GIB)
from _storage_capacity_runtime import quota_snapshot, process_start


def install(alias=None):
    import pwd
    user = pwd.getpwuid(os.getuid())
    if {"wenjie": 1005, "wangly": 1007}.get(user.pw_name) != os.getuid():
        raise StorageBudgetError("容量策略仅安装到核对过的公司研究账户")
    alias = alias or ("sirui-wangly" if user.pw_name == "wangly" else "s3")
    home = Path(user.pw_dir)
    policy = dict(schema=POLICY_SCHEMA, account=user.pw_name, uid=os.getuid(), alias=alias,
        publication_prefix=f"{alias}/{user.pw_name}",
        ledger=str(home / ".local/state/sirui/storage-capacity/ledger.sqlite3"), reserve_bytes=0)
    sample = quota_snapshot(policy)
    if sample["system_available_bytes"] < 3*GIB:
        raise StorageBudgetError("系统盘余量不足，不能安装容量保护")
    ledger = CapacityLedger(policy["ledger"], user.pw_name)
    ledger.refresh(**sample)
    target = home / ".config/sirui/storage-policy.json"
    if target.is_symlink():
        raise StorageBudgetError("策略文件不能是链接")
    if target.exists() and json.loads(target.read_text()) != policy:
        raise StorageBudgetError("已有不同的容量策略，须核对后显式迁移")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    durable_json(target, policy)
    target.chmod(0o600)
    if installed_policy() != policy:
        raise StorageBudgetError("安装后策略身份不一致")
    return dict(installed=True, policy=policy, capacity=ledger.inspect())


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="operation", required=True)
    commands.add_parser("install").add_argument("--alias")
    commands.add_parser("status")
    commands.add_parser("reconcile-lease").add_argument("--token", required=True)
    commands.add_parser("reconcile-absent").add_argument("--path", required=True)
    validate = commands.add_parser("validate"); validate.add_argument("--plan", type=Path, required=True)
    make = commands.add_parser("make-plan")
    for key in ("task-id", "purpose", "consumer", "expires-when", "estimate-evidence"):
        make.add_argument("--"+key, required=True)
    make.add_argument("--root", action="append", required=True)
    for key in ("remaining-units", "retained-bytes-per-unit", "working-set-bytes", "migration-bytes",
                "metadata-bytes", "system-peak-bytes", "hot-peak-bytes"):
        make.add_argument("--"+key, type=int, required=True)
    make.add_argument("--output", type=Path, required=True)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if args.operation == "install":
        result = install(args.alias)
    elif args.operation == "validate":
        plan = StoragePlan(json.loads(args.plan.read_text(encoding="utf-8")))
        result = dict(valid=True, peak_additional_bytes=plan.peak_bytes, plan=plan.document)
    else:
        policy = installed_policy()
        if policy is None:
            raise StorageBudgetError("账户容量策略尚未安装")
        if args.operation in {"status", "reconcile-lease", "reconcile-absent"}:
            ledger = CapacityLedger(policy["ledger"], policy["account"])
            ledger.refresh(**quota_snapshot(policy))
            if args.operation == "reconcile-lease":
                def live(pid, started):
                    try:
                        return process_start(pid) == started
                    except FileNotFoundError:
                        return False
                def empty(scope):
                    path = Path(scope)
                    if not path.is_relative_to("/sys/fs/cgroup"):
                        raise StorageBudgetError("租约 scope 位置不符")
                    return not path.exists() or not any(p.read_text().strip() for p in path.rglob("cgroup.procs"))
                ledger.reconcile_dead(args.token, owner_is_live=live, scope_is_empty=empty)
            if args.operation == "reconcile-absent":
                from cleanup_wangly_s3 import Objects
                client = Objects(alias=policy["alias"], bucket=policy["account"])
                mount = Path("/home") / policy["account"] / "hdd-store"
                relative = Path(args.path).relative_to(mount).as_posix()
                ledger.reconcile_absent(args.path, verify_absent=lambda p: client.absent(relative))
            result = ledger.inspect()
        else:
            data = {k:v for k,v in vars(args).items() if k not in {"operation", "root", "output"}}
            data.update(schema="sirui-storage-plan-v1", account=policy["account"], roots=args.root)
            plan = StoragePlan(data)
            output = args.output.absolute()
            if output.exists() or output.is_relative_to(Path("/home") / policy["account"] / "hdd-store"):
                raise StorageBudgetError("新预算必须写到独立系统盘文件")
            durable_json(output, data)
            result = dict(path=str(output), peak_additional_bytes=plan.peak_bytes)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
