"""完整日签收后释放订单组件，保留科学结果与可恢复的删除记录。"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from threading import RLock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "因子/algobench/src"))
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
from algobench.formal_model328_manifest import content_hash, load_feature_manifest
from algobench.formal_order_audit_retention import (
    RELEASE_NAME, SCHEMA, durable_json, local_release_root, release_record, validate_release_record)
from algobench.prescreen_runtime import ObjectPublication, publish_file
from cleanup_calibration_storage import no_references
from cleanup_precheck_prediction_exports import VersioningObjects, read_document
from cleanup_wangly_s3 import utc, StorageError

MOUNT = Path("/home/wangly/hdd-store")
KINDS = {"raw_consensus_orders", "f63_scale_comparison", "response_template_winners", "f40_matching_edges"}
NAME = re.compile(r"(" + "|".join(sorted(KINDS)) + r")__(\d{3})")
CONTROL_LOCK = RLock()


class CleanupPublication(ObjectPublication):
    """复用普通对象客户端读取控制记录，发布与引用扫描共用锁。"""
    def __init__(self, mount_root, prefix, reader):
        super().__init__(mount_root, prefix)
        if mount_root != str(MOUNT) or prefix != "sirui-wangly/wangly":
            raise ValueError("历史释放读取必须绑定 wangly 研究挂载")
        object.__setattr__(self, "reader", reader)

    def readback_sha256(self, path):
        return self.reader.hash(self.reader.head(key(path)))

    def read_json(self, path, *, optional=False, with_sha256=False):
        try:
            identity = self.reader.head(key(path))
        except StorageError as error:
            if optional and error.status == 404:
                return None
            raise
        document, digest = read_document(self.reader, identity)
        return (document, digest) if with_sha256 else document

    def upload(self, source, target):
        with CONTROL_LOCK:
            return super().upload(source, target)


def key(path):
    path = Path(os.path.abspath(path))
    value = path.relative_to(MOUNT).as_posix()
    if not value.startswith("outputs/sirui/published/szse-model328-factor-bank/"):
        raise ValueError("订单释放越出因子库命名空间")
    return value


def read_path(objects, path):
    identity = objects.head(key(path))
    document, digest = read_document(objects, identity)
    return document, dict(path=str(path), sha256=digest)


def references(raw_root):
    ancestors, pid = [], os.getppid()
    while pid > 1:
        ancestors.append(pid)
        status = (Path("/proc") / str(pid) / "status").read_text()
        pid = int(next(line.split()[1] for line in status.splitlines() if line.startswith("PPid:")))
    bank = raw_root.parents[3]
    paths = [prefix + key(root) for root in (raw_root, bank)
             for prefix in (str(MOUNT) + "/", "sirui-wangly/wangly/")]
    # 祖先启动参数含本任务路径；其 fd、maps、cwd 与 exe 仍完整检查。
    with CONTROL_LOCK:
        no_references(paths, ignored_command_pids=ancestors)


def prepare_day(store, day, objects):
    merged = store.load(day, "model328")
    if merged is None:
        raise ValueError("完整日尚未签收，不可释放订单")
    old = store.load(day, "old")
    acceptance_paths = [Path(r["path"]) for r in old["artifacts"] if Path(r["path"]).name == "acceptance.json"]
    if len(acceptance_paths) != 1:
        raise ValueError("旧因子完整验收身份不唯一")
    acceptance, acceptance_id = read_path(objects, acceptance_paths[0])
    if (acceptance.get("passed") is not True or acceptance.get("business_correctness_passed") is not True
            or acceptance.get("dates") != [day] or acceptance.get("formal_column_count") != 256
            or any(not acceptance.get(name) for name in ("order_audits", "state_comparisons", "purpose_comparisons",
                                                         "context_comparisons", "panel_invariants"))):
        raise ValueError("旧因子缺少完整订单、状态、目的及上下文验收")
    audits = acceptance["order_audits"]
    if len(audits) != 1 or audits[0]["date"] != day:
        raise ValueError("订单验收日期不唯一")
    audit = audits[0]
    manifest_path = Path(audit["manifest"]["path"])
    bucket = manifest_path.parent
    raw_root = store.root / "old256/runs" / day / old["attempt"]
    expected_bucket = raw_root / "derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935" / ("date=" + day)
    if bucket != expected_bucket:
        raise ValueError("日桶不属于已验收来源的日期、attempt 或窗口")
    references(raw_root)
    if objects.absent(key(raw_root / "KEEP_ORDER_AUDITS.json")) is False:
        return None
    manifest, manifest_id = read_path(objects, manifest_path)
    if manifest_id["sha256"] != audit["manifest"]["file_sha256"]:
        raise ValueError("原完整订单验收与日桶清单不一致")
    metadata = manifest["metadata"]
    counts = {kind: sum(int(r["row_count"]) for r in metadata["entries"][kind].values()) for kind in KINDS}
    if (counts != audit["row_counts"] or metadata["contains_raw_l2_rows"] is not False
            or metadata["factor_window_token"] != "win_0930_0935"):
        raise ValueError("订单行数或窗口与完整验收不一致")
    generation = manifest["generation_id"]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", generation) or generation in (".", ".."):
        raise ValueError("日桶 generation 非法")
    targets = []
    for row in manifest["components"]:
        match = NAME.fullmatch(row["name"])
        if not match:
            continue
        relative = PurePosixPath(row["relative_path"])
        if relative.is_absolute() or ".." in relative.parts or "\\" in str(relative):
            raise ValueError("订单组件相对路径越界")
        target = bucket / "generations" / generation / str(relative)
        identity = objects.head(key(target))
        digest = metadata["component_file_sha256"][row["name"]]
        if (identity.get("uid") != "1007" or not stat.S_ISREG(int(identity.get("mode") or "0"))
                or identity["bytes"] != row["byte_size"] or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("订单组件归属、大小或完整 SHA 不符")
        targets.append(dict(identity=identity, sha256=digest, name=row["name"], rows=row["row_count"]))
    if (not targets or len({r["identity"]["key"] for r in targets}) != len(targets)
            or {r["name"].split("__")[0] for r in targets} != KINDS
            or any(sum(r["rows"] for r in targets if r["name"].split("__")[0] == kind) != counts[kind] for kind in KINDS)):
        raise ValueError("订单组件缺失、重复或行数不完整")
    retained = [acceptance_id, manifest_id]
    for source in (*SOURCES, "model328"):
        receipt = store.load(day, source)
        retained.extend({"path": r["path"], "sha256": r["sha256"]} for r in receipt["artifacts"])
        for name in ("receipt.json", "COMMIT.json"):
            path = store.root / store._base(day, source) / name
            retained.append(dict(path=str(path), sha256=store._hash(path)))
    # 原始面板也属于旧 runner 的续跑依赖，必须绑定其字节身份。
    retained.extend({"path": r["path"], "sha256": r["sha256"]} for r in acceptance["factor_files"])
    retained.extend({"path": r["path"], "sha256": r["file_sha256"]} for r in acceptance["factor_manifest_files"])
    from algobench.paths import formal_l2_availability_path, formal_l2_availability_manifest_path
    for path in (formal_l2_availability_path(raw_root, day, window_token="win_0930_0935"),
                 formal_l2_availability_manifest_path(raw_root, day, window_token="win_0930_0935")):
        retained.append(dict(path=str(path), sha256=store._hash(path)))
    for path in (raw_root / "FACTOR_BANK_RESULT.json", store.root / "run_identity.json"):
        retained.append(dict(path=str(path), sha256=store._hash(path)))
    retained = list({r["path"]: r for r in retained}.values())
    for row in retained:
        if store.root not in Path(row["path"]).parents or objects.hash(objects.head(key(row["path"]))) != row["sha256"]:
            raise ValueError("保留结果完整回读与验收身份不符")
    record = dict(schema=SCHEMA, status="verified_for_release", utc=utc(), date=day,
        bucket_root=str(bucket), raw_root=str(raw_root), factor_bank_root=str(store.root), window_token="win_0930_0935",
        run_identity_sha256=store.identity_hash, original_full_order_validation=audit,
        original_acceptance=acceptance_id, retained=retained, targets=targets,
        max_delete_bytes=sum(r["identity"]["bytes"] for r in targets))
    record["content_sha256"] = content_hash(record)
    validate_release_record(record)
    return record


def publish_record(record, publisher, local):
    target = Path(record["bucket_root"]) / RELEASE_NAME
    current = publisher.read_json(target, optional=True)
    if current is not None:
        if current != record:
            raise ValueError("S3 已有不同的订单释放凭证")
        return
    publish_file(local, target, object_publication=publisher, prepare_parent=False)
    if publisher.read_json(target) != record:
        raise ValueError("S3 释放凭证回读不一致")


def checked_targets(objects, rows, prepared, workers):
    if workers not in (1, 2, 3, 4):
        raise ValueError("订单回读并发须在 1 至 4 内")
    def check(row):
        identity = row["identity"]
        if prepared == identity["key"] and objects.absent(identity["key"]):
            return row, True
        if objects.hash(identity) != row["sha256"]:
            raise ValueError("删除前订单组件完整哈希不同")
        return row, False
    pending, iterator = deque(), iter(rows)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def submit():
            row = next(iterator, None)
            if row is not None:
                pending.append(pool.submit(check, row))
        for _ in range(workers): submit()
        while pending:
            yield pending.popleft().result()
            submit()


def release_day(store, day, *, objects=None, allow_local_certificate=False, workers=4):
    old = store.load(day, "old")
    if old is None:
        raise ValueError("订单释放需要已签收的旧因子来源")
    bucket = store.root / "old256/runs" / day / old["attempt"] / "derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935" / ("date=" + day)
    state_root = local_release_root(bucket)
    state_root.mkdir(parents=True, exist_ok=True)
    with (state_root / "release.lock").open("a+b") as lock:
        if os.name != "nt":
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _release_day_locked(store, day, objects=objects,
            allow_local_certificate=allow_local_certificate, workers=workers)


def _release_day_locked(store, day, *, objects=None, allow_local_certificate=False, workers=4):
    if os.getuid() != 1007 or store.publisher is None or store.publisher.prefix != "sirui-wangly/wangly":
        raise ValueError("订单自动释放仅支持已核对的 wangly 对象发布路径")
    objects = objects or VersioningObjects()
    version = objects.account()["details"]
    if version["versioning"] or version["versioningSuspended"]:
        raise ValueError("版本桶不在订单释放规则内")
    old = store.load(day, "old")
    if old is None or store.load(day, "model328") is None:
        raise ValueError("订单释放需要整日签收")
    bucket = store.root / "old256/runs" / day / old["attempt"] / "derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935" / ("date=" + day)
    state_root = local_release_root(bucket)
    certificate = state_root / RELEASE_NAME
    record = release_record(bucket, publisher=store.publisher)
    if record is None:
        record = prepare_day(store, day, objects)
        if record is None:
            return dict(date=day, status="retained_by_research")
        durable_json(certificate, record)
    elif not certificate.is_file():
        durable_json(certificate, record)
    journal = state_root / "progress.json"
    progress = json.loads(journal.read_text()) if journal.is_file() else dict(
        certificate_sha256=record["content_sha256"], removed=[], prepared=None, complete=False, s3_certificate=False)
    if progress["certificate_sha256"] != record["content_sha256"]:
        raise ValueError("释放断点与凭证身份不同")
    try:
        publish_record(record, store.publisher, certificate)
        progress["s3_certificate"] = True
    except RuntimeError:
        if not allow_local_certificate:
            raise
        progress["s3_certificate"] = False
    durable_json(journal, progress)
    references(Path(record["raw_root"]))
    if not objects.absent(key(Path(record["raw_root"]) / "KEEP_ORDER_AUDITS.json")):
        raise ValueError("该日已有研究保留标记")
    for row in record["retained"]:
        if objects.hash(objects.head(key(row["path"]))) != row["sha256"]:
            raise ValueError("订单释放前保留结果改变")
    removed = set(progress["removed"])
    if not removed <= {r["identity"]["key"] for r in record["targets"]}:
        raise ValueError("释放断点包含未授权对象")
    for name in removed:
        if not objects.absent(name): raise ValueError("已释放组件重新出现")
    remaining = [r for r in record["targets"] if r["identity"]["key"] not in removed]
    for row, recovered_absence in checked_targets(objects, remaining, progress["prepared"], workers):
        identity = row["identity"]
        progress["prepared"] = identity["key"]
        durable_json(journal, progress)
        references(Path(record["raw_root"]))
        if not objects.absent(key(Path(record["raw_root"]) / "KEEP_ORDER_AUDITS.json")):
            raise ValueError("该日出现研究保留标记，停止释放剩余组件")
        if recovered_absence:
            if not objects.absent(identity["key"]):
                raise ValueError("中断恢复的缺失组件重新出现")
        else:
            objects.delete(identity)
        progress["removed"].append(identity["key"])
        progress["prepared"] = None
        durable_json(journal, progress)
    for row in record["targets"]:
        if not objects.absent(row["identity"]["key"]):
            raise ValueError("完成回查发现已释放组件重新出现")
    # 回执提交前再次检查 retained，避免把删除成功等同于结果保全。
    for row in record["retained"]:
        if objects.hash(objects.head(key(row["path"]))) != row["sha256"]:
            raise ValueError("订单释放后保留结果改变")
    progress.update(complete=True, removed_bytes=record["max_delete_bytes"], finished_utc=utc())
    durable_json(journal, progress)
    if not progress["s3_certificate"]:
        try:
            publish_record(record, store.publisher, certificate)
            progress["s3_certificate"] = True
            durable_json(journal, progress)
        except RuntimeError:
            pass
    return dict(date=day, status="released", objects=len(progress["removed"]), bytes=progress["removed_bytes"],
                s3_certificate=progress["s3_certificate"], journal=str(journal))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--feature-manifest", type=Path, required=True)
    parser.add_argument("--date", action="append", default=[])
    parser.add_argument("--accepted-accounting", type=Path)
    parser.add_argument("--accounting-sha256")
    parser.add_argument("--allow-local-certificate", action="store_true")
    parser.add_argument("--day-workers", type=int, choices=(1, 2, 4), default=1)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    publisher = CleanupPublication(str(MOUNT), "sirui-wangly/wangly", VersioningObjects())
    identity = publisher.read_json(args.root / "run_identity.json")
    store = ReceiptStore(args.root, Path.home() / ".cache/sirui-order-release-control", identity,
        load_feature_manifest(args.feature_manifest), publisher=publisher)
    dates = args.date
    if args.accepted_accounting:
        raw = args.accepted_accounting.read_bytes()
        accounting = json.loads(raw)
        if (dates or hashlib.sha256(raw).hexdigest() != args.accounting_sha256
                or accounting.get("complete") is not True or accounting.get("schema") != "accepted-order-audit-accounting-v1"
                or accounting["run_identity_sha256"] != store.identity_hash):
            raise ValueError("历史清单 SHA、完整状态或因子库身份不符")
        dates = [row["date"] for row in accounting["rows"]]
    if not dates or len(set(dates)) != len(dates):
        raise ValueError("释放日期为空或重复")
    if args.verify_only:
        for day in dates:
            print(json.dumps(verify_released_day(store, day)), flush=True)
        return
    for result in release_dates(store, dates, day_workers=args.day_workers,
                                allow_local_certificate=args.allow_local_certificate):
        print(json.dumps(result), flush=True)


def release_dates(store, dates, *, day_workers=1, allow_local_certificate=False):
    """最多四个独立日期；每日日志与删除串行，总组件读取最多四路。"""
    if day_workers not in (1, 2, 4) or len(dates) != len(set(dates)):
        raise ValueError("日期并发或唯一性不符")
    pending, iterator = deque(), iter(dates)
    with ThreadPoolExecutor(max_workers=day_workers) as pool:
        def submit():
            day = next(iterator, None)
            if day is not None:
                pending.append(pool.submit(release_day, store, day,
                    allow_local_certificate=allow_local_certificate, workers=4 // day_workers))
        for _ in range(day_workers): submit()
        while pending:
            yield pending.popleft().result()
            submit()


def verify_released_day(store, day):
    """独立验证已释放日及旧 runner 的正常续跑，不重算也不读取订单。"""
    from algobench.formal_day_buckets import formal_day_bucket_root
    from algobench.formal_order_audit_retention import released_day_matches
    from algobench.formal_panel import _completed_day_matches, _read_json
    from algobench.paths import formal_l2_availability_path, formal_l2_availability_manifest_path
    old = store.load(day, "old")
    if old is None or store.load(day, "model328") is None:
        raise ValueError("释放日的来源或合并因子签收缺失")
    raw = store.root / "old256/runs" / day / old["attempt"]
    bucket = formal_day_bucket_root(raw, day, window_token="win_0930_0935")
    record = release_record(bucket, publisher=store.publisher)
    if record is None or not released_day_matches(raw, date=day, window_token="win_0930_0935", publisher=store.publisher):
        raise ValueError("释放凭证或保留依赖不完整")
    objects = VersioningObjects()
    if any(not objects.absent(row["identity"]["key"]) for row in record["targets"]):
        raise ValueError("释放后的订单组件重新出现")
    acceptance = store.publisher.read_json(Path(record["original_acceptance"]["path"]))
    shard = Path(acceptance["factor_files"][0]["path"])
    telemetry_path = Path(acceptance["factor_manifest_files"][0]["path"])
    envelope = _read_json(telemetry_path, restore_content=False)
    telemetry = {name: envelope[name] for name in ("fingerprint", "derived_bucket_count", "expected_codes", "formal_columns")}
    del envelope
    fingerprint = dict(date=day, fingerprint=telemetry["fingerprint"], factor_window_token="win_0930_0935",
        train_artifact_mode="sufficient", derived_bucket_count=telemetry["derived_bucket_count"])
    if not _completed_day_matches(shard, telemetry_path,
            formal_l2_availability_path(raw, day, window_token="win_0930_0935"),
            formal_l2_availability_manifest_path(raw, day, window_token="win_0930_0935"),
            fingerprint=fingerprint, expected_codes=telemetry["expected_codes"], formal_columns=telemetry["formal_columns"]):
        raise ValueError("释放日的旧 runner 续跑验证未通过")
    return dict(date=day, status="verified", old_runner_resume=True, source_and_model_receipts=True,
        order_objects_absent=len(record["targets"]), certificate_sha256=record["content_sha256"])


def finalize_accepted_day(store, day):
    """本地诊断保留输入；wangly 正式对象发布默认在签收后释放。"""
    if store.publisher is None:
        return
    return release_day(store, day)


if __name__ == "__main__": main()
