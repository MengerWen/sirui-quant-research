"""四日交易所代码名单。保留原始身份，不读取信号、报价和成交。"""

import argparse
import json
from datetime import date
from hashlib import sha256
from pathlib import Path

from . import SECOND, _digest, _exchange_stock, _integer, usable_codes
from .day_source import _unique, commit_bytes, encode
from .prior import DECISIONS, previous_day
from .valuation import load_initial

# base 名单与 join 原始父文件逐日交叉核对。字段为父文件、来源、紧凑数组、行数。
PINS = {
    "2024-09-25": [
        "0ecfdcfdd5ddab430d2885c47461467342c5ce6c5fc3a57f969369075f8dbe23",
        "4a46200510f4839dab3c3430d45811579f57e3178fbeb873599b18e2249ac8c7",
        "3a07fd91dbc30803c8152339faca373a188856f3fb7bc54ec9a5a048ca914795",
        5099,
    ],
    "2024-09-26": [
        "6061c158f8a5c10552e84347d5f8f9029522378827c1720182d20879dee1a563",
        "ef9b7145859754a970f94b251f25d3eb4570dd91abb00523f346ee55543f46e3",
        "3a07fd91dbc30803c8152339faca373a188856f3fb7bc54ec9a5a048ca914795",
        5099,
    ],
    "2024-09-27": [
        "7ac079b45e5b540947fd18b38655b2dfe231bac0714744374d6b1dad4d29693d",
        "f0aa0905d25a6661dc5fe0dde3763bdb054f89a41d43a9ec4b037b2b805adc81",
        "6f70774cf154203cb0536db88bcb89204819a47fd4572faec880df33137befc8",
        5101,
    ],
    "2024-09-30": [
        "d4ba59f5edc871909a45f30f1d63f5fc2032bdd4f0ba28147b12cde035b226bf",
        "1648e8cef862de2c9fe11214fd78dde0a526f823c712529f834e77fa7e4e5d20",
        "27b837c0f40cfb6bdce6c5d68e49e7dd97ff4125bd70731abda16a31c63f050d",
        5100,
    ],
}
ANCHORS = {
    "base-w7-verified.json": "a27f6ca4c8fdc6acf3eeab9ef67b4d4c7d2f9a512ca229add68f7a157296e7a4",
    "join-w8-handoff.json": "08f8ad45e31b4affbc486ce5b4049e1579bf100c730b743d75786b13a486d889",
    "join-w8-verified.json": "f090aaab402c171427a655ccfcf9739527cb8add88748e2284ad9acb3dafa4e2",
    "capacity-w10-verified.json": "91fd28e7c7db9595b1245ea0ab2d3179e37d22e4272f301acdfaf87370aef619",
}
INITIAL = "8d963d44b1b2e36906d74362980714e0e68d2b2aadba02fd58fba01000bb5f79"
COUNTS = (2000, 1999)
SCHEMA = "exchange-roster-v1"


