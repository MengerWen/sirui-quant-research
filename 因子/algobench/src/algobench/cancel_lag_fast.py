"""Doris-side exact reduction for the Open5m cancel-lag study.

The original lifecycle implementation remains the correctness oracle.  This
module evaluates the same frozen order/cancel identity and quality contracts
with generated, read-only SQL so a full market day crosses the process
boundary as at most 30,000 histogram rows plus compact counters rather than
tens of millions of raw messages.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import re
import subprocess
import time
from types import MappingProxyType
from typing import Callable, Mapping, Sequence

import numpy as np

from .cancel_lag_distribution import (
    CANCEL_LAG_SCHEMA_VERSION,
    QUALITY_FIELDS,
)


_CODE_RE = re.compile(r"^[0-9]{6}$")
FastSqlRunner = Callable[[str], tuple[str, float, int]]


@dataclass(frozen=True)
class FastCancelLagDay:
    date: str
    histograms: Mapping[str, np.ndarray]
    qualities: Mapping[str, Mapping[str, int | str]]
    input_rows_by_market: Mapping[str, int]
    elapsed_seconds: float
    stdout_bytes: int
    result_rows: int


def reduce_cancel_lag_day_in_doris(
    date: str,
    codes: Sequence[str],
    *,
    runner: FastSqlRunner | None = None,
) -> FastCancelLagDay:
    """Return exact daily histograms and quality counters for one universe."""

    day = str(date)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("date must be YYYY-MM-DD")
    universe = tuple(dict.fromkeys(str(code) for code in codes))
    if not universe or any(_CODE_RE.fullmatch(code) is None for code in universe):
        raise ValueError("codes must be non-empty unique six-digit strings")
    invalid_market = [code for code in universe if code[0] not in {"0", "3", "6"}]
    if invalid_market:
        raise ValueError(f"unsupported A-share code prefixes: {invalid_market[:5]}")

    sql = build_cancel_lag_fast_sql(day, universe)
    stdout, elapsed, stdout_bytes = (runner or _run_mysql_sql)(sql)
    result = _parse_fast_rows(day, universe, stdout)
    return FastCancelLagDay(
        date=day,
        histograms=MappingProxyType(result[0]),
        qualities=MappingProxyType(
            {
                market: MappingProxyType(values)
                for market, values in result[1].items()
            }
        ),
        input_rows_by_market=MappingProxyType(result[2]),
        elapsed_seconds=float(elapsed),
        stdout_bytes=int(stdout_bytes),
        result_rows=sum(1 for line in stdout.splitlines() if line.strip()),
    )


def build_cancel_lag_fast_sql(date: str, codes: Sequence[str]) -> str:
    """Generate the fixed read-only SQL bundle; arbitrary SQL is impossible."""

    day = str(date)
    start = f"{day} 09:30:00"
    end = f"{day} 09:35:00"
    quoted = ", ".join(f"'{code}'" for code in codes)
    code_filter = f"code IN ({quoted})"
    market = "CASE WHEN LEFT(code, 1) IN ('0', '3') THEN 'szse' ELSE 'sse' END"
    alias_market = lambda alias: (  # noqa: E731 - compact SQL template helper.
        f"CASE WHEN LEFT({alias}.code, 1) IN ('0', '3') "
        "THEN 'szse' ELSE 'sse' END"
    )
    statements = [
        f"""
SELECT 'order_stats', {market}, COUNT(*),
       SUM(IF(data_time >= '{start}', 1, 0))
FROM `order`
WHERE date = '{day}' AND data_time < '{end}' AND {code_filter}
GROUP BY {market}
""",
        f"""
SELECT 'cancel_stats', {market}, COUNT(*),
       SUM(IF(data_time >= '{start}', 1, 0))
FROM cancel
WHERE date = '{day}' AND data_time < '{end}' AND {code_filter}
GROUP BY {market}
""",
        f"""
WITH known_orders AS (
  SELECT code, channel_no, order_id, MIN(seq) AS submit_seq,
         MIN_BY(data_time, seq) AS submit_time
  FROM `order`
  WHERE date = '{day}' AND data_time < '{end}' AND {code_filter}
  GROUP BY code, channel_no, order_id
), trade_rows AS (
  SELECT code, channel_no, seq, bid_id, ask_id
  FROM trade
  WHERE date = '{day}' AND data_time < '{end}' AND {code_filter}
)
SELECT 'trade_stats', {alias_market('t')}, COUNT(*),
       SUM(CASE
         WHEN (b.submit_seq IS NULL OR b.submit_seq >= t.seq)
          AND (a.submit_seq IS NULL OR a.submit_seq >= t.seq) THEN 2
         WHEN (b.submit_seq IS NULL OR b.submit_seq >= t.seq)
          AND a.submit_seq < t.seq AND a.submit_time >= '{start}' THEN 1
         WHEN (a.submit_seq IS NULL OR a.submit_seq >= t.seq)
          AND b.submit_seq < t.seq AND b.submit_time >= '{start}' THEN 1
         ELSE 0
       END)
FROM trade_rows t
LEFT JOIN known_orders b
  ON b.code=t.code AND b.channel_no=t.channel_no AND b.order_id=t.bid_id
