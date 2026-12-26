"""开发期前一交易日收盘价。仅获取阶段可进入 L1 单日网关。"""

import json
from datetime import UTC, date, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path

from . import _digest
from .day_source import SEPTEMBER, commit_bytes, encode

COLUMNS = ("order_book_id", "date", "close", "volume", "total_turnover")
RANGES = {
    "XSHG": (("600000", "605999"), ("688000", "689999")),
    "XSHE": (("000000", "003999"), ("300000", "309999")),
}


def _guard(day, market):
    if (
        type(day) is not date
        or day.isoformat() not in SEPTEMBER
        or market not in RANGES
    ):
        raise ValueError("收盘价分区越界")


def check_pages(day, market, pages, count):
    _guard(day, market)
    complete = []
    for p in pages:
        if (
            p["table"] != "daily_bar"
            or p["date"] != day.isoformat()
            or p["exchange"] != market
            or not _digest(p["sql_sha256"])
            or p["status"] not in ("complete", "discarded")
        ):
            raise ValueError("分页来源错误")
        if p["status"] == "complete":
            if p["read_rows"] != p["retained_rows"]:
                raise ValueError("分页行数不守恒")
            complete.append((int(p["lower"]), int(p["upper"]), p["retained_rows"]))
    if sum(n for _, _, n in complete) != count:
        raise ValueError("分页总量错误")
    remaining = iter(sorted(complete))
    for lo, hi in RANGES[market]:
        cursor = int(lo)
        while cursor <= int(hi):
            a, b, _ = next(remaining, (-1, -1, 0))
            if a != cursor or b < a or b > int(hi):
                raise ValueError("区间缺页、重叠或越界")
            cursor = b + 1
    if next(remaining, None) is not None:
        raise ValueError("多余区间")


def fetch_market(day, market):
    _guard(day, market)
    from algobench.anchors import l1_io

    if l1_io.default_database() != "l1" or l1_io.default_login_path() != "l2":
        raise ValueError("非项目 L1 入口")
    pages = []
    frame = l1_io.fetch_l1_day(
        "daily_bar",
        day=day.isoformat(),
        exchange=market,
        ranges=RANGES[market],
        columns=COLUMNS,
        telemetry=pages.append,
        reader=partial(l1_io.read_l1_day_page, timeout_s=8.0),
    )
    if tuple(frame.columns) != COLUMNS:
        raise ValueError("错列")
    records = frame.astype(object).where(frame.notna(), None).to_dict("records")
    return records, pages


def _check_rows(day, market, records):
    _guard(day, market)
    found = set()
    for item in records:
        symbol = item["order_book_id"]
        if (
            set(item) != set(COLUMNS)
            or item["date"] != day.isoformat()
            or not isinstance(symbol, str)
            or symbol in found
            or not any(
                f"{lo}.{market}" <= symbol <= f"{hi}.{market}"
                for lo, hi in RANGES[market]
            )
        ):
            raise ValueError("分区日期、字段、代码区间或唯一性错误")
        found.add(symbol)


def read_partition(cache, day, market, fetcher=None):
    _guard(day, market)
    cache = Path(cache).resolve()
    folder = cache / day.isoformat() / market
    batch = cache / "batch.json"
    if folder.resolve() != folder or batch.is_symlink():
        raise ValueError("缓存路径重定向")
    if not batch.exists():
        if not fetcher:
            raise FileNotFoundError("缺采集批次")
        commit_bytes(
            batch,
            encode(
                {"provider": "DorisL1", "fetched_at": datetime.now(UTC).isoformat()}
            ),
        )
    meta = json.loads(batch.read_bytes())
    if meta.get("provider") != "DorisL1" or not meta.get("fetched_at"):
        raise ValueError("批次错误")
    files = list(folder.glob("close.*.json"))
    if not files and fetcher:
        records, pages = fetcher(day, market)
        _check_rows(day, market, records)
        check_pages(day, market, pages, len(records))
        payload = {
            **meta,
            "date": day.isoformat(),
            "exchange": market,
            "table": "daily_bar",
            "fields": list(COLUMNS),
            "records": records,
            "pages": pages,
        }
        raw = encode(payload)
        path = folder / f"close.{sha256(raw).hexdigest()}.json"
        commit_bytes(path, raw)
        files = [path]
    if len(files) != 1 or files[0].is_symlink():
        raise ValueError("缺收盘片或日片冲突")
    raw = files[0].read_bytes()
    digest = sha256(raw).hexdigest()
    if files[0].name != f"close.{digest}.json":
        raise ValueError("收盘片摘要错误")
    data = json.loads(raw)
    if (
        data["provider"] != "DorisL1"
        or data["table"] != "daily_bar"
        or data["fields"] != list(COLUMNS)
        or data["date"] != day.isoformat()
        or data["exchange"] != market
        or data["fetched_at"] != meta["fetched_at"]
    ):
        raise ValueError("日片身份错误")
    _check_rows(day, market, data["records"])
    pages = data["pages"]
    check_pages(day, market, pages, len(data["records"]))
    evidence = {
        "sha256": digest,
        "source_rows": len(data["records"]),
        "fetched_at": data["fetched_at"],
        "sql_pages": len(pages),
        "sql_sha256": [p["sql_sha256"] for p in pages],
    }
    for key in ("read_rows", "bytes_read", "seconds", "drain_seconds", "parse_seconds"):
        evidence[key] = sum(p.get(key, 0) for p in pages)
    return data["records"], evidence
