from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from ..config import BenchConfig
from ..read_cache import sha256_file
from ..paths import (
    attention_adjusted_price_manifest_path,
    attention_adjusted_price_root,
    attention_price_smoke_root,
    rqdata_batch_manifest_path,
    rqdata_manifest_path,
    rqdata_preflight_path,
    rqdata_raw_path,
)


PROVIDER = "RQData"
SCHEMA_VERSION = "rqdata-v1"
ATTENTION_PRICE_SCHEMA_VERSION = "attention-price-v1"
# This pre-adjusted cache is shared by attention and PLAN §7 formal labels.
# The tail intentionally extends past the D1 research end so D2-D4 can resolve.
ATTENTION_PRICE_START = "2020-01-01"
ATTENTION_PRICE_END = "2026-07-09"
REQUIRED_DATASETS = (
    "daily_price",
    "turnover",
    "market_cap",
    "st_status",
    "margin_targets",
    "securities_margin",
    "lhb",
    "lhb_detail",
    "index_components",
    "instruments",
)


class RQDataSchemaError(ValueError):
    """Raised when a live response no longer satisfies the frozen API contract."""


@dataclass(frozen=True)
class DatasetSchema:
    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    units: Mapping[str, str]


COMMON_COLUMNS = ("source", "provider", "schema_version", "fetched_at")
SCHEMAS: dict[str, DatasetSchema] = {
    "futures_daily": DatasetSchema(
        ("rq_code", "date", "open", "high", "low", "close", "volume", "total_turnover",
         "open_interest", "settlement") + COMMON_COLUMNS,
        ("rq_code", "date"), {"volume": "contract", "open_interest": "contract", "total_turnover": "CNY"},
    ),
    "futures_minute": DatasetSchema(
        ("rq_code", "date", "timestamp", "open", "high", "low", "close", "volume",
         "total_turnover", "open_interest") + COMMON_COLUMNS,
        ("rq_code", "timestamp"), {"volume": "contract", "open_interest": "contract", "total_turnover": "CNY"},
    ),
    "futures_open_interest": DatasetSchema(
        ("rq_code", "date", "timestamp", "open_interest") + COMMON_COLUMNS,
        ("rq_code", "timestamp"), {"open_interest": "contract"},
    ),
    "minute_price": DatasetSchema(
        ("rq_code", "date", "timestamp", "open", "high", "low", "close", "volume", "total_turnover")
        + COMMON_COLUMNS,
        ("rq_code", "timestamp"),
        {"volume": "share for stocks; contract for futures", "total_turnover": "CNY"},
    ),
    "price_reference": DatasetSchema(
        ("rq_code", "date", "open", "close", "prev_close", "total_turnover") + COMMON_COLUMNS,
        ("rq_code", "date"),
        {"total_turnover": "CNY", "close": "unadjusted"},
    ),
    "circulating_market_cap": DatasetSchema(
        ("rq_code", "date", "circulating_market_cap") + COMMON_COLUMNS,
        ("rq_code", "date"),
        {"circulating_market_cap": "CNY; PIT a_share_market_val_in_circulation"},
    ),
    "suspension_reference": DatasetSchema(
        ("rq_code", "date", "is_suspended") + COMMON_COLUMNS, ("rq_code", "date"),
        {"is_suspended": "RQData daily suspension flag"},
    ),
    "instruments": DatasetSchema(
        (
            "code",
            "rq_code",
            "symbol",
            "exchange",
            "security_type",
            "board_type",
            "special_type",
            "status",
            "listed_date",
            "de_listed_date",
        )
        + COMMON_COLUMNS,
        ("rq_code",),
        {},
    ),
    "trading_calendar": DatasetSchema(
        ("date",) + COMMON_COLUMNS,
        ("date",),
        {},
    ),
    "doris_l2_availability": DatasetSchema(
        ("code", "date") + COMMON_COLUMNS,
        ("code", "date"),
        {},
    ),
    "daily_price": DatasetSchema(
        (
            "code",
            "date",
            "close",
            "high",
            "low",
            "total_turnover",
            "volume",
            "num_trades",
            "is_suspended",
        )
        + COMMON_COLUMNS,
        ("code", "date"),
        {
            "close": "CNY/share, unadjusted",
            "high": "CNY/share, unadjusted",
            "low": "CNY/share, unadjusted",
            "total_turnover": "CNY",
            "volume": "share",
            "num_trades": "count",
        },
    ),
    "daily_price_adjusted": DatasetSchema(
        ("code", "date", "open_adj", "close_adj", "is_suspended") + COMMON_COLUMNS,
        ("code", "date"),
        {
            "open_adj": "CNY/share, pre-adjusted",
            "close_adj": "CNY/share, pre-adjusted",
            "is_suspended": "boolean from rqdatac.is_suspended",
        },
    ),
    "turnover": DatasetSchema(
        ("code", "date", "turnover_rate") + COMMON_COLUMNS,
        ("code", "date"),
        {"turnover_rate": "fraction"},
    ),
    "market_cap": DatasetSchema(
        ("code", "date", "market_cap") + COMMON_COLUMNS,
        ("code", "date"),
        {"market_cap": "CNY, PIT market_cap_3"},
    ),
    "st_status": DatasetSchema(
        ("code", "date", "is_st") + COMMON_COLUMNS,
        ("code", "date"),
        {"is_st": "boolean"},
    ),
    "margin_targets": DatasetSchema(
        ("code", "date", "is_margin_target") + COMMON_COLUMNS,
        ("code", "date"),
        {"is_margin_target": "boolean"},
    ),
    "securities_margin": DatasetSchema(
        (
            "code",
            "date",
            "margin_balance",
            "buy_on_margin_value",
            "short_sell_quantity",
            "margin_repayment",
            "short_balance_quantity",
            "short_repayment_quantity",
            "short_balance",
            "total_balance",
        )
        + COMMON_COLUMNS,
        ("code", "date"),
        {
            "margin_balance": "CNY",
            "buy_on_margin_value": "CNY",
            "short_sell_quantity": "share",
            "margin_repayment": "CNY",
            "short_balance_quantity": "share",
            "short_repayment_quantity": "share",
            "short_balance": "CNY",
            "total_balance": "CNY",
        },
    ),
    "lhb": DatasetSchema(
        (
            "code",
            "date",
            "lhb_type",
            "abnormal_s_date",
            "abnormal_e_date",
            "volume",
            "total_turnover",
            "change_rate",
            "turnover_rate",
            "amplitude",
            "deviation",
            "reason",
        )
        + COMMON_COLUMNS,
        ("code", "date", "lhb_type", "abnormal_s_date", "abnormal_e_date", "reason"),
        {"volume": "share", "total_turnover": "CNY", "turnover_rate": "fraction"},
    ),
    "lhb_detail": DatasetSchema(
        (
            "code",
            "date",
            "side",
            "rank",
            "agency",
            "lhb_type",
            "reason",
            "buy_value",
            "sell_value",
        )
        + COMMON_COLUMNS,
        ("code", "date", "side", "rank", "agency", "lhb_type", "reason"),
        {"buy_value": "CNY", "sell_value": "CNY"},
    ),
    "index_components": DatasetSchema(
        ("index_code", "index_label", "code", "date", "source_create_time") + COMMON_COLUMNS,
        ("index_code", "code", "date"),
        {},
    ),
    "index_component_events": DatasetSchema(
        (
            "index_code",
            "index_label",
            "code",
            "change_type",
            "announcement_date",
            "previous_trading_date",
            "preparation_start",
            "effective_date",
            "source_create_time",
            "announcement_date_semantics",
        )
        + COMMON_COLUMNS,
        ("index_code", "code", "change_type", "effective_date"),
        {},
    ),
}


@dataclass(frozen=True)
class BatchRecord:
    dataset: str
    batch_key: str
    status: str
    path: str
    rows: int
    date_min: str
    date_max: str
    duplicate_primary_keys: int
    abnormal_values: int
    provider: str
    schema_version: str
    fetched_at: str
    content_sha256: str
    error: str = ""


