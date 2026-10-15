"""结束历史定参及逐股误差研究载荷，保留冻结评分和数值证据。"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleanup_calibration_storage import digest, no_references, UnverifiedProcessReferences
from cleanup_completed_calibration_hot import terminal_proof, RUN
from cleanup_precheck_prediction_exports import VersioningObjects, read_document
from cleanup_wangly_s3 import apply, emit, validate_target_identity
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.durable_control import durable_json
from algobench.formal_artifact_retirement import ROOTS, MOUNT, MECHANICAL, category, publish_record, SCHEMA

REPO = Path(__file__).resolve().parents[1]
EXPECTED = {"uncertainty": (601, 57_313_848_325), "f40_facts": (601, 147_503_298_560),
            "f40_episode": (53, 10_524_733_440), "calibration_audit": (2404, 18_354_914_308)}
INVENTORY_SHA = "507acf50a56a90c406034cba52e14a6d7ad830dc88a160db6979bfcb8325f42b"
ORDER = {name: i for i, name in enumerate(EXPECTED)}


def references(roots):
    for attempt in range(3):
        try:return no_references(roots)
        except UnverifiedProcessReferences as error:
            if error.matches or attempt == 2:raise
            time.sleep(.1)


class PrefetchedHashes:
    """仅有界预读SHA；既有apply独占条件删除和回执提交。"""
    def __init__(self, objects, entries, *, workers=4):
        if workers not in (1, 2, 3, 4):raise ValueError("hash并发须在1至4内")
        self.objects, self.entries = objects, iter(entries)
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.pending = deque()
        for _ in range(workers):self._submit()

    def _submit(self):
        row = next(self.entries, None)
        if row is not None:self.pending.append((row["target"], self.pool.submit(self.objects.hash, row["target"])))

    def hash(self, identity):
        target, future = self.pending.popleft()
        if target != identity:raise ValueError("预读目标顺序或身份不同")
        sha = future.result();self._submit()
        return sha

    def __getattr__(self, name):return getattr(self.objects, name)

    def close(self):self.pool.shutdown(wait=True, cancel_futures=True)


def validate_entry(row, plan):
    validate_target_identity(row, plan)
    name = category(row["target"]["key"])
    if (plan.get("retention_schema") != SCHEMA or plan.get("allowed_prefixes") != list(ROOTS)
            or row["classification"] != "obsolete" or row.get("retained_source")
            or row.get("proof", {}).get("category") != name or len(row.get("sha256", "")) != 64):
        raise ValueError("历史到期目标策略不符")


def make_plan(objects):
    path = REPO / "reports/2026-10/2026-10-15-wangly-s3-inventory-cleanup-evidence/metadata.tar.gz"
    if digest(path) != INVENTORY_SHA:raise ValueError("原始盘点身份不同")
    with tarfile.open(path) as tar:inventory = json.load(tar.extractfile("analysis/objects.json"))
    selected = []
    for row in inventory:
        try:name = category(row["key"])
        except ValueError:continue
        selected.append((name, row))
    for name, (count, size) in EXPECTED.items():
        group = [r for n, r in selected if n == name]
        if len(group) != count or sum(r["bytes"] for r in group) != size:raise ValueError("原始目标范围不同")
    terminal = terminal_proof();references([MOUNT + root for root in ROOTS])
    controls, numeric, lock = {}, {}, threading.Lock()

    def document(key):
        identity = objects.head(key);value, sha = read_document(objects, identity)
        with lock:controls[key] = dict(identity=identity, sha256=sha)
        return value, sha

    transfer, transfer_sha = document(MECHANICAL + "TRANSFER_MANIFEST.json")
    success, _ = document(MECHANICAL + "_SUCCESS")
    if success["manifest_sha256"] != transfer_sha:raise ValueError("机械封存身份不同")
    transfer_files = {v["path"]: v for v in transfer["files"]}

    def build(item):
        name, old = item;key = old["key"];target = objects.head(key)
        if (target["bytes"], target["etag"]) != (old["bytes"], old["etag"]):raise ValueError("目标与盘点不同")
        if name == "uncertainty":
            record = transfer_files[key[len(MECHANICAL):]]
            if record["bytes"] != target["bytes"]:raise ValueError("机械载荷清单大小不同")
            sha, control = record["sha256"], MECHANICAL + "TRANSFER_MANIFEST.json"
        else:
            control = key.rsplit("/", 1)[0] + ("/receipt.json" if name == "calibration_audit" else
                "/f40_sources.json" if name == "f40_facts" else "/manifest.json")
            value, _ = document(control)
            sha = value["audit_sha256"] if name == "calibration_audit" else value["archive"]["sha256"]
            if name == "calibration_audit":
                support = objects.head(key.rsplit("/", 1)[0] + "/supports.npz")
                with lock:numeric[support["key"]] = dict(identity=support, sha256=value["support_sha256"])
        row = dict(target=target, sha256=sha, classification="obsolete", reason="历史定参及逐股误差明细已到保留终点",
                   proof=dict(category=name, original_control=control))
        validate_entry(row, dict(retention_schema=SCHEMA, allowed_prefixes=list(ROOTS)))
        return row

    with ThreadPoolExecutor(max_workers=4) as pool:entries = list(pool.map(build, selected))
    emit("target_controls_verified", objects=len(entries))
    previous = Path.home() / ".cache/sirui-retention-second-audit-20261015/calibration-progress-retirement.plan.json"
    if digest(previous) != "7c2b5ac3c710142f8e585808fc9f52f610498491248fa20fe7129e8e73cb61e7":
        raise ValueError("已验收的day pack保护凭证不同")
    for row in json.loads(previous.read_text())["entries"]:
        for value in row["proof"]["retained"].values():numeric[value["identity"]["key"]] = value
    runtime_path = RUN / "calibration/runtime_parameters_v2.json"
    runtime, _ = document(str(runtime_path).removeprefix(MOUNT))
    table_root = runtime["kernel_parameter_table"]["directory"].removeprefix(MOUNT).rstrip("/") + "/"
    kernel_keys = [r["key"] for r in inventory if r["key"].startswith(table_root) and r["bytes"]]
    for source in runtime["source_files"].values():
        identity = objects.head(source["path"].removeprefix(MOUNT))
        numeric[identity["key"]] = dict(identity=identity, sha256=source["sha256"])
    def protect(key):
        identity = objects.head(key)
        return key, dict(identity=identity, sha256=objects.hash(identity))
    with ThreadPoolExecutor(max_workers=4) as pool:numeric.update(pool.map(protect, kernel_keys))
    emit("frozen_parameter_table_verified", objects=len(kernel_keys))
    core_names = ("factor_diagnostics.parquet", "market_states.parquet", "return_diagnostics.parquet",
                  "evaluation_labels.parquet", "support_diagnostics.parquet")
    def protect_mechanical(row):
        identity = objects.head(MECHANICAL + row["path"])
        if identity["bytes"] != row["bytes"]:raise ValueError("保留机械因子大小不同")
        return identity["key"], dict(identity=identity, sha256=row["sha256"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        numeric.update(pool.map(protect_mechanical, [r for r in transfer["files"] if r["path"].endswith(core_names)]))
    numeric.update(controls)
    prior_path = REPO / "reports/2026-10/2026-10-15-wangly-audit-retention-evidence/f40-cache-cleanup.json"
    prior = json.loads(prior_path.read_text())
    if not prior["complete"] or len(prior["removed"]) != 548 or prior["removed_bytes"] != 106_345_738_240:
        raise ValueError("此前548日恢复义务证明不同")
    facts = {r["target"]["key"]: r["sha256"] for r in entries if r["proof"]["category"] == "f40_facts"}
    recovery = []
    for row in prior["removed"]:
        if facts[row["retained_raw_archive"]["key"]] != row["raw_sha256"]:raise ValueError("旧恢复链原始SHA不同")
        recovery.append(dict(key=row["key"], bytes=row["bytes"], sha256=row["sha256"], category=category(row["key"])))
    if terminal_proof() != terminal:raise ValueError("生成计划期间封存不同")
    entries.sort(key=lambda r: (ORDER[r["proof"]["category"]], r["target"]["key"]))
    return dict(schema="wangly-s3-cleanup-v1", retention_schema=SCHEMA, bucket="wangly", terminal=terminal,
                allowed_prefixes=list(ROOTS), entries=entries, max_delete_bytes=sum(r["target"]["bytes"] for r in entries),
                preserved=list(numeric.values()), retired_recovery_obligations=recovery,
                prior_recovery_receipt_sha256=digest(prior_path))


def retire(objects, plan_path, receipt_path, expected_sha256, *, revision, reference_check=references):
    if digest(plan_path) != expected_sha256:raise ValueError("历史到期计划SHA改变")
    plan = json.loads(Path(plan_path).read_text())
    counts, sizes = Counter(), Counter()
    for row in plan["entries"]:
        validate_entry(row, plan);name = row["proof"]["category"];counts[name] += 1;sizes[name] += row["target"]["bytes"]
    if {name: (counts[name], sizes[name]) for name in EXPECTED} != EXPECTED:raise ValueError("历史到期预算不同")
    if set(counts) != set(EXPECTED):raise ValueError("到期清单包含额外类别")
    if terminal_proof() != plan["terminal"]:raise ValueError("冻结参数封存改变")
    account = objects.account()["details"]
    if account.get("versioning") or account.get("versioningSuspended"):raise ValueError("版本桶不能进行此到期删除")
    reference_check([value for prefix in ROOTS for value in (MOUNT + prefix, "sirui-wangly/wangly/" + prefix)])
    def check(value, full=False):
        if objects.head(value["identity"]["key"]) != value["identity"]:raise ValueError("保留项身份改变")
        if full and objects.hash(value["identity"]) != value["sha256"]:raise ValueError("保留项完整SHA改变")
    targets = {r["target"]["key"] for r in plan["entries"]}
    if targets & {v["identity"]["key"] for v in plan["preserved"]}:raise ValueError("保留项也是目标")
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(check, plan["preserved"]))
    certificate_rows = [dict(key=r["target"]["key"], bytes=r["target"]["bytes"], sha256=r["sha256"],
                             category=r["proof"]["category"]) for r in plan["entries"]] + plan["retired_recovery_obligations"]
    certificates = []
    for prefix in ROOTS:
        certificates.append(str(publish_record(prefix, [r for r in certificate_rows if r["key"].startswith(prefix)],
            plan_sha256=expected_sha256, revision=revision, reason="User ended historical recalibration and per-stock uncertainty retention")))
    receipt_path = Path(receipt_path)
    prior = json.loads(receipt_path.read_text()) if receipt_path.exists() else dict(removed=[], prepared=None)
    removed = {r["key"] for r in prior["removed"]};prepared = prior.get("prepared")
    remaining = [r for r in plan["entries"] if r["target"]["key"] not in removed and not
        (prepared and prepared["key"] == r["target"]["key"] and objects.absent(prepared["key"]))]
    source = PrefetchedHashes(objects, remaining)
    try:
        receipt = apply(source, plan_path, receipt_path, expected_sha256, reference_check=reference_check,
                        entry_validator=validate_entry, receipt_writer=durable_json)
    finally:source.close()
    def full_check(value):
        check(value, full=True)
        emit("preserved_verified", key=value["identity"]["key"], bytes=value["identity"]["bytes"])
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(full_check, plan["preserved"]))
    if terminal_proof() != plan["terminal"]:raise ValueError("到期后冻结参数封存改变")
    receipt.update(preserved_full_hashes_verified=len(plan["preserved"]), certificates=certificates,
                   terminal=plan["terminal"], original_recovery_obligations_retired=548, retention_verified=True)
    durable_json(receipt_path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "apply"));parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--receipt", type=Path);parser.add_argument("--plan-sha256");parser.add_argument("--revision")
    args = parser.parse_args()
    if os.getuid() != 1007:raise ValueError("仅允许wangly UID1007执行")
    objects = VersioningObjects()
    if args.mode == "plan":
        if args.plan.exists():raise ValueError("计划已存在")
        plan = make_plan(objects);durable_json(args.plan, plan)
        emit("plan_verified", sha256=digest(args.plan), objects=len(plan["entries"]), bytes=plan["max_delete_bytes"])
    else:
        result = retire(objects, args.plan, args.receipt, args.plan_sha256, revision=args.revision)
        emit("retirement_verified", objects=len(result["removed"]), bytes=result["removed_bytes"])


if __name__ == "__main__":main()
