
"""按写入回执建账，并按明确分区审计、隔离或清理。"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import gzip
import hashlib
import hmac
import http.client
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import quote, urlencode
import xml.etree.ElementTree as ET


ZONES = {
    "scratch/sirui/ephemeral/": "L0",
    "outputs/sirui/trials/": "L1",
    "outputs/sirui/published/": "L2",
}
TTLS = {"L0": timedelta(hours=72), "L1": timedelta(days=14)}
LEDGER = "_ledger.json"
KEYS = "_keys.jsonl.gz"
LIMIT = 50 * 1024**2
SMALL = 64 * 1024
MAX_PAYLOAD_KEYS = 997  # 给两个侧车保留名额。
MAX_CONTROL = 8 * 1024**2
REGISTRIES = (
    "large-artifact-retention", "accepted-detail-summaries",
    "trial-retirements", "order-audit-releases", "authoritative",
)
ALIASES = {"wenjie": "quota", "wangly": "sirui-wangly"}
SERVER_UIDS = {"wenjie": 1005, "wangly": 1007}


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    require(isinstance(value, str), "时间字段须为带时区的字符串")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("到期时间必须包含时区")
    return result


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n").encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def key_name(value):
    require(isinstance(value, str) and value and len(value.encode()) <= 1024,
            "无效的 S3 键长度")
    require(all(part not in ("", ".", "..") for part in value.removesuffix("/").split("/"))
            and not any(c in value for c in ("\\", "\ufffe", "\uffff"))
            and all(ord(c) >= 32 for c in value), "无效的 S3 键路径")
    return value


def prefix_name(value):
    require(key_name(value).endswith("/"), "前缀必须以 / 结尾")
    return value


def zone(prefix):
    prefix_name(prefix)
    for root, tier in ZONES.items():
        if prefix.startswith(root) and prefix != root:
            return tier, prefix[len(root):].split("/", 1)[0]
    raise ValueError("分区不在新增的三区任务命名空间")


def references_prefixes(values):
    prefixes = sorted(set(map(prefix_name, values)))
    require(not any(b.startswith(a) for a, b in zip(prefixes, prefixes[1:])),
            "审计范围包含重叠父子前缀")
    return prefixes


def integer(value):
    return type(value) is int and value >= 0


class NativeS3:
    """复用 cleanup_wangly_s3.py 的 SigV4 签名模式。"""

    def __init__(self, bucket):
        self.bucket = bucket
        aliases = json.loads((Path.home() / ".mc/config.json").read_bytes())["aliases"]
        alias = aliases[ALIASES[bucket]]
        require(alias["url"].rstrip("/") in ("http://127.0.0.1:9000", "http://localhost:9000"),
                "原生治理只接受 http://127.0.0.1:9000")
        self.access, self.secret = alias["accessKey"], alias["secretKey"]
        self.connection = http.client.HTTPConnection("127.0.0.1", 9000, timeout=18)

    def request(self, method, path, *, params=None, headers=None, data=None, missing=False):
        utc = now()
        stamp, day = utc.strftime("%Y%m%dT%H%M%SZ"), utc.strftime("%Y%m%d")
        uri = quote(path, safe="/~")
        query = urlencode(sorted((params or {}).items()), quote_via=quote)
        payload = sha256(data or b"")
        signed = {
            "host": "127.0.0.1:9000", "x-amz-content-sha256": payload,
            "x-amz-date": stamp, **(headers or {}),
        }
        names = ";".join(sorted(signed))
        canonical_headers = "".join(f"{k}:{signed[k]}\n" for k in sorted(signed))
        canonical = "\n".join((method, uri, query, canonical_headers, names, payload))
        scope = day + "/us-east-1/s3/aws4_request"
        to_sign = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, sha256(canonical.encode())))
        key = ("AWS4" + self.secret).encode()
        for part in (day, "us-east-1", "s3", "aws4_request"):
            key = hmac.digest(key, part.encode(), "sha256")
        signature = hmac.digest(key, to_sign.encode(), "sha256").hex()
        signed["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access}/{scope}, "
            f"SignedHeaders={names}, Signature={signature}"
        )
        try:
            self.connection.request(method, uri + ("?" + query if query else ""), data, signed)
            response = self.connection.getresponse()
            result = response.read(MAX_CONTROL + 1)
        except (OSError, http.client.HTTPException):
            self.connection.close()
            raise
        if len(result) > MAX_CONTROL:
            self.connection.close()
            raise ValueError("原生 API 控制响应超出上限")
        if response.status == 404 and missing:
            return None
        require(200 <= response.status < 300, f"原生 API 请求失败，HTTP {response.status}")
        return result, response.headers

    def account(self):
        body, _ = self.request("GET", "/minio/admin/v3/accountinfo",
                               params={"prefix-usage": "true"})
        response = json.loads(body)
        rows = response.get("Buckets", response.get("buckets", []))
        selected = [row for row in rows if row.get("name", row.get("Name")) == self.bucket]
        require(len(selected) == 1, "账户摘要缺少唯一目标桶")
        return selected[0]

    def object_path(self, key):
        return f"/{self.bucket}/{key_name(key)}"

    def get(self, key):
        result = self.request("GET", self.object_path(key), missing=True)
        return None if result is None else result[0]

    def head(self, key):
        result = self.request("HEAD", self.object_path(key), missing=True)
        if result is None:
            return None
        _, headers = result
        return {"key": key, "bytes": int(headers["Content-Length"]), "etag": headers["ETag"]}

    def create(self, key, data):
        previous = self.get(key)
        if previous is None:
            self.request("PUT", self.object_path(key), headers={"if-none-match": "*"}, data=data)
        else:
            require(previous == data, "已有侧车内容不同，请核对分区归属")
        require(self.get(key) == data, "侧车持久回读不一致")

    def list_level(self, prefix, limit=1000):
        require(1 <= limit <= 1000, "ListObjectsV2 上限为 1000")
        body, _ = self.request("GET", "/" + self.bucket, params={
            "list-type": "2", "prefix": prefix_name(prefix), "delimiter": "/", "max-keys": limit,
        })
        root = ET.fromstring(body)
        require(root.tag.split("}")[-1] == "ListBucketResult", "列举响应类型错误")
        flag = root.findtext("{*}IsTruncated")
        require(flag in ("true", "false"), "列举响应缺少覆盖状态")
        keys = [e.findtext("{*}Key") for e in root.findall("{*}Contents")]
        children = [e.findtext("{*}Prefix") for e in root.findall("{*}CommonPrefixes")]
        for child in children:
            require(prefix_name(child).startswith(prefix) and child != prefix
                    and "/" not in child[len(prefix):-1], "列举响应子前缀越界")
        for key in keys:
            require(key_name(key).startswith(prefix)
                    and "/" not in key[len(prefix):].removesuffix("/"), "列举响应键越界")
        return keys, children, flag == "false"

    def require_unversioned(self):
        body, _ = self.request("GET", "/" + self.bucket, params={"versioning": ""})
        root = ET.fromstring(body)
        require(root.tag.split("}")[-1] == "VersioningConfiguration"
                and not list(root), "只支持从未启用版本控制的桶")

    def delete_objects(self, keys):
        require(1 <= len(keys) <= 1000 and len(set(keys)) == len(keys), "批删键数无效")
        root = ET.Element("Delete")
        for key in keys:
            ET.SubElement(ET.SubElement(root, "Object"), "Key").text = key_name(key)
        body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        checksum = base64.b64encode(hashlib.md5(body, usedforsecurity=False).digest()).decode()
        result, _ = self.request("POST", "/" + self.bucket, params={"delete": ""},
                                 headers={"content-md5": checksum, "content-type": "application/xml"},
                                 data=body)
        response = ET.fromstring(result)
        deleted = [e.findtext("{*}Key") for e in response.findall("{*}Deleted")]
        errors = [e.findtext("{*}Code") for e in response.findall("{*}Error")]
        require(response.tag.split("}")[-1] == "DeleteResult" and not errors
                and sorted(deleted) == sorted(keys),
                f"DeleteObjects 未完整确认，错误码 {errors[:10]}，已确认 {len(deleted)}/{len(keys)}")


def validate_ledger(value, bucket, prefix):
    tier, task = zone(prefix)
    require(type(value["schema_version"]) is int and value["schema_version"] == 1
            and value["bucket"] == bucket and value["prefix"] == prefix
            and value["tier"] == tier and value["owner_task"] == task
            and value["sealed"] is True, "账本版本、范围、属主或封存状态不符")
    counts = [value[n] for n in ("bytes", "objects", "small_objects", "keys_bytes")]
    require(all(map(integer, counts)) and value["small_objects"] <= value["objects"]
            <= MAX_PAYLOAD_KEYS and 0 < value["keys_bytes"] <= MAX_CONTROL, "账本统计无效")
    require(re.fullmatch(r"[0-9a-f]{40}", value["git_sha"])
            and isinstance(value["report_path"], str) and bool(value["report_path"].strip())
            and isinstance(value["consumers"], list)
            and all(isinstance(item, str) and item.strip() for item in value["consumers"])
            and re.fullmatch(r"[0-9a-f]{64}", value["keys_sha256"]), "账本来源或键清单身份无效")
    created = timestamp(value["created_at"])
    require(created <= now(), "写入时间晚于当前时刻")
    if tier in TTLS:
        require(created < timestamp(value["expires_at"]) <= created + TTLS[tier], "账本 TTL 无效")
    else:
        require(value["expires_at"] is None, "正式结果不得自动过期")
    return value


def read_bytes(path, limit=MAX_CONTROL):
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    require(len(data) <= limit, f"文件超出控制数据上限 {path}")
    return data


def key_rows(data, prefix):
    rows = []
    seen = set()
    for line in data.splitlines():
        row = json.loads(line)
        key = key_name(row["key"])
        part = key.removeprefix(prefix)
        require(key.startswith(prefix) and part and "/" not in part
                and part not in (LEDGER, KEYS) and key not in seen, "键越界、重复或占用侧车名称")
        require(integer(row["bytes"]) and re.fullmatch(r'"[0-9a-fA-F]{32}(-[1-9][0-9]*)?"',
                                                     row["etag"]), "写入回执缺少有效大小或 ETag")
        seen.add(key)
        rows.append({field: row[field] for field in ("key", "bytes", "etag")})
        require(len(rows) <= MAX_PAYLOAD_KEYS, "单分区含侧车必须少于 1000 个对象")
    return sorted(rows, key=lambda row: row["key"])


def totals(rows):
    return {
        "bytes": sum(row["bytes"] for row in rows),
        "objects": len(rows),
        "small_objects": sum(row["bytes"] < SMALL for row in rows),
    }


def verify_identity(s3, rows, *, resume=False):
    pending = []
    for row in rows:
        live = s3.head(row["key"])
        if live is None and resume:
            continue
        require(live == row, f"对象身份与写入回执不一致 {row['key']}")
        pending.append(row["key"])
    return pending


def atomic_write(path, data):
    temp = path.with_name("." + path.name + ".partial")
    require(not os.path.lexists(temp), f"需先核对中断残留 {temp}")
    handle = temp.open("xb")
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def write_ledger(args):
    tier, owner = zone(args.prefix)
    require(args.owner_task == owner, "任务身份必须匹配分区首段")
    created = timestamp(args.created_at)
    review = timestamp(args.expires_at) if args.expires_at is not None else None
    if review is None and tier in TTLS:
        review = created + TTLS[tier]
    rows = key_rows(read_bytes(args.receipts), args.prefix)
    key_file = gzip.compress(b"".join(map(encoded, rows)), mtime=0)
    ledger = validate_ledger({
        "schema_version": 1, "bucket": args.bucket, "prefix": args.prefix,
        "owner_task": owner, "tier": tier, **totals(rows),
        "git_sha": args.git_sha, "report_path": args.report_path, "consumers": args.consumer,
        "created_at": created.isoformat(),
        "expires_at": review.isoformat() if review else None,
        "sealed": True, "keys_sha256": sha256(key_file), "keys_bytes": len(key_file),
    }, args.bucket, args.prefix)
    if args.publish:
        s3 = NativeS3(args.bucket)
        with control_lock(server_control(args)) as control:
            require(not receipt_path(control, args.bucket, args.prefix).parent.exists(),
                    "分区已有退役凭证，请使用新分区")
            expected = verify_identity(s3, rows)
            for name in (KEYS, LEDGER):
                if s3.head(args.prefix + name) is not None:
                    expected.append(args.prefix + name)
            verify_membership(s3, args.prefix, expected)
            s3.create(args.prefix + KEYS, key_file)
            s3.create(args.prefix + LEDGER, encoded(ledger))
    else:
        args.output.mkdir(exist_ok=False)
        atomic_write(args.output / KEYS, key_file)
        atomic_write(args.output / LEDGER, encoded(ledger))
    return ledger


def ledger_audit(args):
    s3 = NativeS3(args.bucket)
    account = s3.account()
    size, quota = account["size"], account["details"]["quota"]["quota"]
    require(integer(size) and integer(quota) and quota > 0, "账户摘要缺少有效配额")
    ratio = size / quota
    watermark = "red" if size * 10 > quota * 7 else "yellow" if size * 2 >= quota else "green"
    prefixes = list(args.prefix)
    discovery = {}
    for parent in args.discover:
        prefix_name(parent)
        try:
            keys, children, complete = s3.list_level(parent)
        except (OSError, ValueError, http.client.HTTPException, ET.ParseError) as error:
            discovery[parent] = {"complete": False, "error": str(error)}
            continue
        if (set(keys) & {parent + LEDGER, parent + KEYS}) or (keys and not children):
            prefixes.append(parent)
        else:
            prefixes.extend(children)
        discovery[parent] = {
            "complete": complete, "unassigned_direct_keys": [
                key for key in keys if key not in (parent + LEDGER, parent + KEYS)
            ] if parent not in prefixes else [],
            "unassigned_children": children if parent in prefixes else [],
        }
    ledgers, missing, invalid = {}, [], {}
    accounted = {"bytes": 0, "objects": 0, "small_objects": 0}
    for prefix in references_prefixes(prefixes):
        try:
            raw = s3.get(prefix + LEDGER)
            if raw is None:
                missing.append(prefix)
                continue
            value = validate_ledger(json.loads(raw), args.bucket, prefix)
            ledgers[prefix] = value
            accounted["bytes"] += value["bytes"] + len(raw) + value["keys_bytes"]
            accounted["objects"] += value["objects"] + 2
            accounted["small_objects"] += (value["small_objects"] + (len(raw) < SMALL)
                                           + (value["keys_bytes"] < SMALL))
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            invalid[prefix] = str(error)
    ext4 = args.ext4_free_bytes
    require(ext4 is None or integer(ext4), "ext4 剩余配额必须为非负字节")
    gib = 1024**3
    return {
        "checked_at": now().isoformat(), "bucket": args.bucket, "account_bytes": size,
        "account_objects": account["objects"], "account_prefix_usage": account.get("prefixUsage", {}),
        "quota_bytes": quota, "usage_ratio": ratio, "s3_watermark": watermark,
        "ext4_free_bytes": ext4, "ext4_watermark": (
            "unknown" if ext4 is None else "red" if ext4 < gib else
            "yellow" if ext4 < 3 * gib // 2 else "green"
        ),
        "scope": sorted(set(prefixes)), "discovery": discovery, "unledgered": missing,
        "invalid": invalid, "ledgers": ledgers, "ledger_total": accounted,
        "verification": {"valid_ledgers": len(ledgers), "verified_key_lists": 0,
                         "payload_heads": 0, "payload_bodies": 0},
        "unreconciled_bytes": size - accounted["bytes"],
        "unreconciled_objects": account["objects"] - accounted["objects"],
        "expired": [p for p, row in ledgers.items()
                    if row["expires_at"] and timestamp(row["expires_at"]) <= now()],
    }




def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def real_path(path):
    path = Path(path)
    require(path.is_absolute() and ".." not in path.parts, "需要无上溯段的绝对路径")
    for part in (path, *path.parents):
        require(not is_link(part.lstat()), f"路径包含软链或重解析点 {part}")
    return path.resolve(strict=True)


def under(path, other):
    if os.name == "nt":
        path = Path(str(path).removeprefix("\\\\?\\"))
        other = Path(str(other).removeprefix("\\\\?\\"))
    return path == other or path.is_relative_to(other)


def path_terms(paths):
    raw = {str(path) for path in paths}
    if os.name == "nt":
        raw |= {path.removeprefix("\\\\?\\") for path in raw}
    return sorted({form for path in raw for form in (path, path.replace("\\", "/"),
                                                    path.replace("/", "\\"))})


def contains_terms(value, terms):
    if os.name == "nt":
        value = value.casefold()
        terms = (term.casefold() for term in terms)
    return any(term in value for term in terms)


def process_refs(terms, config):
    if os.name == "nt":
        command = config["process_checker"]
        require(isinstance(command, list) and command
                and all(isinstance(part, str) and part for part in command),
                "Windows 需要登记可核对进程、句柄和锁的检查器")
        real_path(Path(command[0]))
        result = subprocess.run(command, input=encoded({"terms": terms}), capture_output=True,
                                timeout=30, check=True)
        evidence = json.loads(result.stdout)
        require(evidence["complete"] is True and isinstance(evidence["hits"], list)
                and all(isinstance(hit, str) and hit for hit in evidence["hits"]),
                "进程与锁证据不完整")
        return evidence["hits"][:10]

    from cleanup_calibration_storage import UnverifiedProcessReferences, no_references

    try:
        no_references(terms, login_user=Path.home().name)
    except UnverifiedProcessReferences as error:
        require(not error.unreadable, f"存在仍活跃且不可读的进程 {error.unreadable[:10]}")
        return [f"PID {pid}" for pid in error.matches[:10]]
    result = subprocess.run(["lslocks", "--json", "--notruncate", "--output", "PID,PATH"],
                            capture_output=True, check=True, timeout=15)
    matches = []
    for lock in json.loads(result.stdout)["locks"] or []:
        path = lock["path"]
        if path and contains_terms(path, terms):
            matches.append(path)
        if not path or not path.startswith("/") or path.startswith("/..."):
            pid = lock["pid"]
            if not pid or int(pid) <= 0:
                raise ValueError("存在无可归属的锁")
            try:
                require((Path("/proc") / str(pid)).stat().st_uid != os.getuid(),
                        f"本账户锁路径不可核验 {pid}")
            except FileNotFoundError:
                pass
    return matches[:10]


def symlink_refs(roots, paths, *, advisory_roots=()):
    matches = []
    errors = []
    warnings = []
    advisory_roots = {Path(root) for root in advisory_roots}
    for root in roots:
        problems = warnings if Path(root) in advisory_roots else errors
        try:
            directories = [real_path(root)]
        except (OSError, ValueError, RuntimeError) as error:
            problems.append(f"正式索引无法核验 {root}：{error}")
            continue
        while directories:
            directory = directories.pop()
            try:
                entries = sorted(directory.iterdir())
            except OSError as error:
                problems.append(f"正式索引无法核验 {directory}：{error}")
                continue
            for entry in entries:
                try:
                    info = entry.lstat()
                except OSError as error:
                    problems.append(f"正式索引无法核验 {entry}：{error}")
                    continue
                if stat.S_ISDIR(info.st_mode) and not is_link(info):
                    directories.append(entry)
                    continue
                # 普通 README 等元数据不是软链，也不能产生软链引用。
                if stat.S_ISREG(info.st_mode) and not is_link(info):
                    continue
                if not stat.S_ISLNK(info.st_mode):
                    problems.append(f"正式索引包含未知类型条目 {entry}")
                    continue
                try:
                    target = entry.parent / os.readlink(entry)
                except OSError as error:
                    problems.append(f"正式索引无法核验 {entry}：{error}")
                    continue
                destinations = [Path(os.path.normpath(target))]
                try:
                    destinations.append(target.resolve(strict=True))
                except (FileNotFoundError, NotADirectoryError, RuntimeError):
                    problems.append(f"正式索引存在断链或循环 {entry}")
                except OSError as error:
                    if error.errno == errno.ELOOP:
                        problems.append(f"正式索引存在断链或循环 {entry}")
                    else:
                        problems.append(f"正式索引无法核验 {entry}：{error}")
                if any(under(destination, candidate) or under(candidate, destination)
                       for destination in destinations for candidate in paths):
                    matches.append(str(entry))
    report = {"hits": matches, "complete": not errors}
    if errors:
        report["error"] = "\n".join(errors)
    if warnings:
        report["warnings"] = warnings
    return report


def ide_alias_refs(candidate, ide_root):
    """核对本地 IDE 选择器及所有候选之外的软链，不遍历软链目标。"""
    hits = []
    directories = [ide_root]
    while directories:
        for entry in directories.pop().iterdir():
            if under(entry, candidate):
                continue
            info = entry.lstat()
            if is_link(info):
                target = entry.parent / os.readlink(entry)
                destinations = [Path(os.path.normpath(target)), target.resolve(strict=False)]
                if any(under(destination, candidate) or under(candidate, destination)
                       for destination in destinations):
                    hits.append(str(entry))
            elif stat.S_ISDIR(info.st_mode):
                directories.append(entry)
    return hits


def json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from json_strings(item)


def registry_files(root):
    root = real_path(root)
    if root.is_file() and root.suffix == ".json":
        yield root
        return
    require(root.is_dir(), f"注册表必须是 JSON 文件或目录 {root}")

    def raise_error(error):
        raise error

    for directory, dirs, files in os.walk(root, onerror=raise_error):
        for name in dirs + files:
            path = Path(directory) / name
            info = path.lstat()
            require(not is_link(info), f"注册表树出现链接 {path}")
            if name in files and path.suffix == ".json":
                require(stat.S_ISREG(info.st_mode), f"注册表包含非普通文件 {path}")
                yield path


def registry_refs(roots, terms):
    matches = []
    for root in roots:
        for path in registry_files(root):
            payload = json.loads(read_bytes(path, 16_000_000))
            if any(contains_terms(value, terms) for value in json_strings(payload)):
                if len(matches) < 10:
                    matches.append(str(path))
    return matches


def repo_refs(repo, terms):
    root = real_path(repo)
    require((root / ".git").exists() and (root / "AGENT.md").is_file(), "主仓根目录身份未确认")
    command = ["rg", "--no-config", "--files-with-matches", "--fixed-strings",
               "--hidden", "--iglob", "!.git", "--iglob", "!.git/**"]
    if os.name == "nt":
        command.append("--ignore-case")
    # 从 stdin 传入模式，避免候选路径出现在检查器自己的命令行。
    result = subprocess.run(command + ["-f", "-", "--", str(root)],
                            input=("\n".join(terms) + "\n").encode(), capture_output=True, timeout=30)
    require(result.returncode in (0, 1) and not result.stderr, "主仓 rg 未完整完成")
    return result.stdout.decode("utf-8", errors="replace").splitlines()[:10]


def reference_check(args, *, checkers=None):
    config = json.loads(read_bytes(args.refs)) if args.refs else {}
    require(isinstance(config, dict), "引用配置必须是 JSON 对象")
    indexes = config.get("formal_indexes", [])
    registries = config.get("registries", [])
    require(isinstance(indexes, list) and isinstance(registries, list),
            "正式索引和注册表配置必须是路径数组")
    repo = config.get("repo")
    advisory_indexes = []
    ide_root = None
    if args.prefix is not None:
        prefix = prefix_name(args.prefix)
        require(prefix.startswith(("outputs/sirui/", "scratch/sirui/")),
                "前缀不在思瑞 S3 命名空间")
        require(args.bucket is not None, "S3 反查需要账户")
        mount = Path(f"/home/{args.bucket}/hdd-store")
        candidate = mount / prefix
        search_paths = [candidate, prefix, prefix.removesuffix("/")]
        # 任务级引用可能通过日期拼接定位子分区，按同一任务家族阻断。
        for zone_root in ZONES:
            if prefix.startswith(zone_root) and prefix != zone_root:
                _, owner = zone(prefix)
                task_key = zone_root + owner
                search_paths.extend([
                    task_key, mount / task_key, f"s3://{args.bucket}/{task_key}",
                    f"{ALIASES[args.bucket]}/{args.bucket}/{task_key}",
                    # 历史回执仍可能使用旧别名；反查不能因别名收敛漏掉引用。
                    f"usage/{args.bucket}/{task_key}", f"quota/{args.bucket}/{task_key}",
                ])
                break
    else:
        candidate = (real_path(args.path) if os.path.lexists(args.path)
                     else real_path(args.path.parent) / args.path.name)
        search_paths = [candidate]
        mounted = re.fullmatch(r"/home/[^/]+/hdd-store/((?:outputs|scratch)/sirui(?:/.*)?)",
                               candidate.as_posix())
        if mounted:
            key = mounted[1]
            search_paths.extend([key, key + "/"])
    terms = path_terms(search_paths)
    if os.name == "posix" and Path.home().name in ALIASES:
        # 已部署服务器的权威来源不能由额外配置覆盖。
        home = Path.home()
        require(args.bucket in (None, home.name) and os.getuid() == SERVER_UIDS[home.name]
                and home == Path("/home") / home.name, "只能反查本账户")
        repo = home / "src/sirui-quant-research"
        formal_index = home / "hdd-store/outputs/sirui/formal-results"
        indexes = [formal_index, *indexes]
        # S3 正式索引的约定目标是研究产物，不是 ext4 的 IDE 安装。
        # 对 IDE 仍扫描可读链接并阻断实际命中；额外登记的索引仍严格检查。
        if args.prefix is None and candidate != home / ".vscode-server" and under(candidate, home / ".vscode-server"):
            ide_root = real_path(home / ".vscode-server")
            advisory_indexes = [formal_index]
        state = real_path(home / ".local/state/sirui")
        # 账户从未创建的注册表无记录，已有路径一律核验。
        existing = {path.name: path for path in state.iterdir()}
        registries = [*(existing[name] for name in REGISTRIES if name in existing), *registries]
        require(REGISTRIES[0] in existing, "缺少正式产物保留注册表")
    require(repo and indexes and registries, "必须提供主仓、正式索引及权威注册表的检查范围")
    require(all("\n" not in term and "\r" not in term for term in terms), "引用路径含换行")
    checks = checkers if checkers is not None else {
        "process_and_locks": lambda: process_refs(terms, config),
        "formal_results": lambda: (symlink_refs(indexes, [candidate], advisory_roots=advisory_indexes)
                                  if advisory_indexes else symlink_refs(indexes, [candidate])),
        "registries": lambda: registry_refs(registries, terms),
        "repo_rg": lambda: repo_refs(repo, terms),
    }
    if checkers is None and ide_root is not None:
        checks["ide_aliases"] = lambda: ide_alias_refs(candidate, ide_root)
    checks_report = {}
    for name, checker in checks.items():
        try:
            result = checker()
            checks_report[name] = result if isinstance(result, dict) else {"hits": result, "complete": True}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError,
                subprocess.SubprocessError) as error:
            checks_report[name] = {"hits": [], "complete": False, "error": str(error)}
    return {"target": args.prefix or str(candidate), "checks": checks_report,
            "clear": all(row["complete"] and not row["hits"] for row in checks_report.values())}


def require_clear(args):
    report = reference_check(args)
    require(report["clear"], "四重反查未通过 " + json.dumps(report, ensure_ascii=False))
    return report


def mount_path(path):
    if sys.platform == "linux":
        mounts = []
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            identity, rest = line.split(" - ", 1)
            raw = identity.split()[4]
            decoded = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), raw)
            mounts.append((Path(decoded), rest.split()[0]))
        covering = [(mount, fs) for mount, fs in mounts if under(path, mount)]
        nearest = max(covering, key=lambda row: len(row[0].parts))
        require(nearest[1] == "ext4", "服务器隔离目标需要 ext4")
        return nearest[0], [mount for mount, _ in mounts if under(mount, path)]
    require(os.name == "nt", "隔离只支持 Windows 本地盘或服务器 ext4")
    return path.anchor, []


def no_registered_wsl(path):
    if os.name != "nt":
        return
    import winreg

    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Microsoft\Windows\CurrentVersion\Lxss")
    except FileNotFoundError:
        return
    with root:
        for index in range(winreg.QueryInfoKey(root)[0]):
            name = winreg.EnumKey(root, index)
            if re.fullmatch(r"\{[0-9a-fA-F-]{36}\}", name):
                with winreg.OpenKey(root, name) as entry:
                    location, _ = winreg.QueryValueEx(entry, "BasePath")
                registered = Path(os.path.expandvars(location).removeprefix("\\\\?\\"))
                if registered.is_absolute():
                    require(not under(registered.resolve(), path), "候选包含已注册 WSL 环境")


def no_worktree(path, args):
    home = Path.home()
    if home.name in ALIASES and os.name == "posix":
        repo = home / "src/sirui-quant-research"
    else:
        repo = json.loads(read_bytes(args.refs))["repo"]
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "worktree",
                             "list", "--porcelain", "-z"], capture_output=True, timeout=15, check=True)
    for record in result.stdout.decode("utf-8").split("\0"):
        if record.startswith("worktree "):
            registered = Path(record.removeprefix("worktree ")).resolve()
            require(not under(registered, path) and not under(path, registered),
                    "已登记的 Git worktree 使用所属仓库的移除入口")


def content_identity(root):
    """按相对路径绑定整个隔离件，移动根目录后仍可核对。"""
    digest = hashlib.sha256()
    device = root.lstat().st_dev
    pending = [root]
    count = size = 0
    while pending:
        path = pending.pop()
        info = path.lstat()
        require(not is_link(info) and info.st_dev == device, f"隔离件含链接或跨设备条目 {path}")
        if os.name == "posix":
            require(info.st_uid == os.getuid(), f"隔离件属主不一致 {path}")
        name = path.relative_to(root).as_posix()
        if stat.S_ISDIR(info.st_mode):
            digest.update(encoded([name, "directory"]))
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                    f"隔离件须为单链接普通文件 {path}")
            with path.open("rb") as handle:
                require(os.path.samestat(info, os.fstat(handle.fileno())), "读取前隔离件身份发生变化")
                value = hashlib.file_digest(handle, "sha256").hexdigest()
            latest = path.lstat()
            require(os.path.samestat(info, latest) and info.st_size == latest.st_size
                    and info.st_mtime_ns == latest.st_mtime_ns, "读取期间隔离件发生变化")
            digest.update(encoded([name, "file", info.st_size, value]))
            count += 1
            size += info.st_size
    return {"sha256": digest.hexdigest(), "files": count, "bytes": size}


def review_quarantine(args):
    """复核内容和两处引用，实际调用结果及保留源由操作者验收。"""
    path = real_path(args.manifest)
    record = json.loads(read_bytes(path))
    require(record.get("content") and record.get("review_event"), "旧隔离记录须独立复核保留源与内容")
    payload = real_path(Path(record["quarantined"]))
    require(payload == path.parent / "payload" and not mount_path(payload)[1], "隔离位置或挂载不符")
    source = Path(record["source"])
    require(not os.path.lexists(source), "原路径已被重新占用")
    info = payload.lstat()
    require(str(info.st_dev) == record["device"] and str(info.st_ino) == record["inode"]
            and content_identity(payload) == record["content"], "隔离件内容或身份已改变")
    for candidate in (source, payload):
        require_clear(argparse.Namespace(path=candidate, prefix=None, bucket=None, refs=args.refs))
    return {"manifest": str(path), "review_event": record["review_event"],
            "content": record["content"], "references_clear": True}


def quarantine(args):
    require(args.u_class in ("U0", "U1", "U2"), "U3 需要迁移消费者与单独审批")
    require(args.review_event.strip(), "隔离须指定可验证的复核事件")
    source = real_path(args.path)
    source_root = real_path(args.source_root)
    require(source.parent == source_root, "候选须是已核对源目录的单个直接子项")
    source_stat = source.lstat()
    require(stat.S_ISREG(source_stat.st_mode) or stat.S_ISDIR(source_stat.st_mode),
            "仅隔离普通文件或目录")
    if os.name == "posix":
        require(source_stat.st_uid == os.getuid(), "隔离目标须归当前账户")
    require(args.quarantine_root is not None or source_root.name == "active",
            "存量路径须指定已登记的同盘隔离根")
    requested = args.quarantine_root or source_root.parent / "_quarantine"
    require(requested.name == "_quarantine", "隔离根须命名为 _quarantine")
    quarantine_root = real_path(requested.parent) / requested.name
    require(not under(quarantine_root, source), "隔离根不能在候选内")
    parent = real_path(quarantine_root if os.path.lexists(quarantine_root) else quarantine_root.parent)
    source_mount, nested = mount_path(source)
    target_mount, _ = mount_path(parent)
    require(not nested and source_mount == target_mount
            and source_stat.st_dev == parent.stat().st_dev, "拒绝跨文件系统或包含子挂载的隔离")
    no_worktree(source, args)
    no_registered_wsl(source)
    content = content_identity(source)
    require_clear(args)
    require(os.path.samestat(source.lstat(), source_stat), "源身份在检查期间发生变化")

    quarantine_root.mkdir(exist_ok=True)
    root = real_path(quarantine_root)
    isolated_at = now()
    day = root / isolated_at.date().isoformat()
    day.mkdir(exist_ok=True)
    day = real_path(day)
    day_mount, _ = mount_path(day)
    require(day_mount == source_mount and day.stat().st_dev == source_stat.st_dev,
            "隔离日期目录跨文件系统")
    slot = day / sha256(os.fsencode(source))[:20]
    slot.mkdir(exist_ok=True)
    slot = real_path(slot)
    require(slot.stat().st_dev == source_stat.st_dev, "隔离登记目录跨文件系统")
    destination = slot / "payload"
    # 使用 argv 以便按当前 shell 转义；恢复前仍需核对原位空闲。
    restore = [
        sys.executable, "-c",
        "import os,sys; a,b,dev,ino=sys.argv[1:]; s=os.lstat(a); "
        "sys.exit('restore identity or destination changed') if "
        "(str(s.st_dev),str(s.st_ino)) != (dev,ino) or os.path.lexists(b) else os.rename(a,b)",
        str(destination), str(source), str(source_stat.st_dev), str(source_stat.st_ino),
    ]
    manifest = {
        "source": str(source), "quarantined": str(destination), "classification": args.u_class,
        "device": str(source_stat.st_dev), "inode": str(source_stat.st_ino),
        "isolated_at": isolated_at.isoformat(),
        "review_event": args.review_event.strip(), "content": content, "restore_argv": restore,
    }
    # 先落可恢复凭证。若 rename 失败，凭证与实际源/目标状态共同定位断点。
    path = slot / "manifest.json"
    if os.path.lexists(path):
        previous = json.loads(read_bytes(real_path(path)))
        identity = ("source", "quarantined", "classification", "device", "inode", "content", "review_event")
        require(all(previous.get(key) == manifest[key] for key in identity)
                and not os.path.lexists(destination), "已有隔离记录，须先核对源与目标")
    atomic_write(path, encoded(manifest))
    require(os.path.samestat(source.lstat(), source_stat) and not os.path.lexists(destination),
            "移动前路径身份发生变化")
    try:
        source.rename(destination)
    except OSError as error:
        if error.errno == errno.EXDEV:
            raise ValueError("拒绝跨文件系统移动") from None
        raise
    isolated = destination.lstat()
    require(not os.path.lexists(source) and (isolated.st_dev, isolated.st_ino)
            == (source_stat.st_dev, source_stat.st_ino), "隔离后的身份或原位状态不符")
    require(content_identity(destination) == content, "隔离期间内容改变，保留现场核查")
    return {"manifest": str(path), **manifest}




@contextmanager
def control_lock(root):
    root = real_path(root)
    require(root.is_dir(), "控制目录必须是已登记的目录")
    lock = root / ".storage-lifecycle.lock"
    if os.path.lexists(lock):
        require(stat.S_ISREG(real_path(lock).stat().st_mode), "控制锁必须是普通文件")
    with lock.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root


def receipt_path(control, bucket, prefix):
    identity = sha256(encoded([bucket, prefix]))
    return control / "_tombstones" / identity / "tombstone.json"


def check_control_budget(root, extra):
    total = extra
    directories = [root]
    while directories:
        for child in directories.pop().iterdir():
            info = child.lstat()
            require(not is_link(info) and info.st_dev == root.stat().st_dev,
                    "控制目录出现链接或跨文件系统条目")
            if stat.S_ISDIR(info.st_mode):
                directories.append(child)
            else:
                require(stat.S_ISREG(info.st_mode), "控制目录出现非普通文件")
                total += info.st_size
                require(total <= LIMIT, "本地控制日志总量超出 50 MiB")
    require(total <= LIMIT, "本地控制日志总量超出 50 MiB")


def server_control(args):
    require(sys.platform == "linux" and Path.home() == Path("/home") / args.bucket
            and os.getuid() == SERVER_UIDS[args.bucket],
            "S3 正式批删须在目标账户的服务器上执行")
    expected = real_path(Path.home() / ".local/state/sirui/runs")
    require(real_path(args.control_dir) == expected, "须使用本账户 runs 控制目录")
    mount_path(expected)
    return expected


def load_receipt(path, args):
    if not os.path.lexists(path):
        for parent in (path.parent, path.parent.parent):
            if os.path.lexists(parent):
                real_path(parent)
        return None
    value = json.loads(read_bytes(real_path(path)))
    require(value["schema_version"] == 1 and value["bucket"] == args.bucket
            and value["prefix"] == args.prefix and value["state"] in (
                "prepared", "payload_deleted", "completed"
            ), "退役凭证身份无效")
    require(all(re.fullmatch(r"[0-9a-f]{64}", value[n]) for n in ("ledger_sha256", "keys_sha256"))
            and integer(value["deleted_objects"]) and value["deleted_objects"] <= MAX_PAYLOAD_KEYS
            and integer(value["deleted_bytes"]) and integer(value["deleted_sidecar_bytes"]),
            "退役凭证内容无效")
    return value


def read_partition(s3, args):
    raw = s3.get(args.prefix + LEDGER)
    require(raw is not None, "缺少已封存账本")
    value = validate_ledger(json.loads(raw), args.bucket, args.prefix)
    key_file = s3.get(args.prefix + KEYS)
    require(key_file is not None and len(key_file) == value["keys_bytes"]
            and sha256(key_file) == value["keys_sha256"], "键清单与账本身份不符")
    with gzip.GzipFile(fileobj=io.BytesIO(key_file)) as compressed:
        data = compressed.read(MAX_CONTROL + 1)
    require(len(data) <= MAX_CONTROL, "解压后的键清单超出控制数据上限")
    rows = key_rows(data, args.prefix)
    require(totals(rows) == {field: value[field] for field in totals(rows)}, "键清单统计与账本不符")
    return raw, value, rows


def verify_membership(s3, prefix, expected):
    keys, children, complete = s3.list_level(prefix)
    require(complete and not children and len(keys) == len(set(keys)) and set(keys) == set(expected),
            "分区仍有未登记对象或子前缀，或分区列举未完成")


def verify_consumer_release(args, ledger, ledger_digest):
    if not ledger["consumers"]:
        return None
    require(args.consumer_release is not None, "账本仍登记消费者，缺少结项凭证")
    release_path = real_path(args.consumer_release)
    raw = read_bytes(release_path)
    release = json.loads(raw)
    evidence = release["evidence"]
    hashes = release.get("evidence_sha256")
    require(release["ledger_sha256"] == ledger_digest and isinstance(evidence, dict)
            and set(evidence) == set(ledger["consumers"])
            and isinstance(hashes, dict) and set(hashes) == set(evidence)
            and all(isinstance(item, str) and item.strip() for item in evidence.values()),
            "消费者结项凭证须绑定原账本并逐一列出证据路径和 SHA-256")
    for consumer, item in evidence.items():
        path = real_path(release_path.parent / item)
        require(path.is_file() and not path.samefile(release_path), "结项证据须是独立文件")
        data = read_bytes(path)
        require(data.strip() and sha256(data) == hashes[consumer], "结项证据为空或与登记内容不符")
    return sha256(raw)


def delete_partition(s3, args, control):
    tier, owner = zone(args.prefix)
    require(tier in TTLS, "L2 结果不允许通过批删入口删除")
    if args.close_task is not None:
        require(tier == "L0" and args.close_task == owner, "提前清零仅限已结项的本任务 L0")
    path = receipt_path(control, args.bucket, args.prefix)
    existing = load_receipt(path, args)
    require(existing is None or args.u_class in (None, existing["classification"]),
            "重试须沿用原凭证定级")
    if existing is not None and existing["state"] == "completed":
        verify_membership(s3, args.prefix, [])
        return {"dry_run": not args.apply, "tombstone": str(path), **existing}

    s3.require_unversioned()
    if existing is None or existing["state"] == "prepared":
        raw, ledger, rows = read_partition(s3, args)
        ledger_digest = sha256(raw)
        release_digest = verify_consumer_release(args, ledger, ledger_digest)
        require(timestamp(ledger["expires_at"]) <= now() or args.close_task == owner,
                "账本尚未到期")
        receipt = {
            "schema_version": 1, "bucket": args.bucket, "prefix": args.prefix,
            "tier": tier, "owner_task": owner, "git_sha": ledger["git_sha"],
            "report_path": ledger["report_path"], "ledger_sha256": ledger_digest,
            "classification": args.u_class if existing is None else existing["classification"],
            "consumer_release_sha256": release_digest,
            "keys_sha256": ledger["keys_sha256"], "deleted_objects": ledger["objects"],
            "deleted_bytes": ledger["bytes"], "deleted_sidecar_bytes": len(raw) + ledger["keys_bytes"],
            "state": "prepared",
            "prepared_at": (existing or {}).get("prepared_at", now().isoformat()),
        }
        require(existing is None or existing == receipt, "恢复账本与准备凭证不一致")
        pending = verify_identity(s3, rows, resume=existing is not None)
        verify_membership(s3, args.prefix, [*pending, args.prefix + LEDGER, args.prefix + KEYS])
        sidecars = [args.prefix + LEDGER, args.prefix + KEYS]
    else:
        receipt, pending, sidecars = existing, [], []
        for name, digest_field in ((LEDGER, "ledger_sha256"), (KEYS, "keys_sha256")):
            key = args.prefix + name
            raw = s3.get(key)
            if raw is not None:
                require(sha256(raw) == receipt[digest_field], "恢复时侧车身份已改变")
                sidecars.append(key)
        verify_membership(s3, args.prefix, sidecars)

    require_clear(args)
    completed = {**receipt, "state": "completed", "completed_at": now().isoformat()}
    # 给最终凭证及原子替换时共存的上一版预留空间。
    check_control_budget(control, len(encoded(completed)) * 2)
    if not args.apply:
        return {"dry_run": True, "remaining_payload_objects": len(pending),
                "remaining_sidecars": len(sidecars), "prefix": args.prefix, "tier": tier}

    # 反查可能耗时较长，在冻结写入的维护窗口内再核对即将删除的键。
    if receipt["state"] == "prepared":
        require(verify_consumer_release(args, ledger, ledger_digest) == release_digest,
                "反查期间消费者凭证发生变化")
        require(verify_identity(s3, rows, resume=existing is not None) == pending,
                "反查期间分区载荷发生变化")
    for key in sidecars:
        digest = receipt["ledger_sha256" if key == args.prefix + LEDGER else "keys_sha256"]
        data = s3.get(key)
        require(data is not None and sha256(data) == digest, "反查期间侧车内容改变")
    verify_membership(s3, args.prefix, [*pending, *sidecars])

    path.parent.parent.mkdir(exist_ok=True)
    path.parent.mkdir(exist_ok=True)
    real_path(path.parent)
    if existing is None:
        atomic_write(path, encoded(receipt))
    if receipt["state"] == "prepared":
        for start in range(0, len(pending), 1000):
            s3.delete_objects(pending[start:start + 1000])
        verify_membership(s3, args.prefix, sidecars)
        atomic_write(path, encoded({**receipt, "state": "payload_deleted"}))
    if sidecars:
        s3.delete_objects(sidecars)
    verify_membership(s3, args.prefix, [])
    completed["completed_at"] = now().isoformat()
    atomic_write(path, encoded(completed))
    return {"dry_run": False, "tombstone": str(path), **completed}


def batch_delete(args):
    tier, _ = zone(args.prefix)
    require(tier in TTLS, "L2 结果不允许通过批删入口删除")
    require(args.u_class != "U3", "U3 需要迁移消费者与单独审批")
    require(not args.apply or args.u_class is not None, "正式批删需要明确给出 U0–U2 定级")
    control = server_control(args) if args.apply else real_path(args.control_dir)
    s3 = NativeS3(args.bucket)
    if args.apply:
        with control_lock(control):
            return delete_partition(s3, args, control)
    return delete_partition(s3, args, control)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)

    def bucket(command, *, required=True):
        command.add_argument("--bucket", choices=ALIASES, required=required)

    write = commands.add_parser("write-ledger", help="按对象写入回执生成封存账本")
    bucket(write)
    write.add_argument("--prefix", required=True)
    write.add_argument("--owner-task", required=True)
    write.add_argument("--git-sha", required=True)
    write.add_argument("--report-path", required=True)
    write.add_argument("--consumer", action="append", default=[])
    write.add_argument("--created-at", required=True, help="分区首个写入的带时区时间")
    write.add_argument("--expires-at", help="带时区的首次复核时间，L0 默认 72 小时、L1 默认 14 天，可提前")
    write.add_argument("--receipts", type=Path, required=True, help="逐行 JSON，包含 key、bytes、etag")
    destination = write.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", type=Path, help="输出到独占的新目录")
    destination.add_argument("--publish", action="store_true", help="经原生 API 提交两个侧车")
    write.add_argument("--control-dir", type=Path)

    audit = commands.add_parser("ledger-audit", help="核对账户摘要和指定分区账本")
    bucket(audit)
    audit.add_argument("--prefix", action="append", default=[])
    audit.add_argument("--discover", action="append", default=[], help="仅列举指定父前缀的直接子分区")
    audit.add_argument("--ext4-free-bytes", type=int, help="本账户的 quota 余量")

    refs = commands.add_parser("check-refs", help="核对进程和锁、正式软链、JSON 注册表及主仓")
    refs.add_argument("--refs", type=Path, help="补充引用来源的 JSON 配置")
    bucket(refs, required=False)
    target = refs.add_mutually_exclusive_group(required=True)
    target.add_argument("--prefix")
    target.add_argument("--path", type=Path)

    isolate = commands.add_parser("quarantine", help="按具体复核事件隔离一个可回滚候选")
    isolate.add_argument("--refs", type=Path)
    isolate.add_argument("--path", type=Path, required=True)
    isolate.add_argument("--source-root", "--active-root", type=Path, required=True)
    isolate.add_argument("--quarantine-root", type=Path)
    isolate.add_argument("--review-event", required=True, help="用于验证依赖的实际调用或恢复演练")
    isolate.add_argument("--u-class", choices=("U0", "U1", "U2", "U3"), required=True)
    isolate.set_defaults(prefix=None, bucket=None)

    review = commands.add_parser("review-quarantine", help="只读核验隔离件内容、原位置和两处引用")
    review.add_argument("--manifest", type=Path, required=True)
    review.add_argument("--refs", type=Path)

    delete = commands.add_parser("batch-delete-s3", help="按封存键清单预演或执行 L0/L1 退役")
    bucket(delete)
    delete.add_argument("--prefix", required=True)
    delete.add_argument("--control-dir", type=Path, required=True)
    delete.add_argument("--refs", type=Path)
    delete.add_argument("--close-task", help="任务验收时提前清零本任务 L0")
    delete.add_argument("--u-class", choices=("U0", "U1", "U2", "U3"), help="执行时必填定级")
    delete.add_argument("--consumer-release", type=Path, help="绑定原账本的消费者结项凭证")
    mode = delete.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="默认，仅校验并展示计划")
    mode.add_argument("--apply", action="store_true", help="执行已获授权的删除")
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    if args.command == "write-ledger" and args.publish and args.control_dir is None:
        cli.error("--publish 需要 --control-dir")
    commands = {
        "write-ledger": write_ledger, "ledger-audit": ledger_audit, "check-refs": reference_check,
        "quarantine": quarantine, "review-quarantine": review_quarantine, "batch-delete-s3": batch_delete,
    }
    try:
        report = commands[args.command](args)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, EOFError,
            http.client.HTTPException, subprocess.SubprocessError, ET.ParseError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True))
    return 1 if args.command == "check-refs" and not report["clear"] else 0


if __name__ == "__main__":
    sys.exit(main())
