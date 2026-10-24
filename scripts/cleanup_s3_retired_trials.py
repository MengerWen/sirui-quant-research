"""按精确清单退役已结束试跑的载荷，保留双份持久凭证。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import urllib.parse

import cleanup_wangly_s3 as storage
from cleanup_calibration_storage import digest, no_references

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.durable_control import durable_json

ACCOUNTS = {"wenjie": (1005, "usage"), "wangly": (1007, "sirui-wangly")}
BATCHES = ("primary", "f40-duplicates")
CERTIFICATE = "outputs/sirui/storage-cleanup/2026-10-24-retired-trials/"
PROTECTED = ("outputs/sirui/formal-results/", "outputs/sirui/environment/",
             "outputs/sirui/code-archives/", "outputs/sirui/cleanup-archives/",
             "outputs/sirui/storage-cleanup/")


def client(account, batch="primary"):
    if batch not in BATCHES:
        raise ValueError("清理批次名称不符")
    uid, alias = ACCOUNTS[account]
    if os.getuid() != uid or Path.home() != Path("/home") / account:
        raise ValueError("执行账户与清单不符")
    storage.BUCKET = account
    storage.MOUNT = f"/home/{account}/hdd-store/"
    config = json.loads((Path.home() / ".mc/config.json").read_text())["aliases"][alias]
    endpoint = urllib.parse.urlsplit(config["url"])
    if endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("对象入口必须是已登记的本机 MinIO")
    value = storage.Objects.__new__(storage.Objects)
    value.endpoint = config["url"].rstrip("/")
    value.access, value.secret, value.timeout = config["accessKey"], config["secretKey"], 30
    value.cleanup_batch = batch
    return value


def validate(row, plan):
    account = plan["bucket"]
    uid = str(ACCOUNTS[account][0])
    target = row["target"]
    key = storage.object_key(target["key"])
    prefixes = [storage.task_prefix(p) for p in plan["allowed_prefixes"]]
    if (key.endswith("/") or not any(key.startswith(p) for p in prefixes)
            or any(key.startswith(p) for p in (*PROTECTED, *plan["protected_prefixes"]))
            or key in {r["identity"]["key"] for r in plan.get("retained", [])}):
        raise ValueError("目标越出试跑范围或属于保留集合")
    if target.get("uid") != uid or not stat.S_ISREG(int(target.get("mode") or "0")):
        raise ValueError("目标不是本账户的普通对象")
    if (row.get("classification") not in ("obsolete", "duplicate")
            or not row.get("reason") or not row.get("proof") or len(row.get("sha256", "")) != 64):
        raise ValueError("缺少到期依据或完整内容身份")
    source = row.get("retained_source")
    if row["classification"] == "duplicate":
        if (not source or source["key"] == key or source["bytes"] != target["bytes"]
                or source.get("uid") != uid or not stat.S_ISREG(int(source.get("mode") or "0"))):
            raise ValueError("重复对象缺少独立的本账户保留来源")


def filesystem_check(account, identity, objects=None):
    root = Path(f"/home/{account}/hdd-store")
    path = root / storage.object_key(identity["key"])
    try:
        for parent in (path, *path.parents):
            if parent == root.parent:
                break
            if parent.is_symlink():
                raise ValueError(f"对象路径含符号链接：{path}")
        info = path.stat()
    except PermissionError:
        if objects is None:
            raise
        markers, virtual = [], 0
        for parent in PurePosixPath(identity["key"]).parents:
            if str(parent) == ".":
                continue
            key = str(parent) + "/"
            try:
                marker = objects.head(key)
            except storage.StorageError as error:
                if error.status != 404:
                    raise
                markers.append(dict(key=key, virtual=True))
                virtual += 1
                continue
            mode = int(marker.get("mode") or "0")
            directory = stat.S_ISDIR(mode) or (stat.S_IFMT(mode) == 0
                        and marker["key"].endswith("/") and marker["bytes"] == 0)
            if (marker.get("uid") != str(ACCOUNTS[account][0])
                    or not directory or mode & 0o700 != 0o700):
                raise ValueError("实际目录标记归属、类型或权限不符")
            markers.append(marker)
        if (not virtual or objects.head(identity["key"]) != identity
                or identity.get("uid") != str(ACCOUNTS[account][0])
                or not stat.S_ISREG(int(identity.get("mode") or "0"))):
            raise ValueError("不能将权限错误确认为 S3FS 虚拟目录映射")
        return dict(projection="virtual-directory", markers=markers)
    if (info.st_uid != ACCOUNTS[account][0] or info.st_dev != root.stat().st_dev
            or not stat.S_ISREG(info.st_mode) or info.st_size != identity["bytes"]):
        raise ValueError(f"挂载路径身份不符：{path}")
    return dict(projection="direct", device=info.st_dev, uid=info.st_uid)


def publish(objects, account, name, raw):
    batch = getattr(objects, "cleanup_batch", "primary")
    if batch not in BATCHES:
        raise ValueError("清理批次越出凭证命名空间")
    key = CERTIFICATE + account + "/" + (batch + "/" if batch != "primary" else "") + name
    headers = {"Content-Type": "application/json", "x-amz-meta-uid": str(ACCOUNTS[account][0]),
               "x-amz-meta-gid": str(os.getgid()), "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
    with objects.request("PUT", "/" + account + "/" + key, headers=headers, data=raw) as response:
        response.read()
    identity = objects.head(key)
    if identity["bytes"] != len(raw) or objects.hash(identity) != hashlib.sha256(raw).hexdigest():
        raise ValueError("S3 凭证未通过完整回读")


def verify_retained(objects, records):
    for row in records:
        if objects.hash(row["identity"]) != row["sha256"]:
            raise ValueError("保留参数或验收证据发生变化")


def prepare(objects, spec, output):
    account = spec["account"]
    targets = [r["key"] for r in spec["targets"]]
    if len(targets) != len(set(targets)) or set(targets).intersection(spec["retained_keys"]):
        raise ValueError("目标重复或包含保留证据")
    roots = [storage.MOUNT + p for p in spec["allowed_prefixes"]]
    no_references(roots, login_user=account)
    plan = dict(schema="wangly-s3-cleanup-v1", bucket=account, allowed_prefixes=spec["allowed_prefixes"],
                cleanup_batch=getattr(objects, "cleanup_batch", "primary"),
                protected_prefixes=spec["protected_prefixes"], entries=[], retained=[],
                created_utc=storage.utc(), lifecycle=spec["lifecycle"],
                execution_revision=subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True).strip())
    for key in spec["retained_keys"]:
        identity = objects.head(key)
        plan["retained"].append(dict(identity=identity, sha256=objects.hash(identity)))
    for item in spec["targets"]:
        identity = objects.head(item["key"])
        if (identity["bytes"] != item["expected_bytes"]
                or identity["etag"].strip('"') != item["expected_etag"].strip('"')):
            raise ValueError("目标与本次完整盘点不符")
        path_check = filesystem_check(account, identity, objects)
        row = dict(target=identity, sha256=objects.hash(identity), classification=item["classification"],
                   reason=item["reason"], proof=item["proof"])
        row["path_check"] = path_check
        if item.get("retained_source"):
            row["retained_source"] = objects.head(item["retained_source"])
            if objects.hash(row["retained_source"]) != row["sha256"]:
                raise ValueError("重复对象完整 SHA 不同")
        validate(row, plan)
        plan["entries"].append(row)
    if not plan["retained"] or not plan["entries"]:
        raise ValueError("保留证据或删除目标为空")
    plan["max_delete_bytes"] = sum(r["target"]["bytes"] for r in plan["entries"])
    verify_retained(objects, plan["retained"])
    durable_json(output, plan)
    publish(objects, account, "plan.json", output.read_bytes())
    print(json.dumps(dict(plan_sha256=digest(output), objects=len(plan["entries"]),
                          bytes=plan["max_delete_bytes"])), flush=True)


def apply(objects, plan_path, receipt_path, expected_sha):
    plan = json.loads(plan_path.read_text())
    account = plan["bucket"]
    if plan.get("cleanup_batch", "primary") != getattr(objects, "cleanup_batch", "primary"):
        raise ValueError("执行批次与清单不同")
    if digest(plan_path) != expected_sha:
        raise ValueError("清单 SHA 不符")
    verify_retained(objects, plan["retained"])
    publish(objects, account, "plan.json", plan_path.read_bytes())
    original_delete = objects.delete

    def delete(identity):
        filesystem_check(account, identity, objects)
        original_delete(identity)

    objects.delete = delete

    def references(roots):
        no_references(roots, login_user=account)

    def receipt(path, document):
        durable_json(path, document)
        publish(objects, account, "receipt.json", Path(path).read_bytes())

    result = storage.apply(objects, plan_path, receipt_path, expected_sha,
                           reference_check=references, entry_validator=validate, receipt_writer=receipt)
    verify_retained(objects, plan["retained"])
    result["retained_verified_utc"] = storage.utc()
    receipt(receipt_path, result)
    print(json.dumps({k: result[k] for k in ("complete", "removed_bytes", "retained_verified_utc")}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "apply"))
    parser.add_argument("--account", choices=tuple(ACCOUNTS), required=True)
    parser.add_argument("--batch", choices=BATCHES, default="primary")
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    objects = client(args.account, args.batch)
    if args.mode == "prepare":
        spec = json.loads(args.spec.read_text(encoding="utf-8-sig"))
        if spec["account"] != args.account:
            raise ValueError("规格账户不符")
        prepare(objects, spec, args.plan)
    else:
        if json.loads(args.plan.read_text())["bucket"] != args.account:
            raise ValueError("删除账户不符")
        apply(objects, args.plan, args.receipt, args.plan_sha256)


if __name__ == "__main__":
    main()
