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
import time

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

# New reference jobs use these single-day raw-field contracts. Historical
# range helpers remain available only for existing archived callers.
DAY_TABLE_COLUMNS = {
    'instrument_daily': ('order_book_id','date','name','exchange','status','board_type','special_type','listed_date','de_listed_date'),
    'daily_bar': ('order_book_id','date','prev_close','open','close','high','low','limit_up','limit_down','total_turnover','volume','num_trades'),
    'st_status': ('order_book_id','date','is_st'),
    'share_structure': ('order_book_id','date','circulation_a'),
    'adjustment_factor': ('order_book_id','date','ex_cum_factor'),
}


DAY_OPTIONAL_COLUMNS = {'share_structure': ('total_a', 'free_circulation')}


def day_columns(table, columns=None):
    if table not in DAY_TABLE_COLUMNS:
        raise ValueError('unsupported L1 daily table')
    if columns is None:
        return DAY_TABLE_COLUMNS[table]
    selected = tuple(columns)
    allowed = set(DAY_TABLE_COLUMNS[table]) | set(DAY_OPTIONAL_COLUMNS.get(table, ()))
    if (not {'order_book_id', 'date'}.issubset(selected) or len(set(selected)) != len(selected)
            or any(c not in allowed for c in selected)):
        raise ValueError('invalid L1 raw column projection')
    return selected


def sql_l1_day_page(table, *, day, lower, upper, exchange='XSHG', columns=None, inspect_all=False):
    if table not in DAY_TABLE_COLUMNS or exchange not in ('XSHE','XSHG'):
        raise ValueError('unsupported L1 daily table or exchange')
    if not all(re.fullmatch(r'\d{6}',str(c)) for c in (lower,upper)) or lower>upper:
        raise ValueError('invalid L1 code interval')
    if inspect_all and (lower!=upper or columns is not None):
        raise ValueError('L1 field inspection requires one security and no projection')
    fields='*' if inspect_all else ', '.join(f'`{c}`' for c in day_columns(table, columns))
    return (f'SELECT {fields} FROM `{table}` WHERE `date` = \'{_date(day)}\' '
            f"AND order_book_id >= '{lower}.{exchange}' AND order_book_id <= '{upper}.{exchange}'")