LEFT JOIN known_orders a
  ON a.code=t.code AND a.channel_no=t.channel_no AND a.order_id=t.ask_id
GROUP BY {alias_market('t')}
""",
        f"""
SELECT 'channel_count', market, COUNT(*)
FROM (
  SELECT market, code, channel_no
  FROM (
    SELECT {market} AS market, code, channel_no FROM `order`
    WHERE date='{day}' AND data_time<'{end}' AND {code_filter}
    UNION ALL
    SELECT {market} AS market, code, channel_no FROM trade
    WHERE date='{day}' AND data_time<'{end}' AND {code_filter}
    UNION ALL
    SELECT {market} AS market, code, channel_no FROM cancel
    WHERE date='{day}' AND data_time<'{end}' AND {code_filter}
  ) event_rows
  GROUP BY market, code, channel_no
) channels
GROUP BY market
""",
        f"""
SELECT 'duplicate_order', market, SUM(n)
FROM (
  SELECT {market} AS market, code, channel_no, order_id, COUNT(*) AS n
  FROM `order`
  WHERE date='{day}' AND data_time<'{end}' AND {code_filter}
  GROUP BY market, code, channel_no, order_id
  HAVING COUNT(*) > 1
) duplicates
GROUP BY market
""",
        f"""
WITH known_orders AS (
  SELECT code, channel_no, order_id, MIN(seq) AS submit_seq
  FROM `order`
  WHERE date='{day}' AND data_time<'{end}' AND {code_filter}
  GROUP BY code, channel_no, order_id
)
SELECT 'orphan_cancel', {alias_market('c')}, COUNT(*)
FROM cancel c
LEFT JOIN known_orders o
  ON o.code=c.code AND o.channel_no=c.channel_no AND o.order_id=c.order_id
WHERE c.date='{day}' AND c.data_time<'{end}'
  AND c.code IN ({quoted})
  AND (o.submit_seq IS NULL OR o.submit_seq >= c.seq)
GROUP BY {alias_market('c')}
""",
        f"""
SELECT 'histogram', {alias_market('c')},
       milliseconds_diff(c.data_time, o.data_time), COUNT(*)
FROM cancel c
JOIN `order` o
  ON o.date=c.date AND o.code=c.code AND o.channel_no=c.channel_no
  AND o.order_id=c.order_id AND o.seq<c.seq
WHERE c.date='{day}'
  AND c.data_time>='{start}' AND c.data_time<'{end}'
  AND o.data_time>='{start}' AND o.data_time<'{end}'
  AND c.code IN ({quoted})
GROUP BY {alias_market('c')}, milliseconds_diff(c.data_time, o.data_time)
ORDER BY {alias_market('c')}, milliseconds_diff(c.data_time, o.data_time)
""",
        f"""
