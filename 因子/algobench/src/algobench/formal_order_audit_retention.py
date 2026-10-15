"""已验收订单明细的释放凭证与历史续跑边界。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath

from .formal_model328_manifest import content_hash
from .ml.artifacts import sha256_file

RELEASE_NAME = "ORDER_AUDIT_RELEASE.json"
SCHEMA = "accepted-order-audit-release-v1"
AUDIT_KINDS = frozenset({"raw_consensus_orders", "f63_scale_comparison", "response_template_winners", "f40_matching_edges"})


class OrderAuditReleasedError(RuntimeError):
    """逐订单再研究需要重新生成已释放的数据。"""


def local_release_root(bucket_root):
    identity = hashlib.sha256(os.path.abspath(bucket_root).encode("utf-8")).hexdigest()
    return Path.home() / ".local/state/sirui/order-audit-releases" / identity


def durable_json(path, document):
    """先落盘、再原子替换并回读；持久凭证不得放在 tmpfs。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = path.with_name(path.name + ".new")
    with temporary.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    if os.name != "nt":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if path.read_bytes() != raw:
        raise ValueError("释放凭证持久回读不一致")


def release_record(bucket_root, *, publisher=None):
    """只有显式释放记录能解释订单缺失；网络错误继续向上传播。"""
    bucket_root = Path(bucket_root)
    fallback = local_release_root(bucket_root) / RELEASE_NAME
    if fallback.is_file():
        if fallback.is_symlink() or (hasattr(os, "getuid") and fallback.stat().st_uid != os.getuid()):
            raise ValueError("释放凭证的本地归属不符")
        record = json.loads(fallback.read_text(encoding="utf-8"))
    elif publisher:
        record = publisher.read_json(bucket_root / RELEASE_NAME, optional=True)
    else:
        path = bucket_root / RELEASE_NAME
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if record is None:
        return None
    if (record.get("schema") != SCHEMA or record.get("status") != "verified_for_release"
            or record.get("bucket_root") != str(bucket_root)
            or record.get("content_sha256") != content_hash({k: v for k, v in record.items() if k != "content_sha256"})):
        raise ValueError("订单释放凭证的身份或完整性不符")
    validate_release_record(record)
    return record


def validate_release_record(record):
    """即使恢复凭证可读，也重新限定唯一日期与组件命名空间。"""
    import re
    from datetime import date
    day = record["date"]
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("订单释放日期非法")
    base, raw, bucket = (PurePosixPath(record[n]) for n in ("factor_bank_root", "raw_root", "bucket_root"))
    if (not base.is_absolute() or raw.parent != base / "old256/runs" / day
            or bucket != raw / "derived_day_buckets/formal_derived_day_buckets_v1" / record["window_token"] / ("date=" + day)
            or record["window_token"] != "win_0930_0935"):
        raise ValueError("订单释放凭证命名空间非法")
    proof = record.get("original_full_order_validation", {})
    if (proof.get("date") != day or proof.get("manifest", {}).get("path") != str(bucket / "manifest.json")
            or set(proof.get("row_counts", {})) != AUDIT_KINDS):
        raise ValueError("释放凭证缺少原始订单验收绑定")
    targets = record.get("targets", [])
    keys = set()
    counts = {kind: 0 for kind in AUDIT_KINDS}
    for row in targets:
        name, identity = row["name"], row["identity"]
        kind, number = name.rsplit("__", 1)
        path = PurePosixPath("/home/wangly/hdd-store") / identity["key"]
        if (kind not in AUDIT_KINDS or not re.fullmatch(r"\d{3}", number)
                or path.parent.parent.parent != bucket / "generations"
                or path.parent.name != kind or path.name != "bucket=" + number + ".parquet"
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                or identity.get("uid") != "1007" or identity["bytes"] < 0
                or ".." in path.parts or identity["key"] in keys):
            raise ValueError("释放目标不属于固定订单组件范围")
        keys.add(identity["key"])
        counts[kind] += row["rows"]
    if counts != proof["row_counts"] or not targets or sum(r["identity"]["bytes"] for r in targets) != record["max_delete_bytes"]:
        raise ValueError("释放目标预算或完整行数不符")


def require_order_audits(bucket_root, *, publisher=None):
    if release_record(bucket_root, publisher=publisher) is not None:
        raise OrderAuditReleasedError("该日订单明细已在完整验收后释放；逐订单研究或重新深度验收须在新运行目录重新计算")


