"""九月前日权重模拟金额。按决策日分区，禁止作为可用股数或正式底仓。"""

import argparse
import json
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from . import _digest, _integer
from .daily import _clocks
from .day_source import (
    INDEX,
    SEPTEMBER,
    RQSource,
    _verify,
    commit_bytes,
    encode,
    read_day,
)
from .quality import _identity, _match, _value

NAV = 100_000_000 * 100
BUDGET = 97_000_000 * 100
DECISIONS = tuple(date(2024, 9, n) for n in (25, 26, 27, 30))
SCHEMA = "csi2000-prior-amount-v1"


def previous_day(decision):
    if type(decision) is not date or decision not in DECISIONS:
        raise ValueError("不在四个已核决策日")
    day = decision - timedelta(days=1)
    # 仅适用于公告核对过的 9 月 24–30 日。29 日调休上班，当日证券市场休市。
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    if day.isoformat() != SEPTEMBER[DECISIONS.index(decision)]:
        raise ValueError("前日映射不符")
    return day


def simulate_prior(decision, load):
    """只请求该决策的 T−1 日片，load(day) 返回 read_day 的已核单日对象。"""
    day = previous_day(decision)
    doc = load(day)
    if doc is not None:
        _verify(doc, day, "weights")
        if not _digest(doc.get("sha256")):
            raise ValueError("日片缺少摘要")
    quality = _match(None, doc)
    row = {
        "date": decision.isoformat(),
        "asof": day.isoformat(),
        "index": INDEX,
        "nav_fen": NAV,
        "budget_fen": BUDGET,
        "cash_target_fen": NAV - BUDGET,
        "stock_fen": 0,
        "cash_fen": NAV,
        "quality": quality,
        "simulation_ready": False,
        "formal_eligible": False,
        "independent_roster": False,
        "inventory": None,
        "close_status": "missing_signed_previous_close",
        "clock_gaps": _clocks(doc, decision, "weights"),
        "assumption": "previous_session_raw_fraction_available_before_open",
        "published": None,
        "received": None,
    }
    result = {"schema": SCHEMA, "summary": row, "targets": []}
    if doc is None:
        row["blocked"] = "missing_weights"
        return result
    row.update(
        {
            k: doc.get(k)
            for k in (
                "published",
                "received",
                "effective",
                "valid_through",
                "clock_proof_sha256",
                "retrieved_utc",
                "sdk",
                "sdk_source_sha256",
                "sdk_connection_sha256",
                "response_shape",
                "request_start",
                "request_end",
                "response_date",
                "unit_proof_sha256",
            )
        }
    )
    row["weight_sha256"] = doc["sha256"]
    row["api"] = "index_weights_ex" if doc["provider"] == "index_weights_ex" else None
    row["quota_prechecked"] = doc.get("quota_before") is not None
    if doc.get("quota_after") is not None and row["quota_prechecked"]:
        row["quota_delta"] = doc["quota_before"] - doc["quota_after"]
    if (
        doc["provider"] != "index_weights_ex"
        or doc.get("response_shape") != "dated_weight_table"
        or any(
            doc.get(k) != day.isoformat()
            for k in ("request_start", "request_end", "response_date")
        )
        or doc.get("weight_unit") != "fraction"
    ):
        row["blocked"] = "unverified_source_or_scale"
        return result
    if not quality["rows"] or any(
        quality[k] for k in ("negative", "invalid", "invalid_codes", "duplicates")
    ):
        row["blocked"] = "invalid_weights"
        return result

    total = Decimal(quality["raw_sum"])
    eligible = Decimal(quality["markets"]["shsz"]["raw_sum"])
    other = Decimal(quality["markets"]["other"]["raw_sum"])
    row.update(
        gap_fen=str(max(1 - total, Decimal(0)) * BUDGET),
        excess_fen=str(max(total - 1, Decimal(0)) * BUDGET),
        other_unallocated_fen=str(other * BUDGET),
        shsz_raw_fen=str(eligible * BUDGET),
        shsz_excess_fen=str(max(eligible - 1, Decimal(0)) * BUDGET),
    )
    targets = []
    venue_totals = {}
    for record in doc["data"]:
        market, code = _identity(record["order_book_id"], doc)
        weight = _value(record)
        venue = market if market in ("XSHE", "XSHG", "BJSE") else "other"
        stats = venue_totals.setdefault(
            venue, {"rows": 0, "zero": 0, "raw_sum": Decimal(0), "target_fen": 0}
        )
        stats["rows"] += 1
        stats["zero"] += int(weight == 0)
        stats["raw_sum"] += weight
        if market in ("XSHE", "XSHG") and 0 < eligible <= 1:
            stats["target_fen"] += int(weight * BUDGET)
            targets.append(
                {
                    "exchange": market,
                    "code": code,
                    "raw_weight": str(weight),
                    "target_fen": int(weight * BUDGET),
                }
            )
    for stats in venue_totals.values():
        stats["raw_sum"] = str(stats["raw_sum"])
    row["by_exchange"] = venue_totals
    if eligible > 1 or eligible <= 0:
        row["blocked"] = "shsz_budget_exceeded" if eligible > 1 else "no_positive_shsz"
        return result
    stock = sum(t["target_fen"] for t in targets)
    rounding = eligible * BUDGET - stock
    cash = NAV - stock
    if not (
        0 <= stock <= BUDGET
        and stock == sum(s["target_fen"] for s in venue_totals.values())
        and 0 <= rounding < len(targets)
        and cash == NAV - BUDGET + other * BUDGET + (1 - total) * BUDGET + rounding
    ):
        raise ValueError("金额不守恒")
    row.update(
        simulation_ready=True,
        stock_fen=stock,
        cash_fen=cash,
        rounding_fen=str(rounding),
        positive_targets=sum(t["target_fen"] > 0 for t in targets),
    )
    result["targets"] = sorted(targets, key=lambda t: (t["exchange"], t["code"]))
    return result


