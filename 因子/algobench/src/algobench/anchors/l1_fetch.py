"""Build the shared reference-data caches from the company Doris ``l1`` database.

Produces datasets that are schema- and layout-compatible with the historical
RQData fetchers, so every downstream consumer (attention panel, formal label
pipeline, pilot runner) keeps reading the exact same parquet caches:

- ``trading_calendar`` / ``instruments`` / ``daily_price`` / ``st_status`` /
  ``doris_l2_availability`` under ``rqdata_raw_path(output_root)`` with
  ``batch_manifest.jsonl`` receipts;
- ``daily_price_adjusted`` under ``attention_adjusted_price_root(output_root)``
  with its own manifest.

Semantics mirrored from the RQData path:

- raw ``daily_price`` excludes suspended stock-days (rq used
  ``skip_suspended=True``); ``daily_price_adjusted`` keeps them and carries the
  authoritative ``is_suspended`` flag, derived here as ``volume == 0``;
- pre-adjustment uses the sparse cumulative ``ex_cum_factor`` as-of each date,
  re-anchored to the factor as of ``adjusted_end_date`` so the anchor is
  deterministic and reproducible: ``px_adj = px * f(d) / f(anchor)``.

The formal chain has no RQData fallback.  Legacy normalisation/schema helpers
remain imported for cache compatibility; margin/LHB/index datasets are
intentionally not produced here (out of scope for the formal factor work).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

from ..config import BenchConfig
from ..paths import (
    attention_adjusted_price_manifest_path,
    attention_adjusted_price_root,
    rqdata_batch_manifest_path,
    rqdata_manifest_path,
    rqdata_preflight_path,
    rqdata_raw_path,
)
from . import l1_io
from .rqdata_fetch import (
    ATTENTION_PRICE_END,
    ATTENTION_PRICE_SCHEMA_VERSION,
    ATTENTION_PRICE_START,
    BatchManifest,
    BatchRecord,
    RQDataSchemaError,
    _atomic_write_parquet,
    _explicit_doris_scope,
    _now,
    month_chunks,
    normalize_daily_price,
    normalize_instruments,
    scan_doris_l2_availability,
)

PROVIDER = "DorisL1"
SCHEMA_VERSION = "l1-v1"


class L1SchemaError(RQDataSchemaError):
    """Raised when an l1 table no longer satisfies the expected contract."""


@dataclass(frozen=True)
class L1FetchResult:
    manifest_path: Path
    adjusted_manifest_path: Path
    preflight_path: Path
    passed: bool
    records: tuple[BatchRecord, ...]
    adjusted_records: tuple[BatchRecord, ...]
    warnings: tuple[str, ...]


def _require(frame: pd.DataFrame, required: Sequence[str], dataset: str) -> None:
    missing = [col for col in required if col not in frame.columns]
    if missing:
        raise L1SchemaError(
            f"l1 {dataset} schema drift; missing columns: {missing}; got={list(frame.columns)}"
        )


def build_trading_calendar(raw: pd.DataFrame) -> pd.DataFrame:
    _require(raw, ["date"], "trading_days")
    dates = sorted({str(value) for value in raw["date"].dropna()})
    if not dates:
        raise L1SchemaError("l1 trading_days returned no rows for the requested window")
    return pd.DataFrame({"date": dates})


def build_instruments(raw: pd.DataFrame, *, start: str, end: str) -> pd.DataFrame:
    _require(
        raw,
        ["order_book_id", "exchange", "board_type", "listed_date", "de_listed_date"],
        "instrument_daily",
    )
    source = pd.DataFrame(
        {
            "order_book_id": raw["order_book_id"].astype(str),
            "symbol": raw.get("name", pd.Series("", index=raw.index)).astype(str),
            "exchange": raw["exchange"].astype(str),
            # instrument_daily carries A-share common stocks only; the rq-side
            # normalizer still re-checks the .XSHE suffix and 0/3 code prefix.
            "type": "CS",
            "board_type": raw["board_type"].astype(str),
            "special_type": raw.get("special_type", pd.Series("", index=raw.index)).astype(str),
            "status": raw.get("status", pd.Series("", index=raw.index)).astype(str),
            "listed_date": raw["listed_date"],
            "de_listed_date": raw["de_listed_date"],
        }
    )
    return normalize_instruments(source, start=start, end=end)


def build_daily_price(raw: pd.DataFrame) -> pd.DataFrame:
    required = [
        "order_book_id",
        "date",
        "close",
        "high",
        "low",
        "total_turnover",
        "volume",
        "num_trades",
    ]
    _require(raw, required, "daily_bar")
    source = raw.loc[:, required].copy()
    for col in ["close", "high", "low", "total_turnover", "volume", "num_trades"]:
        source[col] = pd.to_numeric(source[col], errors="coerce")
    # Mirror the rq raw cache (skip_suspended=True): suspended days are absent.
    source = source[source["volume"].fillna(0) > 0].reset_index(drop=True)
    return normalize_daily_price(source)


def build_turnover_rate(raw: pd.DataFrame) -> pd.DataFrame:
    """Reconstruct fraction-valued turnover from same-day Doris L1 fields.

    ``turnover_rate = daily_bar.volume / share_structure.circulation_a``.
    Missing or non-positive circulating A shares remain economically undefined
    (NaN); they are never replaced by free float or transaction amount.
    """

    required = ["order_book_id", "date", "volume", "circulation_a"]
    _require(raw, required, "daily_bar/share_structure turnover join")
    source = raw.loc[:, required].copy()
    identifiers = source["order_book_id"].astype("string")
    invalid_identifiers = ~identifiers.str.fullmatch(r"\d{6}\.XSHE", na=False)
    if invalid_identifiers.any():
        values = sorted(identifiers.loc[invalid_identifiers].astype(str).unique())[:5]
        raise L1SchemaError(
            f"l1 turnover join contains invalid XSHE order_book_id values: {values}"
        )
    dates = pd.to_datetime(source["date"], errors="coerce")
    if dates.isna().any():
        raise L1SchemaError("l1 turnover join contains invalid dates")
    source["date"] = dates.dt.strftime("%Y-%m-%d")
    source["code"] = identifiers.str.slice(0, 6)
    if source.duplicated(["code", "date"]).any():
        raise L1SchemaError(
            "l1 turnover join contains duplicate code/date rows; "
            "share_structure must be unique on the same-day join keys"
        )

    volume = pd.to_numeric(source["volume"], errors="coerce")
    if volume.isna().any() or (~np.isfinite(volume)).any() or volume.lt(0).any():
        raise L1SchemaError("l1 daily_bar volume must be finite and non-negative")
    circulation = pd.to_numeric(source["circulation_a"], errors="coerce")
    valid_denominator = circulation.notna() & np.isfinite(circulation) & circulation.gt(0)
    turnover_rate = (volume / circulation.where(valid_denominator)).astype("float64")
    result = pd.DataFrame(
        {
            "code": source["code"].astype(str),
            "date": source["date"].astype(str),
            "turnover_rate": turnover_rate,
        }
    )
    return result.sort_values(["code", "date"], kind="mergesort").reset_index(
        drop=True
    )


def build_adjusted_daily(
    bars: pd.DataFrame, factors: pd.DataFrame, *, anchor_date: str
) -> pd.DataFrame:
    _require(bars, ["order_book_id", "date", "open", "close", "volume"], "daily_bar")
    out = bars.loc[:, ["order_book_id", "date", "open", "close", "volume"]].copy()
    for col in ["open", "close", "volume"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    # Non-positive prices carry no information (placeholder rows on suspended
    # days); they become NaN instead of polluting the adjusted series.
    for col in ["open", "close"]:
        out[col] = out[col].where(out[col] > 0)
    out["date_ts"] = pd.to_datetime(out["date"], errors="coerce")
    out = out.dropna(subset=["date_ts"])

    if factors.empty:
        table = pd.DataFrame(
            {"order_book_id": pd.Series(dtype=str), "date_ts": pd.Series(dtype="datetime64[ns]"),
             "ex_cum_factor": pd.Series(dtype=float)}
        )
    else:
        _require(factors, ["order_book_id", "date", "ex_cum_factor"], "adjustment_factor")
        table = factors.loc[:, ["order_book_id", "date", "ex_cum_factor"]].copy()
        table["ex_cum_factor"] = pd.to_numeric(table["ex_cum_factor"], errors="coerce")
        table["date_ts"] = pd.to_datetime(table["date"], errors="coerce")
        table = (
            table.dropna(subset=["date_ts", "ex_cum_factor"])
            .loc[:, ["order_book_id", "date_ts", "ex_cum_factor"]]
            .sort_values(["order_book_id", "date_ts"], kind="mergesort")
        )

    anchor_ts = pd.Timestamp(anchor_date)
    anchor_factor = (
        table[table["date_ts"] <= anchor_ts]
        .groupby("order_book_id")["ex_cum_factor"]
        .last()
    )
    merged = pd.merge_asof(
        out.sort_values("date_ts", kind="mergesort"),
        table.sort_values("date_ts", kind="mergesort"),
        on="date_ts",
        by="order_book_id",
        direction="backward",
    )
    # Before the first recorded corporate action the cumulative factor is 1.
    factor = merged["ex_cum_factor"].fillna(1.0)
    anchor = merged["order_book_id"].map(anchor_factor).fillna(1.0)
    scale = factor / anchor
    result = pd.DataFrame(
        {
            "code": merged["order_book_id"],
            "date": merged["date"],
            "open_adj": merged["open"] * scale,
            "close_adj": merged["close"] * scale,
            "is_suspended": ~(merged["volume"].fillna(0) > 0),
        }
    )
    return result.sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)


def build_st_status(raw: pd.DataFrame) -> pd.DataFrame:
    _require(raw, ["order_book_id", "date", "is_st"], "st_status")
    flags = pd.to_numeric(raw["is_st"], errors="coerce")
    if flags.isna().any():
        raise L1SchemaError("l1 st_status contains non-numeric is_st values")
    return pd.DataFrame(
        {
            "code": raw["order_book_id"].astype(str),
            "date": raw["date"].astype(str),
            "is_st": flags.astype(int).astype(bool),
        }
    )


def _write_l1_manifest(
    path: Path,
    *,
    records: Sequence[BatchRecord],
    adjusted_records: Sequence[BatchRecord],
    preflight: pd.DataFrame,
    start: str,
    end: str,
    warnings: Sequence[str],
) -> Path:
    lines = [
        "# L1 Reference Cache Manifest",
        "",
        f"- generated_at: `{_now()}`",
        f"- provider: `{PROVIDER}` (company Doris l1 database)",
        f"- schema_version: `{SCHEMA_VERSION}` (adjusted: `{ATTENTION_PRICE_SCHEMA_VERSION}`)",
        f"- date_window: `{start}` to `{end}`",
        "- evaluation_access: `offline cache only; SQL access is fetch-stage only`",
        "",
        "## Dataset Summary",
        "",
        "| dataset | batches | rows | failed |",
        "|---|---:|---:|---:|",
    ]
    frame = pd.DataFrame(
        [
            {"dataset": item.dataset, "rows": item.rows, "failed": item.status == "failed"}
            for item in [*records, *adjusted_records]
        ]
    )
    if not frame.empty:
        for dataset, part in frame.groupby("dataset", sort=True):
            ok = part[~part["failed"]]
            lines.append(
                f"| `{dataset}` | {len(part)} | {int(ok['rows'].sum())} | {int(part['failed'].sum())} |"
            )
    lines.extend(["", "## Preflight", ""])
    for row in preflight.to_dict("records"):
        state = "yes" if bool(row.get("passed")) else "no"
        lines.append(f"- `{row.get('gate', '')}`: passed={state} ({row.get('detail', '')})")
    lines.extend(["", "## Warnings", ""])
    if warnings:
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.append("- none")
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def fetch_l1_reference(
    cfg: BenchConfig,
    *,
    force: bool = False,
    runner: l1_io.QueryRunner | None = None,
    include_availability: bool = False,
) -> L1FetchResult:
    params = dict(cfg.raw.get("l1", {}))
    rq_params = dict(cfg.raw.get("rqdata", {}))
    start = str(params.get("start_date", rq_params.get("start_date", "2020-01-01")))
    end = str(params.get("end_date", rq_params.get("end_date", "2026-07-10")))
    market = str(params.get("calendar_market", "cn"))
    adj_start = str(params.get("adjusted_start_date", ATTENTION_PRICE_START))
    adj_end = str(params.get("adjusted_end_date", ATTENTION_PRICE_END))
    login_path = params.get("login_path")
    database = params.get("database")
    if runner is None:
        runner = lambda sql: l1_io.run_l1_query(sql, login_path=login_path, database=database)

    # Freeze one generation timestamp for every newly fetched shard in this
    # invocation.  BatchManifest preserves an existing fetched_at column.
    generation_timestamp = _now()

    def _generation(frame: pd.DataFrame) -> pd.DataFrame:
        stamped = frame.copy()
        stamped["fetched_at"] = generation_timestamp
        return stamped

    root = rqdata_raw_path(cfg.output_root)
    root.mkdir(parents=True, exist_ok=True)
    manifest = BatchManifest(rqdata_batch_manifest_path(cfg.output_root), schema_version=SCHEMA_VERSION)
    warnings: list[str] = []

    calendar_key = f"trading_calendar__{start}_{end}"
    calendar_path = root / "trading_calendar" / f"{calendar_key}.parquet"
    item = manifest.run(
        dataset="trading_calendar",
        batch_key=calendar_key,
        path=calendar_path,
        fetcher=lambda: _generation(
            build_trading_calendar(
                runner(l1_io.sql_trading_days(start=start, end=end, market=market))
            )
        ),
        force=force,
        provider=PROVIDER,
    )
    trading_dates: list[str] = []
    if item.status != "failed" and calendar_path.exists():
        trading_dates = pd.read_parquet(calendar_path)["date"].dropna().astype(str).tolist()
    if not trading_dates:
        warnings.append("trading calendar is empty; all date-dependent datasets are blocked")

    instruments_key = f"instruments__{start}_{end}"
    instruments_path = root / "instruments" / f"{instruments_key}.parquet"
    item = manifest.run(
        dataset="instruments",
        batch_key=instruments_key,
        path=instruments_path,
        fetcher=lambda: _generation(
            build_instruments(
                runner(l1_io.sql_instruments_latest(end=end)), start=start, end=end
            )
        ),
        force=force,
        provider=PROVIDER,
    )
    instruments = (
        pd.read_parquet(instruments_path)
        if item.status != "failed" and instruments_path.exists()
        else pd.DataFrame()
    )
    if instruments.empty:
        warnings.append("instrument candidate set is empty; all dependent datasets are blocked")

    if include_availability and not instruments.empty and trading_dates:
        doris_instruments, doris_dates = _explicit_doris_scope(
            cfg, instruments=instruments, trading_dates=trading_dates
        )
        l2_dates = scan_doris_l2_availability(
            cfg,
            instruments=doris_instruments,
            manifest=manifest,
            root=root,
            dates=doris_dates,
            force=force,
        )
        if not l2_dates:
            warnings.append("no Doris L2 availability rows were found for the explicit stock-date checks")

    if trading_dates:
        for chunk_start, chunk_end in month_chunks(start, end):
            key = f"daily_price__{chunk_start}_{chunk_end}__xshe_all"
            path = (
                root
                / "daily_price"
                / f"year={chunk_start[:4]}"
                / f"month={chunk_start[5:7]}"
                / f"{key}.parquet"
            )
            manifest.run(
                dataset="daily_price",
                batch_key=key,
                path=path,
                fetcher=lambda s=chunk_start, e=chunk_end: _generation(
                    build_daily_price(runner(l1_io.sql_daily_bar(start=s, end=e)))
                ),
                force=force,
                provider=PROVIDER,
            )
        for chunk_start, chunk_end in month_chunks(start, end):
            key = f"st_status__{chunk_start}_{chunk_end}__xshe_all"
            path = (
                root
                / "st_status"
                / f"year={chunk_start[:4]}"
                / f"month={chunk_start[5:7]}"
                / f"{key}.parquet"
            )
            manifest.run(
                dataset="st_status",
                batch_key=key,
                path=path,
                fetcher=lambda s=chunk_start, e=chunk_end: _generation(
                    build_st_status(runner(l1_io.sql_st_status(start=s, end=e)))
                ),
                force=force,
                provider=PROVIDER,
            )

    adjusted_root = attention_adjusted_price_root(cfg.output_root)
    adjusted_root.mkdir(parents=True, exist_ok=True)
    adjusted_manifest = BatchManifest(
        attention_adjusted_price_manifest_path(cfg.output_root),
        schema_version=ATTENTION_PRICE_SCHEMA_VERSION,
    )
    factor_cache: dict[str, pd.DataFrame] = {}

    def _factors() -> pd.DataFrame:
        if "frame" not in factor_cache:
            factor_cache["frame"] = runner(l1_io.sql_adjustment_factor(end=adj_end))
        return factor_cache["frame"]

    if trading_dates:
        for chunk_start, chunk_end in month_chunks(adj_start, adj_end):
            key = f"daily_price_adjusted__{chunk_start}_{chunk_end}__xshe_all"
            path = (
                adjusted_root
                / f"year={chunk_start[:4]}"
                / f"month={chunk_start[5:7]}"
                / f"{key}.parquet"
            )
            adjusted_manifest.run(
                dataset="daily_price_adjusted",
                batch_key=key,
                path=path,
                fetcher=lambda s=chunk_start, e=chunk_end: _generation(
                    build_adjusted_daily(
                        runner(l1_io.sql_daily_bar(start=s, end=e)),
                        _factors(),
                        anchor_date=adj_end,
                    )
                ),
                force=force,
                provider=PROVIDER,
            )

    # The shared provider-neutral root can also contain optional RQData-only
    # datasets.  L1 acceptance is scoped to the four core raw datasets plus
    # the adjusted fifth dataset below; L2 availability has its own provider.
    l1_raw_datasets = {
        "trading_calendar",
        "instruments",
        "daily_price",
        "st_status",
    }
    records = tuple(
        record for record in manifest.records if record.dataset in l1_raw_datasets
    )
    adjusted_records = tuple(
        record for record in adjusted_manifest.records if record.dataset == "daily_price_adjusted"
    )
    all_records = [*records, *adjusted_records]
    failures = [record for record in all_records if record.status == "failed"]
    duplicates = [record for record in all_records if record.duplicate_primary_keys]
    abnormal = [record for record in all_records if record.abnormal_values]
    generation_timestamps: set[str] = set()
    invalid_generation = False
    cache_providers: set[str] = set()
    for record in all_records:
        path = Path(record.path)
        if record.status == "failed" or not path.exists():
            continue
        provenance = pd.read_parquet(path, columns=["fetched_at", "provider"])
        parsed = pd.to_datetime(provenance["fetched_at"], errors="coerce", utc=True)
        if parsed.isna().any():
            invalid_generation = True
        generation_timestamps.update(
            value.isoformat() for value in parsed.dropna().unique()
        )
        cache_providers.update(provenance["provider"].dropna().astype(str).unique())
    if failures:
        warnings.append(f"failed batches: {len(failures)}")
    if duplicates:
        warnings.append(f"batches with duplicate primary keys: {len(duplicates)}")
    if abnormal:
        warnings.append(f"batches with abnormal values: {len(abnormal)}")
    if len(generation_timestamps) != 1 or invalid_generation:
        warnings.append(
            "reference cache mixes fetched_at generations (exact timestamps); "
            "rerun the complete "
            "L1 fetch with an explicitly approved full refresh"
        )
    if cache_providers != {PROVIDER}:
        warnings.append(
            f"formal L1 cache provider mismatch: {sorted(cache_providers)}"
        )

    gates = [
        ("trading_calendar_rows", bool(trading_dates), f"{len(trading_dates)} dates"),
        ("instruments_rows", not instruments.empty, f"{len(instruments)} instruments"),
        ("no_failed_batches", not failures, f"{len(failures)} failed"),
        ("no_duplicate_primary_keys", not duplicates, f"{len(duplicates)} batches"),
        ("no_abnormal_values", not abnormal, f"{len(abnormal)} batches"),
        (
            "single_fetched_at_generation",
            len(generation_timestamps) == 1 and not invalid_generation,
            "generation_count="
            f"{len(generation_timestamps)} min={min(generation_timestamps, default='')} "
            f"max={max(generation_timestamps, default='')} invalid={invalid_generation}",
        ),
        (
            "formal_cache_provider",
            cache_providers == {PROVIDER},
            f"providers={sorted(cache_providers)}",
        ),
    ]
    preflight = pd.DataFrame(
        [
            {
                "gate": gate,
                "value": float(passed),
                "threshold": 1.0,
                "passed": passed,
                "detail": detail,
            }
            for gate, passed, detail in gates
        ]
    )
    preflight_path = rqdata_preflight_path(cfg.output_root)
    _atomic_write_parquet(preflight, preflight_path)
    manifest_md = _write_l1_manifest(
        rqdata_manifest_path(cfg.output_root),
        records=records,
        adjusted_records=adjusted_records,
        preflight=preflight,
        start=start,
        end=end,
        warnings=warnings,
    )
    return L1FetchResult(
        manifest_path=manifest_md,
        adjusted_manifest_path=adjusted_manifest.path,
        preflight_path=preflight_path,
        passed=all(passed for _, passed, _ in gates),
        records=records,
        adjusted_records=adjusted_records,
        warnings=tuple(warnings),
    )