def read_l1_day_page(table, *, day, lower, upper, exchange='XSHG',telemetry=None,
                     max_bytes=64<<20,max_rows=1_000_000,timeout_s=120.,columns=None,inspect_all=False):
    """Fetch one bounded raw L1 page under the account SQL/window discipline."""
    from ..paths import ensure_reuse_paths
    ensure_reuse_paths()
    from snapshot import io as gateway
    from snapshot.bounded_page_io import _BudgetRaw,query_slot,seconds_until_page_allowed,PageBudgetExceeded
    from sirui_trading_window import ActiveTimer
    import pyarrow as pa
    import pyarrow.csv as csv
    import threading
    sql=sql_l1_day_page(table,day=day,lower=lower,upper=upper,exchange=exchange,columns=columns,inspect_all=inspect_all)
    if max_bytes>64<<20 or max_rows>1_000_000 or timeout_s>120 or min(max_bytes,max_rows,timeout_s)<=0:
        raise ValueError('L1 page budgets exceed shared policy')
    started=time.perf_counter()
    raw=None
    completed=False
    expired=threading.Event()
    row=dict(table=table,date=day,lower=lower,upper=upper,exchange=exchange,
             sql_sha256=__import__('hashlib').sha256(sql.encode()).hexdigest(),query_count=1)
    try:
        with query_slot():
            while (remaining:=seconds_until_page_allowed(timeout_s))>0:
                time.sleep(min(60.,remaining))
            command=['mysql',f'--login-path={_name(default_login_path(),label="login path")}',
                     f'--database={_name(default_database(),label="database")}', '--batch','--quick',
                     '--skip-column-names','--default-character-set=utf8mb4']
            if inspect_all:command.remove('--skip-column-names')
            process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
            stderr=gateway._StderrDrain(process.stderr)
            stderr.start()
            drain_started=time.perf_counter()
            raw=_BudgetRaw(process.stdout,started=drain_started,max_bytes=max_bytes,max_rows=max_rows)
            def abort():
                expired.set()
                if gateway._process_running(process): process.kill()
            timer=ActiveTimer(timeout_s,abort)
            timer.daemon=True
            timer.start()
            try:
                process.stdin.write((sql+'\n').encode())
                process.stdin.close()
                data=io.BufferedReader(raw,buffer_size=1<<20).read()
                completed=True
            finally:
                timer.cancel()
                if not completed and gateway._process_running(process): gateway._terminate_process(process)
                process.stdout.close()
                code=gateway._wait_process(process)
                stderr.join()
            row['drain_seconds']=time.perf_counter()-drain_started
            if expired.is_set(): raise L1QueryError('L1 page query timed out')
            if code: raise L1QueryError(gateway._safe_diagnostic(stderr.text()))
        parse_started=time.perf_counter()
        if inspect_all and data:
            header,separator,data=data.partition(b'\n')
            columns=tuple(header.decode('utf-8').rstrip('\r').split('\t'))
            if not {'order_book_id','date'}.issubset(columns) or any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',c) for c in columns):
                raise L1QueryError('invalid L1 field inspection header')
        else:
            columns=day_columns(table, columns)
        if not data:
            frame=pd.DataFrame({c:pd.Series(dtype='string') for c in columns})
        else:
            previous_threads=pa.cpu_count()
            pa.set_cpu_count(4)
            try:
                frame=csv.read_csv(pa.BufferReader(data),
                    read_options=csv.ReadOptions(column_names=list(columns),block_size=4<<20,use_threads=True),
                    parse_options=csv.ParseOptions(delimiter='\t',quote_char=False),
                    convert_options=csv.ConvertOptions(column_types={c:pa.string() for c in columns},
                        null_values=['NULL'],strings_can_be_null=True)).to_pandas(types_mapper=pd.ArrowDtype)
            finally:
                pa.set_cpu_count(previous_threads)
            escape={'0':'\0','n':'\n','r':'\r','t':'\t','b':'\b','Z':'\x1a','\\':'\\'}
            for c in columns:
                frame[c]=frame[c].astype('string').str.replace(r'\\([0nrtbZ\\])',lambda m:escape[m[1]],regex=True)
        row.update(parse_seconds=time.perf_counter()-parse_started,retained_rows=len(frame),status='complete')
        return frame
    except Exception as exc:
        row.update(status='discarded' if isinstance(exc,PageBudgetExceeded) else 'failed',error_type=type(exc).__name__)
        raise
    finally:
        row.update(bytes_read=raw.bytes_read if raw else 0,read_rows=raw.lines if raw else 0,
                   seconds=time.perf_counter()-started)
        if telemetry is not None: telemetry(row)


def fetch_l1_day(table, *, day, exchange='XSHG',ranges=(('600000','605999'),('688000','689999')),
                 telemetry=None,reader=read_l1_day_page,columns=None):
    """Split over-budget SQL intervals and retain complete pages only."""
    from ..paths import ensure_reuse_paths
    ensure_reuse_paths()
    from snapshot.bounded_page_io import PageBudgetExceeded
    projection = {} if columns is None else {'columns': day_columns(table, columns)}
    def fetch(lo,hi):
        try:
            return [reader(table,day=day,lower=lo,upper=hi,exchange=exchange,telemetry=telemetry,**projection)]
        except PageBudgetExceeded:
            if lo==hi: raise
            mid=(int(lo)+int(hi))//2
            return fetch(lo,f'{mid:06d}')+fetch(f'{mid+1:06d}',hi)
    frames=[f for lo,hi in ranges for f in fetch(lo,hi)]
    out=pd.concat(frames,ignore_index=True)
    if not out.empty and (not out.date.eq(day).all() or out.duplicated(['order_book_id','date']).any()):
        raise L1QueryError('L1 page date or unique instrument/day contract failed')
    return out.sort_values(['order_book_id','date'],kind='stable').reset_index(drop=True)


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