def _partition(root, decision):
    previous_day(decision)
    root = Path(root).resolve()
    folder = root / INDEX / decision.isoformat()
    path = folder / "amounts.json"
    if path.resolve() != path or path.is_symlink():
        raise ValueError("模拟分区重定向")
    return path


def load_for_join(root, decision, expected_sha256):
    """仅按指定决策日和上游已签收摘要读取。金额单位为分。"""
    day = previous_day(decision)
    if not _digest(expected_sha256):
        raise ValueError("缺日分区摘要")
    raw = _partition(root, decision).read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("模拟金额摘要不符")
    payload = json.loads(raw)
    info = payload["summary"]
    if (
        payload["schema"] != SCHEMA
        or info["index"] != INDEX
        or info["date"] != decision.isoformat()
        or info["asof"] != day.isoformat()
        or not info["simulation_ready"]
        or info["formal_eligible"]
        or info["inventory"] is not None
        or not _digest(info["weight_sha256"])
    ):
        raise ValueError("不可用的模拟目标")
    amounts = {}
    for item in payload["targets"]:
        key = item["exchange"], item["code"]
        amount = _integer(item["target_fen"])
        if (
            key in amounts
            or key[0] not in ("XSHG", "XSHE")
            or amount != int(Decimal(item["raw_weight"]) * BUDGET)
        ):
            raise ValueError("目标金额或证券身份不符")
        amounts[key] = amount
    stock = sum(amounts.values())
    if stock != info["stock_fen"] or stock > BUDGET or stock + info["cash_fen"] != NAV:
        raise ValueError("金额超支")
    return {
        "date": decision,
        "asof": day,
        "amounts_fen": amounts,
        "raw_weights": {
            (t["exchange"], t["code"]): t["raw_weight"] for t in payload["targets"]
        },
        "cash_fen": info["cash_fen"],
        "inventory": None,
        "formal_eligible": False,
        "weight_sha256": info["weight_sha256"],
    }


def publish(cache, output, mode, rate=625_000):
    if mode not in ("offline", "rq"):
        raise ValueError("未知来源")
    native = RQSource(cache, rate, window="september") if mode == "rq" else None

    def load(day):
        return read_day(cache, day, "weights", native, archive=False)

    days = []
    for decision in DECISIONS:
        result = simulate_prior(decision, load)
        info = result["summary"]
        if native and info.get("blocked") == "missing_weights":
            info["request_reason"] = native.reasons.get((info["asof"], "weights"))
        raw = encode(result)
        digest = sha256(raw).hexdigest()
        commit_bytes(_partition(output, decision), raw)
        if info["simulation_ready"]:
            load_for_join(output, decision, digest)
        days.append({**info, "target_sha256": digest})
    report = {
        "schema": SCHEMA,
        "mode": mode,
        "days": days,
        "weight_days": sum("weight_sha256" in i for i in days),
        "simulation_days": sum(i["simulation_ready"] for i in days),
        "formal_days": 0,
        "inventory_days": 0,
        "source_sha256": {
            name: sha256(
                Path(__file__).with_name(name).read_text(encoding="utf8").encode()
            ).hexdigest()
            for name in (
                "prior.py",
                "daily.py",
                "day_source.py",
                "quality.py",
                "__init__.py",
                "coverage.py",
            )
        },
    }
    path = output / "prior-anonymous.json"
    commit_bytes(path, encode(report))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "rq"), required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rate", type=int, default=625_000)
    args = parser.parse_args()
    try:
        path = publish(args.cache, args.output, args.mode, args.rate)
    except Exception as exc:  # noqa: BLE001 -- SDK 异常可能含敏感内容
        raise SystemExit(f"前日模拟未完成 ({type(exc).__name__})") from None
    print(
        encode(
            {"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
        ).decode()
    )


if __name__ == "__main__":
    main()