def codes_digest(codes):
    return sha256(
        json.dumps(codes, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _partition(root, day):
    previous_day(day)
    base = Path(root)
    path = base / (day.isoformat() + ".json")
    if base.is_symlink() or path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("名单重定向")
    return path


def _signed(path, pin):
    if not _digest(pin) or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError("日片或摘要错误")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("名单签收不符")
    return raw


def _select(day, codes):
    previous_day(day)
    _, _, pin, total = PINS[day.isoformat()]
    if (
        type(codes) not in (tuple, list)
        or len(codes) != total
        or codes_digest(codes) != pin
    ):
        raise ValueError("原始有序键不符")
    kept = usable_codes(day, codes)
    if len(kept) != total - 1 or {c[:2] for c in kept} != {"00", "30", "60", "68"}:
        raise ValueError("与四日独立签收的异常数或板块不符")
    return kept


def derive(parent, day):
    prior = previous_day(day).isoformat()
    ds = day.isoformat()
    pin, source, raw_pin, count = PINS[ds]
    obj = json.loads(_signed(_partition(parent, day), pin), object_pairs_hook=_unique)
    codes = obj.pop("codes")
    if type(codes) is not list or obj != {
        "date": ds,
        "prior_date": prior,
        "source_sha256": source,
        "scope": "prior_session_reference",
    }:
        raise ValueError("父名单身份错误")
    kept = _select(day, codes)
    return {
        **obj,
        "schema": SCHEMA,
        "parent_sha256": pin,
        "parent_codes_sha256": raw_pin,
        "parent_count": count,
        "count": len(kept),
        "excluded_wrong_period": count - len(kept),
        "duplicates": 0,
        "ambiguous": 0,
        "wrong_market": 0,
        "missing_active": 0,
        "codes_sha256": codes_digest(kept),
        "dated_sha256": codes_digest([SCHEMA, ds, prior, pin, kept]),
        "codes": list(kept),
        "preopen_verified": False,
        "trading_eligible": False,
    }


def load_usable(parent, root, day: date, expected_sha256: str) -> tuple[str, ...]:
    """按日重派生父子关系，拒绝用同日异名单或其他日期的签收件替代。"""
    expected = derive(parent, day)
    if _signed(_partition(root, day), expected_sha256) != encode(expected):
        raise ValueError("子名单与父名单不符")
    return tuple(expected["codes"])


def bind_batch(day: date, codes, decision_ns: int, rows) -> tuple[dict, ...]:
    """rows 必须已按决策时刻限界。完整核对原始键后，只返回有效码的原行。"""
    kept = set(_select(day, codes))
    if _integer(decision_ns) >= 86400 * SECOND:
        raise ValueError("决策时刻越界")
    stream = iter(rows)
    valid = []
    for code in codes:
        row = next(stream, None)
        market = "XSHG" if code.startswith("6") else "XSHE"
        if (
            not isinstance(row, dict)
            or type(row.get("decision_ns")) is not int
            or (
                row.get("date"),
                row.get("exchange"),
                row.get("code"),
                row.get("decision_ns"),
            )
            != (day.isoformat(), market, code, decision_ns)
        ):
            raise ValueError("原始键流缺失、错序或身份不符")
        if code in kept:
            valid.append(row)
    sentinel = object()
    if next(stream, sentinel) is not sentinel:
        raise ValueError("原始键流多行")
    return tuple(valid)


def coverage(day, codes, positions):
    universe = set(codes)
    seen = set()
    positive = 0
    for p in positions:
        stock = p["exchange"], p["code"]
        _exchange_stock(stock, day)
        if stock in seen or stock[1] not in universe:
            raise ValueError("底仓重复或未覆盖")
        seen.add(stock)
        positive += int(_integer(p["shares"]) > 0)
    if (len(seen), positive) != COUNTS:
        raise ValueError("底仓统计与独立签收不符")
    return {"covered": len(seen), "positive_covered": positive, "absent": 0}


def publish(parent, valuation, output):
    output = Path(output)
    if any(
        output.resolve().is_relative_to(Path(src).resolve())
        for src in (parent, valuation)
    ):
        raise ValueError("只读输入")
    days = {}
    for day in DECISIONS:
        obj = derive(parent, day)
        data = encode(obj)
        pin = sha256(data).hexdigest()
        commit_bytes(_partition(output, day), data)
        codes = load_usable(parent, output, day, pin)
        days[day.isoformat()] = {
            **{k: v for k, v in obj.items() if k != "codes"},
            "sha256": pin,
        }
        if day == DECISIONS[0]:
            positions = load_initial(valuation, INITIAL)["rows"]
        days[day.isoformat()].update(coverage(day, codes, positions))
    report = {
        "schema": SCHEMA,
        "days": days,
        "anchors": ANCHORS,
        "initial_sha256": INITIAL,
        "preopen_verified": False,
        "formal_days": 0,
        "trading_eligible": False,
        "code_sha256": {
            name: sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in (
                "__init__.py",
                "roster.py",
                "prior.py",
                "day_source.py",
                "valuation.py",
            )
        },
    }
    path = output / "roster-anonymous.json"
    commit_bytes(path, encode(report))
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("parent", "valuation", "output"):
        p.add_argument("--" + flag, type=Path, required=True)
    args = p.parse_args()
    try:
        path = publish(args.parent, args.valuation, args.output)
    except Exception as exc:  # noqa: BLE001 -- 不输出逐股内容
        raise SystemExit(f"名单未签收 ({type(exc).__name__})") from None
    print(sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
