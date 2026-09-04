"""订单股数分布的稀疏计数与只读 Doris 聚合。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_type
import io
import os
import re
import subprocess
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd


EXACT_COLUMNS = (
    "scope_type",
    "scope_value",
    "qty",
    "order_count",
    "order_mass",
    "cumulative_mass",
    "qty_rank",
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CODE_RE = re.compile(r"^[03]\d{5}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_QUERY_COLUMNS = (
    "record_type",
    "qty",
    "side",
    "ord_type",
    "board",
    "metric",
    "value",
)
_QUALITY_METRICS = (
    "total_row_count",
    "valid_qty_count",
    "invalid_qty_count",
    "stock_count",
    "unknown_side_count",
    "unknown_ord_type_count",
    "duplicate_order_key_count",
    "duplicate_extra_row_count",
)


@dataclass(frozen=True)
class OrderQtyDay:
    date: str
    counts: pd.DataFrame
    quality: pd.DataFrame
    sql_seconds: float
    doris_output_bytes: int


def _canonical_day(value: str) -> str:
    day = str(value)
    if not _DATE_RE.fullmatch(day):
        raise ValueError(f"day must be YYYY-MM-DD: {value!r}")
    try:
        parsed = date_type.fromisoformat(day)
    except ValueError as exc:
        raise ValueError(f"day must be a valid date: {value!r}") from exc
    if parsed.isoformat() != day:
        raise ValueError(f"day must be canonical YYYY-MM-DD: {value!r}")
    return day


def _canonical_codes(values: Sequence[str]) -> tuple[str, ...]:
    codes = tuple(sorted(dict.fromkeys(str(value) for value in values)))
    if not codes or any(not _CODE_RE.fullmatch(code) for code in codes):
        raise ValueError("codes must be a non-empty collection of six-digit SZSE codes")
    return codes


def build_order_qty_distribution_sql(day: str, codes: Sequence[str]) -> str:
    selected_day = _canonical_day(day)
    selected_codes = _canonical_codes(codes)
    code_list = ", ".join(f"'{code}'" for code in selected_codes)
    valid_qty = "qty IS NOT NULL AND qty > 0 AND qty = FLOOR(qty)"
    return f"""WITH scoped AS (
    SELECT date, code, channel_no, order_id, qty, side, ord_type
    FROM `order`
    WHERE date = '{selected_day}'
      AND data_time >= '{selected_day} 09:30:00'
      AND data_time <  '{selected_day} 09:35:00'
      AND code IN ({code_list})
), quality AS (
    SELECT COUNT(*) AS total_row_count,
           SUM(CASE WHEN {valid_qty} THEN 1 ELSE 0 END) AS valid_qty_count,
           SUM(CASE WHEN {valid_qty} THEN 0 ELSE 1 END) AS invalid_qty_count,
           COUNT(DISTINCT code) AS stock_count,
           SUM(CASE WHEN {valid_qty}
                         AND UPPER(COALESCE(side, '')) NOT IN ('B', 'S')
                    THEN 1 ELSE 0 END) AS unknown_side_count,
           SUM(CASE WHEN {valid_qty}
                         AND UPPER(COALESCE(ord_type, '')) NOT IN ('L', 'M', 'U')
                    THEN 1 ELSE 0 END) AS unknown_ord_type_count
    FROM scoped
), duplicates AS (
    SELECT COUNT(*) AS duplicate_order_key_count,
           COALESCE(SUM(row_count - 1), 0) AS duplicate_extra_row_count
    FROM (
        SELECT date, code, channel_no, order_id, COUNT(*) AS row_count
        FROM scoped
        GROUP BY date, code, channel_no, order_id
        HAVING COUNT(*) > 1
    ) duplicate_keys
)
SELECT 'count' AS record_type,
       qty,
       UPPER(side) AS side,
       UPPER(ord_type) AS ord_type,
       CASE WHEN LEFT(code, 1) = '3' THEN 'chi_next' ELSE 'main' END AS board,
       '' AS metric,
       COUNT(*) AS value