def evaluate_retained_order_distributions(accepted, root, local_temp_root, *, publish_outputs):
    """订单释放后只读复用完整统计交付，保留原科学代码及身份约束。"""
    from . import formal_mechanism_distributions as distributions
    from .formal_raw_bank_startup import file_identity
    audits = accepted["order_audits"]
    if [row["date"] for row in audits] != accepted["dates"]:
        raise ValueError("distribution source dates differ from accepted factor dates")
    released = []
    for source in audits:
        bucket = Path(source["manifest"]["path"]).parent
        record = release_record(bucket)
        if record is not None:
            proof = record["original_full_order_validation"]
            if (proof["manifest"] != source["manifest"]
                    or any(proof["row_counts"][kind] != source["row_counts"][kind] for kind in distributions.METRICS)):
                raise ValueError("distribution release source differs from accepted audits")
            released.append(bucket)
    if not released:
        return distributions.evaluate_order_distributions(accepted, root, local_temp_root, publish_outputs=publish_outputs)
    destination = Path(root) / "mechanism_distributions"
    identity_path, result_path = destination / "identity.json", destination / "result.json"
    if not identity_path.is_file() or not result_path.is_file():
        require_order_audits(released[0])
    expected = dict(schema_version="raw-bank-order-distributions-v1", sources=audits,
        code=file_identity(distributions.__file__),
        binning_code=file_identity(Path(distributions.__file__).with_name("formal_raw_bank_evaluation.py")),
        metrics=distributions.METRICS, domain=[0., 1.], bins=100,
        population="All persisted consensus orders; positive response winners; selected F40 edges",
        pooling="Order observations and equal dates with an observed population; no averaged quantiles")
    if json.loads(identity_path.read_text(encoding="utf-8")) != json.loads(json.dumps(expected)):
        raise ValueError("distribution resume identity differs")
    reference = file_identity(identity_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    expected_receipts = [file_identity(destination / f"{day}.json") for day in accepted["dates"]]
    if (result.get("passed") is not True or result.get("date_count") != len(audits)
            or result.get("identity") != reference or result.get("day_receipts") != expected_receipts
            or result.get("quantiles_estimated") is not False or result.get("source_values_clipped") is not False):
        raise ValueError("distribution completed result differs")

    def verify_files(rows, names):
        if len(rows) != len(names) or {row["name"] for row in rows} != names:
            raise ValueError("distribution resume artifact coverage differs")
        for row in rows:
            if file_identity(destination / row["name"])["file_sha256"] != row["sha256"]:
                raise ValueError("distribution resume artifact differs")

    verify_files(result["files"], {f"annual_{kind}.parquet" for kind in distributions.METRICS})
    for source in audits:
        if file_identity(source["manifest"]["path"]) != source["manifest"]:
            raise ValueError("distribution bucket manifest changed after acceptance")
        day = source["date"]
        receipt = json.loads((destination / f"{day}.json").read_text(encoding="utf-8"))
        if (receipt.get("identity") != reference or receipt.get("date") != day
                or receipt.get("row_counts") != {kind: source["row_counts"][kind] for kind in distributions.METRICS}):
            raise ValueError("distribution resume artifact differs")
        verify_files(receipt["files"], {f"{day}.parquet"})
    return result


def released_day_matches(output_root, *, date, window_token, publisher=None):
    """复用因子时重查保留文件；历史全量验收不等于本次订单重验。"""
    from .formal_day_buckets import formal_day_bucket_root
    bucket = formal_day_bucket_root(output_root, date, window_token=window_token)
    record = release_record(bucket, publisher=publisher)
    if record is None:
        return False
    if record.get("date") != date or record.get("window_token") != window_token:
        raise ValueError("订单释放凭证的日期或窗口不符")
    retained = record.get("retained", [])
    if not retained or not record.get("original_full_order_validation"):
        raise ValueError("订单释放凭证缺少原始完整验收")
    base = Path(record["factor_bank_root"])
    if base not in Path(output_root).parents:
        raise ValueError("订单释放凭证不属于当前因子库")
    for row in retained:
        path = Path(row["path"])
        if base not in path.parents:
            raise ValueError("释放凭证的保留文件越界")
        actual = publisher.readback_sha256(path) if publisher else sha256_file(path)
        if actual != row["sha256"]:
            raise ValueError("订单释放后的保留验收或因子文件发生变化")
    return True
