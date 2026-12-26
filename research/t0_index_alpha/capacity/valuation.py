"""四日固定股数的原价估值。仅用于无交易、无对冲、无分红的研究诊断。"""

import argparse
import json
from datetime import date
from hashlib import sha256
from pathlib import Path

from . import _board, _digest, _integer
from .close_pages import RANGES, fetch_market, read_partition
from .day_source import INDEX, commit_bytes, encode
from .inventory import _number, _tick, load_inventory
from .prior import BUDGET, DECISIONS, NAV, previous_day

FIRST = DECISIONS[0]
SCHEMA = "csi2000-frozen-v1"
# 独立签收。读取首日或某日收盘不需要读取下一日的库存文件。
LOCKS = {
    date.fromisoformat(
        "2024-09-25"
    ): "35815c9f4448d287c4d657046bf56d5625c40d347523e81f657a42206cfb22d9",
    date.fromisoformat(
        "2024-09-26"
    ): "175648712e4530819f4adacf0fd2e5ecdfdbb149833f0da6af40a73a2d307dae",
    date.fromisoformat(
        "2024-09-27"
    ): "79f841e2bbf06eb6d656031203d8e518ad92c9dddc3a3839a4139366776f1eb5",
    date.fromisoformat(
        "2024-09-30"
    ): "cbbbf3ceeaa75ff039c6cf67492636dfba468072803abada908dab2b49768389",
}
CLOSES = {
    (
        date.fromisoformat("2024-09-25"),
        "XSHG",
    ): "320de6532658d8f2c13c7dd14644f93a06904941dbac5dc786e3d0ac22b75ab5",
    (
        date.fromisoformat("2024-09-25"),
        "XSHE",
    ): "0e361eb61f36cdb1a23e9598dceacbc5c2d1470b11b1cf14edf977bcfc22942d",
    (
        date.fromisoformat("2024-09-26"),
        "XSHG",
    ): "2574d4e24a286b920ef97b8b305782819863716397656acf1c23250b27f1f5ae",
    (
        date.fromisoformat("2024-09-26"),
        "XSHE",
    ): "b5f5e89105e0d191ee8199ef3970e92fe8b348a659405d58d040aa6ce1af5dea",
    (
        date.fromisoformat("2024-09-27"),
        "XSHG",
    ): "c48381d9528422d9cea08ae80985b1fe9cec937ea2b9fad8d6e7752ada10306f",
    (
        date.fromisoformat("2024-09-27"),
        "XSHE",
    ): "d28e79d01103ac3427bbaa3534ae99e4d8d3efd28d097b65cf88c47cba1c10a9",
}