FROM scoped
WHERE {valid_qty}
GROUP BY qty, UPPER(side), UPPER(ord_type),
         CASE WHEN LEFT(code, 1) = '3' THEN 'chi_next' ELSE 'main' END
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'total_row_count', total_row_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'valid_qty_count', valid_qty_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'invalid_qty_count', invalid_qty_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'stock_count', stock_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'unknown_side_count', unknown_side_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'unknown_ord_type_count', unknown_ord_type_count
FROM quality
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'duplicate_order_key_count',
       duplicate_order_key_count
FROM duplicates
UNION ALL
SELECT 'quality', NULL, NULL, NULL, NULL, 'duplicate_extra_row_count',
       duplicate_extra_row_count
FROM duplicates
ORDER BY record_type, metric, qty, side, ord_type, board"""


def reduce_order_qty_day_in_doris(
    day: str, codes: Sequence[str], *, runner=None
) -> OrderQtyDay:
    selected_day = _canonical_day(day)
    selected_codes = _canonical_codes(codes)
    sql = build_order_qty_distribution_sql(selected_day, selected_codes)
    query_runner = runner or _run_order_qty_query
    started = time.monotonic()
    raw_result = query_runner(sql)
    sql_seconds = time.monotonic() - started
    if isinstance(raw_result, tuple):
        if len(raw_result) != 2:
            raise ValueError("query runner tuple must contain frame and output bytes")
        raw, output_bytes = raw_result
    else:
        raw, output_bytes = raw_result, 0
    if not isinstance(raw, pd.DataFrame) or tuple(raw.columns) != _QUERY_COLUMNS:
        raise ValueError("Doris result schema mismatch")
    if raw.empty:
        raise ValueError("Doris result is empty")

    quality_rows = raw.loc[raw["record_type"].astype(str).eq("quality")].copy()
    if (
        len(quality_rows) != len(_QUALITY_METRICS)
        or quality_rows["metric"].astype(str).duplicated().any()
        or set(quality_rows["metric"].astype(str)) != set(_QUALITY_METRICS)
    ):
        raise ValueError("Doris quality metric inventory mismatch")
    quality_values = pd.to_numeric(quality_rows["value"], errors="coerce")
    if (
        quality_values.isna().any()
        or not np.equal(quality_values, np.floor(quality_values)).all()
        or quality_values.lt(0).any()
        or quality_values.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("Doris quality metrics must be non-negative int64 values")
    quality = pd.DataFrame(
        {
            "date": selected_day,
            "metric": quality_rows["metric"].astype(str).to_numpy(),
            "value": quality_values.astype("int64").to_numpy(),
        }
    ).sort_values("metric", kind="mergesort", ignore_index=True)
    metric = dict(zip(quality["metric"], quality["value"], strict=True))
    if int(metric["total_row_count"]) != int(metric["valid_qty_count"]) + int(
        metric["invalid_qty_count"]
    ):
        raise ValueError("Doris valid and invalid quantity counts do not reconcile")
    if int(metric["stock_count"]) > len(selected_codes):
        raise ValueError("Doris stock count exceeds the explicit universe")

    count_rows = raw.loc[raw["record_type"].astype(str).eq("count")].copy()
    if count_rows.empty and int(metric["valid_qty_count"]) != 0:
        raise ValueError("Doris returned no sparse counts for valid orders")
    qty = pd.to_numeric(count_rows["qty"], errors="coerce")
    order_count = pd.to_numeric(count_rows["value"], errors="coerce")
    if (
        qty.isna().any()
        or order_count.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(order_count, np.floor(order_count)).all()
        or qty.le(0).any()
        or qty.gt(1_000_000_000).any()
        or order_count.le(0).any()
        or order_count.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("Doris sparse counts contain invalid qty or count values")
    side = count_rows["side"].fillna("").astype(str).str.upper()
    ord_type = count_rows["ord_type"].fillna("").astype(str).str.upper()
    board = count_rows["board"].fillna("").astype(str)
    if not board.isin(["main", "chi_next"]).all():
        raise ValueError("Doris sparse counts contain an invalid board")
    counts = pd.DataFrame(
        {
            "date": selected_day,
            "qty": qty.astype("int64").to_numpy(),
            "side": side.where(side.isin(["B", "S"]), "UNKNOWN").to_numpy(),
            "ord_type": ord_type.where(
                ord_type.isin(["L", "M", "U"]), "UNKNOWN"
            ).to_numpy(),
            "board": board.to_numpy(),
            "order_count": order_count.astype("int64").to_numpy(),
        }
    ).sort_values(
        ["qty", "side", "ord_type", "board"], kind="mergesort", ignore_index=True
    )
    if counts.duplicated(["qty", "side", "ord_type", "board"]).any():
        raise ValueError("Doris sparse count keys are duplicated")
    if sum(int(value) for value in counts["order_count"]) != int(
        metric["valid_qty_count"]
    ):
        raise ValueError("Doris sparse count conservation failed")
    if sum(
        int(value)
        for value in counts.loc[counts["side"].eq("UNKNOWN"), "order_count"]
    ) != int(metric["unknown_side_count"]):
        raise ValueError("Doris unknown-side quality count does not reconcile")
    if sum(
        int(value)
        for value in counts.loc[counts["ord_type"].eq("UNKNOWN"), "order_count"]
    ) != int(metric["unknown_ord_type_count"]):
        raise ValueError("Doris unknown-order-type quality count does not reconcile")
    if int(metric["duplicate_order_key_count"]) or int(
        metric["duplicate_extra_row_count"]
    ):
        raise ValueError("duplicate order identity quality gate failed")
    return OrderQtyDay(
        date=selected_day,
        counts=counts,
        quality=quality,
        sql_seconds=float(sql_seconds),
        doris_output_bytes=int(output_bytes),
    )


def _run_order_qty_query(sql: str) -> tuple[pd.DataFrame, int]:
    login = os.environ.get("SIRUI_DB_LOGIN_PATH", "").strip()
    database = os.environ.get("SIRUI_DB_NAME", "").strip()
    if not _NAME_RE.fullmatch(login) or not _NAME_RE.fullmatch(database):
        raise RuntimeError(
            "Doris query requires valid SIRUI_DB_LOGIN_PATH and SIRUI_DB_NAME"
        )
    command = [
        "mysql",
        f"--login-path={login}",
        "--batch",
        "--raw",
        database,
        "-e",
        sql,
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=7_200, check=False
        )
    except FileNotFoundError as exc:
        raise RuntimeError("mysql client is not available on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Doris order quantity query timed out") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()[:1_000]
        raise RuntimeError(
            f"Doris order quantity query failed (exit {completed.returncode}): {detail}"
        )
    output = completed.stdout
    if not output.strip():
        raise RuntimeError("Doris order quantity query returned no output")
    frame = pd.read_csv(
        io.StringIO(output),
        sep="\t",
        dtype=str,
        keep_default_na=False,
        na_values=["NULL", "\\N"],
    )
    return frame, len(output.encode("utf-8"))


def period_for_date(day: str) -> str:
    try:
        selected_day = _canonical_day(str(day))
    except ValueError as exc:
        raise ValueError(
            f"date is outside the frozen study periods: {day!r}"
        ) from exc
    if "2024-01-01" <= selected_day <= "2024-12-31":
        return "2024"
    if "2025-01-01" <= selected_day <= "2025-12-31":
        return "2025"
    if "2026-01-01" <= selected_day <= "2026-06-30":
        return "2026H1"
    raise ValueError(f"date is outside the frozen study periods: {day!r}")


def _validated_daily_counts(daily: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "qty", "side", "ord_type", "board", "order_count"}
    missing = sorted(required - set(daily.columns))
    if missing:
        raise ValueError(f"daily counts are missing columns: {missing}")
    result = daily.loc[:, list(required)].copy()
    qty = pd.to_numeric(result["qty"], errors="coerce")
    count = pd.to_numeric(result["order_count"], errors="coerce")
    if (
        qty.isna().any()
        or count.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(count, np.floor(count)).all()
        or qty.le(0).any()
        or count.le(0).any()
        or qty.gt(np.iinfo(np.int64).max).any()
        or count.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("qty and order_count must be positive int64 values")
    result["qty"] = qty.astype("int64")
    result["order_count"] = count.astype("int64")
    result["date"] = result["date"].astype(str)
    result["period"] = result["date"].map(period_for_date)
    for column in ("side", "ord_type", "board"):
        result[column] = result[column].fillna("UNKNOWN").astype(str)
    return result


def _checked_int64_total(values: Sequence[object]) -> int:
    total = sum(int(value) for value in values)
    if total < 0 or total > np.iinfo(np.int64).max:
        raise OverflowError("count total exceeds int64")
    return total


def _ranked_scope(frame: pd.DataFrame, scope_type: str, scope_value: str) -> pd.DataFrame:
    total = _checked_int64_total(frame["order_count"])
    grouped = (
        frame.groupby("qty", sort=True, as_index=False)["order_count"]
        .sum()
        .sort_values(["order_count", "qty"], ascending=[False, True], kind="mergesort")
        .reset_index(drop=True)
    )
    if total <= 0:
        raise ValueError("scope order count must be positive")
    grouped.insert(0, "scope_value", scope_value)
    grouped.insert(0, "scope_type", scope_type)
    grouped["order_count"] = grouped["order_count"].astype("int64")
    grouped["order_mass"] = grouped["order_count"].astype(float) / total
    grouped["cumulative_mass"] = grouped["order_mass"].cumsum()
    grouped["qty_rank"] = np.arange(1, len(grouped) + 1, dtype=np.int64)
    return grouped.loc[:, EXACT_COLUMNS]


def reduce_exact_counts(daily: pd.DataFrame) -> pd.DataFrame:
    source = _validated_daily_counts(daily)
    pieces = [_ranked_scope(source, "all", "all")]
    for scope_type in ("period", "side", "board", "ord_type"):
        for scope_value, group in source.groupby(scope_type, sort=True, dropna=False):
            pieces.append(_ranked_scope(group, scope_type, str(scope_value)))
    return pd.concat(pieces, ignore_index=True)


def weighted_qty_quantiles(
    counts: pd.DataFrame, probabilities: Sequence[float]
) -> dict[str, int]:
    if not {"qty", "order_count"}.issubset(counts.columns):
        raise ValueError("counts must contain qty and order_count")
    qty = pd.to_numeric(counts["qty"], errors="coerce")
    weight = pd.to_numeric(counts["order_count"], errors="coerce")
    if (
        counts.empty
        or qty.isna().any()
        or weight.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(weight, np.floor(weight)).all()
        or qty.le(0).any()
        or weight.le(0).any()
        or qty.gt(np.iinfo(np.int64).max).any()
        or weight.gt(np.iinfo(np.int64).max).any()
    ):
        raise ValueError("quantile counts must be positive int64 values")
    values = pd.DataFrame(
        {"qty": qty.astype("int64"), "order_count": weight.astype("int64")}
    )
    total = _checked_int64_total(values["order_count"])
    values = values.groupby("qty", sort=True, as_index=False)["order_count"].sum()
    cumulative = values["order_count"].cumsum().to_numpy(dtype=np.int64)
    result: dict[str, int] = {}
    for probability in probabilities:
        value = float(probability)
        if not np.isfinite(value) or not 0 < value <= 1:
            raise ValueError(f"quantile probability must be in (0, 1]: {probability!r}")
        threshold = max(1, int(np.ceil(value * total)))
        position = int(np.searchsorted(cumulative, threshold, side="left"))
        percent = f"{value * 100:.9f}".rstrip("0").rstrip(".").replace(".", "_")
        result[f"p{percent}"] = int(values.iloc[position]["qty"])
    return result


def build_log_binned_distribution(
    counts: pd.DataFrame, edges: np.ndarray
) -> pd.DataFrame:
    boundaries = np.asarray(edges)
    if (
        boundaries.ndim != 1
        or len(boundaries) < 2
        or not np.issubdtype(boundaries.dtype, np.integer)
        or np.any(boundaries <= 0)
        or np.any(boundaries[1:] <= boundaries[:-1])
    ):
        raise ValueError("log-bin edges must be increasing positive integers")
    boundaries = boundaries.astype(np.int64, copy=False)
    exact = counts.copy() if "scope_type" in counts.columns else reduce_exact_counts(counts)
    required = {"scope_type", "scope_value", "qty", "order_count"}
    if not required.issubset(exact.columns):
        raise ValueError("exact counts have an invalid schema")
    exact = exact.loc[exact["scope_type"].isin(["all", "period"]), list(required)]
    if exact.empty:
        raise ValueError("log-bin distribution requires all or period counts")
    qty = pd.to_numeric(exact["qty"], errors="coerce")
    order_count = pd.to_numeric(exact["order_count"], errors="coerce")
    if (
        qty.isna().any()
        or order_count.isna().any()
        or not np.equal(qty, np.floor(qty)).all()
        or not np.equal(order_count, np.floor(order_count)).all()
        or qty.le(0).any()
        or order_count.le(0).any()
        or int(qty.min()) < int(boundaries[0])
        or int(qty.max()) >= int(boundaries[-1])
    ):
        raise ValueError("log-bin edges do not cover positive integer counts")
    exact["qty"] = qty.astype("int64")
    exact["order_count"] = order_count.astype("int64")

    pieces: list[pd.DataFrame] = []
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        positions = np.searchsorted(
            boundaries, group["qty"].to_numpy(dtype=np.int64), side="right"
        ) - 1
        max_position = int(positions.max())
        histogram = np.zeros(max_position + 1, dtype=np.int64)
        for position, count in zip(
            positions,
            group["order_count"].to_numpy(dtype=np.int64),
            strict=True,
        ):
            next_value = int(histogram[int(position)]) + int(count)
            if next_value > np.iinfo(np.int64).max:
                raise OverflowError("log-bin count exceeds int64")
            histogram[int(position)] = next_value
        binned = pd.DataFrame(
            {
                "scope_type": str(scope_type),
                "scope_value": str(scope_value),
                "bin_index": np.arange(max_position + 1, dtype=np.int64),
                "bin_left": boundaries[: max_position + 1],
                "bin_right": boundaries[1 : max_position + 2],
                "order_count": histogram.astype(np.int64),
            }
        )
        total = _checked_int64_total(binned["order_count"])
        binned["order_mass"] = binned["order_count"].astype(float) / total
        binned["ccdf"] = binned["order_mass"][::-1].cumsum()[::-1]
        pieces.append(binned)
    return pd.concat(pieces, ignore_index=True)


def build_remainder100_distribution(counts: pd.DataFrame) -> pd.DataFrame:
    if "scope_type" in counts.columns:
        selected = counts.loc[
            counts["scope_type"].eq("side"),
            ["scope_value", "qty", "order_count"],
        ].rename(columns={"scope_value": "side"})
        if selected.empty:
            raise ValueError("exact counts contain no side scopes")
    else:
        selected = _validated_daily_counts(counts)[["side", "qty", "order_count"]]
    pieces: list[pd.DataFrame] = []
    for side, group in selected.groupby("side", sort=True, dropna=False):
        qty = pd.to_numeric(group["qty"], errors="coerce")
        order_count = pd.to_numeric(group["order_count"], errors="coerce")
        if (
            qty.isna().any()
            or order_count.isna().any()
            or not np.equal(qty, np.floor(qty)).all()
            or not np.equal(order_count, np.floor(order_count)).all()
            or qty.le(0).any()
            or order_count.le(0).any()
        ):
            raise ValueError("remainder counts must be positive integers")
        histogram = np.zeros(100, dtype=np.int64)
        for remainder, count in zip(
            np.remainder(qty.astype("int64").to_numpy(), 100),
            order_count.astype("int64").to_numpy(),
            strict=True,
        ):
            next_value = int(histogram[int(remainder)]) + int(count)
            if next_value > np.iinfo(np.int64).max:
                raise OverflowError("remainder count exceeds int64")
            histogram[int(remainder)] = next_value
        total = _checked_int64_total(histogram)
        piece = pd.DataFrame(
            {
                "side": str(side),
                "remainder100": np.arange(100, dtype=np.int64),
                "order_count": histogram.astype(np.int64),
                "order_mass": histogram.astype(float) / total,
            }
        )
        pieces.append(piece)
    return pd.concat(pieces, ignore_index=True)


def build_qty_summary(counts: pd.DataFrame) -> pd.DataFrame:
    exact = counts.copy() if "scope_type" in counts.columns else reduce_exact_counts(counts)
    required = {"scope_type", "scope_value", "qty", "order_count"}
    if not required.issubset(exact.columns):
        raise ValueError("exact counts have an invalid schema")
    exact = exact.loc[
        exact["scope_type"].isin(["all", "period", "side"]),
        ["scope_type", "scope_value", "qty", "order_count"],
    ]
    rows: list[dict[str, object]] = []
    probabilities = (0.5, 0.75, 0.9, 0.95, 0.99, 0.999)
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        total = _checked_int64_total(group["order_count"])
        if total <= 0:
            raise ValueError("summary scope order count must be positive")
        quantiles = weighted_qty_quantiles(group, probabilities)
        row: dict[str, object] = {
            "scope_type": str(scope_type),
            "scope_value": str(scope_value),
            "valid_order_count": total,
            "invalid_order_count": 0,
            "unique_qty_count": int(group["qty"].nunique()),
            "min_qty": int(group["qty"].min()),
            "max_qty": int(group["qty"].max()),
        }
        row.update({f"{key}_qty": value for key, value in quantiles.items()})
        qty_values = group["qty"].to_numpy(dtype=np.int64)
        weights = group["order_count"].to_numpy(dtype=np.int64)
        for divisor in (100, 200, 500, 1_000):
            row[f"divisible_{divisor}_mass"] = float(
                weights[np.remainder(qty_values, divisor) == 0].sum() / total
            )
            row[f"exact_{divisor}_mass"] = float(
                weights[qty_values == divisor].sum() / total
            )
        ranked = group.sort_values(
            ["order_count", "qty"], ascending=[False, True], kind="mergesort"
        )
        for top_n in (10, 50, 100):
            row[f"top_{top_n}_mass"] = float(
                ranked.head(top_n)["order_count"].sum() / total
            )
        rows.append(row)
    result = pd.DataFrame(rows)
    integer_columns = [
        "valid_order_count",
        "invalid_order_count",
        "unique_qty_count",
        "min_qty",
        "max_qty",
        "p50_qty",
        "p75_qty",
        "p90_qty",
        "p95_qty",
        "p99_qty",
        "p99_9_qty",
    ]
    result[integer_columns] = result[integer_columns].astype("int64")
    return result


def validate_distribution_bundle(bundle: Mapping[str, pd.DataFrame]) -> None:
    required = {"exact", "log_bins", "remainder100", "summary"}
    missing = sorted(required - set(bundle))
    if missing:
        raise ValueError(f"distribution bundle is missing tables: {missing}")
    exact = bundle["exact"]
    log_bins = bundle["log_bins"]
    remainder = bundle["remainder100"]
    summary = bundle["summary"]
    if tuple(exact.columns) != EXACT_COLUMNS:
        raise ValueError("exact distribution schema mismatch")
    numeric_tables = (
        (exact, ("qty", "order_count", "order_mass", "cumulative_mass", "qty_rank")),
        (log_bins, ("bin_left", "bin_right", "order_count", "order_mass", "ccdf")),
        (remainder, ("remainder100", "order_count", "order_mass")),
    )
    for frame, columns in numeric_tables:
        if frame.empty or any(column not in frame.columns for column in columns):
            raise ValueError("distribution bundle table is empty or malformed")
        values = frame.loc[:, columns].apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(values.to_numpy(dtype=float)).all():
            raise ValueError("distribution bundle contains NaN or infinite values")

    all_exact = exact.loc[
        exact["scope_type"].eq("all") & exact["scope_value"].eq("all")
    ]
    if all_exact.empty:
        raise ValueError("exact distribution has no all scope")
    overall_total = _checked_int64_total(all_exact["order_count"])
    for (scope_type, scope_value), group in exact.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        total = _checked_int64_total(group["order_count"])
        expected_mass = group["order_count"].to_numpy(dtype=float) / total
        if (
            total <= 0
            or not np.allclose(group["order_mass"], expected_mass, rtol=0, atol=1e-12)
            or not np.allclose(
                group["cumulative_mass"], np.cumsum(expected_mass), rtol=0, atol=1e-12
            )
            or group["qty_rank"].tolist() != list(range(1, len(group) + 1))
        ):
            raise ValueError(
                f"exact distribution mass or rank failed: {scope_type}/{scope_value}"
            )
    for scope_type in ("period", "side", "board", "ord_type"):
        scoped_total = _checked_int64_total(
            exact.loc[exact["scope_type"].eq(scope_type), "order_count"]
        )
        if scoped_total != overall_total:
            raise ValueError(f"exact {scope_type} count conservation failed")

    for (scope_type, scope_value), group in log_bins.groupby(
        ["scope_type", "scope_value"], sort=True, dropna=False
    ):
        masses = group["order_mass"].to_numpy(dtype=float)
        ccdf = group["ccdf"].to_numpy(dtype=float)
        if (
            _checked_int64_total(group["order_count"]) <= 0
            or not np.isclose(masses.sum(), 1.0, rtol=0, atol=1e-12)
            or np.any(np.diff(ccdf) > 1e-12)
            or not np.isclose(ccdf[-1], masses[-1], rtol=0, atol=1e-12)
        ):
            raise ValueError(f"log-bin mass failed: {scope_type}/{scope_value}")
    log_total = _checked_int64_total(
        log_bins.loc[
            log_bins["scope_type"].eq("all") & log_bins["scope_value"].eq("all"),
            "order_count",
        ]
    )
    if log_total != overall_total:
        raise ValueError("log-bin count conservation failed")

    for side, group in remainder.groupby("side", sort=True, dropna=False):
        if (
            _checked_int64_total(group["order_count"]) <= 0
            or not np.isclose(group["order_mass"].sum(), 1.0, rtol=0, atol=1e-12)
            or set(group["remainder100"].astype(int)) != set(range(100))
        ):
            raise ValueError(f"remainder mass failed: {side}")
    if _checked_int64_total(remainder["order_count"]) != overall_total:
        raise ValueError("remainder count conservation failed")

    summary_all = summary.loc[
        summary["scope_type"].eq("all") & summary["scope_value"].eq("all")
    ]
    if len(summary_all) != 1 or int(summary_all.iloc[0]["valid_order_count"]) != overall_total:
        raise ValueError("summary count conservation failed")


__all__ = [
    "EXACT_COLUMNS",
    "OrderQtyDay",
    "build_log_binned_distribution",
    "build_order_qty_distribution_sql",
    "build_qty_summary",
    "build_remainder100_distribution",
    "period_for_date",
    "reduce_exact_counts",
    "reduce_order_qty_day_in_doris",
    "validate_distribution_bundle",
    "weighted_qty_quantiles",
]
