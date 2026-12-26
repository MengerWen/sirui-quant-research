"""四个独立快照。模拟股数永不授权真实卖出，连续模拟只可首日初始化。"""

import argparse
import json
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import ulp
from pathlib import Path

from . import _board, _digest, _integer, _lot
from .close_pages import RANGES, fetch_market, read_partition
from .day_source import INDEX, commit_bytes, encode
from .prior import BUDGET, DECISIONS, NAV, load_for_join, previous_day

# 上游逐决策日签收的金额分区，不为读取某一日而加载整批清单。
TARGETS = {
    date(
        2024, 9, 25
    ): "c2c7a88ecc12f41cdfeea538bbb956638539742d4ddd192ac0515d662214e1d8",
    date(
        2024, 9, 26
    ): "239e7e0970284d32084ff5480e3092af7c7014348dcd33cd82c4d177de813b6f",
    date(
        2024, 9, 27
    ): "952b0ac2ccb83389d137e3b89a2aee1b7fc4b049413d4cebffc44c076fc7eaa8",
    date(
        2024, 9, 30
    ): "50c4d08e40b4a997e99b2e53d7aa3f3fcbf2273c0ce71d0b95b601097f4ed88f",
}
SCHEMA = "csi2000-previous-close-inventory-v1"


def _number(value):
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    return n if n.is_finite() else None


def _tick(px):
    # 仅容忍报价转成浮点数再转文本的尾差，不对实际的分以下报价取整。
    if px is None or px <= 0:
        return None
    fen = px * 100
    nearest = fen.to_integral_value()
    bound = min(Decimal("1e-8"), Decimal.from_float(ulp(float(px))) * 200)
    if nearest <= 0 or abs(fen - nearest) > bound:
        return None
    return int(nearest)


