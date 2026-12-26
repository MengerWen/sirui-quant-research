"""开盘前库存凭证与开发期单日投影对接。只生成调仓需求，不模拟成交。"""

import argparse
import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType

from . import (
    PPB,
    PPM,
    Account,
    Release,
    Stock,
    _board,
    _digest,
    _exchange_stock,
    _integer,
    _lot,
    _session_end,
    _stamp,
    known_weights,
    usable_codes,
)
from .day_source import INDEX, commit_bytes, encode
from .inventory import _number, _tick
from .prior import NAV
from .projection import (
    CALENDAR,
    DAYS,
    FIELDS,
    HISTORY,
    PREV,
    bind,
    document,
    projected,
    sha,
    sources,
)

PROOFS = (
    "members",
    "weights",
    "listing",
    "halt",
    "action",
    "reference",
    "lot",
    "settlement",
    "sellable",
)
ROW = {
    "stock",
    "listed_date",
    "de_listed_date",
    "halted",
    "action",
    "reference",
    "previous_close",
    "factor",
    "limit_up",
    "limit_down",
    "sellable",
    "lot",
}


@dataclass(frozen=True)
class Carry:
    day: date
    cash: int
    held: Mapping[Stock, int]

    @property
    def digest(self):
        return sha(encode([str(self.day), self.cash, sorted(self.held.items())]))


def _seed_mismatches(held, certified):
    """逐股核对交收凭证，停牌只改变当日可交易数量。"""
    return sum(
        type(certified.get(k)) is not int or certified[k] != q for k, q in held.items()
    )


@dataclass(frozen=True)
class Opening:
    issues: Counter
    state: Carry | None = None
    account: Account | None = None
    release: Release | None = None
    marks: dict | None = None
    delta: dict | None = None
    limits: dict | None = None
    suspended: frozenset[Stock] = frozenset()
    certified_sellable: Mapping[Stock, int] | None = None
    target_shares: Mapping[Stock, int] | None = None

    def price_limits(self):
        if self.account is None:
            raise ValueError("当日无法接入账簿")
        return tuple({k[1]: v[i] / 100 for k, v in self.limits.items()} for i in (0, 1))

    def seed(self):
        """仅首次可传给 ledger.account.Seed。其初始股数全部视作已交收。"""
        if (
            self.issues
            or self.account is None
            or self.state is None
            or self.state.day != DAYS[0]
            or self.certified_sellable is None
            or _seed_mismatches(self.state.held, self.certified_sellable)
            or any(
                self.account.sellable.get(k) != (0 if k in self.suspended else q)
                for k, q in self.state.held.items()
            )
        ):
            raise ValueError("不可初始化")
        return {
            "cash": self.state.cash / 100,
            "shares": {k[1]: q for k, q in self.state.held.items()},
            "marks": {k[1]: p / 100 for k, (p, _) in self.marks.items()},
        }


def _stock(key, day):
    stock = _exchange_stock(tuple(key), day)
    usable_codes(day, [stock[1]])
    return stock


def _time(pair):
    return _stamp((date.fromisoformat(pair[0]), pair[1]))


def _release(raw, at, proofs):
    day = at[0]
    if (
        not raw
        or not _digest(proofs.get("weights"))
        or not _digest(proofs.get("members"))
    ):
        return None
    if proofs["weights"].lower() == proofs["members"].lower():
        return None
    try:
        release = Release(
            raw["index"],
            _time(raw["published"]),
            _time(raw["received"]),
            _time(raw["effective"]),
            date.fromisoformat(raw["valid_through"]),
            proofs["weights"],
            tuple(_stock(k, day) for k in raw["members"]),
            tuple((_stock(k, day), w) for k, w in raw["weights_ppb"]),
            code_day=day,
        )
        return known_weights(INDEX, at, [release])
    except (KeyError, ValueError, TypeError, IndexError):
        return None


def _settle(day, ledger, prior):
    """只接已结清的现货账簿净变动，含成本。仅首日接受初值。"""
    first = day == DAYS[0]
    if first:
        if prior is not None or set(ledger) != {"cash_fen", "shares"}:
            raise ValueError("缺首次初始化")
        cash = _integer(ledger["cash_fen"])
        held = {}
        updates = ledger["shares"]
    else:
        if (
            set(ledger) != {"changes", "cash_delta_fen", "parent_sha256"}
            or prior.day != PREV[day]
            or ledger["parent_sha256"] != prior.digest
        ):
            raise ValueError("结算不连续或重复初始化")
        change = ledger["cash_delta_fen"]
        if type(change) is not int:
            raise ValueError("现金净变动须为整数分")
        cash = _integer(prior.cash + change)
        held = prior.held.copy()
        updates = ledger["changes"]
    seen = set()
    for key, qty in updates:
        stock = _stock(key, PREV[day])
        if stock in seen or type(qty) is not int:
            raise ValueError("结算股数重复或非整数")
        seen.add(stock)
        held[stock] = _integer(held.get(stock, 0) + qty)
        if not held[stock]:
            del held[stock]
    return Carry(day, cash, MappingProxyType(held))


