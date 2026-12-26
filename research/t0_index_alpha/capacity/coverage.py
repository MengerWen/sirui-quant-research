"""逐决策审计已在源端裁剪、具备独立凭证的历史权重批次。"""

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from . import PPB, START, Release, _digest, _integer, _stamp, known_weights

_REQUIRED = (
    "machine",
    "path",
    "index",
    "snapshot",
    "published",
    "received",
    "effective",
    "valid_through",
    "code_space",
    "weight_unit",
    "expected_count",
    "sha256",
    "read",
)


def _stock(symbol):
    code, exchange = symbol.split(".")
    return exchange, code


def _weights(data, unit):
    scale = {"fraction": PPB, "percent": PPB // 100}[unit]
    values = []
    for row in data:
        weight = Decimal(str(row["weight"]))
        if not weight.is_finite() or not 0 < weight <= 100:
            raise ValueError("invalid_weight")
        values.append((_stock(row["order_book_id"]), weight * scale))

    # 只接收总和与 1 的偏差不超过半个十亿分位的批次。按余数分配量化尾差。
    if abs(sum(v for _, v in values) - PPB) > Decimal("0.5"):
        raise ValueError("weight_sum")
    units = [int(v) for _, v in values]
    remainder = PPB - sum(units)
    order = sorted(
        range(len(values)), key=lambda k: (units[k] - values[k][1], values[k][0])
    )
    for k in order[:remainder]:
        units[k] += 1
    return tuple((item[0], n) for item, n in zip(values, units, strict=True))


def _audit(index, at, meta, report):
    missing = (
        ["batch"]
        if meta is None
        else [
            k
            for k in _REQUIRED
            if meta.get(k) is None
            or isinstance(meta[k], str)
            and not meta[k].strip()
            or (
                k in ("published", "received", "effective")
                and isinstance(meta[k], (list, tuple))
                and (len(meta[k]) != 2 or None in meta[k])
            )
        ]
    )
    if missing:
        report.update(status="missing", missing=missing)
        return None
    published, received, effective = (
        _stamp(meta[k]) for k in ("published", "received", "effective")
    )
    snapshot = meta["snapshot"]
    if (
        index != meta["index"]
        or not _digest(meta["sha256"])
        or not callable(meta["read"])
        or not all(isinstance(meta[k], str) for k in ("machine", "path"))
        or meta["code_space"] not in ("exchange", "rq_normalized")
        or meta["weight_unit"] not in ("fraction", "percent")
    ):
        raise ValueError("invalid_manifest")
    expected = _integer(meta["expected_count"], 1)
    if not (
        type(snapshot) is date and snapshot <= published[0] and published <= received
    ):
        raise ValueError("invalid_clock")
    if max(effective, received) > at or meta["valid_through"] < at[0]:
        report.update(status="unavailable", reason="outside_window")
        return None
    report.update(
        expected=expected,
        sha256=meta["sha256"],
        snapshot=snapshot.isoformat(),
        published=[published[0].isoformat(), published[1]],
        received=[received[0].isoformat(), received[1]],
        effective=[effective[0].isoformat(), effective[1]],
        valid_through=meta["valid_through"].isoformat(),
        machine=meta["machine"],
        path=meta["path"],
        code_space=meta["code_space"],
        weight_unit=meta["weight_unit"],
    )
    raw = meta["read"]()
    if raw is None:
        report.update(status="missing", missing=["payload"])
        return None
    if sha256(raw).hexdigest() != meta["sha256"].lower():
        raise ValueError("digest_mismatch")
    payload = json.loads(raw, parse_float=Decimal)
    required = ("index", "date", "members", "data")
    missing = [k for k in required if payload.get(k) is None]
    if missing:
        report.update(status="missing", missing=missing)
        return None
    if payload["index"] != index or payload["date"] != snapshot.isoformat():
        raise ValueError("batch_identity")
    members = tuple(map(_stock, payload["members"]))
    data = payload["data"]
    missing = [
        k
        for k in ("order_book_id", "weight")
        if any(row.get(k) in (None, "") for row in data)
    ]
    if missing:
        report.update(status="missing", missing=missing)
        return None
    keys = [_stock(row["order_book_id"]) for row in data]
    actual = set(keys)
    roster = set(members)
    report.update(
        members=len(members),
        rows=len(keys),
        matched=len(roster & actual),
        missing_members=len(roster - actual),
        extra_members=len(actual - roster),
        duplicate_members=len(members) - len(roster),
        duplicate_weights=len(keys) - len(actual),
    )
    if not (
        len(keys) == len(members) == len(actual) == len(roster) == expected
        and actual == roster
    ):
        raise ValueError("incomplete_membership")
    if any(
        row.get("date", payload["date"]) != payload["date"]
        or row.get("index", index) != index
        for row in data
    ):
        raise ValueError("row_identity")
    weights = _weights(data, meta["weight_unit"])
    batch = Release(
        index,
        published,
        received,
        effective,
        meta["valid_through"],
        meta["sha256"],
        members,
        weights,
        meta["code_space"],
        snapshot,
    )
    return known_weights(index, at, [batch])


def audit_coverage(requests, lookup):
    """逐项返回可序列化的覆盖记录及可用 Release，缺失项始终保留。"""
    for index, at in requests:
        if not index or _stamp(at)[0] < START:
            raise ValueError("请求超出开发期或缺指数")
        report = {"index": index, "date": at[0].isoformat(), "decision_ns": at[1]}
        try:
            release = _audit(index, at, lookup(index, at), report)
        except FileNotFoundError:
            report.update(status="missing", missing=["file"])
            release = None
        except KeyError as exc:
            report.update(status="missing", missing=[str(exc.args[0])])
            release = None
        except (TypeError, ValueError, AttributeError, InvalidOperation) as exc:
            report.update(
                status="invalid",
                reason=str(exc) if type(exc) is ValueError else type(exc).__name__,
            )
            release = None
        if release is not None:
            report["status"] = "covered"
        yield report, release
