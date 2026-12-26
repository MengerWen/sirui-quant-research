"""Read one independently sealed vintage on its host. No client initialization."""

from datetime import date
from decimal import Decimal

from . import _exchange_stock
from . import day_source as ds
from .lineage import require
from .projection import document, sha


def load_for_join(plan, root, day, pin, *, synthetic=False):
    """Return (source metadata, {prior exchange stock: Decimal | None}) or no day."""
    from .gap_days import make_plan

    require(
        type(day) is date
        and plan == make_plan(plan["model"])
        and str(day) in plan["unknown"],
        "scope",
    )
    stamp = plan["axis"][str(day)]
    prior = date.fromisoformat(stamp)
    if pin is None:
        return None, None
    require(ds._digest(pin), "day seal")
    path = root / ds.INDEX / stamp / f"weights.{pin}.json"
    item = document(path, pin)
    require(item.get("synthetic", False) is synthetic, "fixture isolation")
    ds._verify(item, prior, "weights")
    require(
        item["provider"] == "index_weights_ex"
        and item["sdk"] == "3.5.3.1"
        and item["sdk_source_sha256"] == ds.SDK_SOURCE
        and item["sdk_connection_sha256"] == ds.SDK_CONNECTION
        and item["request_start"]
        == item["request_end"]
        == item["response_date"]
        == stamp
        and item["weight_unit_basis"] == "project_assumption"
        and item["weight_unit"] == "fraction"
        and item["response_shape"] == "dated_weight_table"
        and item["data"],
        "source",
    )
    table = {}
    for row in item["data"]:
        code, market = row["order_book_id"].split(".")
        require(
            len(code) == 6
            and code.isascii()
            and code.isdigit()
            and market in ("XSHG", "XSHE", "BJSE"),
            "symbol",
        )
        raw = (market, code)
        stock = (
            raw if market == "BJSE" else _exchange_stock(raw, prior, item["code_space"])
        )
        require(stock not in table, "duplicate")
        value = row["weight"]
        w = None if value is None else Decimal(str(value))
        require(w is None or w.is_finite() and 0 <= w <= 1, "weight")
        table[stock] = w
    return {
        "prior": stamp,
        "sha256": pin,
        "source": "index_weights_ex",
        "version": ds.SDK_SOURCE,
        "weight_unit_basis": "project_assumption",
        "published": None,
        "received": None,
        "revision_time": None,
        "strict": False,
        "sellable": None,
    }, table


def for_model(table):
    return None if table is None else {c + "." + m: v for (m, c), v in table.items()}


def lookup(table, stock):
    if table is None:
        return "no_day", None
    if stock not in table:
        return "no_row", None
    value = table[stock]
    if value is None:
        return "null", None
    return ("zero" if not value else "positive"), value


def fixture(prior):
    return {
        "index": ds.INDEX,
        "date": prior,
        "kind": "weights",
        "code_space": "rq_normalized" if prior < "2025-02-17" else "exchange",
        "request_start": prior,
        "request_end": prior,
        "response_date": prior,
        "provider": "index_weights_ex",
        "sdk": "3.5.3.1",
        "sdk_source_sha256": ds.SDK_SOURCE,
        "sdk_connection_sha256": ds.SDK_CONNECTION,
        "response_shape": "dated_weight_table",
        "weight_unit_basis": "project_assumption",
        "weight_unit": "fraction",
        "synthetic": True,
        "data": [
            {"order_book_id": "302132.XSHE", "weight": "0.100000007"},
            {"order_book_id": "000001.XSHE", "weight": "0"},
            {"order_book_id": "600001.XSHG", "weight": None},
            {"order_book_id": "920001.BJSE", "weight": "0.02"},
        ],
    }


def exercise(plan, root, days):
    """Exercise the same archive reader twice, without market data or a client."""
    hashes = {}
    for d in days:
        day = date.fromisoformat(d)
        p = plan["axis"][d]
        path = root / ds.INDEX / p
        raw = ds.encode(fixture(p))
        pin = sha(raw)
        ds.commit_bytes(path / f"weights.{pin}.json", raw)
        first = load_for_join(plan, root, day, pin, synthetic=True)
        require(first == load_for_join(plan, root, day, pin, synthetic=True), "reentry")
        _, table = first
        require(
            lookup(table, ("XSHE", "000001"))[0] == "zero"
            and lookup(table, ("XSHG", "600001"))[0] == "null"
            and lookup(table, ("XSHE", "000002"))[0] == "no_row"
            and lookup(table, ("BJSE", "920001"))[1] == Decimal("0.02"),
            "states",
        )
        hashes[d] = pin
    return {
        "days": len(days),
        "digest": sha(ds.encode(hashes)),
        "reentry": True,
        "requests": 0,
    }
