"""摘要并退役固定旧试跑载荷；活动生产、参数和订单摘要继续保留。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "因子/algobench/src"))
from algobench import formal_trial_retention as policy
from algobench.formal_accepted_detail_retention import summarize
from algobench.durable_control import durable_bytes, durable_json
from cleanup_calibration_storage import digest, no_references
from cleanup_precheck_prediction_exports import read_document
from cleanup_s3_retired_trials import filesystem_check
from cleanup_wangly_s3 import Objects, StorageError, apply, emit, validate_target_identity

ASSESSMENT_SHA = "e84085afa1443dd5b9459bd310305b298f6f0b85550e9edbad206807228b050f"
CERTIFICATE = "outputs/sirui/storage-cleanup/2026-10-30-z3-retirement/"
EXPECTED_BYTES = 22_771_630_423
EXPECTED_OBJECTS = 516


def selected(assessment):
    if policy.content_hash(assessment) != ASSESSMENT_SHA:
        raise ValueError("本次535对象候选身份改变")
    rows = [row for group in assessment["groups"] for row in group["objects"]]
    if len(rows) != 535 or len({row["key"] for row in rows}) != 535:
        raise ValueError("候选对象覆盖不符")
    kept = [row for row in rows if "/order_audit_summary/" in row["key"]]
    if len(kept) != 19 or sum(row["bytes"] for row in kept) != 3_824_781:
        raise ValueError("订单摘要保留范围不符")
    targets = [row for row in rows if row not in kept]
    if len(targets) != EXPECTED_OBJECTS or sum(row["bytes"] for row in targets) != EXPECTED_BYTES:
        raise ValueError("实际目标预算不符")
    for row in targets:
        policy.category(row["key"])
    return sorted(targets, key=lambda row: row["key"]), kept


def put(objects, key, raw):
    if not key.startswith(CERTIFICATE) or len(raw) > 16 * 1024**2:
        raise ValueError("凭证写入越界或过大")
    sha = hashlib.sha256(raw).hexdigest()
    if not objects.absent(key):
        identity = objects.head(key)
        if objects.hash(identity) != sha:
            raise ValueError("既有S3保留凭证内容不同")
        return dict(identity=identity, sha256=sha)
    headers = {"Content-Type": "application/octet-stream", "x-amz-meta-uid": "1007",
               "x-amz-meta-gid": str(os.getgid()), "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
    with objects.request("PUT", "/wangly/" + key, data=raw, headers=headers) as response:
        response.read()
    identity = objects.head(key)
    if identity["bytes"] != len(raw) or objects.hash(identity) != sha:
        raise ValueError("保留凭证持久回读失败")
    return dict(identity=identity, sha256=sha)


def small_document(objects, key, *, optional=False):
    try:
        identity = objects.head(key)
    except StorageError as error:
        if optional and error.status == 404:
            return None
        raise
    if identity["bytes"] > 256 * 1024**2:
        raise ValueError("控制文件超过原始清单预算")
    value, sha = read_document(objects, identity)
    return value, dict(identity=identity, sha256=sha)


def check_budget(control):
    size = sum(path.stat().st_size for root in (control, policy.registry()) if root.exists()
               for path in root.rglob("*") if path.is_file())
    if size > 512 * 1024**2:
        raise ValueError("试跑摘要与控制文件超过512MiB预算")
    return size


def telemetry_summary(value, original_sha256):
    if value.get("status") != "success" or value.get("factor_window_token") != "win_0930_0935":
        raise ValueError("只摘要已成功的固定窗口日遥测")
    result = summarize(value, "telemetry", original_sha256=original_sha256)
    # 逐股计时和诊断远小于订单级列表，仍保留以复核异常和利用率。
    result["stock_day_phase_rows"] = value.get("stock_day_phase_rows", [])
    result["detail_retention"]["retired_fields"].pop("stock_day_phase_rows", None)
    result["stock_diagnostic_summaries"] = [
        {key: item for key, item in row.items() if not isinstance(item, (list, dict))
         or key in {"diagnostics", "window_state_comparison", "context_version_comparison"}}
        for row in value.get("stock_proxy_bank_telemetry", [])
    ]
    return result


def prepare(objects, assessment, inventory, control):
    targets, summaries = selected(assessment)
    if objects.account()["details"].get("versioning") or objects.account()["details"].get("versioningSuspended"):
        raise ValueError("版本桶不能执行普通退役")
    roots = sorted({trial_root(row["key"]) for row in targets})
    no_references([policy.MOUNT + root for root in roots])
    control.mkdir(parents=True, exist_ok=True)
    entries = []
    for index, old in enumerate(targets):
        checkpoint = control / "prepared" / (hashlib.sha256(old["key"].encode()).hexdigest() + ".json")
        if checkpoint.exists():
            row = json.loads(checkpoint.read_bytes())
            if objects.head(old["key"]) != row["target"]:
                raise ValueError("准备断点的原始对象改变")
            entries.append(row)
            continue
        identity = objects.head(old["key"])
        if identity["bytes"] != old["bytes"] or identity["etag"] != old["etag"]:
            raise ValueError("原始目标与盘点不同")
        filesystem_check("wangly", identity, objects)
        kind = policy.category(old["key"])
        proof = dict(category=kind)
        if kind == "telemetry":
            if identity["bytes"] > 180_000_000:
                raise ValueError("遥测超过已测180MB输入预算")
            hasher = hashlib.sha256()
            class Reader:
                def read(self, size=-1):
                    raw = source.read(size)
                    hasher.update(raw)
                    return raw
            with objects.request("GET", "/wangly/" + old["key"], headers={"If-Match": identity["etag"]}) as source:
                with gzip.GzipFile(fileobj=Reader()) as stream:
                    value = json.load(stream)
            sha = hasher.hexdigest()
            day = old["key"].split("/old256/runs/", 1)[1].split("/")[0]
            if value.get("date") != day or objects.head(old["key"]) != identity:
                raise ValueError("遥测日期或读取身份改变")
            summary = telemetry_summary(value, sha)
            del value
            raw = gzip.compress((json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n").encode(),
                                compresslevel=6, mtime=0)
            del summary
            if not 0 < len(raw) < identity["bytes"] or len(raw) > 8 * 1024**2:
                raise ValueError("摘要没有减少体积或超出8MiB预算")
            backup = put(objects, CERTIFICATE + "summaries/" + hashlib.sha256(old["key"].encode()).hexdigest() + ".json.gz", raw)
            local = policy.control_path(old["key"]).with_suffix(".payload")
            if local.exists() and local.read_bytes() != raw:
                raise ValueError("准备断点的摘要正文不同")
            if not local.exists():
                durable_bytes(local, raw)
            proof.update(summary_sha256=backup["sha256"], summary_bytes=len(raw), backup=backup)
        else:
            sha = objects.hash(identity)
        row = dict(target=identity, sha256=sha, classification="obsolete",
                   reason="旧试跑的完整订单重放或成功逐股展开用途结束；结果与证据保留", proof=proof)
        durable_json(checkpoint, row)
        entries.append(row)
        emit("trial_prepared", index=index + 1, objects=len(targets), bytes=identity["bytes"], category=kind,
             control_bytes=check_budget(control))
    target_keys = {row["target"]["key"] for row in entries}
    preserved = {}
    all_rows = {row["key"]: row for row in inventory + summaries if row["bytes"] and row["key"] not in target_keys}
    def protect(old):
        identity = objects.head(old["key"])
        if identity["bytes"] != old["bytes"] or identity["etag"] != old["etag"]:
            raise ValueError("保留结果与盘点不同：" + old["key"])
        return old["key"], dict(identity=identity, sha256=objects.hash(identity))
    with ThreadPoolExecutor(max_workers=2) as pool:
        for key, value in pool.map(protect, all_rows.values()):
            preserved[key] = value
    buckets = {}
    for row in entries:
        if row["proof"]["category"] == "telemetry":
            backup = row["proof"]["backup"]
            preserved[backup["identity"]["key"]] = backup
            continue
        root = row["target"]["key"].split("/generations/")[0]
        buckets.setdefault(root, []).append(dict(key=row["target"]["key"], sha256=row["sha256"]))
    for root in buckets:
        value, retained = small_document(objects, root + "/manifest.json")
        preserved[retained["identity"]["key"]] = retained
        if value.get("metadata", {}).get("contains_raw_l2_rows") is not False:
            raise ValueError("旧逐订单桶缺少派生产物证明")
    for key, expected in (
        ("outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json",
         "5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb"),
        ("outputs/sirui/f40-full-period-20261024/calibration/runtime_parameters.json",
         "7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25"),
    ):
        identity = objects.head(key)
        if objects.hash(identity) != expected:
            raise ValueError("当前生产的必要冻结参数发生变化")
        preserved[key] = dict(identity=identity, sha256=expected)
    plan = dict(schema="wangly-s3-cleanup-v1", retention_schema=policy.SCHEMA, bucket="wangly",
                assessment_sha256=ASSESSMENT_SHA, allowed_prefixes=roots, entries=entries,
                max_delete_bytes=sum(row["target"]["bytes"] for row in entries), preserved=list(preserved.values()),
                buckets=buckets, retained_order_summaries=summaries,
                execution_revision=os.environ.get("SIRUI_EXECUTION_REVISION", ""))
    durable_json(control / "plan.json", plan)
    put(objects, CERTIFICATE + "plan.json", (control / "plan.json").read_bytes())
    return plan


def trial_root(key):
    for root in policy.DETAIL_ROOTS:
        if key.startswith(root):
            return root
    if key.startswith(policy.BANK):
        run = key[len(policy.BANK):].split("/")[0]
        if run in policy.TELEMETRY_RUNS:
            return policy.BANK + run + "/"
    raise ValueError("试跑根不在固定范围")


def certificate(row, plan_sha):
    proof = row["proof"]
    value = dict(schema=policy.SCHEMA, status="retired", category=proof["category"], key=row["target"]["key"],
                 original_sha256=row["sha256"], original_bytes=row["target"]["bytes"], plan_sha256=plan_sha)
    if proof["category"] == "telemetry":
        value.update(storage="ext4", summary_sha256=proof["summary_sha256"], summary_bytes=proof["summary_bytes"],
                     backup=proof["backup"])
    return value


def validate_entry(row, plan):
    validate_target_identity(row, plan)
    if (plan.get("retention_schema") != policy.SCHEMA or plan.get("assessment_sha256") != ASSESSMENT_SHA
            or policy.category(row["target"]["key"]) != row["proof"]["category"]
            or row["classification"] != "obsolete" or len(row.get("sha256", "")) != 64):
        raise ValueError("试跑删除清单身份不符")


def verify_preserved(objects, plan, *, full):
    def verify(row):
        if objects.head(row["identity"]["key"]) != row["identity"]:
            raise ValueError("保留结果身份改变")
        if full and objects.hash(row["identity"]) != row["sha256"]:
            raise ValueError("保留结果完整SHA改变")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(verify, plan["preserved"]))


def verify_component_bindings(objects, plan):
    targets = {row["target"]["key"]: row for row in plan["entries"]
               if row["proof"]["category"] == "order_details"}
    matched = set()
    for root in plan["buckets"]:
        manifest, _ = small_document(objects, root + "/manifest.json")
        generation = manifest["generation_id"]
        hashes = manifest["metadata"]["component_file_sha256"]
        for component in manifest["components"]:
            key = policy.key(root + "/generations/" + generation + "/" + component["relative_path"])
            row = targets.get(key)
            if row is None:
                continue
            if (key in matched or hashes.get(component["name"]) != row["sha256"]
                    or component["byte_size"] != row["target"]["bytes"]):
                raise ValueError("逐订单载荷与原桶manifest的完整SHA或大小不同")
            matched.add(key)
    if matched != set(targets):
        raise ValueError("逐订单目标未全部绑定原始generation和组件manifest")
    return len(matched)


def register(objects, control, plan, plan_sha):
    no_references([policy.MOUNT + root for root in plan["allowed_prefixes"]])
    verify_preserved(objects, plan, full=True)
    bindings = verify_component_bindings(objects, plan)
    durable_json(control / "component-binding-verification.json", dict(verified_objects=bindings))
    for row in plan["entries"]:
        value = policy.publish_record(certificate(row, plan_sha))
        if value["category"] == "telemetry":
            policy.summary_payload(policy.MOUNT + value["key"])
            if objects.head(value["backup"]["identity"]["key"]) != value["backup"]["identity"]:
                raise ValueError("删除前S3摘要恢复副本身份改变")
        path = policy.control_path(value["key"])
        put(objects, CERTIFICATE + "registry/" + path.name, path.read_bytes())
    for root, targets in plan["buckets"].items():
        value = dict(schema=policy.SCHEMA, status="retired", category="bucket", key=root,
                     targets=targets, plan_sha256=plan_sha)
        policy.publish_record(value)
        path = policy.control_path(root, bucket=True)
        put(objects, CERTIFICATE + "registry/" + path.name, path.read_bytes())
    check_budget(control)


def verify_readers(objects, control, plan):
    from types import SimpleNamespace
    from algobench.formal.panel import resolve_day_manifest
    from algobench.formal_accepted_detail_retention import current_hash, matches_identity
    from algobench.formal_order_audit_retention import require_order_audits
    from algobench.formal_artifact_commit import resolve_artifact_components
    from algobench.formal_artifact_retirement import HistoricalArtifactRetiredError
    from algobench.formal_model328_sources import source_panel_frame
    from algobench.artifact_io import ObjectPublication
    publisher = ObjectPublication(policy.MOUNT.rstrip("/"), "sirui-wangly/wangly")
    result = dict(telemetry=0, retired_bucket_reads=0, panels=0, receipt_artifact_bindings=0)
    for row in plan["entries"]:
        if row["proof"]["category"] != "telemetry":
            continue
        path = policy.MOUNT + row["target"]["key"]
        day = row["target"]["key"].split("/old256/runs/", 1)[1].split("/")[0]
        value = resolve_day_manifest(dict(date=day, manifest_reference=dict(path=path, sha256=row["sha256"], compression="gzip")))
        if value.get("status") != "success" or value["detail_retention"]["original_sha256"] != row["sha256"]:
            raise ValueError("旧日遥测读取没有正确绑定摘要与原始SHA")
        result["telemetry"] += 1
    for root in plan["buckets"]:
        for reader in (require_order_audits, resolve_artifact_components):
            try:
                reader(Path(policy.MOUNT + root))
            except HistoricalArtifactRetiredError:
                result["retired_bucket_reads"] += 1
            else:
                raise ValueError("旧完整订单读取没有明确报告退役")
    scratch = control / "reader-staging"
    scratch.mkdir(exist_ok=True)
    store = SimpleNamespace(publisher=publisher, hot_root=scratch)
    for row in plan["preserved"]:
        name = row["identity"]["key"]
        if name.endswith("/factors.parquet"):
            frame = source_panel_frame(store, dict(path=policy.MOUNT + name, sha256=row["sha256"]))
            if frame.empty or "code" not in frame:
                raise ValueError("保留因子面板读取失败")
            result["panels"] += 1
        elif name.endswith("/receipt.json"):
            value, _ = small_document(objects, name)
            for artifact in value.get("artifacts", []):
                if "path" not in artifact or "sha256" not in artifact:
                    raise ValueError("旧来源receipt缺少完整产物身份")
                actual = current_hash(artifact["path"], publisher)
                if not matches_identity(artifact["path"], artifact["sha256"], actual):
                    raise ValueError("旧来源receipt无法读取保留结果或摘要")
                result["receipt_artifact_bindings"] += 1
    durable_json(control / "reader-verification.json", result)
    return result


def retire(objects, control, plan_sha):
    path = control / "plan.json"
    if digest(path) != plan_sha:
        raise ValueError("试跑清单SHA改变")
    plan = json.loads(path.read_bytes())
    if len(plan["entries"]) != EXPECTED_OBJECTS or plan["max_delete_bytes"] != EXPECTED_BYTES:
        raise ValueError("试跑清单完整范围改变")
    register(objects, control, plan, plan_sha)
    before = verify_readers(objects, control, plan)
    def checked(row, document):
        validate_entry(row, document)
        value = policy.record(policy.MOUNT + row["target"]["key"])
        if value is None or value["original_sha256"] != row["sha256"] or value["plan_sha256"] != plan_sha:
            raise ValueError("删除前退役凭证不符")
        if value["category"] == "telemetry":
            policy.summary_payload(policy.MOUNT + value["key"])
            if objects.head(value["backup"]["identity"]["key"]) != value["backup"]["identity"]:
                raise ValueError("摘要恢复副本在条件删除前改变")
    def receipt_writer(target, value):
        durable_json(target, value)
        raw = Path(target).read_bytes()
        name = CERTIFICATE + "receipt.json"
        headers = {"Content-Type": "application/json", "x-amz-meta-uid": "1007",
                   "x-amz-meta-gid": str(os.getgid()), "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
        if not objects.absent(name):
            headers["If-Match"] = objects.head(name)["etag"]
        with objects.request("PUT", "/wangly/" + name, data=raw, headers=headers) as stream:
            stream.read()
        identity = objects.head(name)
        if objects.hash(identity) != hashlib.sha256(raw).hexdigest():
            raise ValueError("删除准备回执的S3回读失败")
    def references(roots):
        no_references(roots)
    class CheckedObjects:
        def __getattr__(self, name):
            return getattr(objects, name)
        def delete(self, identity):
            filesystem_check("wangly", identity, objects)
            return objects.delete(identity)
    result = apply(CheckedObjects(), path, control / "receipt.json", plan_sha, reference_check=references,
                   entry_validator=checked, receipt_writer=receipt_writer)
    verify_preserved(objects, plan, full=True)
    after = verify_readers(objects, control, plan)
    result["preserved_full_hashes_verified"] = len(plan["preserved"])
    result.update(readers_before=before, readers_after=after)
    receipt_writer(control / "receipt.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "register", "apply"))
    parser.add_argument("--assessment", type=Path)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    if os.getuid() != 1007 or Path.home() != Path("/home/wangly"):
        raise ValueError("仅允许wangly UID1007执行")
    for root in (args.control, policy.registry()):
        if not root.is_absolute() or Path.home() not in root.parents:
            raise ValueError("控制和摘要必须位于本账户持久home内")
        root.mkdir(parents=True, exist_ok=True)
        if root.resolve() != root or root.stat().st_dev != Path.home().stat().st_dev or root.stat().st_uid != 1007:
            raise ValueError("控制或摘要目录的链接、设备或属主不符")
    start = time.monotonic()
    objects = Objects(timeout=30)
    if args.mode == "prepare":
        plan = prepare(objects, json.loads(args.assessment.read_bytes()), json.loads(args.inventory.read_bytes()), args.control)
        result = dict(objects=len(plan["entries"]), bytes=plan["max_delete_bytes"], sha256=digest(args.control / "plan.json"))
    elif args.mode == "register":
        path = args.control / "plan.json"
        if digest(path) != args.plan_sha256:
            raise ValueError("试跑清单SHA改变")
        register(objects, args.control, json.loads(path.read_bytes()), args.plan_sha256)
        result = dict(registered=True)
    else:
        receipt = retire(objects, args.control, args.plan_sha256)
        result = dict(complete=receipt["complete"], removed_bytes=receipt["removed_bytes"])
    emit("trial_retirement_stage_complete", mode=args.mode, seconds=time.monotonic() - start, **result)


if __name__ == "__main__":
    main()