def _check(row, day, stock, project, held, issues):
    px = _tick(_number(row.get("reference")))
    up, down = (_tick(_number(row.get(k))) for k in ("limit_up", "limit_down"))
    if px is None or px != _tick(_number(row.get("previous_close"))):
        issues["reference"] += 1
    if not up or not down or not px or not down <= px <= up:
        issues["limits"] += 1
    factor = row.get("factor")
    if type(factor) not in (int, float) or not math.isfinite(factor) or factor <= 0:
        issues["factor"] += 1
    if stock[0] == "XSHE":
        if stock not in project:
            issues["projection"] += 1
        else:
            f, ref, retired, executable, _ = project[stock]
            if (
                f != factor
                or ref != row.get("reference")
                or retired != 0
                or executable != 1
            ):
                issues["projection_conflict"] += 1
    listed = row.get("listed_date")
    retired = row.get("de_listed_date")
    if (
        not listed
        or date.fromisoformat(listed) >= day
        or "de_listed_date" not in row
        or (retired is not None and date.fromisoformat(retired) <= day)
    ):
        issues["listing"] += 1
    if type(row.get("halted")) is not bool:
        issues["halt"] += 1
    if row.get("action") != "none":
        issues["action"] += 1
    qty = row.get("sellable")
    if type(qty) is not int or not 0 <= qty <= held:
        issues["sellable"] += 1
    expected = [200, 1] if _board(stock) == "star" else [100, 100]
    if row.get("lot") != expected or any(type(v) is not int for v in row["lot"]):
        issues["lot"] += 1
    return px, (up, down)


def adapt(day, ns, packet, project, prior=None):
    """将一个决策日前已独立签收的记录转成容量接口。缺证不能生成可用账户。"""
    bind(day, packet)
    at = _stamp((day, ns))
    _session_end(ns)
    if not packet.get("received"):
        return Opening(Counter(received=1))
    received = _time(packet["received"])
    if received[0] != day or received > at:
        return Opening(Counter(received=1))
    proofs = packet.get("proofs", {})
    issues = Counter(k for k in PROOFS if not _digest(proofs.get(k)))
    release = _release(packet.get("release"), at, proofs)
    if release is None or release.received > received:
        issues["weights"] = 1
        release = None
    weights = dict(release.weights_ppb) if release else {}
    rows = {}
    for row in packet.get("rows", []):
        if row.keys() - ROW:
            raise ValueError("非事前字段")
        stock = _stock(row["stock"], day)
        if stock in rows:
            raise ValueError("重复证券")
        rows[stock] = row
    if day != DAYS[0] and prior is None:
        issues["carry"] += 1
    if packet.get("ledger") is None:
        issues["settlement"] = 1
    state = None
    if not issues["carry"] and not issues["settlement"]:
        state = _settle(day, packet["ledger"], prior)
    held = state.held if state else {}
    for k in held:
        try:
            _exchange_stock(k, day)
        except ValueError:
            issues["action"] += 1
    missing = (held.keys() | weights.keys()) - rows.keys()
    if missing:
        issues["missing_rows"] = len(missing)
    marks, limits, certified = {}, {}, {}
    suspended = set()
    for k in sorted(rows.keys() & (held.keys() | weights.keys())):
        px, limits[k] = _check(rows[k], day, k, project, held.get(k, 0), issues)
        marks[k] = (px, received[1])
        certified[k] = rows[k].get("sellable")
        if rows[k].get("halted") is True:
            suspended.add(k)
    if day == DAYS[0] and (mismatches := _seed_mismatches(held, certified)):
        issues["seed_settlement"] = mismatches
    if issues:
        return Opening(issues)
    nav = state.cash + sum(q * marks[k][0] for k, q in held.items())
    if nav <= 0 or (day == DAYS[0] and nav != NAV):
        raise ValueError("首日净资产或账簿金额错误")
    sellable = {k: 0 if k in suspended else q for k, q in certified.items()}
    account = Account(INDEX, at, nav, state.cash, held.copy(), sellable)
    target_shares, delta = {}, {}
    for k, (price, _) in marks.items():
        target = nav * account.spot_ppm * weights.get(k, 0) // (PPM * PPB)
        target_shares[k] = target // price
        gap = target_shares[k] - held.get(k, 0)
        delta[k] = _lot(k, gap) if gap > 0 else -_lot(k, min(-gap, sellable[k]))
        if k in suspended:
            delta[k] = 0
    return Opening(
        issues,
        state,
        account,
        release,
        marks,
        delta,
        limits,
        frozenset(suspended),
        certified_sellable=MappingProxyType(certified),
        target_shares=MappingProxyType(target_shares),
    )