def position(stock, target, bar):
    market, code = stock
    _integer(target)
    board = _board(stock)
    row = {
        "exchange": market,
        "code": code,
        "board": board,
        "target_fen": target,
        "price_fen": None,
        "shares": 0,
        "amount_fen": 0,
        "residual_fen": target,
        "close_raw": None,
        "tick_adjusted": False,
    }
    if bar is None:
        row["status"] = "missing_bar"
        return row
    if bar["order_book_id"] != f"{code}.{market}":
        row["status"] = "identity_mismatch"
        return row
    row["close_raw"] = bar["close"]
    px, vol, turn = (_number(bar.get(k)) for k in ("close", "volume", "total_turnover"))
    price = _tick(px)
    if vol == 0:
        row["status"] = "zero_volume"
    elif px is None or px <= 0:
        row["status"] = "missing_close"
    elif vol is None or vol < 0 or turn is None or turn <= 0:
        row["status"] = "missing_activity"
    elif price is None or not px * vol / 2 <= turn <= 2 * px * vol:
        # 成交均价仅核对价格数量级，不能替代收盘价。
        row["status"] = "unit_ambiguous"
    else:
        row["tick_adjusted"] = px * 100 != price
        shares = _lot(stock, target // price)
        cost = shares * price
        row.update(
            price_fen=price,
            shares=shares,
            amount_fen=cost,
            residual_fen=target - cost,
            status="allocated"
            if shares
            else "below_minimum"
            if target
            else "zero_target",
        )
    return row


def simulate_snapshot(decision, prior_root, target_digest, read_market):
    day = previous_day(decision)
    prior = load_for_join(prior_root, decision, target_digest)
    summary = {
        "date": decision.isoformat(),
        "asof": day.isoformat(),
        "index": INDEX,
        "target_sha256": target_digest,
        "weight_sha256": prior["weight_sha256"],
        "provider": "DorisL1",
        "price_basis": "l1.daily_bar.close",
        "unit": "yuan_unadjusted",
        "historical_receipt": None,
        "target_cash_fen": prior["cash_fen"],
        "markets": {},
        "formal_eligible": False,
        "real_sellable": None,
        "corporate_action": "unverified",
        "suspension": "unverified",
        "trading_eligibility": "unknown",
        "initialization_allowed": decision == DECISIONS[0],
    }
    positions = []
    for market in RANGES:
        data = read_market(day, market)
        prices = {}
        mismatches = set()
        for bar in data:
            if bar["date"] != day.isoformat() or bar["order_book_id"] in prices:
                raise ValueError("日片错日或重复代码")
            symbol = bar["order_book_id"]
            prices[symbol] = bar
            if not symbol.endswith("." + market):
                mismatches.add(symbol.split(".")[0])
        rows = []
        for stock, target in sorted(prior["amounts_fen"].items()):
            exchange, code = stock
            if exchange != market:
                continue
            entry = position(stock, target, prices.get(f"{code}.{market}"))
            if entry["status"] == "missing_bar" and code in mismatches:
                entry["status"] = "identity_mismatch"
            entry["raw_weight"] = prior["raw_weights"][stock]
            rows.append(entry)
        statuses = Counter(row["status"] for row in rows)
        summary["markets"][market] = {
            "source_rows": len(prices),
            "other_suffix_rows": sum(not s.endswith("." + market) for s in prices),
            "targets": len(rows),
            "exact_matches": len(rows)
            - statuses["identity_mismatch"]
            - statuses["missing_bar"],
            "priced": sum(row["price_fen"] is not None for row in rows),
            "status": dict(statuses),
            "tick_adjusted": sum(row["tick_adjusted"] for row in rows),
            "target_fen": sum(row["target_fen"] for row in rows),
            "stock_fen": sum(row["amount_fen"] for row in rows),
            "residual_fen": sum(row["residual_fen"] for row in rows),
            "shares": sum(row["shares"] for row in rows),
        }
        positions.extend(rows)
    stock = sum(row["amount_fen"] for row in positions)
    cash = prior["cash_fen"] + sum(row["residual_fen"] for row in positions)
    if (
        stock + cash != NAV
        or cash < prior["cash_fen"]
        or len(positions) != len(prior["amounts_fen"])
    ):
        raise ValueError("股数或现金未对平")
    summary.update(
        stock_fen=stock, cash_fen=cash, residual_fen=cash - prior["cash_fen"]
    )
    return {"schema": SCHEMA, "summary": summary, "positions": positions}


def _file(root, decision):
    previous_day(decision)
    path = Path(root).resolve() / INDEX / decision.isoformat() / "inventory.json"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("库存路径重定向")
    return path


def load_inventory(root, decision, expected_sha256, *, initialize=False):
    day = previous_day(decision)
    if initialize and decision != DECISIONS[0]:
        raise ValueError("连续账簿仅允许首日初始化")
    if not _digest(expected_sha256):
        raise ValueError("缺库存摘要")
    raw = _file(root, decision).read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("库存摘要不符")
    payload = json.loads(raw)
    s = payload["summary"]
    if (
        payload["schema"] != SCHEMA
        or s["index"] != INDEX
        or s["target_sha256"] != TARGETS[decision]
        or s["date"] != decision.isoformat()
        or s["asof"] != day.isoformat()
        or s["formal_eligible"]
        or s["real_sellable"] is not None
    ):
        raise ValueError("库存身份不符")
    seen = set()
    stock = 0
    targets = 0
    for row in payload["positions"]:
        key = row["exchange"], row["code"]
        price = row["price_fen"]
        amount = _integer(row["amount_fen"])
        shares = _integer(row["shares"])
        target = _integer(row["target_fen"])
        if (
            key in seen
            or row["board"] != _board(key)
            or target != int(Decimal(row["raw_weight"]) * BUDGET)
            or amount + _integer(row["residual_fen"]) != target
            or shares
            != (_lot(key, target // _integer(price, 1)) if price is not None else 0)
            or (price is not None and _tick(_number(row["close_raw"])) != price)
            or amount != shares * (price or 0)
        ):
            raise ValueError("库存明细错误")
        seen.add(key)
        stock += amount
        targets += target
    if (
        targets > BUDGET
        or targets + _integer(s["target_cash_fen"]) != NAV
        or targets - stock != s["residual_fen"]
        or stock != s["stock_fen"]
        or stock + _integer(s["cash_fen"]) != NAV
    ):
        raise ValueError("库存现金错误")
    return {
        "date": decision,
        "asof": day,
        "positions": payload["positions"],
        "cash_fen": s["cash_fen"],
        "formal_eligible": False,
        "real_sellable": None,
        "usage": "initialize" if initialize else "diagnostic",
    }


def publish_inventory(prior_root, cache, output, *, fetch=False):
    reports = []
    for decision in DECISIONS:
        day = previous_day(decision)
        if fetch:
            load_for_join(prior_root, decision, TARGETS[decision])
            for market in RANGES:
                read_partition(cache, day, market, fetch_market)
        sources = {}

        def read(source_day, market, sources=sources):
            records, sources[market] = read_partition(cache, source_day, market)
            return records

        payload = simulate_snapshot(decision, prior_root, TARGETS[decision], read)
        payload["summary"]["sources"] = sources
        raw = encode(payload)
        digest = sha256(raw).hexdigest()
        commit_bytes(_file(output, decision), raw)
        load_inventory(output, decision, digest)
        reports.append({**payload["summary"], "inventory_sha256": digest})
    report = {
        "schema": SCHEMA,
        "days": reports,
        "formal_days": 0,
        "real_sellable_days": 0,
        "initialization_date": DECISIONS[0].isoformat(),
        "code_sha256": {
            name: sha256(
                Path(__file__).with_name(name).read_text(encoding="utf8").encode()
            ).hexdigest()
            for name in (
                "inventory.py",
                "close_pages.py",
                "prior.py",
                "day_source.py",
                "__init__.py",
            )
        },
    }
    path = Path(output) / "inventory-anonymous.json"
    commit_bytes(path, encode(report))
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prior", type=Path, required=True)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    try:
        path = publish_inventory(a.prior, a.cache, a.output, fetch=a.fetch)
    except Exception as exc:  # noqa: BLE001 -- 仅输出异常类型
        raise SystemExit(f"库存核验未完成 ({type(exc).__name__})") from None
    print(
        encode(
            {"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
        ).decode()
    )


if __name__ == "__main__":
    main()
