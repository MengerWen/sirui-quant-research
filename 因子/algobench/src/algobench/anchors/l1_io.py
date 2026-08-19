"""Read-only SQL gateway for the company Doris ``l1`` reference database.

This is the approved reference-data access path: SELECT only, fetch stage
only, ``l1`` database only.  It is intentionally separate from the L2 event
gateway ``lv2_snapshot_workspace/src/snapshot/io.py`` — that module's
``TABLE_COLUMNS`` contract is asserted by ``attention_panel`` and must not
change.  Downstream evaluation code keeps reading offline parquet caches and
never imports this module.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
from typing import Callable

import pandas as pd

__all__ = [
    "L1QueryError",
    "QueryRunner",
    "default_database",
    "default_login_path",
    "run_l1_query",
    "sql_adjustment_factor",
    "sql_daily_bar",
    "sql_daily_bar_price_reference",
    "sql_instruments_latest",
    "sql_st_status",
    "sql_trading_days",
    "sql_turnover_rate",
]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")

QueryRunner = Callable[[str], pd.DataFrame]


class L1QueryError(RuntimeError):
    """Raised when the l1 SQL subprocess fails or returns malformed output."""


def default_login_path() -> str:
    return os.environ.get("SIRUI_DB_LOGIN_PATH", "l2")


def default_database() -> str:
    return os.environ.get("SIRUI_L1_DB_NAME", "l1")


def _date(value: str) -> str:
    text = str(value)
    if not _DATE_RE.match(text):
        raise ValueError(f"invalid ISO date literal: {value!r}")
    return text


def _name(value: str, *, label: str) -> str:
    text = str(value)
    if not _NAME_RE.match(text):
        raise ValueError(f"invalid {label}: {value!r}")
    return text


def run_l1_query(
    sql: str,
    *,
    login_path: str | None = None,
    database: str | None = None,
    timeout_s: int = 600,
) -> pd.DataFrame:
    """Run one SELECT through the same mysql login-path used by the L2 gateway.

    Returns every column as string dtype; callers convert numerics explicitly.
    """

    login = _name(login_path or default_login_path(), label="login path")
    db = _name(database or default_database(), label="database")
    command = ["mysql", f"--login-path={login}", "--batch", db, "-e", sql]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except FileNotFoundError as exc:
        raise L1QueryError("mysql client is not available on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise L1QueryError(f"l1 query timed out after {timeout_s}s") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()[:500]
        raise L1QueryError(f"l1 query failed (exit {completed.returncode}): {detail}")
    text = completed.stdout
    if not text.strip():
        return pd.DataFrame()
    return pd.read_csv(
        io.StringIO(text),
        sep="\t",
        dtype=str,
        na_values=["NULL"],
        keep_default_na=False,
    )


def sql_trading_days(*, start: str, end: str, market: str = "cn") -> str:
    return (
        "SELECT `date` FROM trading_days "
        f"WHERE market = '{_name(market, label='market')}' "
        f"AND `date` BETWEEN '{_date(start)}' AND '{_date(end)}' "
        "ORDER BY `date`"
    )


def sql_instruments_latest(*, end: str, exchange: str = "XSHE") -> str:
    """Latest row per instrument on an exchange (keeps delisted rows)."""

    day = _date(end)
    market = _name(exchange, label="exchange")
    if market not in {"XSHE", "XSHG"}:
        raise ValueError(f"unsupported exchange: {exchange!r}")
    return (
        "SELECT t.order_book_id, t.name, t.exchange, t.status, t.board_type, "
        "t.special_type, t.listed_date, t.de_listed_date "
        "FROM instrument_daily t "
        "JOIN (SELECT order_book_id, MAX(`date`) AS `date` FROM instrument_daily "
        f"WHERE `date` <= '{day}' AND exchange = '{market}' "
        "GROUP BY order_book_id) latest "
        "ON t.order_book_id = latest.order_book_id AND t.`date` = latest.`date` "
        f"WHERE t.exchange = '{market}'"
    )


def sql_daily_bar(*, start: str, end: str) -> str:
    return (
        "SELECT order_book_id, `date`, prev_close, `open`, `close`, `high`, `low`, "
        "limit_up, limit_down, total_turnover, volume, num_trades "
        "FROM daily_bar "
        f"WHERE exchange = 'XSHE' AND `date` BETWEEN '{_date(start)}' AND '{_date(end)}' "
        "ORDER BY order_book_id, `date`"
    )


def sql_daily_bar_price_reference(*, start: str, end: str) -> str:
    """Minimal daily fields needed to adjust reconstructed intraday prices."""

    return (
        "SELECT order_book_id, `date`, prev_close, `open`, `close`, volume "
        "FROM daily_bar "
        f"WHERE exchange = 'XSHE' AND `date` BETWEEN '{_date(start)}' AND '{_date(end)}' "
        "ORDER BY order_book_id, `date`"
    )


def sql_turnover_rate(*, start: str, end: str) -> str:
    """Daily SZSE volume and same-day circulating A shares for turnover.

    The ratio is deliberately computed by the Python fetch-stage normalizer so
    its unit and invalid-denominator handling remain explicit and testable.
    """

    return (
        "SELECT b.order_book_id, b.`date`, b.volume, s.circulation_a "
        "FROM daily_bar b "
        "LEFT JOIN share_structure s "
        "ON b.order_book_id = s.order_book_id AND b.`date` = s.`date` "
        "WHERE b.exchange = 'XSHE' "
        f"AND b.`date` BETWEEN '{_date(start)}' AND '{_date(end)}' "
        "ORDER BY b.order_book_id, b.`date`"
    )


def sql_adjustment_factor(*, end: str) -> str:
    return (
        "SELECT order_book_id, `date`, ex_cum_factor FROM adjustment_factor "
        f"WHERE `date` <= '{_date(end)}' AND order_book_id LIKE '%.XSHE' "
        "ORDER BY order_book_id, `date`"
    )


def sql_st_status(*, start: str, end: str) -> str:
    return (
        "SELECT order_book_id, `date`, is_st FROM st_status "
        f"WHERE order_book_id LIKE '%.XSHE' "
        f"AND `date` BETWEEN '{_date(start)}' AND '{_date(end)}' "
        "ORDER BY order_book_id, `date`"
    )