def iter_inputs(root, pin, days, ns):
    """顺序产生已验库存与证明摘要，始终只保留一天及前一份账簿。"""
    _session_end(_integer(ns))
    if _integer(days) != len(DAYS) and not 3 <= days <= 16:
        raise ValueError("限工程门或完整开发期")
    records, codes = sources(root, pin)
    prior = None
    for day in DAYS[:days]:
        record = records[str(day)]
        panel = {}
        if record is None:
            result = Opening(Counter((*PROOFS, "projection", "opening")))
        else:
            panel = projected(root, day, record, codes)
            if record.get("opening_sha256") is None:
                result = Opening(Counter((*PROOFS, "opening")))
            else:
                packet = document(
                    root / "opening" / f"{day}.json", record["opening_sha256"]
                )
                result = adapt(day, ns, packet, panel, prior)
        prior = result.state
        positive = [v for v in panel.values() if math.isfinite(v[4]) and v[4] > 0]
        usable = sum(
            math.isfinite(f)
            and f > 0
            and _tick(_number(p)) is not None
            and r == 0
            and x == 1
            for f, p, r, x, _ in positive
        )
        report = {
            "day": str(day),
            "previous": str(PREV[day]),
            "decision_ns": ns,
            "source_sha256": sha(
                encode(
                    [
                        record["key_sha"],
                        [record["column_sha"][j] for j in FIELDS],
                        record.get("opening_sha256"),
                    ]
                )
            )
            if record
            else None,
            "xshe_rows": len(panel),
            "proxy_positive": len(positive),
            "proxy_zero": sum(v[4] == 0 for v in panel.values()),
            "proxy_invalid": sum(
                not math.isfinite(v[4]) or v[4] < 0 for v in panel.values()
            ),
            "suspended": len(result.suspended),
            "proxy_reference_ok": usable,
            "issues": dict(result.issues),
            "ready": result.account is not None,
        }
        if result.account:
            account = result.account
            parts = [
                [
                    k,
                    account.held.get(k, 0),
                    account.sellable[k],
                    result.delta[k],
                    result.marks[k][0],
                    result.limits[k],
                ]
                for k in result.delta
            ]
            report.update(
                nav_fen=account.nav_fen,
                cash_fen=account.free_fen,
                held=len(account.held),
                positive=len(result.release.members),
                rebalance=sum(q != 0 for q in result.delta.values()),
                inventory_sha256=sha(encode(parts)),
                state_sha256=result.state.digest,
            )
        yield result, report


def run(root, pin, output, days, ns):
    if output.resolve() != output.absolute() or output.resolve() == root.resolve():
        raise ValueError("输出目录重定向或与输入相同")
    missing = Counter()
    ready = 0
    parent = None
    for result, report in iter_inputs(root, pin, days, ns):
        missing.update(result.issues.keys())
        ready += int(report["ready"])
        report["parent_sha256"] = parent
        raw = encode(report)
        commit_bytes(output / (report["day"] + ".json"), raw)
        parent = sha(raw)
    summary = {
        "history": HISTORY,
        "calendar_sha256": CALENDAR,
        "manifest_sha256": pin,
        "days": days,
        "ready": ready,
        "missing_days": dict(missing),
        "last_sha256": parent,
    }
    commit_bytes(output / f"summary-{days}.json", encode(summary))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--days", type=int, required=True)
    parser.add_argument("--decision-ns", type=int, required=True)
    args = parser.parse_args()
    summary = run(
        args.root, args.manifest_sha256, args.output, args.days, args.decision_ns
    )
    print(encode(summary).decode())
    return 0 if summary["ready"] == args.days else 2


if __name__ == "__main__":
    raise SystemExit(main())
