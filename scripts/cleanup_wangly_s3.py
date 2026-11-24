"""按任务前缀盘点 wangly 对象，并执行显式核验过的删除清单。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleanup_calibration_storage import digest, no_references

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.artifact_io import ObjectPublication, write_json

BUCKET = "wangly"
MOUNT = "/home/wangly/hdd-store/"
PROTECTED = (
    ".venvs/", "outputs/sirui/formal-results/", "outputs/sirui/cleanup-archives/",
    "outputs/sirui/code-archives/", "outputs/sirui/environment/",
    "outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/",
    "outputs/sirui/published/szse-model328-factor-bank/model328-preparation-20261012T0328Z/",
    "outputs/sirui/published/grouped-kernel-parameter-table/",
    "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/",
    "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z/calibration/",
    "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration/",
    "outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/",
)


def utc():
    return datetime.now(timezone.utc).isoformat()


def emit(stage, **values):
    print(json.dumps({"stage": stage, "utc": utc(), **values}, ensure_ascii=False), flush=True)


def object_key(key):
    if not isinstance(key, str) or not key or key.startswith("/"):
        raise ValueError("对象键必须是非空相对路径")
    if any(part in ("", ".", "..") for part in key.rstrip("/").split("/")):
        raise ValueError("对象键包含无效路径段")
    if "\\" in key or "\x00" in key:
        raise ValueError("对象键包含无效字符")
    return key


def task_prefix(prefix):
    object_key(prefix)
    if not prefix.endswith("/") or len(PurePosixPath(prefix).parts) < 3:
        raise ValueError("平面盘点必须限定具体任务前缀")
    if not prefix.startswith(("outputs/sirui/", "scratch/sirui/", "home/wangly/")):
        raise ValueError("任务前缀不在 wangly 研究命名空间内")
    return prefix


class StorageError(RuntimeError):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(f"对象请求失败：HTTP {status}，{code}")


class Objects:
    def __init__(self, *, timeout=30):
        alias = json.loads((Path.home() / ".mc/config.json").read_text(encoding="utf-8"))["aliases"]["sirui-wangly"]
        self.endpoint = alias["url"].rstrip("/")
        parsed = urllib.parse.urlsplit(self.endpoint)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password or parsed.path:
            raise ValueError("对象别名需要没有用户信息或路径的 HTTP 端点")
        self.access, self.secret, self.timeout = alias["accessKey"], alias["secretKey"], timeout

    def request(self, method, path, *, params=None, headers=None, data=None):
        now = datetime.now(timezone.utc)
        stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        uri = urllib.parse.quote(path, safe="/~")
        query = urllib.parse.urlencode(sorted((params or {}).items()), quote_via=urllib.parse.quote)
        payload = hashlib.sha256(data or b"").hexdigest()
        signed = {"host": urllib.parse.urlsplit(self.endpoint).netloc,
                  "x-amz-content-sha256": payload, "x-amz-date": stamp,
                  **{k.lower(): str(v).strip() for k, v in (headers or {}).items()}}
        names = ";".join(sorted(signed))
        canonical_headers = "".join(f"{key}:{signed[key]}\n" for key in sorted(signed))
        canonical = "\n".join((method, uri, query, canonical_headers, names, payload))
        scope = day + "/us-east-1/s3/aws4_request"
        string = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()))
        key = ("AWS4" + self.secret).encode()
        for part in (day, "us-east-1", "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(key, string.encode(), hashlib.sha256).hexdigest()
        signed["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.access}/{scope}, "
                                    f"SignedHeaders={names}, Signature={signature}")
        request = urllib.request.Request(self.endpoint + uri + ("?" + query if query else ""),
                                         method=method, headers=signed, data=data)
        try:
            return urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            raw = error.read(65536)
            try:
                code = ET.fromstring(raw).findtext("Code")
            except (ET.ParseError, ValueError):
                try:
                    code = json.loads(raw).get("Code", "HTTPError")
                except ValueError:
                    code = "HTTPError"
            raise StorageError(error.code, code) from None
        except (OSError, TimeoutError, urllib.error.URLError) as error:
            raise StorageError(0, type(error).__name__) from None

    def account(self):
        with self.request("GET", "/minio/admin/v3/accountinfo", params={"prefix-usage": "true"}) as response:
            value = json.load(response)
        return next(row for row in value.get("Buckets", value.get("buckets", []))
                    if row.get("name", row.get("Name")) == BUCKET)

    def page(self, prefix, *, token=None, delimiter=None, limit=1000, start_after=None):
        if prefix:
            object_key(prefix)
        if not 1 <= limit <= 1000:
            raise ValueError("对象分页大小必须在 1 至 1000 内")
        params = {"list-type": "2", "prefix": prefix, "max-keys": str(limit)}
        if start_after is not None:
            if not prefix or token is not None:
                raise ValueError("显式键范围需要非空前缀，不能与延续令牌混用")
            object_key(start_after)
            if not start_after.startswith(prefix):
                raise ValueError("键范围锚点越出请求前缀")
            params["start-after"] = start_after
        if token:
            params["continuation-token"] = token
        if delimiter:
            params["delimiter"] = delimiter
        try:
            with self.request("GET", "/" + BUCKET, params=params) as response:
                root = ET.fromstring(response.read())
        except (OSError, TimeoutError) as error:
            raise StorageError(0, type(error).__name__) from None
        rows = [dict(key=e.findtext("{*}Key"), bytes=int(e.findtext("{*}Size")),
                     etag=e.findtext("{*}ETag"), modified=e.findtext("{*}LastModified"))
                for e in root.findall("{*}Contents")]
        if any(not row["key"].startswith(prefix) for row in rows):
            raise ValueError("分页结果越出请求前缀")
        complete = root.findtext("{*}IsTruncated") == "false"
        token = root.findtext("{*}NextContinuationToken")
        if not complete and not token:
            raise ValueError("不完整分页缺少续查令牌")
        children = [e.findtext("{*}Prefix") for e in root.findall("{*}CommonPrefixes")]
        result = dict(rows=rows, children=children, complete=complete, next_token=token)
        if start_after is not None:
            if any(not key.startswith(prefix) or key <= start_after
                   for key in [row["key"] for row in rows] + children):
                raise ValueError("键范围响应越界或没有超过锚点")
            result["start_after"] = start_after
        return result

    def head(self, key):
        object_key(key)
        with self.request("HEAD", "/" + BUCKET + "/" + key) as response:
            h = response.headers
            return dict(key=key, bytes=int(h["Content-Length"]), etag=h["ETag"],
                        modified=h.get("Last-Modified"), uid=h.get("x-amz-meta-uid"),
                        mode=h.get("x-amz-meta-mode"))

    def absent(self, key):
        try:
            self.head(key)
        except StorageError as error:
            if error.status == 404:
                return True
            raise
        return False

    def hash(self, identity):
        if self.head(identity["key"]) != identity:
            raise ValueError("哈希前对象身份改变")
        h, size = hashlib.sha256(), 0
        with self.request("GET", "/" + BUCKET + "/" + identity["key"],
                          headers={"If-Match": identity["etag"]}) as response:
            for block in iter(lambda: response.read(1024 * 1024), b""):
                size += len(block)
                if size > identity["bytes"]:
                    raise ValueError("对象超过已核对大小")
                h.update(block)
        if size != identity["bytes"] or self.head(identity["key"]) != identity:
            raise ValueError("完整回读期间对象身份或大小改变")
        return h.hexdigest()

    def delete(self, identity):
        if self.head(identity["key"]) != identity:
            raise ValueError("删除前对象身份改变")
        with self.request("DELETE", "/" + BUCKET + "/" + identity["key"],
                          headers={"If-Match": identity["etag"]}) as response:
            response.read()
        if not self.absent(identity["key"]):
            raise ValueError("删除后对象仍存在")


def inventory(objects, prefix, out, *, max_pages=1000, seconds=3600, page_size=1000):
    task_prefix(prefix)
    if not 1 <= page_size <= 1000:
        raise ValueError("对象分页大小必须在 1 至 1000 内")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    progress = out / "progress.json"
    state = json.loads(progress.read_text(encoding="utf-8")) if progress.exists() else dict(
        prefix=prefix, pages=0, objects=0, logical_bytes=0, next_token=None, last_key=None, complete=False)
    if state["prefix"] != prefix:
        raise ValueError("续查目录属于其他前缀")
    started = time.monotonic()
    count = 0
    while not state["complete"] and count < max_pages and time.monotonic() - started < seconds:
        page_path = out / f"page-{state['pages'] + 1:05d}.json"
        try:
            if page_path.exists():
                page = json.loads(page_path.read_text(encoding="utf-8"))
            else:
                page = objects.page(prefix, token=state["next_token"], limit=page_size)
                page.update(prefix=prefix, request_token=state["next_token"], request_page_size=page_size)
                write_json(page_path, page)
            if page["prefix"] != prefix or page["request_token"] != state["next_token"]:
                raise ValueError("分页续查身份不同")
            last = state["last_key"]
            for row in page["rows"]:
                if not row["key"].startswith(prefix) or (last is not None and row["key"] <= last):
                    raise ValueError("分页键越界、重复或顺序错误")
                last = row["key"]
            if not page["complete"] and (not page["next_token"] or page["next_token"] == state["next_token"]):
                raise ValueError("分页没有前进")
            state.update(pages=state["pages"] + 1, objects=state["objects"] + len(page["rows"]),
                         logical_bytes=state["logical_bytes"] + sum(row["bytes"] for row in page["rows"]),
                         last_key=last, next_token=page["next_token"], complete=page["complete"], error=None,
                         updated_utc=utc())
            write_json(progress, state)
            count += 1
            emit("inventory_page", **state)
        except (StorageError, ValueError, OSError) as error:
            state.update(error=str(error), updated_utc=utc())
            write_json(progress, state)
            emit("inventory_incomplete", **state)
            break
    return summarize_inventory(state, out)


def summarize_inventory(state, out):
    groups, extensions, largest = defaultdict(int), defaultdict(int), []
    for index in range(1, state["pages"] + 1):
        for row in json.loads((out / f"page-{index:05d}.json").read_text(encoding="utf-8"))["rows"]:
            relative = row["key"][len(state["prefix"]):]
            groups["/".join(relative.split("/")[:3])] += row["bytes"]
            extensions[PurePosixPath(row["key"]).suffix or "(none)"] += row["bytes"]
            largest.append(row)
        largest = sorted(largest, key=lambda row: row["bytes"], reverse=True)[:30]
    summary = dict(state, groups=dict(sorted(groups.items(), key=lambda item: -item[1])),
                   extensions=dict(extensions), largest=largest)
    write_json(out / "summary.json", summary)
    return summary


def mc_inventory(objects, prefix, out, *, max_pages=1000, seconds=3600, page_size=1000, runner=None,
                 publication=None):
    """使用原生客户端复查单个已登记任务段；失败结果不进入完整清单。"""
    task_prefix(prefix)
    if max_pages < 1 or not 1 <= page_size <= 1000 or seconds <= 0:
        raise ValueError("原生列表预算必须为正")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    progress, page_path = out / "progress.json", out / "page-00001.json"
    state = json.loads(progress.read_text(encoding="utf-8")) if progress.exists() else dict(
        prefix=prefix, collector="mc", pages=0, objects=0, logical_bytes=0, complete=False, attempts=0)
    if state["prefix"] != prefix or state.get("collector") != "mc":
        raise ValueError("原生列表断点的身份或模式不符")
    if state["complete"]:
        return summarize_inventory(state, out)
    state["attempts"] += 1
    try:
        if page_path.exists():
            page = json.loads(page_path.read_text(encoding="utf-8"))
            if page.get("prefix") != prefix or page.get("collector") != "mc" or not page.get("complete"):
                raise ValueError("原生列表已保存页的身份不符")
            rows = page["rows"]
        else:
            publication = publication or ObjectPublication(os.path.abspath(MOUNT), "sirui-wangly/" + BUCKET)
            if (os.path.abspath(publication.mount_root) != os.path.abspath(MOUNT)
                    or publication.prefix.rsplit('/', 1)[-1] != BUCKET):
                raise ValueError("原生列表账户与对象读取账户不同")
            argv = [publication.executable, "ls", "--json", "--recursive", publication.target(MOUNT + prefix) + "/"]
            result = (runner or subprocess.run)(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=min(seconds, getattr(objects, "timeout", seconds)))
            if result.returncode or len(result.stdout) > 64 * 1024**2:
                raise ValueError("原生列表退出失败或超过元数据体积预算")
            rows, absent_folders = [], 0
            for line in result.stdout.splitlines():
                entry = json.loads(line)
                if entry.get("status") != "success" or entry.get("type") not in ("file", "folder"):
                    raise ValueError("原生列表含失败或未知条目")
                relative = entry.get("key")
                if not isinstance(relative, str) or (relative.startswith("/") and relative != "/"):
                    raise ValueError("原生列表相对对象键不符")
                key = object_key(prefix if relative == "/" else prefix + relative)
                url_path = urllib.parse.unquote(urllib.parse.urlsplit(entry.get("url", "")).path)
                if url_path != "/" + BUCKET + "/" + prefix or not key.startswith(prefix):
                    raise ValueError("原生列表越出请求前缀")
                if entry["type"] == "folder":
                    try:
                        identity = objects.head(key)
                    except StorageError as error:
                        if error.status != 404:
                            raise
                        absent_folders += 1
                        continue
                    row = {name: identity[name] for name in ("key", "bytes", "etag", "modified")}
                    row["modified"] = parsedate_to_datetime(row["modified"]).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                else:
                    size, etag = entry.get("size"), entry.get("etag")
                    if type(size) is not int or size < 0 or not isinstance(etag, str) or not etag.strip('"'):
                        raise ValueError("原生列表缺少对象大小或 ETag")
                    modified = datetime.fromisoformat(entry["lastModified"])
                    if modified.tzinfo is None:
                        raise ValueError("原生列表时间缺少时区")
                    row = dict(key=key, bytes=size, etag='"' + etag.strip('"') + '"',
                        modified=modified.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
                rows.append(row)
            rows.sort(key=lambda row: row["key"])
            page = dict(prefix=prefix, collector="mc", complete=True, rows=rows, children=[],
                        next_token=None, source_sha256=hashlib.sha256(result.stdout).hexdigest(),
                        absent_or_virtual_folders=absent_folders, argv=argv)
        keys = [row["key"] for row in rows]
        if len(rows) > max_pages * page_size or len(keys) != len(set(keys)):
            raise ValueError("原生列表对象重复或超过对象数预算")
        if any(not key.startswith(prefix) for key in keys):
            raise ValueError("原生列表页越界")
        write_json(page_path, page)
        state.update(pages=1, objects=len(rows), logical_bytes=sum(row["bytes"] for row in rows),
                     complete=True, error=None, error_kind=None, updated_utc=utc())
    except (OSError, ValueError, KeyError, TypeError, StorageError, subprocess.TimeoutExpired) as error:
        kind = type(error).__name__
        state.update(complete=False, error="原生列表未完成：" + kind, error_kind=kind, updated_utc=utc())
    write_json(progress, state)
    emit("inventory_native", prefix=prefix, complete=state["complete"], objects=state["objects"],
         logical_bytes=state["logical_bytes"], error=state.get("error"))
    return summarize_inventory(state, out)


def _queued_tree_page(objects, prefix, current, state, page_size, executor, prefetched):
    object_key(current)
    if not current.startswith(prefix) or not current.endswith("/"):
        raise ValueError("逐层请求目录越出任务前缀")
    token = state["next_token"]
    if executor is None:
        return objects.page(current, token=token, delimiter="/", limit=page_size)
    # 只提前发出请求；页验证与状态提交仍按原目录队列依次进行。
    request = prefetched.pop((current, token), None)
    if request is None:
        request = executor.submit(objects.page, current, token=token, delimiter="/", limit=page_size)
    for candidate in state["pending"][1:]:
        if len(prefetched) >= 3:
            break
        object_key(candidate)
        if not candidate.startswith(prefix) or not candidate.endswith("/"):
            raise ValueError("逐层预读目录越出任务前缀")
        candidate_token = state["resumes"].get(candidate, {}).get("next_token")
        identity = (candidate, candidate_token)
        if identity not in prefetched:
            prefetched[identity] = executor.submit(objects.page, candidate, token=candidate_token,
                                                   delimiter="/", limit=page_size)
    return request.result()


def tree_inventory(objects, prefix, out, *, max_pages=1000, seconds=3600, page_size=1000,
                   page_executor=None):
    """逐层保存目录与页；可借用调用方管理的共享线程池预读三个后续目录。"""
    task_prefix(prefix)
    if not 1 <= page_size <= 1000:
        raise ValueError("对象分页大小必须在 1 至 1000 内")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    progress = out / "progress.json"
    state = json.loads(progress.read_text(encoding="utf-8")) if progress.exists() else dict(
        prefix=prefix, traversal="delimiter", pages=0, objects=0, logical_bytes=0,
        pending=[prefix], discovered=[prefix], next_token=None, last_key=None,
        directories_complete=0, complete=False)
    if state["prefix"] != prefix or state.get("traversal") != "delimiter":
        raise ValueError("逐层续查目录的身份或模式不符")
    state.setdefault("blocked", [])
    state.setdefault("resumes", {})
    state.setdefault("request_failures", {})
    for blocked in state["blocked"]:
        if blocked["prefix"] in state["pending"] or blocked["prefix"] in state["resumes"]:
            raise ValueError("超时目录重复出现在待查队列中")
        state["pending"].append(blocked["prefix"])
        state["resumes"][blocked["prefix"]] = blocked
    state["blocked"] = []
    started = time.monotonic()
    count = 0
    prefetched = {}
    while state["pending"] and count < max_pages and time.monotonic() - started < seconds:
        current = state["pending"][0]
        if current in state["resumes"]:
            resumed = state["resumes"].pop(current)
            state.update(next_token=resumed["next_token"], last_key=resumed["last_key"])
        page_path = out / f"page-{state['pages'] + 1:05d}.json"
        try:
            if page_path.exists():
                page = json.loads(page_path.read_text(encoding="utf-8"))
            else:
                page = _queued_tree_page(objects, prefix, current, state, page_size,
                                         page_executor, prefetched)
                page.update(prefix=current, request_token=state["next_token"], request_page_size=page_size)
                write_json(page_path, page)
            if page["prefix"] != current or page["request_token"] != state["next_token"]:
                raise ValueError("逐层分页续查身份不同")
            last = state["last_key"]
            for row in page["rows"]:
                key = object_key(row["key"])
                if not key.startswith(current) or "/" in key[len(current):] or (last is not None and key <= last):
                    raise ValueError("逐层对象越界、重复或顺序错误")
                last = key
            children = page["children"]
            for child in children:
                object_key(child)
                if (not child.startswith(current) or child == current or not child.endswith("/")
                        or "/" in child[len(current):-1] or child in state["discovered"]):
                    raise ValueError("逐层子目录越界或重复")
            if len(children) != len(set(children)):
                raise ValueError("逐层子目录重复")
            if not page["complete"] and page["next_token"] == state["next_token"]:
                raise ValueError("逐层分页没有前进")
            pending = state["pending"] + children
            if page["complete"]:
                pending = pending[1:]
            state.update(pages=state["pages"] + 1, objects=state["objects"] + len(page["rows"]),
                         logical_bytes=state["logical_bytes"] + sum(row["bytes"] for row in page["rows"]),
                         pending=pending, discovered=state["discovered"] + children,
                         directories_complete=state["directories_complete"] + int(page["complete"]),
                         next_token=None if page["complete"] else page["next_token"],
                         last_key=None if page["complete"] else last,
                         complete=not pending and not state["blocked"],
                         error=None if not state["blocked"] else "仍有目录请求失败", updated_utc=utc())
            write_json(progress, state)
            count += 1
            emit("inventory_directory", prefix=prefix, current=current, pages=state["pages"],
                 objects=state["objects"], logical_bytes=state["logical_bytes"],
                 pending=len(pending), complete=state["complete"])
        except StorageError as error:
            if error.status != 0:
                state.update(error=str(error), updated_utc=utc())
                write_json(progress, state)
                emit("inventory_incomplete", prefix=prefix, current=current, error=str(error))
                break
            state["request_failures"][current] = state["request_failures"].get(current, 0) + 1
            state["blocked"].append(dict(prefix=current, next_token=state["next_token"],
                                         last_key=state["last_key"], error=str(error), failed_utc=utc()))
            state.update(pending=state["pending"][1:], next_token=None, last_key=None,
                         complete=False, error=str(error), updated_utc=utc())
            write_json(progress, state)
            emit("inventory_blocked_directory", prefix=prefix, current=current, error=str(error),
                 pending=len(state["pending"]), blocked=len(state["blocked"]))
        except ValueError as error:
            state.update(error=str(error), updated_utc=utc())
            write_json(progress, state)
            emit("inventory_incomplete", prefix=prefix, current=current, error=str(error))
            break
    for request in prefetched.values():
        request.cancel()
    return summarize_inventory(state, out)


def allowed_target(row, plan):
    key = object_key(row["target"]["key"])
    if key.endswith("/") or any(key.startswith(prefix) for prefix in (*PROTECTED, *plan.get("protected_prefixes", []))):
        raise ValueError("删除目标属于保护范围或目录标记")
    validate_target_identity(row, plan)


def validate_target_identity(row, plan):
    """共享路径、归属与用途校验；特殊保留策略须另行限定固定目标。"""
    key = object_key(row["target"]["key"])
    if key.endswith("/"):
        raise ValueError("删除目标是目录标记")
    prefixes = [task_prefix(prefix) for prefix in plan["allowed_prefixes"]]
    if not any(key.startswith(prefix) for prefix in prefixes):
        raise ValueError("删除目标越出显式任务范围")
    target = row["target"]
    if target.get("uid") != "1007" or not stat.S_ISREG(int(target.get("mode") or "0")):
        raise ValueError("目标没有 wangly 普通文件归属证明")
    if row.get("classification") not in ("duplicate", "obsolete") or not row.get("reason") or not row.get("proof"):
        raise ValueError("删除目标缺少用途评核依据")
    if row["classification"] == "duplicate":
        source = row.get("retained_source")
        if not source or source["key"] == key or source["bytes"] != target["bytes"]:
            raise ValueError("重复副本缺少不同键的等长保留来源")
        object_key(source["key"])
        if source.get("uid") != "1007" or not stat.S_ISREG(int(source.get("mode") or "0")):
            raise ValueError("保留来源没有 wangly 普通文件归属证明")


def apply(objects, plan_path, receipt_path, expected_sha256, *, reference_check=no_references,
          entry_validator=allowed_target, receipt_writer=write_json):
    plan_path, receipt_path = Path(plan_path), Path(receipt_path)
    if digest(plan_path) != expected_sha256:
        raise ValueError("删除清单 SHA-256 改变")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("schema") != "wangly-s3-cleanup-v1" or plan.get("bucket") != BUCKET:
        raise ValueError("删除清单的账户或版本不符")
    entries = plan["entries"]
    targets = {row["target"]["key"] for row in entries}
    if len(targets) != len(entries) or sum(row["target"]["bytes"] for row in entries) != plan["max_delete_bytes"]:
        raise ValueError("删除目标重复或字节预算不同")
    for row in entries:
        entry_validator(row, plan)
        if row.get("retained_source", {}).get("key") in targets:
            raise ValueError("保留来源也出现在删除集合中")
    account = objects.account()
    if account["details"].get("versioning") or account["details"].get("versioningSuspended"):
        raise ValueError("版本桶不能使用普通对象删除清单")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.exists() else dict(
        plan_sha256=expected_sha256, started_utc=utc(), removed=[], prepared=None, complete=False)
    if receipt["plan_sha256"] != expected_sha256:
        raise ValueError("删除回执属于其他清单")
    roots = [value for prefix in plan["allowed_prefixes"] for value in
             (MOUNT + prefix, "sirui-wangly/wangly/" + prefix)]
    reference_check(roots)
    removed = {row["key"] for row in receipt["removed"]}
    for row in entries:
        target = row["target"]
        if target["key"] in removed:
            if not objects.absent(target["key"]):
                raise ValueError("已删除目标重新出现")
            continue
        reference_check(roots)
        entry_validator(row, plan)
        prepared = receipt.get("prepared")
        if prepared and prepared["key"] == target["key"] and objects.absent(target["key"]):
            verified = prepared
        else:
            target_hash = objects.hash(target)
            if row.get("sha256") and target_hash != row["sha256"]:
                raise ValueError("目标内容与计划不同")
            if row["classification"] == "duplicate" and objects.hash(row["retained_source"]) != target_hash:
                raise ValueError("目标与保留来源完整内容不同")
            verified = dict(key=target["key"], bytes=target["bytes"], sha256=target_hash,
                            retained_source=row.get("retained_source"), reason=row["reason"], proof=row["proof"])
            receipt["prepared"] = verified
            receipt_writer(receipt_path, receipt)
            reference_check(roots)
            entry_validator(row, plan)
            if row.get("retained_source") and objects.head(row["retained_source"]["key"]) != row["retained_source"]:
                raise ValueError("删除前保留来源发生改变")
            objects.delete(target)
        receipt["removed"].append(verified)
        receipt["prepared"] = None
        receipt["removed_bytes"] = sum(item["bytes"] for item in receipt["removed"])
        receipt_writer(receipt_path, receipt)
        emit("deleted", key=target["key"], bytes=target["bytes"], removed_bytes=receipt["removed_bytes"])
    for row in entries:
        if not objects.absent(row["target"]["key"]):
            raise ValueError("最终检查发现目标仍存在")
        if row["classification"] == "duplicate":
            expected = next(item["sha256"] for item in receipt["removed"] if item["key"] == row["target"]["key"])
            if objects.hash(row["retained_source"]) != expected:
                raise ValueError("最终保留来源发生改变")
    receipt.update(complete=True, completed_utc=utc())
    receipt_writer(receipt_path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("account", "discover", "inventory", "batch", "apply"))
    parser.add_argument("--prefix", default="")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scopes", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--page-size", type=int, default=1000)
    parser.add_argument("--tree", action="store_true", help="在限定任务内逐层盘点，保留目录队列断点")
    parser.add_argument("--client", choices=("api", "mc"), default="api", help="原生客户端用于小任务段的完整复查")
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    if args.client == "mc" and (args.tree or args.mode not in ("inventory", "batch")):
        parser.error("原生客户端仅用于 inventory/batch，不能与逐层模式并用")
    objects = Objects(timeout=args.timeout)
    if args.mode == "account":
        value = dict(utc=utc(), bucket=objects.account())
        write_json(args.out, value)
        emit("account", **value)
    elif args.mode == "discover":
        pages, token = [], None
        for _ in range(args.max_pages):
            page = objects.page(args.prefix, token=token, delimiter="/", limit=args.page_size)
            pages.append(page)
            if page["complete"]:
                break
            if page["next_token"] == token:
                raise ValueError("浅层发现分页没有前进")
            token = page["next_token"]
        value = dict(prefix=args.prefix, pages=pages, complete=pages[-1]["complete"])
        write_json(args.out, value)
        emit("discovered", prefix=args.prefix, complete=value["complete"],
             children=[child for page in pages for child in page["children"]])
    elif args.mode == "inventory":
        scan = mc_inventory if args.client == "mc" else (tree_inventory if args.tree else inventory)
        scan(objects, args.prefix, args.out, max_pages=args.max_pages, seconds=args.seconds, page_size=args.page_size)
    elif args.mode == "batch":
        scopes = json.loads(args.scopes.read_text(encoding="utf-8"))
        if len(scopes) != len(set(scopes)):
            raise ValueError("批次前缀重复")
        for prefix in scopes:
            task_prefix(prefix)
        def scan(prefix):
            folder = args.out / hashlib.sha256(prefix.encode()).hexdigest()[:16]
            function = mc_inventory if args.client == "mc" else (tree_inventory if args.tree else inventory)
            return function(objects, prefix, folder, max_pages=args.max_pages, seconds=args.seconds, page_size=args.page_size)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(scan, scopes))
        write_json(args.out / "batch-summary.json", results)
        emit("batch_complete", complete=sum(row["complete"] for row in results), total=len(results))
    else:
        if os.getuid() != 1007:
            raise ValueError("删除只能在 wangly UID 1007 执行")
        apply(objects, args.plan, args.out, args.plan_sha256)


if __name__ == "__main__":
    main()
