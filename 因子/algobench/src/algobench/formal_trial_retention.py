"""固定旧试跑的逐订单退役和可验证遥测摘要。"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .durable_control import durable_bytes, durable_json
from .formal_artifact_retirement import HistoricalArtifactRetiredError, content_hash

SCHEMA = "completed-trial-retention-v1"
MOUNT = "/home/wangly/hdd-store/"
BANK = "outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027/"
TELEMETRY_RUNS = frozenset((
    "cpp-boundary-p75-r02", "cpp-speed-batch-r02", "cpp-speed-batch-r03", "full-profile-p75-r03",
    "speed-arrays-sparse-r01", "speed-column-array-text-r01", "speed-columnar-r01", "speed-context-r01",
    "speed-cpu-r01", "speed-early-extract-r01", "speed-f40-input-r01", "speed-inventory-r01",
    "speed-matrix-memory-r01", "speed-queue-reuse-r01", "speed-quote-project-r01", "speed-sequence-r01",
    "speed-source-buffer-r01", "speed-sz1-sz7-r03", "speed-sz1-sz7-r04", "speed-sz1-sz7-r08",
    "speed-sz1-sz7-r09", "speed-text-r01", "speed-text-r02", "speed-three-inflight-r01",
    "speed-urgency-r01", "speed-window-identity-trigger-r01", "z3-b-r02", "z3-b-r03", "z3-c-r01",
    "z3-c-r02", "z3-c-r03", "z3-d-r01", "z3-d-r02", "z3-d-r03", "z3-d-r04",
))
DETAIL_ROOTS = tuple(BANK + run + "/" for run in (
    "speed-baseline-r02", "speed-sz1-sz7-r03", "speed-sz1-sz7-r04",
)) + (
    "outputs/sirui/szse-z3-speed-20261027/z3-b-r01/",
    "outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/",
)
KINDS = "raw_consensus_orders|f63_scale_comparison|response_template_winners|f40_matching_edges"
BUCKET_TAIL = r"derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date=(\d{4}-\d{2}-\d{2})"


def key(path):
    value = os.fspath(path).replace("\\", "/")
    if value.startswith(MOUNT):
        value = value[len(MOUNT):]
    if value.startswith("/") or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("旧试跑路径必须为固定挂载内的规范对象键")
    return value


def category(path):
    value = key(path)
    for root in DETAIL_ROOTS:
        if not value.startswith(root):
            continue
        tail = value[len(root):]
        raw = (r"factor/" if "old-factor-binding-regression/" in root else
               r"old256/runs/(\d{4}-\d{2}-\d{2})/[A-Za-z0-9][A-Za-z0-9._-]*/")
        match = re.fullmatch(raw + BUCKET_TAIL + r"/generations/[A-Za-z0-9][A-Za-z0-9._-]*/(?:"
                             + KINDS + r")/bucket=\d{3}\.parquet", tail)
        if match:
            days = match.groups()
            if len(set(days)) != 1:
                raise ValueError("旧试跑逐订单日期不一致")
            date.fromisoformat(days[0])
            return "order_details"
    if value.startswith(BANK):
        run, separator, tail = value[len(BANK):].partition("/")
        match = re.fullmatch(r"old256/runs/(\d{4}-\d{2}-\d{2})/[A-Za-z0-9][A-Za-z0-9._-]*/"
                             r"panel_win0930_0935/shards/date=(\d{4}-\d{2}-\d{2})\.telemetry\.json\.gz", tail)
        if separator and run in TELEMETRY_RUNS and match and match[1] == match[2]:
            date.fromisoformat(match[1])
            return "telemetry"
    raise ValueError("对象不属于本次已授权的旧试跑载荷")


def registry():
    return Path(os.environ.get("SIRUI_TRIAL_RETENTION_REGISTRY",
                               Path.home() / ".local/state/sirui/trial-retirements"))


def control_path(path, *, bucket=False):
    value = key(path)
    return registry() / (("bucket-" if bucket else "object-") + hashlib.sha256(value.encode()).hexdigest() + ".json")


def validate_record(value):
    if (value.get("schema") != SCHEMA or value.get("status") != "retired"
            or value.get("content_sha256") != content_hash({k: v for k, v in value.items() if k != "content_sha256"})
            or not re.fullmatch(r"[0-9a-f]{64}", value.get("plan_sha256", ""))):
        raise ValueError("旧试跑退役凭证身份或完整性不符")
    if value.get("category") == "bucket":
        rows = value.get("targets", [])
        if not rows or len({row["key"] for row in rows}) != len(rows):
            raise ValueError("旧试跑桶的退役目标为空或重复")
        for row in rows:
            if category(row["key"]) != "order_details" or row["key"].split("/generations/")[0] != value["key"]:
                raise ValueError("退役桶包含其他对象")
            if not re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", "")):
                raise ValueError("退役组件缺少原始SHA")
    else:
        if category(value["key"]) != value.get("category"):
            raise ValueError("旧试跑凭证类别不符")
        if not re.fullmatch(r"[0-9a-f]{64}", value.get("original_sha256", "")) or value.get("original_bytes", -1) < 0:
            raise ValueError("旧试跑凭证缺少原始内容身份")
        if value["category"] == "telemetry":
            if (not re.fullmatch(r"[0-9a-f]{64}", value.get("summary_sha256", ""))
                    or not 0 < value.get("summary_bytes", 0) <= 8 * 1024**2
                    or value["summary_bytes"] >= value["original_bytes"] or value.get("storage") != "ext4"):
                raise ValueError("旧试跑摘要大小或身份不符")
    return value


def publish_record(value, *, payload=None):
    value = dict(value)
    value["content_sha256"] = content_hash(value)
    validate_record(value)
    path = control_path(value["key"], bucket=value["category"] == "bucket")
    if path.is_symlink():
        raise ValueError("退役凭证不能是链接")
    if payload is not None:
        if len(payload) != value["summary_bytes"] or hashlib.sha256(payload).hexdigest() != value["summary_sha256"]:
            raise ValueError("摘要正文与凭证不符")
        target = path.with_suffix(".payload")
        if target.is_symlink() or target.exists() and target.read_bytes() != payload:
            raise ValueError("已有摘要正文发生变化")
        if not target.exists():
            durable_bytes(target, payload)
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError("已有试跑凭证属于其他计划")
    else:
        durable_json(path, value)
    return value


@lru_cache(maxsize=1024)
def _load(path, modified_ns, size):
    source = Path(path)
    info = source.lstat()
    if (source.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024**2
            or hasattr(os, "getuid") and info.st_uid != os.getuid()):
        raise ValueError("旧试跑凭证归属或大小不符")
    return validate_record(json.loads(source.read_bytes()))


def record(path, *, bucket=False):
    try:
        value = key(path)
        if not bucket:
            category(value)
        elif not any(value.startswith(root) for root in DETAIL_ROOTS):
            return None
    except ValueError:
        return None
    target = control_path(value, bucket=bucket)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None
    result = _load(str(target), info.st_mtime_ns, info.st_size)
    if result["key"] != value:
        raise ValueError("旧试跑凭证路径不符")
    return result


def summary_payload(path):
    value = record(path)
    if value is None or value["category"] != "telemetry":
        return None
    target = control_path(value["key"]).with_suffix(".payload")
    info = target.lstat()
    if (target.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size != value["summary_bytes"]
            or hasattr(os, "getuid") and info.st_uid != os.getuid()):
        raise ValueError("旧试跑摘要的属主或大小不符")
    raw = target.read_bytes()
    if hashlib.sha256(raw).hexdigest() != value["summary_sha256"]:
        raise ValueError("旧试跑摘要完整SHA不符")
    return raw


def require_full_artifact(path):
    value = record(path)
    if value is not None:
        raise HistoricalArtifactRetiredError("旧试跑完整载荷已退役；参数、结果和摘要仍保留：" + value["key"])


def require_bucket(path):
    value = record(path, bucket=True)
    if value is not None:
        raise HistoricalArtifactRetiredError("旧试跑逐订单桶已退役；原验收身份和结果仍保留：" + value["key"])
