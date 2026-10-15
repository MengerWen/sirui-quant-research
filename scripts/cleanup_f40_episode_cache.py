"""保留原始定标来源，回收已封存任务中可重建的 episode 归档。"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from cleanup_calibration_storage import digest, no_references
from cleanup_completed_calibration_hot import terminal_proof
from cleanup_precheck_prediction_exports import VersioningObjects, read_document
from cleanup_wangly_model328_storage import save

REPO = Path(__file__).resolve().parents[1]
MOUNT = "/home/wangly/hdd-store/"
BASE = "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration/"
CACHE = BASE + "f40_episode_cache/"
KEEP_DATES = {"2024-01-02", "2024-04-22", "2024-12-30", "2025-04-02",
              "2026-01-07", "2026-01-08", "2026-01-13", "2026-01-14", "2026-04-22"}
TARGET = re.compile(re.escape(CACHE) + r"date=(\d{4}-\d{2}-\d{2})/([0-9a-f]{64})/episodes\.tar")
RECOVERY = REPO / "reports/2026-10/2026-10-12-calibration-storage-cleanup-evidence/cleanup-receipt.json"


def protected_archives():
    document = json.loads(RECOVERY.read_text(encoding="utf-8"))
    if document.get("complete") is not True or len(document["source_archives"]) != 45:
        raise ValueError("历史恢复索引不完整")
    return {row["path"].removeprefix(MOUNT) for row in document["source_archives"]}


def validate_entry(row, protected):
    target = row["prepared_archive"]
    match = TARGET.fullmatch(target["key"])
    if not match or match[1] != row["date"] or row["date"] in KEEP_DATES or target["key"] in protected:
        raise ValueError("归档属于保护范围或越出固定缓存命名空间")
    if date.fromisoformat(row["date"]).isoformat() != row["date"] or target["bytes"] <= 0:
        raise ValueError("缓存日期或大小不同")
    parent = str(Path(target["key"]).parent).replace("\\", "/")
    if row["prepared_manifest"]["key"] != parent + "/manifest.json":
        raise ValueError("缓存来源清单不在固定目录")
    source = BASE + "daily_supports/date=" + row["date"] + "/"
    if (row["raw_manifest"]["key"] != source + "f40_sources.json"
            or row["raw_archive"]["key"] != source + "f40_sources.tar"):
        raise ValueError("保留来源越出同日原始来源目录")
    reference = "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/calibration/f40_reuse/episodes-" + row["date"] + ".json"
    if row["reuse_reference"]["key"] != reference:
        raise ValueError("复用引用不属于已封存的同日结果")
    for kind in ("prepared_archive", "prepared_manifest", "raw_archive", "raw_manifest", "reuse_reference"):
        identity = row[kind]
        if identity.get("uid") != "1007" or not stat.S_ISREG(int(identity.get("mode") or "0")):
            raise ValueError("对象没有 wangly 普通文件归属证明")
    for field in ("prepared_manifest_sha256", "prepared_archive_sha256", "raw_manifest_sha256", "raw_archive_sha256", "reuse_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", row[field]):
            raise ValueError("来源或缓存 SHA-256 不完整")


def validate_rebuild(proof):
    if (any(proof.get(name) is not True for name in ("prepared_manifest_identity_equal",
            "all_member_metadata_and_sha256_exact", "archive_identity_exact")) or proof.get("source_count", 0) <= 0
            or proof.get("used_doris") is not False):
        raise ValueError("需要完整成员及归档的重建样本证明")


def make_plan(inventory, proof, rebuild):
    validate_rebuild(rebuild)
    if (inventory.get("schema") != "f40-source-cache-accounting-v1" or inventory.get("complete") is not True
            or inventory["verified_cache_days"] != 601 or inventory["errors"]):
        raise ValueError("需要完整 601 日缓存盘点")
    rows = inventory["rows"]
    if len(rows) != 601 or len({row["date"] for row in rows}) != 601:
        raise ValueError("缓存日期清单重复或缺失")
    protected = protected_archives()
    selected = [row for row in rows if row["date"] not in KEEP_DATES
                and row["prepared_archive"]["key"] not in protected]
    for row in selected:
        validate_entry(row, protected)
    if len({r["prepared_archive"]["key"] for r in selected}) != len(selected):
        raise ValueError("缓存归档重复")
    sample = [row for row in rows if row["date"] == rebuild["date"]]
    if (len(sample) != 1 or sample[0]["prepared_archive_sha256"] != rebuild["original_archive"]["sha256"]
            or sample[0]["raw_archive_sha256"] != rebuild["retained_raw_sha256"]):
        raise ValueError("重建样本不属于本次来源清单")
    return dict(schema="f40-episode-cache-retirement-v1", terminal_proof=proof, reconstruction=rebuild,
                protected_archive_keys=sorted(protected), entries=selected,
                max_delete_bytes=sum(row["prepared_archive"]["bytes"] for row in selected))


def verify_inputs(objects, row):
    prepared, prepared_sha = read_document(objects, row["prepared_manifest"])
    raw, raw_sha = read_document(objects, row["raw_manifest"])
    ref, ref_sha = read_document(objects, row["reuse_reference"])
    if (prepared_sha != row["prepared_manifest_sha256"] or raw_sha != row["raw_manifest_sha256"]
            or ref_sha != row["reuse_sha256"] or ref["manifest"] != MOUNT + row["prepared_manifest"]["key"]
            or ref["manifest_sha256"] != prepared_sha or ref["archive_sha256"] != row["prepared_archive_sha256"]):
        raise ValueError("不可变来源与恢复引用的绑定不同")
    if (raw["date"] != row["date"]
            or any(item["date"] != row["date"] for item in prepared["sources"])
            or prepared["identity_sha256"] != Path(row["prepared_manifest"]["key"]).parent.name
            or prepared["universe_hash"] != raw["universe_hash"]
            or prepared["source_business_revision"] != raw["business_revision"]):
        raise ValueError("加工缓存与原始来源身份不同")
    sources = {item["code"]: item["sha256"] for item in raw["sources"]}
    members = {item["code"]: item["source_sha256"] for item in prepared["sources"]}
    if (len(sources) != len(raw["sources"]) or len(members) != len(prepared["sources"]) or sources != members):
        raise ValueError("加工成员没有完整原始来源")
    for name, document, sha_field in (("prepared_archive", prepared, "prepared_archive_sha256"),
                                      ("raw_archive", raw, "raw_archive_sha256")):
        if (document["archive"]["sha256"] != row[sha_field]
                or document["archive"]["bytes"] != row[name]["bytes"]):
            raise ValueError("归档与来源清单绑定不同")
    if objects.hash(row["raw_archive"]) != row["raw_archive_sha256"]:
        raise ValueError("保留的原始归档完整哈希不同")


def verified_rows(objects, entries, prepared, workers):
    """有界预读完整来源；删除和回执仍由调用者串行执行。"""
    if workers not in (1, 2, 3, 4):
        raise ValueError("完整回读并发必须在 1 至 4 内")

    def verify(row):
        verify_inputs(objects, row)
        target = row["prepared_archive"]
        if prepared and prepared["key"] == target["key"] and objects.absent(target["key"]):
            return prepared, True
        if objects.hash(target) != row["prepared_archive_sha256"]:
            raise ValueError("缓存完整哈希不同")
        return dict(key=target["key"], bytes=target["bytes"], sha256=row["prepared_archive_sha256"],
                    retained_raw_archive=row["raw_archive"], raw_sha256=row["raw_archive_sha256"]), False

    iterator, pending = iter(entries), deque()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def submit():
            row = next(iterator, None)
            if row is not None:
                pending.append((row, pool.submit(verify, row)))
        for _ in range(workers):
            submit()
        while pending:
            row, future = pending.popleft()
            proof, absent = future.result()
            yield row, proof, absent
            submit()


def retire(objects, plan_path, expected_sha, receipt_path, *, references=no_references, terminal=terminal_proof,
           read_workers=4):
    raw = Path(plan_path).read_bytes()
    if os.getuid() != 1007 or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("清理账户或计划 SHA 不符")
    plan = json.loads(raw)
    validate_rebuild(plan["reconstruction"])
    if plan.get("schema") != "f40-episode-cache-retirement-v1" or terminal() != plan["terminal_proof"]:
        raise ValueError("定标封存状态发生变化")
    protected = protected_archives()
    if set(plan["protected_archive_keys"]) != protected:
        raise ValueError("历史恢复保护范围发生变化")
    entries = plan["entries"]
    if (len({row["prepared_archive"]["key"] for row in entries}) != len(entries)
            or sum(row["prepared_archive"]["bytes"] for row in entries) != plan["max_delete_bytes"]):
        raise ValueError("删除清单或容量预算不同")
    for row in entries:
        validate_entry(row, protected)
    version = objects.account()["details"]
    if version["versioning"] or version["versioningSuspended"]:
        raise ValueError("版本桶需要单独的保留规则")
    receipt_path = Path(receipt_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.exists() else dict(
        plan_sha256=expected_sha, complete=False, removed=[], prepared=None)
    if receipt["plan_sha256"] != expected_sha:
        raise ValueError("回执不属于该清单")
    receipt["complete"] = False
    save(receipt_path, receipt)
    source_run = BASE.removesuffix("calibration/").rstrip("/")
    final_run = plan["terminal_proof"]["run_root"].removeprefix(MOUNT).rstrip("/")
    roots = [prefix + run for run in (source_run, final_run)
             for prefix in (MOUNT, "sirui-wangly/wangly/")]
    removed = {row["key"] for row in receipt["removed"]}
    for row in entries:
        target = row["prepared_archive"]
        if target["key"] in removed and not objects.absent(target["key"]):
            raise ValueError("已删除缓存重新出现")
    remaining = [row for row in entries if row["prepared_archive"]["key"] not in removed]
    for row, prepared, absent in verified_rows(objects, remaining, receipt.get("prepared"), read_workers):
        target = row["prepared_archive"]
        references(roots)
        receipt["prepared"] = prepared
        save(receipt_path, receipt)
        references(roots)
        for name in ("raw_archive", "raw_manifest", "prepared_manifest", "reuse_reference"):
            if objects.head(row[name]["key"]) != row[name]:
                raise ValueError("删除前保留来源发生变化")
        if absent:
            if not objects.absent(target["key"]):
                raise ValueError("中断恢复项在预取后重新出现")
        else:
            objects.delete(target)
        receipt["removed"].append(prepared)
        receipt["prepared"] = None
        receipt["removed_bytes"] = sum(item["bytes"] for item in receipt["removed"])
        save(receipt_path, receipt)
        print(json.dumps(dict(removed=len(receipt["removed"]), removed_bytes=receipt["removed_bytes"])), flush=True)
    for row in entries:
        if not objects.absent(row["prepared_archive"]["key"]):
            raise ValueError("最终检查发现缓存仍存在")
        for name in ("raw_archive", "raw_manifest", "prepared_manifest", "reuse_reference"):
            if objects.head(row[name]["key"]) != row[name]:
                raise ValueError("最终保留来源检查失败")
    if terminal() != plan["terminal_proof"]:
        raise ValueError("最终定标封存状态不同")
    receipt.update(complete=True, retained_verified=True)
    save(receipt_path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "apply"))
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--rebuild-proof", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--read-workers", type=int, choices=(1, 2, 3, 4), default=4)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.mode == "plan":
        value = make_plan(json.loads(args.inventory.read_text(encoding="utf-8")), terminal_proof(),
                          json.loads(args.rebuild_proof.read_text(encoding="utf-8")))
        save(args.out, value)
        print(json.dumps(dict(targets=len(value["entries"]), bytes=value["max_delete_bytes"], sha256=digest(args.out))))
    else:
        value = retire(VersioningObjects(timeout=30), args.plan, args.plan_sha256, args.out,
                       read_workers=args.read_workers)
        print(json.dumps(dict(complete=value["complete"], removed_bytes=value["removed_bytes"])))


if __name__ == "__main__":
    main()