@dataclass(frozen=True)
class RQDataFetchResult:
    manifest_path: Path
    preflight_path: Path
    passed: bool
    records: tuple[BatchRecord, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class AttentionPriceFetchResult:
    manifest_path: Path
    passed: bool
    records: tuple[BatchRecord, ...]
    warnings: tuple[str, ...]
    start: str
    end: str
    codes: int
    rows: int


@dataclass(frozen=True)
class AttentionPriceSmokeResult:
    manifest_path: Path
    parquet_path: Path
    passed: bool
    codes: tuple[str, ...]
    dates: tuple[str, ...]
    suspended_code: str
    suspended_date: str
    rows: int
    warnings: tuple[str, ...]


class BatchManifest:
    def __init__(self, path: str | Path, *, schema_version: str = SCHEMA_VERSION) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.schema_version = schema_version
        self._latest: dict[tuple[str, str], BatchRecord] = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = BatchRecord(**json.loads(line))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                self._latest[(item.dataset, item.batch_key)] = item

    @property
    def records(self) -> tuple[BatchRecord, ...]:
        return tuple(sorted(self._latest.values(), key=lambda x: (x.dataset, x.batch_key)))

    def record(self, item: BatchRecord) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(asdict(item), ensure_ascii=False, sort_keys=True) + "\n")
        self._latest[(item.dataset, item.batch_key)] = item

    def run(
        self,
        *,
        dataset: str,
        batch_key: str,
        path: str | Path,
        fetcher: Callable[[], pd.DataFrame],
        force: bool,
        provider: str = PROVIDER,
        compression: str = "snappy",
        strict_cache: bool = False,
        propagate_errors: tuple[type[Exception], ...] = (),
    ) -> BatchRecord:
        output = Path(path)
        existing = self._latest.get((dataset, batch_key))
        if output.exists() and not force:
            if strict_cache and (existing is None or existing.content_sha256 != _sha256_file(output)):
                raise RQDataSchemaError(f"unverified or incompatible cached shard: {output}")
            if existing is not None and existing.content_sha256 == _sha256_file(output):
                item = BatchRecord(**{**asdict(existing), "status": "cached", "fetched_at": _now()})
            else:
                frame = pd.read_parquet(output)
                frame = _conform_frame(dataset, frame, provider=provider, schema_version=self.schema_version)
                item = _batch_record(
                    dataset,
                    batch_key,
                    output,
                    frame,
                    status="cached",
                    provider=provider,
                    schema_version=self.schema_version,
                )
            self.record(item)
            print(f"[cached] {dataset} {batch_key} rows={item.rows}", flush=True)
            return item
        failure = None
        try:
            frame = fetcher()
            frame = _conform_frame(dataset, frame, provider=provider, schema_version=self.schema_version)
            _atomic_write_parquet(frame, output, compression=compression)
            item = _batch_record(
                dataset,
                batch_key,
                output,
                frame,
                status="fetched",
                provider=provider,
                schema_version=self.schema_version,
            )
            print(f"[fetched] {dataset} {batch_key} rows={item.rows}", flush=True)
        except Exception as exc:
            if isinstance(exc, propagate_errors):
                failure = exc
            item = BatchRecord(
                dataset=dataset,
                batch_key=batch_key,
                status="failed",
                path=str(output),
                rows=0,
                date_min="",
                date_max="",
                duplicate_primary_keys=0,
                abnormal_values=0,
                provider=provider,
                schema_version=self.schema_version,
                fetched_at=_now(),
                content_sha256="",
                error=f"{type(exc).__name__}: {exc}",
            )
            print(f"[failed] {dataset} {batch_key}: {item.error}", flush=True)
        self.record(item)
        if item.status == "failed" and propagate_errors and failure is not None:
            raise failure
        return item


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: str | Path) -> str:
    return sha256_file(path)


def _atomic_write_parquet(frame: pd.DataFrame, path: str | Path, *, compression: str = "snappy") -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    frame.to_parquet(temporary, index=False, compression=compression)
    os.replace(temporary, output)


def _batch_record(
    dataset: str,
    batch_key: str,
    path: Path,
    frame: pd.DataFrame,
    *,
    status: str,
    provider: str,
    schema_version: str = SCHEMA_VERSION,
) -> BatchRecord:
    schema = SCHEMAS[dataset]
    duplicate_count = int(frame.duplicated(list(schema.primary_key), keep=False).sum()) if not frame.empty else 0
    dates = pd.to_datetime(frame.get("date", pd.Series(dtype=str)), errors="coerce")
    return BatchRecord(
        dataset=dataset,
        batch_key=batch_key,
        status=status,
        path=str(path),
        rows=len(frame),
        date_min=dates.min().date().isoformat() if dates.notna().any() else "",
        date_max=dates.max().date().isoformat() if dates.notna().any() else "",
        duplicate_primary_keys=duplicate_count,
        abnormal_values=_abnormal_value_count(dataset, frame),
        provider=provider,
        schema_version=schema_version,
        fetched_at=_now(),
        content_sha256=_sha256_file(path),
    )


