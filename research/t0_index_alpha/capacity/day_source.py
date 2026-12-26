"""中证 2000 单日成分和日度权重。实取连接只在按日缺件时初始化。"""

import json
import lzma
import os
import shutil
import time
from datetime import UTC, date, datetime
from hashlib import sha1, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import _CHANGE, END, START, _digest

INDEX = "932000.INDX"
JUNE = ("2025-06-12", "2025-06-13", "2025-06-16", "2025-06-17")
SEPTEMBER = ("2024-09-24", "2024-09-25", "2024-09-26", "2024-09-27")
REQUEST_BUDGET = 2 << 20
SDK_SOURCE = "ad595a3d998c78b24c170f086467264d5dec297b20b58d267b35efcd6bf74257"
SDK_CONNECTION = "e868ffd8308d56e4035ec0176e90aa7f058ff4c0d54931ff49f6a91dfd143add"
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


def _native_day(day, kind, window):
    _guard(day, kind)
    if day.isoformat() not in {"june": JUNE, "september": SEPTEMBER}.get(window, ()):
        raise ValueError("不在已核接口范围")


def rq_slice(client, day, kind, *, window="june"):
    _native_day(day, kind, window)
    if kind != "weights":
        raise ValueError("单日成分代码校验依赖全量证券表")
    stamp = day.isoformat()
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
    codes = [str(c) for c in table["order_book_id"]]
    return {
        "date": stamp,
        "kind": kind,
        "index": INDEX,
        "published": None,
        "received": None,
        "sdk": client.__version__,
        "request_start": stamp,
        "request_end": stamp,
        "provider": "index_weights_ex",
        "response_shape": "dated_weight_table",
        "response_date": dates.pop(),
        "weight_unit_basis": "project_assumption",
        "weight_unit": "fraction",
        "code_space": _space(day, codes),
        "retrieved_utc": datetime.now(UTC).isoformat(),
        "data": [
            {"order_book_id": c, "weight": str(v)}
            for c, v in zip(codes, table["weight"], strict=True)
        ],
    }


def _checked_sdk():
    import rqdatac as rq

    # 审阅范围包括公开入口、装饰器、参数转换、连接和惰性初始化。
    root = Path(rq.__file__).parent
    files = sorted(root.rglob("*.py"))
    digest = sha256(
        b"".join(
            p.relative_to(root).as_posix().encode()
            + bytes(1)
            + sha256(p.read_bytes()).digest()
            for p in files
        )
    ).hexdigest()
    binary = list(root.glob("connection.*.so"))
    if (
        rq.__version__ != "3.5.3.1"
        or digest != SDK_SOURCE
        or len(binary) != 1
        or sha256(binary[0].read_bytes()).hexdigest() != SDK_CONNECTION
    ):
        raise RuntimeError("SDK 身份未核验")
    return rq


def _outside_session():
    from sirui_trading_window import is_trading_day, now_beijing

    now = now_beijing()
    if (
        is_trading_day(now.date())
        and 8 * 60 + 45 <= now.hour * 60 + now.minute < 15 * 60
    ):
        raise RuntimeError("交易日下载保护")


class RQSource:
    def __init__(self, root, rate, *, window="june"):
        self.window = window
        if not 0 < rate <= 625_000:
            raise ValueError("无效限速")
        self.root = root
        self.rate = rate
        self.client = None
        self.reasons = {}
        self.stop = None

    def _remaining(self):
        from algobench.anchors.rqdata_minute_dataset import quota_remaining

        _outside_session()
        return quota_remaining(self.client.user.get_quota())

    def _prepare(self):
        _outside_session()
        if self.client is None:
            import stat

            conf = Path("/home/wenjie/.rqdatac_conf.sh")
            info = conf.lstat()
            if not (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and Path.home() == conf.parent
                and os.environ.get("RQDATAC_CONF")
            ):
                raise RuntimeError("配置未核准")
            sdk = _checked_sdk()
            sdk.init(lazy=True, auto_load_plugins=False)
            self.client = sdk
        before = self._remaining()
        # 只在非交易时段按单次预算预留下载间隔，避免调整 SDK 连接实现。
        if before >= REQUEST_BUDGET:
            time.sleep(REQUEST_BUDGET / self.rate)
            _outside_session()
        return self.client, before

    def __call__(self, day, kind):
        _native_day(day, kind, self.window)
        key = (day.isoformat(), kind)
        if kind == "members":
            self.reasons[key] = "unbounded_code_lookup"
            return None
        folder = self.root / INDEX / key[0]
        if folder.resolve() != self.root.resolve() / INDEX / key[0]:
            raise ValueError("分区路径重定向")
        folder.mkdir(parents=True, exist_ok=True)
        # 发请求前独占登记。意外中断时留待核查，避免重入重复计费。
        marker = folder / "weights.request"
        if marker.exists():
            self.reasons[key] = "request_without_verified_slice"
            return None
        if self.stop:
            self.reasons[key] = self.stop
            return None
        if shutil.disk_usage(folder).free < 32 << 20:
            raise RuntimeError("单日证据空间不足")
        try:
            client, before = self._prepare()
        except Exception as exc:  # noqa: BLE001 -- SDK 诊断只保留错误类型
            self.stop = "preflight_failed_" + type(exc).__name__
            self.reasons[key] = self.stop
            return None
        if before < REQUEST_BUDGET:
            self.stop = "quota_insufficient"
            self.reasons[key] = self.stop
            return None
        with marker.open("xb") as f:
            f.write(encode({"index": INDEX, "date": key[0], "kind": kind}))
            f.flush()
            os.fsync(f.fileno())
        try:
            item = rq_slice(client, day, kind, window=self.window)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001 -- 未签收的调用保留占位，不重试
            self.stop = "request_without_verified_slice"
            item = None
        if item is None:
            self.reasons[key] = "request_without_verified_slice"
            return None
        item.update(
            quota_before=before,
            sdk_source_sha256=SDK_SOURCE,
            sdk_connection_sha256=SDK_CONNECTION,
            rate=self.rate,
        )
        try:
            item["quota_after"] = self._remaining()
        except Exception:  # noqa: BLE001 -- 保留本片，额度未知时停止后续请求
            self.stop = "quota_after_unavailable"
        return item