def _category(r):
    market, code = r["exchange"], r["code"]
    board = _board((market, code))
    minimum, step, cap = {
        "star": (200, 1, 100000),
        "chinext": (100, 100, 300000),
        "main": (100, 100, 1000000),
    }[board]
    price = r["price_fen"]
    target = _integer(r["target_fen"])
    if price is None:
        qty = 0
        reason = "zero_volume" if r["status"] == "zero_volume" else "unpriced"
    else:
        n = target // _integer(price, 1)
        qty = min(n // step * step, cap) if n >= minimum else 0
        reason = "below_minimum" if n < minimum else "order_limit" if n > cap else "lot"
    if (
        r["shares"] != qty
        or r["amount_fen"] != qty * (price or 0)
        or r["residual_fen"] != target - r["amount_fen"]
        or r["board"] != board
    ):
        raise ValueError("分项股数或成本错误")
    return reason


def audit_cash(snapshot):
    markets = {}
    total = 0
    for market in RANGES:
        rows = [r for r in snapshot["positions"] if r["exchange"] == market]
        stats = {
            "rows": len(rows),
            "star_count": 0,
            "star_non_round_lots": 0,
            "target_fen": 0,
            "stock_fen": 0,
        }
        for key in ("lot", "order_limit", "below_minimum", "zero_volume", "unpriced"):
            stats[key + "_fen"] = stats[key + "_rows"] = 0
        for row in rows:
            reason = _category(row)
            stats[reason + "_rows"] += 1
            stats[reason + "_fen"] += row["residual_fen"]
            stats["target_fen"] += row["target_fen"]
            stats["stock_fen"] += row["amount_fen"]
            if row["board"] == "star":
                stats["star_count"] += 1
                stats["star_non_round_lots"] += int(row["shares"] % 100 != 0)
        total += stats["target_fen"]
        markets[market] = stats
    residual = sum(r["residual_fen"] for r in snapshot["positions"])
    if (
        total > BUDGET
        or NAV - total + residual != snapshot["cash_fen"]
        or sum(x["rows"] for x in markets.values()) != len(snapshot["positions"])
    ):
        raise ValueError("分项留现不平")
    return {
        "markets": markets,
        "base_cash_fen": NAV - BUDGET,
        "weight_residual_fen": BUDGET - total,
        "target_cash_fen": NAV - total,
        "quantity_residual_fen": residual,
        "cash_fen": snapshot["cash_fen"],
    }


def _header(day, kind):
    previous_day(day)
    return {
        "schema": SCHEMA,
        "date": day.isoformat(),
        "kind": kind,
        "index": INDEX,
        "initial_inventory_sha256": LOCKS[FIRST],
        "formal_eligible": False,
        "historical_receipt": None,
        "real_sellable": None,
    }


def initial(old):
    first = load_inventory(
        Path(old) / "inventory", FIRST, LOCKS[FIRST], initialize=True
    )
    audit_cash(first)
    return {
        **_header(FIRST, "initial"),
        "asof": first["asof"].isoformat(),
        "cash_fen": first["cash_fen"],
        "nav_fen": NAV,
        "rows": first["positions"],
    }


def change(q, previous, ref, close):
    base = ref["prev_close_fen"]

    def diff(a, b):
        if not q:
            return 0
        return None if a is None or b is None else q * (a - b)

    return {
        "reference_gap_fen": diff(base, previous),
        "from_reference_fen": diff(close, base),
        "price_change_fen": diff(close, previous),
        "market_value_fen": diff(close, 0),
    }


def _file(root, day, kind):
    previous_day(day)
    path = Path(root).resolve() / day.isoformat() / (kind + ".json")
    if path.resolve() != path:
        raise ValueError("估值路径重定向")
    return path


def _load(root, day, kind, digest):
    if not _digest(digest):
        raise ValueError("缺签收摘要")
    raw = _file(root, day, kind).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("分区摘要错误")
    obj = json.loads(raw)
    if any(obj[k] != v for k, v in _header(day, kind).items()):
        raise ValueError("日期或用途错误")
    return obj


def load_initial(root, expected_sha256):
    return _load(root, FIRST, "initial", expected_sha256)


def load_reference(root, day, expected_sha256):
    """先验参考假设。仅含当日申报参考价和涨跌停，不提供可交易判断。"""
    return _load(root, day, "reference", expected_sha256)


def load_end(root, day, expected_sha256):
    """日终只读，权重分子是 market_value_fen，分母是 nav_fen。"""
    return _load(root, day, "end", expected_sha256)


def _save(root, day, obj):
    raw = encode(obj)
    commit_bytes(_file(root, day, obj["kind"]), raw)
    return sha256(raw).hexdigest()


def _read(old, cache, day, kind, fetch):
    previous_day(day)
    sources = {}
    rows = {}
    for m in RANGES:
        if kind == "close":
            values, source = read_partition(
                Path(old) / "anchors/raw/reference", day, m, expected=CLOSES[day, m]
            )
        else:
            values, source = read_partition(
                cache, day, m, fetch_market if fetch else None, kind=kind
            )
        sources[m] = source
        for r in values:
            symbol = r["order_book_id"]
            if symbol.endswith("." + m):
                rows[m, symbol.split(".")[0]] = r
    return rows, sources


def _key(row):
    return row["exchange"], row["code"]


def _reference(old, cache, day, init, fetch):
    data, sources = _read(old, cache, day, "reference", fetch)
    rows = []
    for p in init["rows"]:
        market, code = _key(p)
        item = data.get((market, code), {})
        row = {
            "exchange": market,
            "code": code,
            "halted": None,
            "trading_eligible": None,
        }
        for field in ("prev_close", "limit_up", "limit_down"):
            row[field + "_fen"] = _tick(_number(item.get(field)))
        lo, base, hi = (
            row[f + "_fen"] for f in ("limit_down", "prev_close", "limit_up")
        )
        row["valid_prices"] = None not in (lo, base, hi) and lo <= base <= hi
        rows.append(row)
    return {**_header(day, "reference"), "sources": sources, "rows": rows}


TOTALS = (
    "market_value_fen",
    "reference_gap_fen",
    "from_reference_fen",
    "price_change_fen",
)


def _totals(rows):
    out = {}
    for k in TOTALS:
        known = [r[k] for r in rows if r[k] is not None]
        out[k] = sum(known) if len(known) == len(rows) else None
    return out


def _end(old, cache, day, init, ref, previous, fetch):
    kind = "end_close" if day == DECISIONS[-1] else "close"
    prices, sources = _read(old, cache, day, kind, fetch)
    factors, events = _read(old, cache, day, "factor", fetch)
    rows = []
    for p, r in zip(init["rows"], ref["rows"], strict=True):
        key = _key(p)
        if key != _key(r):
            raise ValueError("估值与参考身份错位")
        bar = prices.get(key, {})
        raw = bar.get("close")
        px = _tick(_number(raw))
        before = previous[key]
        base = r["prev_close_fen"]
        q = p["shares"]
        rows.append(
            {
                "exchange": key[0],
                "code": key[1],
                "shares": q,
                "initial_cost_fen": p["amount_fen"],
                "previous_mark_fen": before,
                "prev_close_fen": base,
                "close_fen": px,
                "close_raw": raw,
                "reference_mismatch": None
                if base is None or before is None
                else base != before,
                "factor_observed": key in factors,
                "factor_raw": factors.get(key, {}).get("ex_cum_factor"),
                "action_confirmed": None,
                **change(q, before, r, px),
            }
        )
    totals = _totals(rows)
    stock = totals["market_value_fen"]
    nav = None if stock is None else stock + init["cash_fen"]
    return {
        **_header(day, "end"),
        "close_sources": sources,
        "factor_sources": events,
        "cash_fen": init["cash_fen"],
        "nav_fen": nav,
        **totals,
        "rows": rows,
    }


def _summary(end, ref):
    out = {k: end[k] for k in ("date", "cash_fen", "nav_fen", *TOTALS)}
    out["markets"] = {}
    for market in RANGES:
        rows = [r for r in end["rows"] if r["exchange"] == market]
        out["markets"][market] = {
            **_totals(rows),
            "count": len(rows),
            "missing_close": sum(r["close_fen"] is None for r in rows),
            "missing_previous": sum(r["previous_mark_fen"] is None for r in rows),
            "invalid_reference": sum(
                not r["valid_prices"] for r in ref["rows"] if r["exchange"] == market
            ),
            "unmatched_reference_values": sum(
                r["prev_close_fen"] is None for r in rows
            ),
            "reference_mismatches": sum(r["reference_mismatch"] is True for r in rows),
            "factor_rows": sum(r["factor_observed"] for r in rows),
            "mismatches_with_factor": sum(
                r["reference_mismatch"] is True and r["factor_observed"] for r in rows
            ),
            "mismatch_cost_fen": sum(
                r["initial_cost_fen"] for r in rows if r["reference_mismatch"] is True
            ),
        }
    return out


def publish(old, cache, out, *, fetch=False):
    if any(Path(p).resolve().is_relative_to(Path(old).resolve()) for p in (cache, out)):
        raise ValueError("旧目录只读")
    init = initial(old)
    initial_sha = _save(out, FIRST, init)
    # 零量行有原始报价时仍核对前收，模拟持仓数量不变。
    previous = {_key(p): _tick(_number(p["close_raw"])) for p in init["rows"]}
    prev_nav = NAV
    days = []
    for day in DECISIONS:
        ref = _reference(old, cache, day, init, fetch)
        ref_sha = _save(out, day, ref)
        end = _end(old, cache, day, init, ref, previous, fetch)
        end["reference_sha256"] = ref_sha
        end["previous_sha256"] = days[-1]["end_sha256"] if days else initial_sha
        if (
            prev_nav is not None
            and end["nav_fen"] is not None
            and prev_nav + end["price_change_fen"] != end["nav_fen"]
        ):
            raise ValueError("跨日估值不平")
        if (
            end["reference_gap_fen"] is not None
            and end["from_reference_fen"] is not None
            and end["reference_gap_fen"] + end["from_reference_fen"]
            != end["price_change_fen"]
        ):
            raise ValueError("前收差额拆分不平")
        end_sha = _save(out, day, end)
        prev_nav = end["nav_fen"]
        previous = {_key(r): r["close_fen"] for r in end["rows"]}
        days.append(
            {
                **_summary(end, ref),
                "end_sha256": end_sha,
                "reference_sha256": ref_sha,
                "sources": {
                    "reference": ref["sources"],
                    "factor": end["factor_sources"],
                    "close": end["close_sources"],
                },
            }
        )
    # 独立快照仅供分项核算，绝不用于更新连续账户。
    audits = [
        {
            "date": d.isoformat(),
            "sha256": LOCKS[d],
            **audit_cash(load_inventory(Path(old) / "inventory", d, LOCKS[d])),
        }
        for d in DECISIONS
    ]
    report = {
        "schema": SCHEMA,
        "initial_sha256": initial_sha,
        "days": days,
        "snapshot_audits": audits,
        "formal_days": 0,
        "assumptions": [
            "fixed_shares",
            "fixed_cash",
            "no_dividends",
            "no_trades",
            "no_hedge",
            "unadjusted_close",
            "unverified_reference_availability",
        ],
        "code_sha256": {
            name: sha256(
                Path(__file__).with_name(name).read_text(encoding="utf8").encode()
            ).hexdigest()
            for name in (
                "valuation.py",
                "close_pages.py",
                "inventory.py",
                "prior.py",
                "day_source.py",
                "__init__.py",
            )
        },
    }
    path = Path(out) / "valuation-anonymous.json"
    commit_bytes(path, encode(report))
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("old", "cache", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--fetch", action="store_true")
    args = p.parse_args()
    try:
        path = publish(args.old, args.cache, args.output, fetch=args.fetch)
    except Exception as exc:  # noqa: BLE001 -- 不输出逐股信息
        raise SystemExit(f"估值未完成 ({type(exc).__name__})") from None
    print(sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
