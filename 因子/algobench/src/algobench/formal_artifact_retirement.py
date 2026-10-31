"""历史研究载荷的显式到期凭证；冻结参数与因子数值不在此范围。"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
import posixpath
from pathlib import Path
from datetime import date
import re
import stat

from .durable_control import durable_json

SCHEMA = "historical-artifact-retirement-v1"
MOUNT = "/home/wangly/hdd-store/"
CALIBRATION = "outputs/sirui/published/structural-calibration-grouped-v1/"
MECHANICAL = "outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z/"
ROOTS = tuple(CALIBRATION + name + "/calibration/" for name in (
    "full-601d-20261010T1330Z", "full-601d-remaining-20261011T0927Z", "full-601d-exact-20261011T1209Z")) + (MECHANICAL,)
BENCHMARK_ROOTS = tuple(
    f"outputs/sirui/corrected-replay-344-recalibration-20261020/structural-p75-opt-r{run:02d}/"
    for run in (*range(1, 13), *range(15, 23))
)
COMPLETED_SOURCE_ROOT = "outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01/"
SOURCE_REFERENCE_DATES = frozenset((
    "2024-01-02", "2024-10-08", "2024-10-30", "2024-12-30", "2025-08-12", "2025-09-02",
    "2026-01-07", "2026-01-13", "2026-03-19", "2026-04-22", "2026-06-30",
))
WENJIE_MATCHING_ROOT = "outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/f40_matches/"
MATCHING_REFERENCE_DATES = SOURCE_REFERENCE_DATES | {"2024-07-08", "2025-06-30"}
RETIREMENT_ROOTS = ROOTS + BENCHMARK_ROOTS + (COMPLETED_SOURCE_ROOT, WENJIE_MATCHING_ROOT)
PATTERNS = (
    ("f40_facts", re.compile(re.escape(ROOTS[0]) + r"daily_supports/date=\d{4}-\d{2}-\d{2}/f40_sources\.tar")),
    ("f40_episode", re.compile(re.escape(ROOTS[0]) + r"f40_episode_cache/date=\d{4}-\d{2}-\d{2}/[0-9a-f]{64}/episodes\.tar")),
    ("calibration_audit", re.compile("(?:" + "|".join(re.escape(v) for v in ROOTS[:3])
        + r")f40_stages/(?:episode|anchor|cost|match_1)/date=\d{4}-\d{2}-\d{2}/stock_audit\.jsonl")),
    ("uncertainty", re.compile(re.escape(MECHANICAL)
        + r"(?:output/runs/\d{4}-\d{2}-\d{2}|reused_days/\d{4}-\d{2}-\d{2})/output/day=\d{4}-\d{2}-\d{2}/uncertainty\.parquet")),
) + tuple(
    (name, re.compile("(?:" + "|".join(re.escape(root) for root in BENCHMARK_ROOTS)
                     + r")daily_supports/date=2026-04-22/" + re.escape(filename)))
    for name, filename in (("benchmark_day_pack", "day_pack.arrow"), ("benchmark_f40_facts", "f40_sources.tar"))
) + tuple(
    (name, re.compile(re.escape(COMPLETED_SOURCE_ROOT)
        + r"daily_supports/date=\d{4}-\d{2}-\d{2}/" + re.escape(filename)))
    for name, filename in (("completed_day_pack", "day_pack.arrow"),
                           ("completed_f40_facts", "f40_sources.tar"))
) + (("legacy_matching_edges", re.compile(re.escape(WENJIE_MATCHING_ROOT) + r"[0-9a-f]{2}/[0-9a-f]{64}\.parquet")),)


class HistoricalArtifactRetiredError(RuntimeError):
    """需要已经到期的历史中间材料，必须重新设计或另行重算。"""


def content_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def category(key):
    if not isinstance(key, str) or "\\" in key or "\x00" in key or any(v in ("", ".", "..") for v in key.split("/")):
        raise ValueError("到期对象键非法")
    for name, pattern in PATTERNS:
        if pattern.fullmatch(key):
            dates = re.findall(r"(?:date=|day=|reused_days/|runs/)(\d{4}-\d{2}-\d{2})", key)
            for day in dates:date.fromisoformat(day)
            if name.startswith("completed_") and set(dates) & SOURCE_REFERENCE_DATES:
                raise ValueError("基准及异常日期的完整来源继续保留")
            if len(set(dates)) > 1:
                raise ValueError("到期对象日期不一致")
            return name
    raise ValueError("对象不属于已批准的历史载荷范围")


def registry_root():
    return Path(os.environ.get("SIRUI_ARTIFACT_RETIREMENT_REGISTRY", Path.home() / ".local/state/sirui/artifact-retirements"))


def record_path(prefix):
    if prefix not in RETIREMENT_ROOTS:
        raise ValueError("未知到期根")
    return registry_root() / (hashlib.sha256((mount_for(prefix) + prefix).encode()).hexdigest() + ".json")


def mount_for(prefix):
    return "/home/wenjie/hdd-store/" if prefix == WENJIE_MATCHING_ROOT else MOUNT


def validate_record(record):
    if (record.get("schema") != SCHEMA or record.get("status") != "retired"
            or record.get("prefix") not in RETIREMENT_ROOTS or not re.fullmatch(r"[0-9a-f]{64}", record.get("plan_sha256", ""))
            or record.get("content_sha256") != content_hash({k: v for k, v in record.items() if k != "content_sha256"})):
        raise ValueError("历史到期凭证身份或完整性不符")
    targets = record.get("targets", [])
    if not targets or len({v["key"] for v in targets}) != len(targets):
        raise ValueError("到期目标为空或重复")
    for row in targets:
        if (not row["key"].startswith(record["prefix"]) or category(row["key"]) != row["category"]
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) or row["bytes"] < 0):
            raise ValueError("历史到期目标越界")
        if row["category"] == "legacy_matching_edges":
            day = row.get("date", "")
            if date.fromisoformat(day).isoformat() != day or day in MATCHING_REFERENCE_DATES:
                raise ValueError("匹配基准日期继续保留")
    return record


def publish_record(prefix, rows, *, plan_sha256, revision, reason):
    record = dict(schema=SCHEMA, status="retired", prefix=prefix, plan_sha256=plan_sha256,
                  revision=revision, reason=reason, targets=sorted(rows, key=lambda v: v["key"]),
                  recovery_policy=("Listed legacy matching edges are retired; final factor panels, daily statistics and reference dates remain; no edge byte replay guarantee"
                      if prefix == WENJIE_MATCHING_ROOT else
                      "Historical calibration intermediates and per-stock uncertainty are retired; no full replay guarantee"))
    record["content_sha256"] = content_hash(record)
    validate_record(record)
    path = record_path(prefix)
    if path.is_symlink():
        raise ValueError("到期凭证不能是符号链接")
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != record:
            raise ValueError("已有到期凭证属于其他计划")
    else:
        durable_json(path, record)
    return path


@lru_cache(maxsize=16)
def _load_record(path, modified_ns, size):
    p = Path(path)
    info = p.lstat()
    if (p.is_symlink() or not stat.S_ISREG(info.st_mode)
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
        raise ValueError("历史到期凭证归属不符")
    return validate_record(json.loads(p.read_text(encoding="utf-8")))


def retired_identity(path):
    raw = os.fspath(path).replace("\\", "/")
    value = posixpath.normpath(raw) if raw.startswith("/") else os.path.abspath(raw).replace("\\", "/")
    for prefix in RETIREMENT_ROOTS:
        mount = mount_for(prefix)
        if value.startswith(mount + prefix):
            key = value[len(mount):]
            control = record_path(prefix)
            try:
                info = control.lstat()
            except FileNotFoundError:
                return None
            record = _load_record(str(control), info.st_mtime_ns, info.st_size)
            for row in record["targets"]:
                if row["key"] == key:
                    return row
            return None
    return None


def require_historical_artifact(path):
    from .formal_large_artifact_retention import require_full
    require_full(path)
    row = retired_identity(path)
    if row:
        raise HistoricalArtifactRetiredError(
            f"历史材料已按保留策略到期，原完整恢复义务已结束：{row['category']} {path}; 原SHA={row['sha256']}")