def _abnormal_value_count(dataset: str, frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    checks: list[pd.Series] = []
    if dataset == "daily_price":
        for col in ["close", "high", "low", "total_turnover", "volume", "num_trades"]:
            checks.append(pd.to_numeric(frame[col], errors="coerce").lt(0))
        checks.append(pd.to_numeric(frame["high"], errors="coerce").lt(pd.to_numeric(frame["low"], errors="coerce")))
    elif dataset == "daily_price_adjusted":
        for col in ["open_adj", "close_adj"]:
            values = pd.to_numeric(frame[col], errors="coerce")
            checks.append(values.notna() & values.le(0))
    elif dataset == "turnover":
        values = pd.to_numeric(frame["turnover_rate"], errors="coerce")
        checks.extend([values.lt(0), values.gt(1)])
    elif dataset == "market_cap":
        checks.append(pd.to_numeric(frame["market_cap"], errors="coerce").le(0))
    elif dataset in {"securities_margin", "lhb", "lhb_detail"}:
        numeric = [col for col in SCHEMAS[dataset].units if col in frame]
        checks.extend(pd.to_numeric(frame[col], errors="coerce").lt(0) for col in numeric)
    return int(sum(int(check.fillna(False).sum()) for check in checks))


def _conform_frame(dataset: str, frame: pd.DataFrame, *, provider: str, schema_version: str) -> pd.DataFrame:
    if dataset not in SCHEMAS:
        raise KeyError(dataset)
    out = frame.copy()
    for col in COMMON_COLUMNS:
        if col not in out:
            if col == "source":
                out[col] = dataset
            elif col == "provider":
                out[col] = provider
            elif col == "schema_version":
                out[col] = schema_version
            else:
                out[col] = _now()
    schema = SCHEMAS[dataset]
    missing = [col for col in schema.columns if col not in out]
    if missing:
        raise RQDataSchemaError(f"{dataset} normalized schema missing columns: {missing}")
    if "code" in out:
        out["code"] = out["code"].map(_normalize_code)
    for col in [
        "date",
        "listed_date",
        "de_listed_date",
        "abnormal_s_date",
        "abnormal_e_date",
        "announcement_date",
        "previous_trading_date",
        "preparation_start",
        "effective_date",
    ]:
        if col in out:
            if dataset in {"minute_price", "price_reference", "circulating_market_cap", "suspension_reference"}:
                unique = out[col].drop_duplicates()
                out[col] = out[col].map({value: _normalize_date(value) for value in unique})
            else:
                out[col] = out[col].map(_normalize_date)
    return out[list(schema.columns)].reset_index(drop=True)


def _require_columns(frame: pd.DataFrame, required: Sequence[str], dataset: str) -> None:
    missing = [col for col in required if col not in frame.columns]
    if missing:
        raise RQDataSchemaError(f"{dataset} API schema drift; missing columns: {missing}; got={list(frame.columns)}")


def _normalize_code(value: object) -> str:
    if value is None or value is pd.NA:
        return ""
    text = value.decode("ascii", errors="ignore") if isinstance(value, bytes) else str(value)
    text = text.strip().upper().split(".")[0]
    digits = "".join(char for char in text if char.isdigit())
    return digits[-6:].zfill(6) if digits else ""


def to_rq_code(value: object) -> str:
    code = _normalize_code(value)
    if not code.startswith(("0", "3")):
        raise ValueError(f"not a Shenzhen ordinary-stock code: {value!r}")
    return f"{code}.XSHE"


def _normalize_date(value: object) -> str:
    if value is None or value is pd.NA or str(value).strip() in {"", "NaT", "0000-00-00"}:
        return ""
    parsed = pd.to_datetime(value, errors="coerce")
    return parsed.date().isoformat() if pd.notna(parsed) else ""


def _reset_index(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.reset_index() if isinstance(frame.index, (pd.MultiIndex, pd.DatetimeIndex)) or frame.index.name else frame.copy()


def normalize_instruments(frame: pd.DataFrame, *, start: str, end: str) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["instruments"].columns[:10])
    source = frame.copy()
    _require_columns(
        source,
        ["order_book_id", "exchange", "type", "listed_date", "de_listed_date", "board_type"],
        "instruments",
    )
    out = pd.DataFrame(
        {
            "code": source["order_book_id"].map(_normalize_code),
            "rq_code": source["order_book_id"].astype(str),
            "symbol": source.get("symbol", pd.Series("", index=source.index)).astype(str),
            "exchange": source["exchange"].astype(str),
            "security_type": source["type"].astype(str),
            "board_type": source["board_type"].astype(str),
            "special_type": source.get("special_type", pd.Series("", index=source.index)).astype(str),
            "status": source.get("status", pd.Series("", index=source.index)).astype(str),
            "listed_date": source["listed_date"].map(_normalize_date),
            "de_listed_date": source["de_listed_date"].map(_normalize_date),
        }
    )
    out = out[
        out["rq_code"].str.endswith(".XSHE")
        & out["code"].str.match(r"^(0|3)\d{5}$")
        & out["security_type"].eq("CS")
    ].copy()
    listed = pd.to_datetime(out["listed_date"], errors="coerce")
    delisted = pd.to_datetime(out["de_listed_date"], errors="coerce")
    overlaps = listed.le(pd.Timestamp(end)) & (delisted.isna() | delisted.ge(pd.Timestamp(start)))
    return out[overlaps].drop_duplicates("rq_code").reset_index(drop=True)


def normalize_daily_price(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["daily_price"].columns[:9])
    source = _reset_index(frame)
    required = ["order_book_id", "date", "close", "high", "low", "total_turnover", "volume", "num_trades"]
    _require_columns(source, required, "daily_price")
    out = source[required].rename(columns={"order_book_id": "code"})
    out["is_suspended"] = False
    return out


def normalize_daily_price_adjusted(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["code", "date", "open_adj", "close_adj"])
    source = _reset_index(frame)
    required = ["order_book_id", "date", "open", "close"]
    _require_columns(source, required, "daily_price_adjusted")
    return source[required].rename(
        columns={"order_book_id": "code", "open": "open_adj", "close": "close_adj"}
    )


def normalize_suspension_status(frame: pd.DataFrame | pd.Series) -> pd.DataFrame:
    if frame is None or len(frame) == 0:
        return pd.DataFrame(columns=["code", "date", "is_suspended"])
    if isinstance(frame, pd.Series):
        name = str(frame.name or "is_suspended")
        source = frame.rename("is_suspended").reset_index()
        if "date" not in source and len(source.columns) == 2:
            source.columns = ["date", "is_suspended"]
        source["code"] = name
        source = source[["code", "date", "is_suspended"]]
    else:
        source = _reset_index(frame)
        source = source.rename(columns={"order_book_id": "code", "tradedate": "date", "suspended": "is_suspended"})
        if {"code", "date", "is_suspended"}.issubset(source.columns):
            source = source[["code", "date", "is_suspended"]]
        else:
            if "date" not in source:
                raise RQDataSchemaError(
                    f"daily_price_adjusted suspension API schema drift; missing date; got={list(source.columns)}"
                )
            value_cols = [col for col in source.columns if col != "date"]
            if not value_cols:
                raise RQDataSchemaError("daily_price_adjusted suspension API schema drift; no code columns")
            source = source.melt(
                id_vars="date",
                value_vars=value_cols,
                var_name="code",
                value_name="is_suspended",
            )
    source["code"] = source["code"].map(_normalize_code)
    source["date"] = source["date"].map({value: _normalize_date(value) for value in source["date"].drop_duplicates()})
    try:
        source["is_suspended"] = source["is_suspended"].astype("boolean")
    except (TypeError, ValueError) as exc:
        raise RQDataSchemaError(f"daily_price_adjusted invalid is_suspended values: {exc}") from exc
    return source[["code", "date", "is_suspended"]].reset_index(drop=True)


def merge_adjusted_price_suspension(prices: pd.DataFrame, suspension: pd.DataFrame) -> pd.DataFrame:
    key = ["code", "date"]
    price = prices.copy()
    status = suspension.copy()
    for frame, label in ((price, "price"), (status, "suspension")):
        missing = [col for col in key if col not in frame]
        if missing:
            raise RQDataSchemaError(f"daily_price_adjusted {label} missing key columns: {missing}")
        frame["code"] = frame["code"].map(_normalize_code)
        frame["date"] = frame["date"].map(_normalize_date)
        duplicates = int(frame.duplicated(key, keep=False).sum())
        if duplicates:
            raise RQDataSchemaError(f"daily_price_adjusted duplicate {label} primary keys: {duplicates}")
    if price.empty:
        return pd.DataFrame(columns=SCHEMAS["daily_price_adjusted"].columns[:5])
    merged = price.merge(status, on=key, how="left", validate="one_to_one", indicator=True)
    missing_status = merged["_merge"].ne("both") | merged["is_suspended"].isna()
    if missing_status.any():
        sample = merged.loc[missing_status, key].head(5).to_dict("records")
        raise RQDataSchemaError(
            f"daily_price_adjusted suspension status missing for {int(missing_status.sum())} price rows; sample={sample}"
        )
    merged = merged.drop(columns="_merge")
    merged["is_suspended"] = merged["is_suspended"].astype(bool)
    return merged[["code", "date", "open_adj", "close_adj", "is_suspended"]].sort_values(key).reset_index(drop=True)


def normalize_turnover(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["turnover"].columns[:3])
    source = _reset_index(frame).rename(columns={"tradedate": "date", "order_book_id": "code"})
    _require_columns(source, ["code", "date", "today"], "turnover")
    out = source[["code", "date", "today"]].rename(columns={"today": "turnover_rate"})
    out["turnover_rate"] = pd.to_numeric(out["turnover_rate"], errors="coerce") / 100.0
    return out


def normalize_market_cap(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["market_cap"].columns[:3])
    source = _reset_index(frame).rename(columns={"order_book_id": "code", "market_cap_3": "market_cap"})
    _require_columns(source, ["code", "date", "market_cap"], "market_cap")
    return source[["code", "date", "market_cap"]]


def normalize_st_status(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["st_status"].columns[:3])
    source = _reset_index(frame)
    if "date" not in source:
        raise RQDataSchemaError(f"st_status API schema drift; missing date; got={list(source.columns)}")
    value_cols = [col for col in source.columns if col != "date"]
    if not value_cols:
        raise RQDataSchemaError("st_status API schema drift; no code columns")
    out = source.melt(id_vars="date", value_vars=value_cols, var_name="code", value_name="is_st")
    out["is_st"] = out["is_st"].astype("boolean")
    return out


def normalize_securities_margin(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["securities_margin"].columns[:10])
    source = _reset_index(frame).rename(columns={"order_book_id": "code"})
    api_fields = [
        "margin_balance",
        "buy_on_margin_value",
        "short_sell_quantity",
        "margin_repayment",
        "short_balance_quantity",
        "short_repayment_quantity",
        "short_balance",
        "total_balance",
    ]
    _require_columns(source, ["code", "date", *api_fields], "securities_margin")
    return source[["code", "date", *api_fields]]


def normalize_lhb(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["lhb"].columns[:12])
    source = _reset_index(frame).rename(columns={"order_book_id": "code", "type": "lhb_type"})
    required = [
        "code",
        "date",
        "lhb_type",
        "abnormal_s_date",
        "abnormal_e_date",
        "volume",
        "total_turnover",
        "change_rate",
        "turnover_rate",
        "amplitude",
        "deviation",
        "reason",
    ]
    _require_columns(source, required, "lhb")
    out = source[required].copy()
    out["turnover_rate"] = pd.to_numeric(out["turnover_rate"], errors="coerce")
    return out


def normalize_lhb_detail(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=SCHEMAS["lhb_detail"].columns[:9])
    source = _reset_index(frame).rename(columns={"order_book_id": "code", "type": "lhb_type"})
    required = ["code", "date", "side", "rank", "agency", "lhb_type", "reason", "buy_value", "sell_value"]
    _require_columns(source, required, "lhb_detail")
    return source[required].copy()


def normalize_index_components(
    payload: Mapping[object, object],
    *,
    index_code: str,
    index_label: str,
    include_shanghai: bool = False,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for date, value in payload.items():
        members: Iterable[object]
        create_time: object = ""
        if isinstance(value, tuple) and len(value) == 2:
            members, create_time = value
        else:
            members = value if isinstance(value, Iterable) and not isinstance(value, (str, bytes)) else []
        for rq_code in members:
            code = _normalize_code(rq_code)
            if ((str(rq_code).endswith(".XSHE") and code.startswith(("0", "3")))
                    or (include_shanghai and str(rq_code).endswith(".XSHG") and code.startswith("6"))):
                rows.append(
                    {
                        "index_code": index_code,
                        "index_label": index_label,
                        "code": code,
                        "date": _normalize_date(date),
                        "source_create_time": str(create_time),
                    }
                )
    return pd.DataFrame(rows, columns=SCHEMAS["index_components"].columns[:5])


def fetch_rqdata(
    cfg: BenchConfig,
    *,
    force: bool = False,
    live_smoke: bool = False,
    client: Any | None = None,
) -> RQDataFetchResult:
    """Fetch PLAN 11 D1 inputs to immutable local parquet shards.

    The evaluation stack never calls this function. It consumes only the cached
    parquet outputs written here.
    """

    params = dict(cfg.raw.get("rqdata", {}))
    start = _normalize_date(params.get("start_date", "2024-01-01"))
    end = _normalize_date(params.get("end_date", "2026-07-09"))
    if not start or not end or start > end:
        raise ValueError(f"invalid rqdata date range: {start!r} to {end!r}")
    provider = client or _load_rqdata_client()
    root = rqdata_raw_path(cfg.output_root)
    root.mkdir(parents=True, exist_ok=True)
    manifest = BatchManifest(
        rqdata_batch_manifest_path(cfg.output_root),
        schema_version=str(params.get("schema_version", SCHEMA_VERSION)),
    )
    warnings: list[str] = []

    if live_smoke:
        passed, smoke_warnings = run_live_contract_smoke(provider, root=root, force=force)
        warnings.extend(smoke_warnings)
        preflight = pd.DataFrame(
            [{"gate": "live_contract_smoke", "value": float(passed), "threshold": 1.0, "passed": passed, "detail": "; ".join(smoke_warnings)}]
        )
        _atomic_write_parquet(preflight, rqdata_preflight_path(cfg.output_root))
        write_rqdata_manifest(
            rqdata_manifest_path(cfg.output_root),
            records=manifest.records,
            preflight=preflight,
            start=start,
            end=end,
            warnings=warnings,
        )
        return RQDataFetchResult(
            rqdata_manifest_path(cfg.output_root),
            rqdata_preflight_path(cfg.output_root),
            passed,
            manifest.records,
            tuple(warnings),
        )

    instruments = fetch_instruments(provider, manifest=manifest, root=root, start=start, end=end, force=force)
    trading_dates = fetch_trading_calendar(provider, manifest=manifest, root=root, start=start, end=end, force=force)
    if instruments.empty:
        warnings.append("instrument candidate set is empty; all dependent datasets are blocked")
    if not trading_dates:
        warnings.append("trading calendar is empty; all date-dependent datasets are blocked")

    doris_instruments, doris_dates = _explicit_doris_scope(
        cfg,
        instruments=instruments,
        trading_dates=trading_dates,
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

    codes = instruments.get("rq_code", pd.Series(dtype=str)).dropna().astype(str).tolist()
    date_chunks = partition_date_chunks(start, end, frequency=str(params.get("date_batch", "month")))
    code_batch_size = int(params.get("code_batch_size", 150))
    code_batches = list(_chunks(codes, code_batch_size))
    if codes and trading_dates:
        fetch_daily_price(provider, manifest=manifest, root=root, code_batches=code_batches, date_chunks=date_chunks, force=force)
        fetch_turnover(provider, manifest=manifest, root=root, code_batches=code_batches, date_chunks=date_chunks, force=force)
        fetch_market_cap(provider, manifest=manifest, root=root, code_batches=code_batches, date_chunks=date_chunks, force=force)
        fetch_st_status(provider, manifest=manifest, root=root, code_batches=code_batches, date_chunks=date_chunks, force=force)
        fetch_securities_margin(provider, manifest=manifest, root=root, code_batches=code_batches, date_chunks=date_chunks, force=force)

    fetch_margin_targets(provider, manifest=manifest, root=root, trading_dates=trading_dates, force=force)
    fetch_lhb(provider, manifest=manifest, root=root, date_chunks=date_chunks, code_batch_size=code_batch_size, force=force)
    fetch_index_components(
        provider,
        manifest=manifest,
        root=root,
        date_chunks=date_chunks,
        indexes=dict(params.get("indexes", {})),
        force=force,
    )
    build_index_component_events(manifest=manifest, root=root, trading_dates=trading_dates)

    preflight = run_rqdata_preflight(
        cfg,
        records=manifest.records,
        instruments=instruments,
        min_coverage=float(params.get("min_coverage", 0.95)),
    )
    _atomic_write_parquet(preflight, rqdata_preflight_path(cfg.output_root))
    passed = bool(preflight["passed"].all()) if not preflight.empty else False
    write_rqdata_manifest(
        rqdata_manifest_path(cfg.output_root),
        records=manifest.records,
        preflight=preflight,
        start=start,
        end=end,
        warnings=warnings,
    )
    return RQDataFetchResult(
        rqdata_manifest_path(cfg.output_root),
        rqdata_preflight_path(cfg.output_root),
        passed,
        manifest.records,
        tuple(warnings),
    )


def _load_or_fetch_attention_price_references(
    cfg: BenchConfig,
    client: Any,
    *,
    start: str,
    end: str,
) -> tuple[pd.DataFrame, list[str]]:
    legacy_root = rqdata_raw_path(cfg.output_root)
    legacy_root.mkdir(parents=True, exist_ok=True)
    legacy_manifest = BatchManifest(rqdata_batch_manifest_path(cfg.output_root))
    instruments = _read_dataset(legacy_root, "instruments")
    if instruments.empty:
        instruments = fetch_instruments(
            client,
            manifest=legacy_manifest,
            root=legacy_root,
            start=start,
            end=end,
            force=False,
        )
    calendar = _read_dataset(legacy_root, "trading_calendar", columns=["date"])
    if calendar.empty:
        dates = fetch_trading_calendar(
            client,
            manifest=legacy_manifest,
            root=legacy_root,
            start=start,
            end=end,
            force=False,
        )
    else:
        dates = calendar["date"].dropna().map(_normalize_date).tolist()
    dates = sorted({date for date in dates if start <= date <= end})
    if instruments.empty:
        raise RuntimeError("attention-price-fetch requires a non-empty Shenzhen common-stock instrument cache")
    rq_codes = instruments.get("rq_code", pd.Series(dtype=str)).dropna().astype(str)
    instruments = instruments.loc[rq_codes.str.endswith(".XSHE")].copy()
    instruments = instruments.drop_duplicates("rq_code").sort_values("rq_code").reset_index(drop=True)
    if instruments.empty:
        raise RuntimeError("attention-price-fetch found no XSHE common-stock instruments")
    if not dates:
        raise RuntimeError("attention-price-fetch requires a non-empty trading calendar")
    return instruments, dates


def fetch_attention_prices(
    cfg: BenchConfig,
    *,
    force: bool = False,
    client: Any | None = None,
) -> AttentionPriceFetchResult:
    """Cache only pre-adjusted open/close and authoritative suspension flags."""

    provider = client or _load_rqdata_client()
    start, end = ATTENTION_PRICE_START, ATTENTION_PRICE_END
    instruments, _ = _load_or_fetch_attention_price_references(cfg, provider, start=start, end=end)
    root = attention_adjusted_price_root(cfg.output_root)
    root.mkdir(parents=True, exist_ok=True)
    manifest = BatchManifest(
        attention_adjusted_price_manifest_path(cfg.output_root),
        schema_version=ATTENTION_PRICE_SCHEMA_VERSION,
    )
    rq_codes = instruments["rq_code"].dropna().astype(str).tolist()
    params = dict(cfg.raw.get("rqdata", {}))
    code_batch_size = int(params.get("code_batch_size", 150))
    code_batches = list(_chunks(rq_codes, code_batch_size))
    date_chunks = month_chunks(start, end)
    fetch_daily_price_adjusted(
        provider,
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
    )
    records = tuple(record for record in manifest.records if record.dataset == "daily_price_adjusted")
    expected = len(code_batches) * len(date_chunks)
    warnings: list[str] = []
    failures = [record for record in records if record.status == "failed"]
    duplicates = [record for record in records if record.duplicate_primary_keys]
    abnormal = [record for record in records if record.abnormal_values]
    if len(records) != expected:
        warnings.append(f"expected {expected} adjusted-price batches, manifest has {len(records)}")
    if failures:
        warnings.append(f"failed adjusted-price batches: {len(failures)}")
    if duplicates:
        warnings.append(f"adjusted-price batches with duplicate primary keys: {len(duplicates)}")
    if abnormal:
        warnings.append(f"adjusted-price batches with non-positive prices: {len(abnormal)}")
    passed = len(records) == expected and not failures and not duplicates and not abnormal
    return AttentionPriceFetchResult(
        manifest_path=manifest.path,
        passed=passed,
        records=records,
        warnings=tuple(warnings),
        start=start,
        end=end,
        codes=len(rq_codes),
        rows=sum(record.rows for record in records if record.status != "failed"),
    )


def run_attention_price_live_smoke(
    cfg: BenchConfig,
    *,
    force: bool = False,
    client: Any | None = None,
) -> AttentionPriceSmokeResult:
    """Run a real 2-stock x 3-trading-day smoke containing a suspension."""

    provider = client or _load_rqdata_client()
    start, end = ATTENTION_PRICE_START, ATTENTION_PRICE_END
    instruments, trading_dates = _load_or_fetch_attention_price_references(
        cfg, provider, start=start, end=end
    )
    rq_codes = instruments["rq_code"].dropna().astype(str).tolist()
    params = dict(cfg.raw.get("rqdata", {}))
    probe_batches = list(_chunks(rq_codes, int(params.get("code_batch_size", 150))))
    suspended_row: pd.Series | None = None
    for codes in probe_batches:
        status = normalize_suspension_status(provider.is_suspended(list(codes), start, end))
        hits = status.loc[status["is_suspended"].fillna(False)].sort_values(["date", "code"])
        if not hits.empty:
            suspended_row = hits.iloc[0]
            break
    if suspended_row is None:
        raise RuntimeError("real attention-price smoke could not find any suspended stock-day")

    suspended_code = str(suspended_row["code"])
    suspended_date = str(suspended_row["date"])
    if suspended_date not in trading_dates:
        raise RuntimeError(f"suspension date {suspended_date} is absent from the cached trading calendar")
    position = trading_dates.index(suspended_date)
    left = min(max(position - 1, 0), max(len(trading_dates) - 3, 0))
    smoke_dates = tuple(trading_dates[left : left + 3])
    if len(smoke_dates) != 3:
        raise RuntimeError("trading calendar cannot provide a 3-day smoke window")
    suspended_rq_code = to_rq_code(suspended_code)
    stable_candidates = [code for code in ("000001.XSHE", "000002.XSHE") if code != suspended_rq_code]
    stable_candidates.extend(code for code in rq_codes if code != suspended_rq_code and code not in stable_candidates)

    smoke_root = attention_price_smoke_root(cfg.output_root)
    smoke_manifest_path = smoke_root / "adjusted_price_smoke_manifest.jsonl"
    manifest = BatchManifest(smoke_manifest_path, schema_version=ATTENTION_PRICE_SCHEMA_VERSION)
    chosen_codes: tuple[str, str] | None = None
    parquet_path: Path | None = None
    warnings: list[str] = []
    for stable_code in stable_candidates[:20]:
        batch_key = _code_date_batch_key(
            "daily_price_adjusted",
            (suspended_rq_code, stable_code),
            smoke_dates[0],
            smoke_dates[-1],
        )
        fetch_daily_price_adjusted(
            provider,
            manifest=manifest,
            root=smoke_root / "adjusted_daily",
            code_batches=[[suspended_rq_code, stable_code]],
            date_chunks=[(smoke_dates[0], smoke_dates[-1])],
            force=force,
        )
        record = next(
            record
            for record in manifest.records
            if record.dataset == "daily_price_adjusted" and record.batch_key == batch_key
        )
        candidate_path = Path(record.path)
        if record.status == "failed" or not candidate_path.exists():
            warnings.append(f"{stable_code}: {record.error or 'smoke shard missing'}")
            continue
        frame = pd.read_parquet(candidate_path)
        counts = frame.groupby("code")["date"].nunique().to_dict()
        expected_codes = {_normalize_code(suspended_rq_code), _normalize_code(stable_code)}
        if len(frame) == 6 and set(counts) == expected_codes and set(counts.values()) == {3}:
            chosen_codes = (suspended_rq_code, stable_code)
            parquet_path = candidate_path
            break
        warnings.append(f"{stable_code}: expected 6 rows (3 per code), got {len(frame)} rows and counts={counts}")
    if chosen_codes is None or parquet_path is None:
        raise RuntimeError("real attention-price smoke could not construct a complete 2-stock x 3-day window")

    saved = pd.read_parquet(parquet_path)
    duplicate_count = int(saved.duplicated(["code", "date"], keep=False).sum())
    positive = saved[["open_adj", "close_adj"]].apply(pd.to_numeric, errors="coerce").gt(0).all().all()
    suspension_match = saved.loc[
        (saved["code"] == suspended_code) & (saved["date"] == suspended_date), "is_suspended"
    ]
    passed = bool(
        len(saved) == 6
        and duplicate_count == 0
        and positive
        and not suspension_match.empty
        and bool(suspension_match.iloc[0])
        and manifest.path.exists()
        and manifest.path.stat().st_size > 0
    )
    if not passed:
        warnings.append("2-stock x 3-day adjusted-price smoke contract failed")
    report = {
        "generated_at": _now(),
        "codes": list(chosen_codes),
        "dates": list(smoke_dates),
        "suspended_code": suspended_code,
        "suspended_date": suspended_date,
        "adjust_type": "pre",
        "skip_suspended": False,
        "suspension_source": "rqdatac.is_suspended",
        "rows": len(saved),
        "passed": passed,
        "warnings": warnings,
        "parquet_path": str(parquet_path),
        "manifest_path": str(manifest.path),
    }
    smoke_root.mkdir(parents=True, exist_ok=True)
    (smoke_root / "contract_smoke.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return AttentionPriceSmokeResult(
        manifest_path=manifest.path,
        parquet_path=parquet_path,
        passed=passed,
        codes=chosen_codes,
        dates=smoke_dates,
        suspended_code=suspended_code,
        suspended_date=suspended_date,
        rows=len(saved),
        warnings=tuple(warnings),
    )


def _load_rqdata_client() -> Any:
    try:
        import rqdatac as rq
    except ImportError as exc:  # pragma: no cover - exercised only outside the RQData environment
        raise RuntimeError("rqdatac is unavailable; install it in the active Python environment") from exc
    rq.init()
    return rq


MINUTE_FIELDS = ("open", "high", "low", "close", "volume", "total_turnover")
REFERENCE_FIELDS = ("open", "close", "prev_close", "total_turnover")
CIRCULATING_CAP_FACTOR = "a_share_market_val_in_circulation"


def normalize_price_bars(frame: pd.DataFrame, *, frequency: str) -> pd.DataFrame:
    """保留供应商证券身份和真实分钟键，股票、指数及期货共用。"""
    dataset = "minute_price" if frequency == "1m" else "price_reference"
    if frequency not in {"1m", "1d"}:
        raise ValueError("frequency must be 1m or 1d")
    fields = MINUTE_FIELDS if frequency == "1m" else REFERENCE_FIELDS
    if frame is None or frame.empty:
        return pd.DataFrame(columns=[c for c in SCHEMAS[dataset].columns if c not in COMMON_COLUMNS])
    work = _reset_index(frame).rename(columns={"order_book_id": "rq_code"})
    time_key = next((key for key in ("datetime", "timestamp", "date") if key in work), None)
    if time_key is None:
        raise RQDataSchemaError("price bars have no timestamp")
    _require_columns(work, ["rq_code", *fields], dataset)
    work["rq_code"] = work["rq_code"].astype(str)
    stamps = pd.to_datetime(work[time_key], errors="raise")
    if stamps.dt.tz is not None:
        stamps = stamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    work["date"] = stamps.dt.strftime("%Y-%m-%d")
    if frequency == "1m":
        work["timestamp"] = stamps.astype("datetime64[ns]")
    for field in fields:
        work[field] = pd.to_numeric(work[field], errors="raise").astype("float64")
    keys = list(SCHEMAS[dataset].primary_key)
    if work.duplicated(keys).any():
        raise RQDataSchemaError(f"{dataset}: duplicate keys")
    return work[[c for c in SCHEMAS[dataset].columns if c not in COMMON_COLUMNS]].sort_values(keys).reset_index(drop=True)


def normalize_circulating_market_cap(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["rq_code", "date", "circulating_market_cap"])
    work = _reset_index(frame).rename(columns={
        "order_book_id": "rq_code", "tradedate": "date",
        CIRCULATING_CAP_FACTOR: "circulating_market_cap",
    })
    _require_columns(work, ["rq_code", "date", "circulating_market_cap"], "circulating_market_cap")
    work["date"] = pd.to_datetime(work["date"]).dt.strftime("%Y-%m-%d")
    if work.duplicated(["rq_code", "date"]).any():
        raise RQDataSchemaError("circulating_market_cap: duplicate keys")
    return work[["rq_code", "date", "circulating_market_cap"]].reset_index(drop=True)


def fetch_minute_prices(
    client: Any, *, manifest: BatchManifest, root: Path, codes: Sequence[str],
    trade_date: str, batch_size: int = 256, before_call: Callable[[int], None] | None = None,
    propagate_errors: tuple[type[Exception], ...] = (),
) -> BatchRecord:
    """单日单分片；请求有界，已签收分片只在身份一致时复用。"""
    identity = _code_date_batch_key("minute_price", codes, trade_date, trade_date)
    output = root / f"{trade_date}.parquet"
    if not codes or batch_size < 1:
        raise ValueError("minute request requires codes and positive batch_size")
    previous = next((r for r in manifest.records if r.dataset == "minute_price" and r.path == str(output)), None)
    if output.exists() and (previous is None or previous.batch_key != identity or
                            previous.content_sha256 != _sha256_file(output)):
        raise RQDataSchemaError(f"unverified or incompatible minute shard: {output}")

    def fetch() -> pd.DataFrame:
        pieces = []
        for batch in _chunks(list(codes), batch_size):
            if before_call is not None:
                before_call(len(batch) * 240)
            raw = client.get_price(batch, trade_date, trade_date, frequency="1m",
                                   fields=list(MINUTE_FIELDS), adjust_type="none", skip_suspended=True)
            piece = normalize_price_bars(raw, frequency="1m")
            if not piece.empty and (not piece["rq_code"].isin(batch).all() or
                                    not piece["date"].eq(trade_date).all()):
                raise RQDataSchemaError("minute response exceeds requested date or codes")
            pieces.append(piece)
        return pd.concat(pieces, ignore_index=True)

    result = manifest.run(dataset="minute_price", batch_key=identity, path=output,
                          fetcher=fetch, force=False, compression="zstd", strict_cache=True,
                          propagate_errors=propagate_errors)
    if result.status == "failed" or result.duplicate_primary_keys:
        raise RQDataSchemaError(result.error or "duplicate minute keys")
    return result


def fetch_instruments(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    start: str,
    end: str,
    force: bool,
) -> pd.DataFrame:
    key = f"instruments__{start}_{end}"
    path = root / "instruments" / f"{key}.parquet"
    item = manifest.run(
        dataset="instruments",
        batch_key=key,
        path=path,
        fetcher=lambda: normalize_instruments(client.all_instruments(type="CS", date=end), start=start, end=end),
        force=force,
    )
    return pd.read_parquet(path) if item.status != "failed" and path.exists() else pd.DataFrame(columns=SCHEMAS["instruments"].columns)


def fetch_trading_calendar(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    start: str,
    end: str,
    force: bool,
) -> list[str]:
    key = f"trading_calendar__{start}_{end}"
    path = root / "trading_calendar" / f"{key}.parquet"

    def fetch() -> pd.DataFrame:
        return pd.DataFrame({"date": [_normalize_date(value) for value in client.get_trading_dates(start, end)]})

    item = manifest.run(dataset="trading_calendar", batch_key=key, path=path, fetcher=fetch, force=force)
    if item.status == "failed" or not path.exists():
        return []
    return pd.read_parquet(path)["date"].dropna().astype(str).tolist()


def scan_doris_l2_availability(
    cfg: BenchConfig,
    *,
    instruments: pd.DataFrame,
    manifest: BatchManifest,
    root: Path,
    dates: Sequence[str],
    force: bool,
) -> list[str]:
    """Persist a legacy pilot-scope derived availability artifact.

    This explicit stock/date scan is retained for attention-pilot compatibility
    and small contract tests only.  It is not evidence of formal-period coverage;
    the formal runner derives its separate availability telemetry from the
    already-loaded order/trade/cancel day and never calls this function.
    """
    from ..paths import ensure_reuse_paths

    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.io import iter_table_by_code, make_query_spec, validate_explicit_dates

    valid_codes = set(instruments.get("code", pd.Series(dtype=str)).dropna().astype(str))
    if not valid_codes:
        raise ValueError("Doris availability requires at least one explicit stock code")
    code_scope_hash = hashlib.sha256("|".join(sorted(valid_codes)).encode("utf-8")).hexdigest()[:12]
    checked_dates = validate_explicit_dates([str(value) for value in dates])
    completed_dates: list[str] = []
    for date in checked_dates:
        key = f"doris_l2_availability__{date}__{code_scope_hash}"
        path = root / "doris_l2_availability" / f"date={date}" / "availability.parquet"
        matching = next(
            (
                item
                for item in manifest.records
                if item.dataset == "doris_l2_availability" and item.batch_key == key
            ),
            None,
        )
        cached_hash = _sha256_file(path) if path.exists() else ""
        refresh = bool(
            force
            or matching is None
            or matching.status == "failed"
            or not cached_hash
            or matching.content_sha256 != cached_hash
        )

        def fetch(day: str = date) -> pd.DataFrame:
            available = [
                code
                for code, frame in iter_table_by_code(
                    make_query_spec(day, "order", sorted(valid_codes))
                )
                if len(frame) > 0
            ]
            return pd.DataFrame({"code": available, "date": day})

        item = manifest.run(
            dataset="doris_l2_availability",
            batch_key=key,
            path=path,
            fetcher=fetch,
            force=refresh,
            provider="Apache Doris",
        )
        if item.status != "failed":
            completed_dates.append(date)
    return completed_dates


def _explicit_doris_scope(
    cfg: BenchConfig,
    *,
    instruments: pd.DataFrame,
    trading_dates: Sequence[str],
) -> tuple[pd.DataFrame, list[str]]:
    """Require a caller-authored stock/date list before any Doris availability query."""

    universe = dict(cfg.raw.get("universe", {}))
    stock_items = universe.get("stocks", [])
    date_items = universe.get("dates", [])
    codes = sorted(
        {
            _normalize_code(item.get("code") if isinstance(item, Mapping) else item)
            for item in stock_items
        }
        - {""}
    )
    dates = [str(value) for value in date_items]
    if not codes or not dates:
        raise ValueError(
            "Doris availability requires explicit universe.stocks and universe.dates; "
            "automatic full-market or date-range discovery is forbidden"
        )
    if "code" not in instruments:
        raise ValueError("instrument set has no code column for the explicit Doris scope")

    available_codes = set(instruments.get("code", pd.Series(dtype=str)).dropna().astype(str))
    unknown_codes = sorted(set(codes).difference(available_codes))
    if unknown_codes:
        raise ValueError(f"explicit Doris codes are absent from the instrument set: {unknown_codes}")
    calendar = {str(value) for value in trading_dates}
    unknown_dates = sorted(set(dates).difference(calendar))
    if unknown_dates:
        raise ValueError(f"explicit Doris dates are absent from the trading calendar: {unknown_dates}")

    scoped = instruments[instruments["code"].astype(str).isin(codes)].copy()
    return scoped, dates


def fetch_daily_price(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    fields = ["close", "high", "low", "total_turnover", "volume", "num_trades"]
    _fetch_code_date_batches(
        "daily_price",
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
        call=lambda codes, start, end: client.get_price(
            list(codes),
            start,
            end,
            frequency="1d",
            fields=fields,
            adjust_type="none",
            skip_suspended=True,
        ),
        normalize=normalize_daily_price,
    )


def fetch_daily_price_adjusted(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    dataset = "daily_price_adjusted"
    fields = ["open", "close"]
    for start, end in date_chunks:
        for codes in code_batches:
            if not codes:
                continue
            rq_codes = tuple(str(code) for code in codes)
            key = _code_date_batch_key(dataset, rq_codes, start, end)
            path = root / f"year={start[:4]}" / f"month={start[5:7]}" / f"{key}.parquet"

            def fetch(c: tuple[str, ...] = rq_codes, s: str = start, e: str = end) -> pd.DataFrame:
                prices = normalize_daily_price_adjusted(
                    client.get_price(
                        list(c),
                        s,
                        e,
                        frequency="1d",
                        fields=fields,
                        adjust_type="pre",
                        skip_suspended=False,
                    )
                )
                suspension = normalize_suspension_status(client.is_suspended(list(c), s, e))
                return merge_adjusted_price_suspension(prices, suspension)

            manifest.run(
                dataset=dataset,
                batch_key=key,
                path=path,
                fetcher=fetch,
                force=force,
            )


def _code_date_batch_key(dataset: str, codes: Sequence[str], start: str, end: str) -> str:
    if not codes:
        raise ValueError("cannot build a batch key for an empty code batch")
    first, last = _normalize_code(codes[0]), _normalize_code(codes[-1])
    code_hash = hashlib.sha256("|".join(str(code) for code in codes).encode("utf-8")).hexdigest()[:10]
    return f"{dataset}__{start}_{end}__{first}_{last}_{code_hash}"


def fetch_turnover(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    _fetch_code_date_batches(
        "turnover",
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
        call=lambda codes, start, end: client.get_turnover_rate(list(codes), start, end),
        normalize=normalize_turnover,
    )


def fetch_market_cap(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    _fetch_code_date_batches(
        "market_cap",
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
        call=lambda codes, start, end: client.get_factor(list(codes), "market_cap_3", start, end),
        normalize=normalize_market_cap,
    )


def fetch_st_status(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    _fetch_code_date_batches(
        "st_status",
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
        call=lambda codes, start, end: client.is_st_stock(list(codes), start, end),
        normalize=normalize_st_status,
    )


def fetch_securities_margin(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
) -> None:
    _fetch_code_date_batches(
        "securities_margin",
        manifest=manifest,
        root=root,
        code_batches=code_batches,
        date_chunks=date_chunks,
        force=force,
        call=lambda codes, start, end: client.get_securities_margin(list(codes), start, end),
        normalize=normalize_securities_margin,
    )


def _fetch_code_date_batches(
    dataset: str,
    *,
    manifest: BatchManifest,
    root: Path,
    code_batches: Sequence[Sequence[str]],
    date_chunks: Sequence[tuple[str, str]],
    force: bool,
    call: Callable[[Sequence[str], str, str], pd.DataFrame],
    normalize: Callable[[pd.DataFrame], pd.DataFrame],
) -> None:
    for start, end in date_chunks:
        for codes in code_batches:
            if not codes:
                continue
            first, last = _normalize_code(codes[0]), _normalize_code(codes[-1])
            code_hash = hashlib.sha256("|".join(codes).encode("utf-8")).hexdigest()[:10]
            key = f"{dataset}__{start}_{end}__{first}_{last}_{code_hash}"
            path = root / dataset / f"year={start[:4]}" / f"month={start[5:7]}" / f"{key}.parquet"
            manifest.run(
                dataset=dataset,
                batch_key=key,
                path=path,
                fetcher=lambda c=tuple(codes), s=start, e=end: normalize(call(c, s, e)),
                force=force,
            )


def fetch_margin_targets(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    trading_dates: Sequence[str],
    force: bool,
) -> None:
    for date in trading_dates:
        key = f"margin_targets__{date}"
        path = root / "margin_targets" / f"year={date[:4]}" / f"month={date[5:7]}" / f"{key}.parquet"

        def fetch(d: str = date) -> pd.DataFrame:
            codes = client.get_margin_stocks(date=d, exchange="XSHE") or []
            rows = [{"code": code, "date": d, "is_margin_target": True} for code in codes if str(code).endswith(".XSHE")]
            return pd.DataFrame(rows, columns=SCHEMAS["margin_targets"].columns[:3])

        manifest.run(dataset="margin_targets", batch_key=key, path=path, fetcher=fetch, force=force)


def fetch_lhb(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    date_chunks: Sequence[tuple[str, str]],
    code_batch_size: int,
    force: bool,
) -> None:
    for start, end in date_chunks:
        key = f"lhb__{start}_{end}"
        path = root / "lhb" / f"year={start[:4]}" / f"month={start[5:7]}" / f"{key}.parquet"
        item = manifest.run(
            dataset="lhb",
            batch_key=key,
            path=path,
            fetcher=lambda s=start, e=end: normalize_lhb(client.get_abnormal_stocks(s, e)),
            force=force,
        )
        if item.status == "failed" or not path.exists():
            continue
        main = pd.read_parquet(path)
        rq_codes = sorted({to_rq_code(code) for code in main.get("code", pd.Series(dtype=str)).dropna()})
        for codes in _chunks(rq_codes, code_batch_size):
            if not codes:
                continue
            first, last = _normalize_code(codes[0]), _normalize_code(codes[-1])
            code_hash = hashlib.sha256("|".join(codes).encode("utf-8")).hexdigest()[:10]
            detail_key = f"lhb_detail__{start}_{end}__{first}_{last}_{code_hash}"
            detail_path = root / "lhb_detail" / f"year={start[:4]}" / f"month={start[5:7]}" / f"{detail_key}.parquet"

            def fetch_detail(c: tuple[str, ...] = tuple(codes), s: str = start, e: str = end) -> pd.DataFrame:
                response = client.get_abnormal_stocks_detail(list(c), s, e)
                if response is None:
                    return pd.DataFrame(columns=SCHEMAS["lhb_detail"].columns[:9])
                return normalize_lhb_detail(response)

            manifest.run(dataset="lhb_detail", batch_key=detail_key, path=detail_path, fetcher=fetch_detail, force=force)


def fetch_index_components(
    client: Any,
    *,
    manifest: BatchManifest,
    root: Path,
    date_chunks: Sequence[tuple[str, str]],
    indexes: Mapping[str, str],
    force: bool,
    include_shanghai: bool = False,
    strict_cache: bool = False,
    propagate_errors: tuple[type[Exception], ...] = (),
) -> None:
    if not indexes:
        indexes = {"hs300": "000300.XSHG", "zz500": "000905.XSHG", "zz1000": "000852.XSHG"}
    for label, index_code in indexes.items():
        for start, end in date_chunks:
            key = f"index_components__{label}_{index_code}__{start}_{end}"
            path = root / "index_components" / f"index={label}" / f"year={start[:4]}" / f"month={start[5:7]}" / f"{key}.parquet"

            def fetch(code: str = index_code, lab: str = label, s: str = start, e: str = end) -> pd.DataFrame:
                payload = client.index_components(code, start_date=s, end_date=e, return_create_tm=True)
                if not isinstance(payload, Mapping):
                    raise RQDataSchemaError(f"index_components expected mapping for range call, got {type(payload).__name__}")
                return normalize_index_components(payload, index_code=code, index_label=lab,
                                                  include_shanghai=include_shanghai)

            manifest.run(dataset="index_components", batch_key=key, path=path, fetcher=fetch, force=force,
                         strict_cache=strict_cache, propagate_errors=propagate_errors)


def build_index_component_events(
    *,
    manifest: BatchManifest,
    root: Path,
    trading_dates: Sequence[str],
) -> BatchRecord:
    key = "index_component_events__derived"
    path = root / "index_components" / "events" / "index_component_events.parquet"

    def build() -> pd.DataFrame:
        files = [path_i for path_i in (root / "index_components").rglob("*.parquet") if "events" not in path_i.parts]
        snapshots = _read_parquets(files)
        rows: list[dict[str, object]] = []
        calendar = sorted(dict.fromkeys(_normalize_date(value) for value in trading_dates if _normalize_date(value)))
        calendar_pos = {date: i for i, date in enumerate(calendar)}
        if snapshots.empty:
            return pd.DataFrame(columns=SCHEMAS["index_component_events"].columns[:10])
        snapshots = snapshots.sort_values(["index_code", "date", "code"])
        for (index_code, index_label), group in snapshots.groupby(["index_code", "index_label"], dropna=False):
            previous: set[str] | None = None
            previous_date = ""
            for date, part in group.groupby("date", sort=True):
                current = set(part["code"].dropna().astype(str))
                if previous is not None and current != previous:
                    create_times = pd.to_datetime(part["source_create_time"], errors="coerce")
                    create_time = create_times.max() if create_times.notna().any() else pd.NaT
                    announcement = create_time.date().isoformat() if pd.notna(create_time) else ""
                    effective = _normalize_date(date)
                    position = calendar_pos.get(effective, 0)
                    preparation = calendar[max(0, position - 3)] if calendar else previous_date
                    for change_type, codes in (("in", current - previous), ("out", previous - current)):
                        for code in sorted(codes):
                            rows.append(
                                {
                                    "index_code": index_code,
                                    "index_label": index_label,
                                    "code": code,
                                    "change_type": change_type,
                                    "announcement_date": announcement,
                                    "previous_trading_date": previous_date,
                                    "preparation_start": preparation,
                                    "effective_date": effective,
                                    "source_create_time": str(create_time) if pd.notna(create_time) else "",
                                    "announcement_date_semantics": "RQData source_create_time proxy; verify against official notice before L2 event claims",
                                }
                            )
                previous = current
                previous_date = _normalize_date(date)
        return pd.DataFrame(rows, columns=SCHEMAS["index_component_events"].columns[:10])

    # This is a deterministic derivative of all membership shards; always replace
    # it so a resumed fetch cannot retain stale transition events.
    return manifest.run(
        dataset="index_component_events",
        batch_key=key,
        path=path,
        fetcher=build,
        force=True,
    )


def run_live_contract_smoke(client: Any, *, root: str | Path, force: bool = False) -> tuple[bool, list[str]]:
    smoke_root = Path(root) / "live_smoke"
    smoke_root.mkdir(parents=True, exist_ok=True)
    codes = ["000001.XSHE", "000002.XSHE"]
    start, end = "2024-01-02", "2024-01-04"
    warnings: list[str] = []
    passed = True
    try:
        price = normalize_daily_price(
            client.get_price(
                codes,
                start,
                end,
                frequency="1d",
                fields=["close", "high", "low", "total_turnover", "volume", "num_trades"],
                adjust_type="none",
                skip_suspended=True,
            )
        )
        price = _conform_frame("daily_price", price, provider=PROVIDER, schema_version=SCHEMA_VERSION)
        if len(price) != 6:
            passed = False
            warnings.append(f"expected 6 unsuspended price rows, got {len(price)}")
        path = smoke_root / "daily_price__2codes_3days.parquet"
        if force or not path.exists():
            _atomic_write_parquet(price, path)
        reread = pd.read_parquet(path)
        pd.testing.assert_frame_equal(price.reset_index(drop=True), reread.reset_index(drop=True), check_dtype=False)
        if (pd.to_numeric(price["volume"], errors="coerce") <= 0).any() or (pd.to_numeric(price["total_turnover"], errors="coerce") <= 0).any():
            passed = False
            warnings.append("price smoke returned non-positive volume/turnover")
        # Exercise each remaining live contract without turning pytest into a
        # network test. Full schema validation occurs in the normal fetch path.
        normalize_turnover(client.get_turnover_rate(codes, start, end))
        normalize_market_cap(client.get_factor(codes, "market_cap_3", start, end))
        normalize_st_status(client.is_st_stock(codes, start, end))
        normalize_securities_margin(client.get_securities_margin(codes, start, end))
        lhb = normalize_lhb(client.get_abnormal_stocks(start, end))
        detail_codes = [to_rq_code(code) for code in lhb["code"].drop_duplicates().head(2)]
        if detail_codes:
            detail = client.get_abnormal_stocks_detail(detail_codes, start, end)
            if detail is not None:
                normalize_lhb_detail(detail)
        client.get_margin_stocks(date=start, exchange="XSHE")
        payload = client.index_components("000300.XSHG", start_date=start, end_date=end, return_create_tm=True)
        normalize_index_components(payload, index_code="000300.XSHG", index_label="hs300")
        normalize_instruments(client.all_instruments(type="CS", date=end), start=start, end=end)
    except Exception as exc:
        passed = False
        warnings.append(f"{type(exc).__name__}: {exc}")
    report = {
        "generated_at": _now(),
        "codes": codes,
        "start": start,
        "end": end,
        "adjust_type": "none",
        "skip_suspended": True,
        "passed": passed,
        "warnings": warnings,
    }
    (smoke_root / "contract_smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return passed, warnings


def run_rqdata_preflight(
    cfg: BenchConfig,
    *,
    records: Sequence[BatchRecord],
    instruments: pd.DataFrame,
    min_coverage: float,
) -> pd.DataFrame:
    root = rqdata_raw_path(cfg.output_root)
    latest = {(item.dataset, item.batch_key): item for item in records}
    rows: list[dict[str, object]] = []

    for dataset in REQUIRED_DATASETS:
        items = [item for item in latest.values() if item.dataset == dataset]
        failed = sum(item.status == "failed" for item in items)
        duplicates = sum(item.duplicate_primary_keys for item in items if item.status != "failed")
        present = any(item.status != "failed" for item in items)
        passed = present and failed == 0 and duplicates == 0
        rows.append(
            {
                "gate": f"dataset:{dataset}",
                "value": float(present and failed == 0 and duplicates == 0),
                "threshold": 1.0,
                "passed": passed,
                "detail": f"batches={len(items)} failed={failed} duplicate_primary_keys={duplicates}",
            }
        )

    availability = _read_dataset(root, "doris_l2_availability", columns=["code", "date"])
    expected = _eligible_core_keys(
        availability,
        instruments=instruments,
        st_status=_read_dataset(root, "st_status", columns=["code", "date", "is_st"]),
        min_listing_age_days=int(cfg.raw.get("rqdata", {}).get("min_listing_age_days", 60)),
    )
    expected_index = pd.MultiIndex.from_frame(expected[["code", "date"]]) if not expected.empty else pd.MultiIndex.from_arrays([[], []], names=["code", "date"])
    for dataset, value_column in (
        ("daily_price", "total_turnover"),
        ("turnover", "turnover_rate"),
        ("market_cap", "market_cap"),
    ):
        data = _read_dataset(root, dataset, columns=["code", "date", value_column])
        valid = data[pd.to_numeric(data.get(value_column), errors="coerce").notna()][["code", "date"]].drop_duplicates() if not data.empty else data
        valid_index = pd.MultiIndex.from_frame(valid[["code", "date"]]) if not valid.empty else pd.MultiIndex.from_arrays([[], []], names=["code", "date"])
        covered = len(expected_index.intersection(valid_index))
        denominator = len(expected_index)
        coverage = covered / denominator if denominator else 0.0
        rows.append(
            {
                "gate": f"coverage:{dataset}",
                "value": coverage,
                "threshold": min_coverage,
                "passed": bool(denominator and coverage >= min_coverage),
                "detail": f"covered={covered} eligible_core_rows={denominator}",
            }
        )

    price = _read_dataset(root, "daily_price", columns=["code", "date", "volume", "total_turnover"])
    unit_bad = 0
    if not price.empty:
        unit_bad = int(
            (
                pd.to_numeric(price["volume"], errors="coerce").le(0)
                | pd.to_numeric(price["total_turnover"], errors="coerce").le(0)
            ).sum()
        )
    rows.append(
        {
            "gate": "daily_price:positive_unadjusted_denominators",
            "value": float(unit_bad == 0),
            "threshold": 1.0,
            "passed": unit_bad == 0,
            "detail": f"non_positive_rows={unit_bad}; suspended rows are absent by contract",
        }
    )
    return pd.DataFrame(rows)


def _eligible_core_keys(
    availability: pd.DataFrame,
    *,
    instruments: pd.DataFrame,
    st_status: pd.DataFrame,
    min_listing_age_days: int,
) -> pd.DataFrame:
    if availability.empty or instruments.empty:
        return pd.DataFrame(columns=["code", "date"])
    inst = instruments[["code", "listed_date", "de_listed_date"]].drop_duplicates("code")
    out = availability[["code", "date"]].drop_duplicates().merge(inst, on="code", how="inner")
    dates = pd.to_datetime(out["date"], errors="coerce")
    listed = pd.to_datetime(out["listed_date"], errors="coerce")
    delisted = pd.to_datetime(out["de_listed_date"], errors="coerce")
    active = listed.notna() & dates.ge(listed) & (delisted.isna() | dates.le(delisted))
    old_enough = (dates - listed).dt.days.ge(min_listing_age_days)
    out = out[active & old_enough].copy()
    if not st_status.empty:
        st = st_status[["code", "date", "is_st"]].drop_duplicates(["code", "date"])
        out = out.merge(st, on=["code", "date"], how="left")
        out = out[~out["is_st"].fillna(False).astype(bool)]
    return out[["code", "date"]].drop_duplicates().reset_index(drop=True)


def write_rqdata_manifest(
    path: str | Path,
    *,
    records: Sequence[BatchRecord],
    preflight: pd.DataFrame,
    start: str,
    end: str,
    warnings: Sequence[str],
) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# RQData Cache Manifest",
        "",
        f"- generated_at: `{_now()}`",
        f"- provider: `{PROVIDER}`",
        f"- schema_version: `{SCHEMA_VERSION}`",
        f"- date_window: `{start}` to `{end}`",
        "- evaluation_access: `offline cache only; rqdatac is forbidden downstream`",
        "- index announcement_date semantics: `RQData source_create_time proxy; official notice verification is required before event-level claims`",
        "",
        "## Dataset Summary",
        "",
        "| dataset | batches | rows | failed | duplicate primary keys | abnormal values | latest hash |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    frame = pd.DataFrame([asdict(item) for item in records])
    if not frame.empty:
        for dataset, part in frame.groupby("dataset", sort=True):
            successful = part[part["status"] != "failed"]
            latest_hash = next((str(value)[:16] for value in reversed(successful["content_sha256"].tolist()) if value), "")
            lines.append(
                f"| `{dataset}` | {len(part)} | {int(successful['rows'].sum())} | {int(part['status'].eq('failed').sum())} | "
                f"{int(successful['duplicate_primary_keys'].sum())} | {int(successful['abnormal_values'].sum())} | `{latest_hash}` |"
            )
    lines.extend(
        [
            "",
            "## Preflight",
            "",
            "| gate | value | threshold | passed | detail |",
            "|---|---:|---:|:---:|---|",
        ]
    )
    for row in preflight.to_dict("records"):
        lines.append(
            f"| `{row.get('gate', '')}` | {float(row.get('value', 0)):.6f} | {float(row.get('threshold', 0)):.6f} | "
            f"{'yes' if bool(row.get('passed')) else 'no'} | {str(row.get('detail', '')).replace('|', '/')} |"
        )
    failures = [item for item in records if item.status == "failed"]
    lines.extend(["", "## Failed Batches", ""])
    if failures:
        lines.extend(f"- `{item.dataset}/{item.batch_key}`: {item.error}" for item in failures)
    else:
        lines.append("- none")
    lines.extend(["", "## Warnings", ""])
    if warnings:
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.append("- none")
    lines.extend(
        [
            "",
            "The machine-readable per-shard manifest is `batch_manifest.jsonl`; each record contains rows, date range, duplicate keys, abnormal values, failures, provider, schema version, fetch time, and SHA-256 content hash.",
            "",
        ]
    )
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def month_chunks(start: str, end: str) -> list[tuple[str, str]]:
    return partition_date_chunks(start, end, frequency="month")


def partition_date_chunks(start: str, end: str, *, frequency: str) -> list[tuple[str, str]]:
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    aliases = {"month": "M", "monthly": "M", "quarter": "Q", "quarterly": "Q"}
    alias = aliases.get(frequency.lower())
    if alias is None:
        raise ValueError(f"unsupported date batch frequency: {frequency!r}")
    chunks = []
    for period in pd.period_range(start_ts.to_period(alias), end_ts.to_period(alias), freq=alias):
        chunk_start = max(start_ts, period.start_time).date().isoformat()
        chunk_end = min(end_ts, period.end_time.normalize()).date().isoformat()
        chunks.append((chunk_start, chunk_end))
    return chunks


def _chunks(values: Sequence[str], size: int) -> Iterable[list[str]]:
    if size <= 0:
        raise ValueError("batch size must be positive")
    for start in range(0, len(values), size):
        yield list(values[start : start + size])


def _read_parquets(files: Sequence[Path], *, columns: Sequence[str] | None = None) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for path in files:
        try:
            frames.append(pd.read_parquet(path, columns=list(columns) if columns else None))
        except (FileNotFoundError, OSError, ValueError):
            continue
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)


def _read_dataset(root: Path, dataset: str, *, columns: Sequence[str] | None = None) -> pd.DataFrame:
    folder = root / dataset
    if not folder.exists():
        return pd.DataFrame(columns=columns)
    return _read_parquets(sorted(folder.rglob("*.parquet")), columns=columns)
