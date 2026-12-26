"""全市场申请冻结后的指数容量诊断。"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

Stamp = tuple[date, int]
Stock = tuple[str, str]


@dataclass(frozen=True)
class Release:
    index: str
    published: Stamp
    received: Stamp
    effective: Stamp
    valid_through: date
    source_sha256: str
    members: tuple[Stock, ...]
    weights_ppb: tuple[tuple[Stock, int], ...]
    code_space: str = "exchange"
    code_day: date | None = None


PPB = 10**9
PPM = 10**6
SECOND = 10**9
START, END = date(2024, 1, 2), date(2025, 9, 30)


def _integer(n: int, minimum: int = 0) -> int:
    if type(n) is not int or n < minimum:
        raise ValueError("整数超界")
    return n


def _stamp(stamp: Stamp) -> Stamp:
    day, ns = stamp
    if type(day) is not date or day > END or _integer(ns) >= 86400 * SECOND:
        raise ValueError("时点超界")
    return stamp


def _board(stock: Stock) -> str:
    exchange, code = stock
    if re.fullmatch(r"[0-9]{6}", code):
        if exchange == "XSHG":
            if code.startswith(("688", "689")):
                return "star"
            if code.startswith(("600", "601", "603", "605")):
                return "main"
        if exchange == "XSHE":
            if code.startswith("30"):
                return "chinext"
            if code.startswith(("000", "001", "002", "003")):
                return "main"
    raise ValueError("证券与市场不符")


_OLD = ("XSHE", "300114")
_NEW = ("XSHE", "302132")
_CHANGE = date(2025, 2, 17)


def _exchange_stock(stock: Stock, day: date, space: str = "exchange") -> Stock:
    _board(stock)
    if space not in ("exchange", "rq_normalized"):
        raise ValueError("缺少代码口径")
    if stock not in (_OLD, _NEW):
        return stock
    active = _OLD if day < _CHANGE else _NEW
    if stock != (_NEW if space == "rq_normalized" else active):
        raise ValueError("代码与日期或来源不符")
    return active


def _weights_at(release: Release, day: date):
    # 只转换同一证券在有效权重内的身份，保留原件代码与原始生效时间。
    code_day = release.code_day or release.effective[0]
    if code_day > day:
        raise ValueError("权重代码日期超前")
    result = {}
    for stock, weight in release.weights_ppb:
        code = _exchange_stock(stock, code_day, release.code_space)
        if code == _OLD and day >= _CHANGE:
            code = _NEW
        if code in result:
            raise ValueError("同一证券重复权重")
        result[code] = weight
    return result


def _digest(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value) is not None


def known_weights(index: str, at: Stamp, releases: Iterable[Release]) -> Release | None:
    """先取最新已知生效版本，再审完整性。过期、冲突或缺证不回退。"""
    if _stamp(at)[0] < START or not index:
        raise ValueError("指数或日期无效")
    versions = [
        r
        for r in releases
        if r.index == index
        and max(_stamp(r.published), _stamp(r.received), _stamp(r.effective)) <= at
    ]
    if not versions:
        return None

    def key(r):
        return r.effective, r.published, r.received

    current = max(versions, key=key)
    if any(key(r) == key(current) and r != current for r in versions):
        raise ValueError("同一版本存在冲突")
    if current.valid_through < at[0]:
        return None
    weights = dict(current.weights_ppb)
    if (
        current.received < current.published
        or not _digest(current.source_sha256)
        or len(weights) != len(current.weights_ppb)
        or len(weights) != len(current.members)
        or set(weights) != set(current.members)
        or sum(_integer(w, 1) for w in weights.values()) != PPB
    ):
        raise ValueError("成分、权重或发布证据无效")
    _weights_at(current, at[0])
    return current


@dataclass(frozen=True)
class Account:
    index: str
    at: Stamp
    nav_fen: int
    free_fen: int
    held: Mapping[Stock, int]
    sellable: Mapping[Stock, int]
    spot_ppm: int = 970_000


@dataclass(frozen=True)
class Intent:
    at: Stamp
    stock: Stock
    event_id: str
    model_id: str
    side: str
    sequence: int
    shares: int
    limit_fen: int
    upper_fen: int
    source_received_ns: int
    feature_available_ns: int
    fold: str
    label_matured: date
    test_start: date
    source_sha256: str
    tradable: bool | None

    @property
    def key(self):
        return (
            self.at[0],
            *self.stock,
            self.at[1],
            self.event_id,
            self.model_id,
            self.side,
        )


def _session_end(ns: int) -> int:
    if 34200 * SECOND <= ns < 41400 * SECOND:
        return 41400 * SECOND
    if 46800 * SECOND <= ns < 53820 * SECOND:
        return 53820 * SECOND
    raise ValueError("不在连续竞价时段")


def _eligible(i: Intent, at: Stamp) -> str:
    _exchange_stock(i.stock, at[0])
    _integer(i.sequence)
    _integer(i.shares, 1)
    if (
        i.at != at
        or not i.event_id
        or not i.model_id
        or i.side not in ("buy", "sell")
        or _integer(i.limit_fen, 1) > _integer(i.upper_fen, 1)
    ):
        raise ValueError("意图键或限价无效")
    if None in (
        i.source_received_ns,
        i.feature_available_ns,
        i.label_matured,
        i.test_start,
    ):
        return "missing_evidence"
    if not (
        _integer(i.source_received_ns) <= _integer(i.feature_available_ns) <= at[1]
        and i.label_matured < i.test_start <= at[0]
    ):
        raise ValueError("特征或标签时间泄漏")
    if not i.fold or not _digest(i.source_sha256):
        return "missing_evidence"
    return "" if i.tradable is True else "not_tradable"


def _lot(stock: Stock, shares: int) -> int:
    board = _board(stock)
    if board == "star":
        return min(shares, 100_000) if shares >= 200 else 0
    return min(shares // 100 * 100, 300_000 if board == "chinext" else 1_000_000)


def _tracking(account, weights, prices):
    # 加入非股票净资产一项，避免将持有现金造成的单边偏离减半。
    actual = {s: q * prices[s] for s, q in account.held.items()}
    nav = account.nav_fen
    exposure = sum(actual.values())

    def distance(target):
        gaps = [
            actual.get(s, 0) * PPB * PPM - nav * target * weights.get(s, 0)
            for s in actual.keys() | weights.keys()
        ]
        return (sum(map(abs, gaps)) + abs(sum(gaps))) * 5000 / (nav * PPB * PPM)

    return {
        "active_share_bp": distance(PPM),
        "spot_target_gap_bp": distance(account.spot_ppm),
        "stock_exposure_bp": exposure * 10000 / nav,
        "outside_index_fen": sum(v for s, v in actual.items() if s not in weights),
    }


def _ceil_fee(amount, ppm):
    return (amount * ppm + PPM - 1) // PPM


def _cash_terms(side, gross, upper_value, buy_ppm, sell_ppm):
    if side == "buy":
        fee = _ceil_fee(gross, buy_ppm)
        return gross + fee, 0, fee
    reserve = upper_value + _ceil_fee(upper_value, buy_ppm)
    fee = _ceil_fee(gross, sell_ppm)
    return reserve - gross + fee, reserve, fee


def _fund(i, shares, free, buy_ppm, sell_ppm):
    # 买先按委托上限，卖先按最低净卖款抵扣涨停含费备款。逐单费用向上取分。
    def cost(q):
        return _cash_terms(i.side, q * i.limit_fen, q * i.upper_fen, buy_ppm, sell_ppm)

    lo, hi = 0, shares
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if cost(mid)[0] <= free:
            lo = mid
        else:
            hi = mid - 1
    count = _lot(i.stock, lo)
    return count, *cost(count)[:2]


STAGES = ("demand", "eligible", "member", "inventory", "cash")


def _allocate(account, release, orders, prices, buy_ppm, sell_ppm):
    weights = _weights_at(release, account.at[0]) if release else {}
    left = dict(account.sellable)
    free = account.free_fen
    rows = []
    totals = dict.fromkeys(STAGES, 0)
    for i, reason in orders:
        stock = i.stock
        eligible = 0 if reason else i.shares
        member = eligible if stock in weights else 0
        inventory = _lot(stock, min(member, left.get(stock, 0)))
        cash, used, cover = _fund(i, inventory, free, buy_ppm, sell_ppm)
        left[stock] = left.get(stock, 0) - cash
        free -= used
        if not reason:
            if release is None:
                reason = "missing_release"
            elif not member:
                reason = "outside_index"
            elif not inventory:
                reason = "inventory_or_lot"
            elif cash < inventory:
                reason = "cash"
            elif inventory < member:
                reason = "inventory_or_lot"
        row = {
            "key": i.key,
            "demand": i.shares,
            "eligible": eligible,
            "member": member,
            "inventory": inventory,
            "cash": cash,
            "cash_used_fen": used,
            "buyback_fen": cover,
            "reason": reason,
            "mark_fen": prices[stock],
            "limit_fen": i.limit_fen,
            "upper_fen": i.upper_fen,
            "weight_ppb": weights.get(stock),
        }
        row["target_fen"] = (
            account.nav_fen * account.spot_ppm * weights.get(stock, 0) // (PPM * PPB)
            if release
            else None
        )
        rows.append(row)

    # 资金不足时，多单可能看到同一份未用老股。先保留已申报的股数，再按优先级归属余量。
    for row, (i, _) in zip(rows, orders, strict=True):
        stock = i.stock
        extra = (
            _lot(stock, min(row["inventory"], row["cash"] + left[stock])) - row["cash"]
        )
        left[stock] -= extra
        row["inventory"] = row["cash"] + extra
        if row["member"] > row["inventory"] and not extra:
            row["reason"] = "inventory_or_lot"
        for stage in STAGES:
            totals[stage] += row[stage] * prices[stock]
    return {
        "at": account.at,
        "buy_ppm": buy_ppm,
        "sell_ppm": sell_ppm,
        "release": release,
        "rows": rows,
        "totals_fen": totals,
        "cash_used_fen": account.free_fen - free,
        "free_left_fen": free,
        "tracking": _tracking(account, weights, prices) if release else None,
    }


def compare(
    at: Stamp,
    intents: Iterable[Intent],
    accounts: Iterable[Account],
    releases: Iterable[Release],
    marks: Mapping[Stock, tuple[int, int]],
    *,
    buy_ppm: int,
    sell_ppm: int,
    marks_space: str = "exchange",
) -> dict:
    """同一决策批，价格为分，费率为百万分数。marks 传当日价格及实收纳秒。"""
    if _stamp(at)[0] < START or max(_integer(buy_ppm), _integer(sell_ppm)) >= PPM:
        raise ValueError("日期或费率无效")
    _session_end(at[1])
    orders = [(i, _eligible(i, at)) for i in intents]
    if (
        len({i.key for i, _ in orders}) != len(orders)
        or len({i.model_id for i, _ in orders}) > 1
    ):
        raise ValueError("意图重复或模型混用")
    upper = {}
    for i, _ in orders:
        if upper.setdefault(i.stock, i.upper_fen) != i.upper_fen:
            raise ValueError("同股涨停价矛盾")
    orders.sort(key=lambda pair: (pair[0].sequence, pair[0].key))
    prices = {}
    for raw, (price, received) in marks.items():
        stock = _exchange_stock(raw, at[0], marks_space)
        if stock in prices:
            raise ValueError("同一证券重复估值")
        if _integer(received) > at[1]:
            raise ValueError("未来估值")
        prices[stock] = _integer(price, 1)
    if any(i.stock not in prices for i, _ in orders):
        raise ValueError("申请缺估值")
    versions = tuple(releases)
    results = {}
    for a in accounts:
        if (
            a.at != at
            or a.index in results
            or _integer(a.spot_ppm) > PPM
            or _integer(a.free_fen) > _integer(a.nav_fen, 1)
        ):
            raise ValueError("账户时点、身份或金额无效")
        for stock in a.sellable.keys() | a.held.keys():
            if stock not in prices or _integer(a.sellable.get(stock, 0)) > _integer(
                a.held.get(stock, 0)
            ):
                raise ValueError("持仓缺估值或老股超额")
        release = known_weights(a.index, at, versions)
        results[a.index] = _allocate(a, release, orders, prices, buy_ppm, sell_ppm)
    return results


@dataclass(frozen=True)
class Book:
    day: date
    stock: Stock
    side: str
    event_ns: int
    received_ns: int
    levels: tuple[tuple[int, int], ...]
    halted: bool | None


def _valid_levels(book: Book) -> bool:
    if not 0 < len(book.levels) <= 10:
        return False
    prior = None
    for price, qty in book.levels:
        if type(price) is not int or type(qty) is not int or min(price, qty) <= 0:
            return False
        if prior is not None and (
            price <= prior if book.side == "buy" else price >= prior
        ):
            return False
        prior = price
    return True


def _first_books(at, books):
    day, t = at
    end = _session_end(t)
    first = {}
    for b in books:
        if (
            b.day != day
            or b.side not in ("buy", "sell")
            or _stamp((day, b.event_ns)) > _stamp((day, b.received_ns))
        ):
            raise ValueError("盘口日期、方向或时钟无效")
        _exchange_stock(b.stock, day)
        if not (
            t < b.event_ns
            and t + 3 * SECOND <= b.received_ns <= t + 6 * SECOND
            and b.received_ns < end
        ):
            continue
        if not _valid_levels(b) and b.levels:
            continue
        key = (*b.stock, b.side)
        if key not in first or b.received_ns < first[key].received_ns:
            first[key] = b
        elif b.received_ns == first[key].received_ns and b != first[key]:
            raise ValueError("同刻盘口冲突")
    return first


def _measure(account, first, available):
    rows = []
    totals = {**account["totals_fen"], "depth": 0}
    sweep = 0
    for row in account["rows"]:
        _, exchange, code, _, _, _, side = row["key"]
        key = exchange, code, side
        book = first.get(key)
        qty = gross = 0
        if not row["cash"]:
            reason = "no_order"
        elif book is None:
            reason = "missing_book"
        elif book.halted is not False:
            reason = "halted_or_unknown"
        else:
            left = available[key]
            limit = row["limit_fen"]
            for k, (price, _) in enumerate(book.levels):
                if price > row["upper_fen"]:
                    raise ValueError("盘口超过涨停价")
                if (side == "buy" and price > limit) or (
                    side == "sell" and price < limit
                ):
                    break
                take = min(left[k], row["cash"] - qty)
                left[k] -= take
                qty += take
                gross += price * take
                if qty == row["cash"]:
                    break
            reason = "depth_or_limit" if qty < row["cash"] else ""
        totals["depth"] += qty * row["mark_fen"]
        sweep += gross
        used, reserve, fee = _cash_terms(
            side, gross, qty * row["upper_fen"], account["buy_ppm"], account["sell_ppm"]
        )
        if not 0 <= used <= row["cash_used_fen"]:
            raise ArithmeticError("开仓或回购超出冻结资金")
        rows.append(
            dict(
                row,
                depth=qty,
                sweep_cash_fen=used,
                sweep_buyback_fen=reserve,
                sweep_fee_fen=fee,
                sweep_fen=gross,
                depth_reason=reason,
                book_event_ns=book.event_ns if book else None,
                book_received_ns=book.received_ns if book else None,
            )
        )
    losses = {
        b: totals[a] - totals[b]
        for a, b in zip(STAGES, (*STAGES[1:], "depth"), strict=True)
    }
    return dict(account, rows=rows, totals_fen=totals, loss_fen=losses, sweep_fen=sweep)


def measure_depth(frozen: dict, books: Iterable[Book]) -> dict:
    """只测开仓对手盘，深度按账户独立消耗。未成数量不回流同批申报。"""
    return next(measure_sequence([(frozen, books)]))


def measure_sequence(batches):
    """一个场景按决策先后供给各账户快照及对应候选盘口。每次重入从首批重放。"""
    previous = None
    model = None
    remaining = {}
    events = {}
    receipts = {}
    for frozen, books in batches:
        times = {a["at"] for a in frozen.values()}
        if len(times) != 1:
            raise ValueError("需要同一批冻结申请")
        at = times.pop()
        if previous is not None and (
            at <= previous or frozen.keys() != remaining.keys()
        ):
            raise ValueError("决策须严格递增，账户集合固定，同刻申请合批")
        for account in frozen.values():
            for row in account["rows"]:
                current = row["key"][5]
                if model is not None and current != model:
                    raise ValueError("不同模型须分开回放")
                model = current

        # 后续可用盘口必须在决策之后产生。按事件而非重传实收时间扣量。
        day, t = at
        if previous is None or previous[0] != day:
            remaining = {index: {} for index in frozen}
            events = {}
            receipts = {}
        previous = at
        receipts = {k: v for k, v in receipts.items() if k[-1] >= t + 3 * SECOND}
        events = {k: v for k, v in events.items() if k[-1] > t}
        first = _first_books(at, books)
        for key, book in first.items():
            event = (*key, book.event_ns)
            receipt = (*key, book.received_ns)
            identity = (book.levels, book.halted)
            if (
                receipts.setdefault(receipt, event) != event
                or events.setdefault(event, identity) != identity
            ):
                raise ValueError("跨决策盘口身份或档位冲突")

        result = {}
        for index, account in frozen.items():
            pool = {k: v for k, v in remaining[index].items() if k in events}
            available = {
                key: pool.setdefault((*key, b.event_ns), [q for _, q in b.levels])
                for key, b in first.items()
            }
            remaining[index] = pool
            result[index] = _measure(account, first, available)
        yield result


def usable_codes(day: date, codes: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """交易所代码空间。只接收原始严格递增的六位代码，不转换证券身份。"""
    if type(day) is not date or not START <= day <= END or day.weekday() >= 5:
        raise ValueError("名单日期越界")
    if type(codes) not in (list, tuple) or not 0 < len(codes) <= 8192:
        raise ValueError("名单类型或长度错误")
    active, stale = (_OLD, _NEW) if day < _CHANGE else (_NEW, _OLD)
    previous = ""
    kept = []
    for code in codes:
        if (
            type(code) is not str
            or code <= previous
            or not re.fullmatch(r"(?:00[0-3]|30[0-2]|60[0135]|688)[0-9]{3}", code)
        ):
            raise ValueError("未知、重复或乱序代码")
        previous = code
        stock = ("XSHG" if code.startswith("6") else "XSHE", code)
        if stock == stale:
            if active[1] not in codes:
                raise ValueError("缺少当日有效码")
            continue
        _exchange_stock(stock, day)
        kept.append(code)
    return tuple(kept)
