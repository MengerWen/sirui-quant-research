"""原 308 日控制轴与深市单日投影。只映射已签收的单日文件。"""

import json
import math
import mmap
import re
import struct
from datetime import date, timedelta
from hashlib import sha256
from itertools import pairwise

from . import END, _digest, _integer, usable_codes
from .day_source import _unique

HISTORY = "305adb2654cceff868eed57108dac061fd320843"
CALENDAR = "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94"
AXIS = "0f909a53d6c86d6458dcad9f0233e1b10b0ec0730c8aa1c5a9d359e8762b39db"
HEADER = struct.Struct("<10sII7d")
FIELDS = (0, 2, 7, 8, 9)


def sha(raw):
    return sha256(raw).hexdigest()


def _calendar():
    # 由原 calendar.txt 中缺席的工作日重建，按原始 LF 字节逐位核对。
    omitted = {
        "2024-09-16",
        "2024-09-17",
        "2024-10-01",
        "2024-10-02",
        "2024-10-03",
        "2024-10-04",
        "2024-10-07",
        "2025-01-01",
        "2025-01-28",
        "2025-01-29",
        "2025-01-30",
        "2025-01-31",
        "2025-02-03",
        "2025-02-04",
        "2025-04-04",
        "2025-05-01",
        "2025-05-02",
        "2025-05-05",
        "2025-06-02",
    }
    start = date(2024, 7, 1)
    span = (start + timedelta(days=n) for n in range((END - start).days + 1))
    days = tuple(d for d in span if d.weekday() < 5 and str(d) not in omitted)
    if len(days) != 308 or sha("".join(f"{d}\n" for d in days).encode()) != CALENDAR:
        raise ValueError("开发期日历签收不符")
    return days


DAYS = _calendar()
PREV = dict(zip(DAYS, (date(2024, 6, 28), *DAYS[:-1]), strict=True))


def bind(day, record):
    if type(day) is not date or day not in PREV:
        raise ValueError("非开发期决策日")
    if record["day"] != str(day) or record["previous"] != str(PREV[day]):
        raise ValueError("日片或前一交易日错位")


def bounded(path, limit):
    if (
        path.resolve() != path.absolute()
        or not path.is_file()
        or path.stat().st_size > limit
    ):
        raise ValueError("日片路径或上限")
    return path


def signed(path, pin, limit=16 << 20):
    if not _digest(pin):
        raise ValueError("缺签收")
    raw = bounded(path, limit).read_bytes()
    if sha(raw) != pin:
        raise ValueError("签收冲突")
    return raw


def document(path, pin):
    return json.loads(signed(path, pin), object_pairs_hook=_unique)


def sources(root, pin):
    proof = document(root / "manifest.json", pin)
    days = proof["days"]
    if (
        proof["history"] != HISTORY
        or proof["calendar_sha256"] != CALENDAR
        or proof["codes_sha256"] != AXIS
        or list(days) != list(map(str, DAYS))
    ):
        raise ValueError("清单轴不符")
    for day in DAYS:
        record = days[str(day)]
        if record is not None:
            bind(day, record)
    codes = signed(root / "codes.txt", AXIS, 100000).decode("ascii").splitlines()
    signed(root / "joint-codes.txt", AXIS, 100000)
    if codes != sorted(set(codes)) or not all(
        re.fullmatch("[0-9]{6}", c) for c in codes
    ):
        raise ValueError("母轴重复或非法")
    return days, codes


def projected(root, day, record, codes):
    """与 day_project 的键序、列序、NaN 规范相同。绝不读取日终列来决定资格。"""
    bind(day, record)
    n = _integer(record["rows"], 1)
    pins = record["column_sha"]
    if (
        n > min(len(codes), 8192)
        or len(pins) != 52
        or not all(_digest(pins[i]) for i in FIELDS)
    ):
        raise ValueError("日片签收缺列")
    size = HEADER.size + n * (4 + 52 * 8)
    path = bounded(root / "projection" / f"{day}.bin", size)
    with (
        path.open("rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as view,
    ):
        if len(view) != size or struct.unpack_from("<10sII", view) != (
            str(day).encode(),
            n,
            52,
        ):
            raise ValueError("投影头或长度不符")
        ids = struct.unpack_from(f"<{n}I", view, HEADER.size)
        if ids[-1] >= len(codes) or any(a >= b for a, b in pairwise(ids)):
            raise ValueError("错轴")
        keys = [codes[i] for i in ids]
        if sha("\n".join(keys).encode("ascii")) != record["key_sha"] or any(
            c.startswith("6") for c in keys
        ):
            raise ValueError("深市原始键不符")
        valid = set(usable_codes(day, keys))
        columns = []
        for j in FIELDS:
            offset = HEADER.size + n * 4 + j * 8
            vals = [
                struct.unpack_from("<d", view, offset + i * 416)[0] for i in range(n)
            ]
            canonical = struct.pack(
                f"<{n}d", *(math.nan if math.isnan(v) else v for v in vals)
            )
            if sha(canonical) != pins[j]:
                raise ValueError("签收列不符")
            columns.append(vals)
    return {("XSHE", c): v for c, *v in zip(keys, *columns, strict=True) if c in valid}
