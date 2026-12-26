"""中证 2000 单日成分和日度权重。实取连接只在按日缺件时初始化。"""

import json
import lzma
import os
import shutil
from collections.abc import Mapping
from datetime import UTC, date, datetime
from hashlib import sha1, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import _CHANGE, END, START, _digest

INDEX = "932000.INDX"
# 仓库既有开发期单日 index_weights_ex 响应的 Git blob 身份。
_EVENT_BLOBS = {
    "2024-08-07": "7a15d0e80804a7b85619b10283b0aaf286a5418b",
    "2024-08-12": "6651505878239ca6f8c97a82135b250935efe02e",
    "2024-08-26": "ea556ee9491758d2eb4d1e517c387f11eb4f4ab5",
    "2024-09-11": "7cf1e4b4e8379e4235b651ed7954b682b89a857d",
    "2024-09-18": "aa46f2c447e7f8c32c81e81549762d753ea19a8d",
    "2024-12-16": "26704d078e9e44eeee5a8fbcc9aafa5ee76dfa72",
    "2025-03-17": "645f48ed6c994887f6799c711c5b8a945010859c",
    "2025-04-14": "21ae4626c8c86bf593b4461e58e8b6cf6186f9a9",
    "2025-05-12": "c724149a85ae276746ed71d2070b15dd1b9fd64b",
    "2025-06-16": "11a4c21786fc4a9587af3d1ce02075e75314d97d",
    "2025-08-11": "2a52db67ea11cf0fa4b9ec2e0f2fd27beb621156",
    "2025-09-15": "3bf8831c412fbd22db2402adb17888e9302aaf42",
}
_ARCHIVE = (
    Path(__file__).resolve().parents[3]
    / "reports/2026-11/2026-11-12-baseline-base-position-events"
)


def _guard(day, kind):
    if (
        type(day) is not date
        or not START <= day <= END
        or kind not in ("members", "weights")
    ):
        raise ValueError("非法日切请求")


def encode(obj):
    return (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
        + "\n"
    ).encode()