SELECT 'multi_cancel', market, COUNT(*)
FROM (
  SELECT {alias_market('c')} AS market, c.code, c.channel_no, c.order_id
  FROM cancel c
  JOIN `order` o
    ON o.date=c.date AND o.code=c.code AND o.channel_no=c.channel_no
    AND o.order_id=c.order_id AND o.seq<c.seq
  WHERE c.date='{day}'
    AND c.data_time>='{start}' AND c.data_time<'{end}'
    AND o.data_time>='{start}' AND o.data_time<'{end}'
    AND c.code IN ({quoted})
  GROUP BY market, c.code, c.channel_no, c.order_id
  HAVING COUNT(*) > 1
) repeated
GROUP BY market
""",
    ]
    return ";\n".join(statement.strip() for statement in statements) + ";\n"


def build_fast_task_records(
    result: FastCancelLagDay,
    codes: Sequence[str],
    *,
    config_hash: str,
    markets: Sequence[str] = ("szse", "sse"),
) -> list[object]:
    """Adapt aggregate results to the existing atomic daily finalizer."""

    from snapshot.scheduler import TaskRecord

    by_market = {
        "szse": [code for code in codes if str(code)[0] in {"0", "3"}],
        "sse": [code for code in codes if str(code)[0] == "6"],
    }
    requested_markets = tuple(str(market) for market in markets)
    if not requested_markets or any(
        market not in by_market for market in requested_markets
    ):
        raise ValueError("fast task record markets must contain szse and/or sse")
    records: list[object] = []
    for market in requested_markets:
        market_codes = by_market[market]
        if not market_codes:
            raise ValueError(f"fast result has an empty {market} universe")
        aggregate_quality = dict(result.qualities[market])
        if int(aggregate_quality["stock_count"]) != len(market_codes):
            raise RuntimeError(f"{market} stock count differs from the universe")
        representative_quality = dict(aggregate_quality)
        representative_quality["stock_count"] = 1
        histogram = result.histograms[market]
        payload = {
            "schema_version": CANCEL_LAG_SCHEMA_VERSION,
            "config_hash": str(config_hash),
            "date": result.date,
            "code": str(market_codes[0]),
            "market": market,
            "histogram_nonzero_bins": np.flatnonzero(histogram).astype(
                np.int32, copy=False
            ),
            "histogram_nonzero_counts": histogram[histogram != 0].astype(
                np.int64, copy=False
            ),
            "quality": representative_quality,
        }
        records.append(
            TaskRecord(
                consumer="cancel_lag",
                date=result.date,
                code=str(market_codes[0]),
                status="done",
                input_rows=int(result.input_rows_by_market[market]),
                elapsed_seconds=result.elapsed_seconds,
                peak_rss_bytes=0,
                artifact_paths=(),
                payload=payload,
            )
        )
        records.extend(
            TaskRecord(
                consumer="cancel_lag",
                date=result.date,
                code=str(code),
                status="skipped_no_data",
                input_rows=0,
                elapsed_seconds=0.0,
                peak_rss_bytes=0,
                artifact_paths=(),
                error="aggregate fast-path ownership carried by market representative",
            )
            for code in market_codes[1:]
        )
    return records


def _parse_fast_rows(
    day: str,
    codes: Sequence[str],
    stdout: str,
) -> tuple[dict[str, np.ndarray], dict[str, dict[str, int | str]], dict[str, int]]:
    histograms = {
        market: np.zeros(30_000, dtype=np.int64)
        for market in ("szse", "sse")
    }
    qualities: dict[str, dict[str, int | str]] = {}
    input_rows = {"szse": 0, "sse": 0}
    for market in ("szse", "sse"):
        quality: dict[str, int | str] = {
            field: 0 for field in QUALITY_FIELDS
        }
        quality.update(
            {
                "date": day,
                "market": market,
                "stock_count": sum(
                    code[0] in ({"0", "3"} if market == "szse" else {"6"})
                    for code in codes
                ),
                "status": "complete",
            }
        )
        qualities[market] = quality

    for row in csv.reader(io.StringIO(stdout), delimiter="\t"):
        if not row:
            continue
        tag, market = row[0], row[1]
        if market not in qualities:
            raise ValueError(f"unexpected fast reducer market: {market}")
        quality = qualities[market]
        if tag == "order_stats":
            all_rows, window_rows = int(row[2]), int(row[3])
            input_rows[market] += all_rows
            quality["order_messages_in_window"] = window_rows
            quality["target_orders_in_window"] = window_rows
        elif tag == "cancel_stats":
            all_rows, window_rows = int(row[2]), int(row[3])
            input_rows[market] += all_rows
            quality["cancel_messages_in_window"] = window_rows
        elif tag == "trade_stats":
            all_rows, missing = int(row[2]), int(row[3])
            input_rows[market] += all_rows
            quality["trade_missing_ref_count"] = missing
        elif tag == "channel_count":
            quality["channel_count"] = int(row[2])
        elif tag == "duplicate_order":
            quality["duplicate_order_id_count"] = int(row[2])
        elif tag == "orphan_cancel":
            quality["orphan_cancel_count"] = int(row[2])
        elif tag == "multi_cancel":
            quality["multi_cancel_order_count"] = int(row[2])
        elif tag == "histogram":
            lag_ms, count = int(row[2]), int(row[3])
            quality["matched_cancel_messages"] = (
                int(quality["matched_cancel_messages"]) + count
            )
            if lag_ms < 0:
                quality["negative_lag_count"] = int(
                    quality["negative_lag_count"]
                ) + count
            elif lag_ms % 10:
                quality["off_10ms_grid_count"] = int(
                    quality["off_10ms_grid_count"]
                ) + count
            elif lag_ms >= 300_000:
                quality["lag_ge_300s_count"] = int(
                    quality["lag_ge_300s_count"]
                ) + count
            else:
                histograms[market][lag_ms // 10] += count
        else:
            raise ValueError(f"unexpected fast reducer row tag: {tag}")

    for market, quality in qualities.items():
        quality["zero_lag_count"] = int(histograms[market][0])
        quality["cancel_histogram_sum"] = int(histograms[market].sum())
        failures = sum(
            int(quality[field])
            for field in (
                "negative_lag_count",
                "off_10ms_grid_count",
                "lag_ge_300s_count",
                "duplicate_order_id_count",
                "orphan_cancel_count",
            )
        )
        if failures:
            quality["status"] = "failed_quality_gate"
            raise ValueError(f"{day}/{market} fast quality gates failed: {quality}")
        if int(quality["cancel_histogram_sum"]) != int(
            quality["matched_cancel_messages"]
        ):
            raise RuntimeError(f"{day}/{market} fast histogram conservation failed")
    return histograms, qualities, input_rows


def _run_mysql_sql(sql: str) -> tuple[str, float, int]:
    command = [
        "mysql",
        "--login-path=l2",
        "--database=l2",
        "--batch",
        "--raw",
        "--quick",
        "--skip-column-names",
        "--default-character-set=utf8mb4",
    ]
    started = time.perf_counter()
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout_bytes, stderr_bytes = process.communicate(
        sql.encode("utf-8"), timeout=120
    )
    elapsed = time.perf_counter() - started
    if process.returncode:
        detail = stderr_bytes.decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"Doris fast reducer failed: {detail}")
    return (
        stdout_bytes.decode("utf-8", errors="strict"),
        elapsed,
        len(stdout_bytes),
    )
