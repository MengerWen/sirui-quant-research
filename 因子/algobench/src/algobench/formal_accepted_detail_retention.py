"""已验收日的明细摘要与原始身份之间的显式迁移。"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat

from .durable_control import durable_json, durable_bytes

SCHEMA = "accepted-day-detail-summary-v1"
BANK = "/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/factor-bank/"
PRODUCTION_BANK = "/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank/"
APPROVED_BANKS = (BANK, PRODUCTION_BANK)
CURRENT_PRODUCTION_PREFIX = '/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-v3-production-'
DETAIL_FIELDS = ("stock_proxy_bank_telemetry", "stock_response_telemetry", "stock_day_phase_rows",
                 "stock_day_exactness_evidence")


def current_production_bank(path):
    from datetime import datetime
    raw = os.fspath(path).replace('\\','/').rstrip('/')+'/'
    match = re.fullmatch(re.escape(CURRENT_PRODUCTION_PREFIX)+r'(\d{8}T\d{6}Z)/factor-bank/',raw)
    if not match:
        return False
    try:
        datetime.strptime(match[1],'%Y%m%dT%H%M%SZ')
    except ValueError:
        return False
    return True


def approved_bank(path):
    raw = os.fspath(path).replace('\\','/').rstrip('/')+'/'
    return raw in APPROVED_BANKS or current_production_bank(raw)


def production_bank(path):
    raw = os.fspath(path).replace('\\','/').rstrip('/')+'/'
    return raw == PRODUCTION_BANK or current_production_bank(raw)


def category(path):
    raw = os.fspath(path).replace("\\", "/")
    if any(v in (".", "..") for v in raw.split("/")):raise ValueError("摘要路径不能包含相对段")
    value = posixpath.normpath(raw)
    banks = [bank for bank in APPROVED_BANKS if value.startswith(bank)]
    current = re.match(re.escape(CURRENT_PRODUCTION_PREFIX)+r'\d{8}T\d{6}Z/factor-bank/',value)
    if current and current_production_bank(current[0]):
        banks.append(current[0])
    if len(banks) != 1:raise ValueError("摘要路径不属于已批准的因子库")
    tail = value[len(banks[0]):]
    match = re.fullmatch(r"old256/runs/(\d{4}-\d{2}-\d{2})/([A-Za-z0-9._-]+)/(.+)", tail)
    if not match or match[2] in (".", ".."):raise ValueError("摘要来源路径非法")
    day, _, relative = match.groups()
    from datetime import date
    date.fromisoformat(day)
    if relative == f"derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date={day}/manifest.json":return "manifest"
    if relative == f"panel_win0930_0935/shards/date={day}.telemetry.json.gz":return "telemetry"
    raise ValueError("摘要只能替代已批准的日清单与遥测")


def control_path(path):
    category(path)
    root = Path(os.environ.get("SIRUI_ACCEPTED_DETAIL_REGISTRY", Path.home()/".local/state/sirui/accepted-detail-summaries"))
    return root/(hashlib.sha256(os.fspath(path).replace("\\", "/").encode()).hexdigest()+".json")


def content_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_record(value):
    if (value.get("schema") != SCHEMA or category(value["path"]) != value.get("category")
            or value.get("content_sha256") != content_hash({k:v for k,v in value.items() if k != "content_sha256"})
            or any(not re.fullmatch(r"[0-9a-f]{64}", value.get(k, "")) for k in
                   ("original_sha256", "summary_sha256", "release_sha256", "acceptance_sha256"))
            or value.get("summary_bytes", -1) < 0 or value.get("original_bytes", 0) <= value.get("summary_bytes", 0)):
        raise ValueError("日摘要的身份或完整性不符")
    if value.get("storage", "s3") not in ("s3", "ext4"):
        raise ValueError("日摘要存储类型不符")
    return value


def publish_record(value):
    value = dict(value);value["content_sha256"] = content_hash(value);validate_record(value)
    path = control_path(value["path"])
    if path.is_symlink():raise ValueError("日摘要凭证不能是符号链接")
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != value:raise ValueError("已有日摘要属于不同的迁移")
    else:durable_json(path, value)
    return value


@lru_cache(maxsize=1024)
def _load(path, modified, size):
    p = Path(path);info = p.lstat()
    if p.is_symlink() or not stat.S_ISREG(info.st_mode) or hasattr(os,"getuid") and info.st_uid != os.getuid():
        raise ValueError("日摘要凭证归属不符")
    return validate_record(json.loads(p.read_text(encoding="utf-8")))


def record(path):
    from .formal_large_artifact_retention import record as large_record
    large = large_record(path)
    if large is not None and large['category'] == 'telemetry' and large['status'] == 'summarized':
        return dict(large, summary_sha256=large['replacement']['sha256'], summary_bytes=large['replacement']['identity']['bytes'], storage='ext4')
    from .formal_trial_retention import record as trial_record
    trial = trial_record(path)
    if trial is not None and trial["category"] == "telemetry":
        return trial
    try:control = control_path(path)
    except ValueError:return None
    try:info = control.lstat()
    except FileNotFoundError:return None
    value = _load(str(control), info.st_mtime_ns, info.st_size)
    if value["path"] != os.fspath(path).replace("\\", "/"):raise ValueError("日摘要路径不同")
    return value


def matches_identity(path, expected, actual):
    """核对当前字节；摘要须同时绑定旧验收身份与新字节身份。"""
    value = record(path)
    if value is None:return expected == actual
    if expected not in (value["original_sha256"],value["summary_sha256"]):return False
    return actual in (value["original_sha256"],value["summary_sha256"])


def readback_hash(path, expected):
    value = record(path)
    if value is None:return expected
    if expected != value["original_sha256"]:raise ValueError("日摘要与原始引用不符")
    return value["summary_sha256"]


def payload_path(path):
    return control_path(path).with_suffix(".payload")


def persist_payload(path, raw):
    target = payload_path(path)
    if target.is_symlink():raise ValueError("日摘要载荷不能是符号链接")
    if target.exists():
        if target.read_bytes() != raw:raise ValueError("已有日摘要载荷不同")
    else:durable_bytes(target, raw)
    return target


def summary_payload(path):
    from .formal_large_artifact_retention import record as large_record, summary_payload as large_summary
    large = large_record(path)
    if large is not None and large['category'] == 'telemetry' and large['status'] == 'summarized':
        return large_summary(path)
    from .formal_trial_retention import summary_payload as trial_summary
    trial = trial_summary(path)
    if trial is not None:
        return trial
    value = record(path)
    if value is None or value.get("storage", "s3") != "ext4":return None
    target = payload_path(path);info = target.lstat()
    if target.is_symlink() or not stat.S_ISREG(info.st_mode) or hasattr(os,"getuid") and info.st_uid != os.getuid():
        raise ValueError("日摘要载荷归属不符")
    if info.st_size != value["summary_bytes"] or info.st_size > 8*1024**2:raise ValueError("日摘要载荷大小越界")
    raw = target.read_bytes()
    if len(raw) != value["summary_bytes"] or hashlib.sha256(raw).hexdigest() != value["summary_sha256"]:
        raise ValueError("日摘要载荷大小或完整SHA不符")
    return raw


def current_hash(path, publisher=None):
    raw = summary_payload(path)
    if raw is not None:return hashlib.sha256(raw).hexdigest()
    if publisher:return publisher.readback_sha256(path)
    from .ml.artifacts import sha256_file
    return sha256_file(Path(path))


def retained_exists(path):
    return summary_payload(path) is not None or Path(path).exists()


def summarize(value, kind, *, original_sha256):
    if "detail_retention" in value:raise ValueError("日材料已摘要化")
    result = dict(value)
    retired = {}
    if kind == "manifest":
        metadata = dict(result["metadata"])
        entries = metadata.pop("entries")
        metadata["entries_summary"] = {name:dict(stocks=len(rows), rows=sum(int(v["row_count"]) for v in rows.values()),
            codes=sorted(rows)) for name,rows in entries.items()}
        retired["metadata.entries"] = sum(len(rows) for rows in entries.values())
        pool = metadata.pop('entry_metadata_pool', None)
        if pool is not None:
            retired['metadata.entry_metadata_pool'] = len(pool)
        if metadata.pop('entry_metadata_encoding', None) is not None:
            retired['metadata.entry_metadata_encoding'] = 1
        result["metadata"] = metadata
    elif kind == "telemetry":
        for field in DETAIL_FIELDS:
            rows = result.pop(field, None)
            if rows is not None:retired[field] = len(rows)
        exact = value.get("stock_day_exactness_evidence", [])
        if exact:
            result["stock_day_exactness_identities"] = [{k:v for k,v in row.items() if k == "code" or k.endswith("_sha256")}
                                                        for row in exact]
        from .formal_day_manifest_codec import restore_day_manifest
        result = restore_day_manifest(result, in_place=True)
    else:raise ValueError("未知摘要类型")
    result["detail_retention"] = dict(schema=SCHEMA, original_sha256=original_sha256, retired_fields=retired,
        scope="accepted identity, scientific acceptance, exceptional and aggregate diagnostics; full successful-stock detail retired")
    return result