def commit_bytes(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with NamedTemporaryFile(dir=path.parent, delete=False, suffix=".part") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    if path.is_symlink() or path.read_bytes() != raw:
        raise ValueError("回读不符")


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("重复键")
    return out


def _space(day, codes):
    # 只有换码前的这只证券能区分两种口径，同时出现两个代码时由日期校验拒绝。
    return "rq_normalized" if day < _CHANGE and "302132.XSHE" in codes else "exchange"


def _legacy(day):
    _guard(day, "weights")
    stamp = day.isoformat()
    expected = _EVENT_BLOBS.get(stamp)
    if expected is None:
        return None
    path = _ARCHIVE / f"rq-event-weights-{stamp}.json.xz"
    if path.is_symlink() or path.resolve().parent != _ARCHIVE.resolve():
        raise ValueError("非单日归档路径")
    if not path.exists():
        return None
    blob = path.read_bytes()
    if (
        sha1(f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False).hexdigest()
        != expected
    ):
        raise ValueError("日切归档身份不符")
    raw = lzma.decompress(blob)
    data = json.loads(raw, object_pairs_hook=_unique, parse_float=str)
    return {
        "index": INDEX,
        "date": stamp,
        "kind": "weights",
        "provider": "archived_index_weights_ex",
        "code_space": _space(day, data),
        "weight_unit": "fraction",
        "weight_unit_basis": "project_assumption",
        "response_shape": "archived_dictionary",
        "blob": expected,
        "sha256": sha256(raw).hexdigest(),
        "path": str(path),
        "published": None,
        "received": None,
        "data": [{"order_book_id": k, "weight": v} for k, v in data.items()],
    }


def _verify(item, day, kind):
    if (
        item["date"] != day.isoformat()
        or any(
            item.get(k, item["date"]) != item["date"]
            for k in ("request_start", "request_end", "response_date")
        )
        or item["kind"] != kind
        or item["index"] != INDEX
        or item["code_space"] not in ("exchange", "rq_normalized")
        or not item["provider"]
    ):
        raise ValueError("日切来源或身份不符")
    if kind == "weights":
        for row in item["data"]:
            if (
                row.get("date", item["date"]) != item["date"]
                or row.get("index", INDEX) != INDEX
            ):
                raise ValueError("权重混日或混指数")
    else:
        if not isinstance(item["members"], list):
            raise ValueError("成分格式不符")


def read_day(root: Path, day: date, kind: str, fetch=None, *, archive=True):
    """按精确日分区查找。缓存损坏不静默改用其他来源。"""
    _guard(day, kind)
    folder = root / INDEX / day.isoformat()
    if folder.resolve() != root.resolve() / INDEX / day.isoformat():
        raise ValueError("分区路径重定向")
    files = list(folder.glob(f"{kind}.*.json"))
    if len(files) > 1:
        raise ValueError("日切版本冲突")
    if not files:
        if archive and kind == "weights":
            saved = _legacy(day)
            if saved is not None:
                return saved
        if fetch is None:
            return None
        item = fetch(day, kind)
        if item is None:
            return None
        _verify(item, day, kind)
        raw = encode(item)
        path = folder / f"{kind}.{sha256(raw).hexdigest()}.json"
        commit_bytes(path, raw)
    else:
        path = files[0]
    if not _digest(path.name.split(".")[1]) or path.name.count(".") != 2:
        raise ValueError("非摘要文件名")
    if path.is_symlink() or path.resolve().parent != folder.resolve():
        raise ValueError("日切文件重定向")
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if path.name != f"{kind}.{digest}.json":
        raise ValueError("日切摘要不符")
    item = json.loads(raw, object_pairs_hook=_unique)
    _verify(item, day, kind)
    item.update(sha256=digest, path=str(path.resolve()))
    item.setdefault("published", None)
    item.setdefault("received", None)
    return item


def _response_date(value):
    if isinstance(value, date):
        return value.isoformat()[:10]
    return datetime.fromisoformat(str(value)).date().isoformat()


def rq_slice(client, day, kind):
    _guard(day, kind)
    stamp = day.isoformat()
    item = {
        "date": stamp,
        "kind": kind,
        "index": INDEX,
        "published": None,
        "received": None,
        "sdk": client.__version__,
        "request_start": stamp,
        "request_end": stamp,
    }
    if kind == "members":
        result = client.index_components(
            INDEX, start_date=stamp, end_date=stamp, return_create_tm=True
        )
        if result is None or len(result) == 0:
            return None
        if (
            not isinstance(result, Mapping)
            or len(result) != 1
            or _response_date(next(iter(result))) != stamp
        ):
            raise ValueError("成分错日")
        members, created = next(iter(result.values()))
        if isinstance(members, (str, bytes, Mapping)):
            raise ValueError("成分响应结构不符")
        item.update(
            provider="index_components",
            response_shape="dated_members_and_creation",
            response_date=_response_date(next(iter(result))),
            members=sorted(members),
            source_create_time=None if created is None else str(created),
        )
    else:
        frame = client.index_weights_ex(INDEX, start_date=stamp, end_date=stamp)
        if frame is None or not len(frame):
            return None
        table = frame.reset_index()
        if any(
            k not in table or len(table[k]) != len(frame)
            for k in ("date", "order_book_id", "weight")
        ):
            raise ValueError("日频权重响应结构不符")
        dates = {_response_date(d) for d in table["date"]}
        if dates != {stamp}:
            raise ValueError("日频权重错日")
        item.update(
            provider="index_weights_ex",
            response_shape="dated_weight_table",
            response_date=dates.pop(),
            weight_unit_basis="project_assumption",
            weight_unit="fraction",
            data=[
                {"order_book_id": str(c), "weight": str(v)}
                for c, v in zip(table["order_book_id"], table["weight"], strict=True)
            ],
        )
    codes = (
        item["members"]
        if kind == "members"
        else [r["order_book_id"] for r in item["data"]]
    )
    item["code_space"] = _space(day, codes)
    item["retrieved_utc"] = datetime.now(UTC).isoformat()
    return item


class RQSource:
    def __init__(self, root, rate):
        if not 0 < rate <= 625_000:
            raise ValueError("无效限速")
        self.root = root
        self.rate = rate
        self.client = None

    def __call__(self, day, kind):
        _guard(day, kind)
        from algobench.anchors.rqdata_minute_dataset import quota_remaining
        from algobench.anchors.rqdata_network import (
            SocketBudget,
            assert_download_window,
            load_paced_client,
            session_rate_applies,
        )
        from sirui_trading_window import is_trading_day, now_beijing

        def window():
            assert_download_window(now_beijing(), is_trading_day=is_trading_day)

        window()
        self.root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.root).free < 32 << 20:
            raise RuntimeError("单日证据空间不足")
        if self.client is None:
            if not os.environ.get("RQDATAC_CONF"):
                raise RuntimeError("缺米筐环境配置")
            budget = SocketBudget(
                rate=self.rate,
                window=window,
                throttle=lambda: session_rate_applies(
                    now_beijing(), is_trading_day=is_trading_day
                ),
            )
            self.client = load_paced_client(budget)
        before = quota_remaining(self.client.user.get_quota())
        if before < 2 << 20:
            raise RuntimeError("单日请求余量不足")
        window()
        item = rq_slice(self.client, day, kind)
        if item is not None:
            item.update(
                quota_before=before,
                quota_after=quota_remaining(self.client.user.get_quota()),
            )
        return item
