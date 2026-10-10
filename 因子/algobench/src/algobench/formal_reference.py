"""Accepted Doris L1 calendar and point-in-time universe for formal panels.

The formal loaders consume only manifest-selected local reference parquet.
They never inspect L2 availability and never open a Doris or RQData connection.
"""

from __future__ import annotations

from datetime import date as date_type
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq

from .config import BenchConfig
from .paths import rqdata_batch_manifest_path, rqdata_raw_path


FORMAL_L1_PROVIDER = "DorisL1"
FORMAL_L1_SCHEMA_VERSION = "l1-v1"
FORMAL_L1_DATASET_COLUMNS = {
    "trading_calendar": (
        "date",
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ),
    "instruments": (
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
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ),
    "st_status": (
        "code",
        "date",
        "is_st",
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ),
    "turnover": (
        "code",
        "date",
        "turnover_rate",
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ),
    "daily_price": (
        "code",
        "date",
        "close",
        "high",
        "low",
        "total_turnover",
        "volume",
        "num_trades",
        "is_suspended",
        "source",
        "provider",
        "schema_version",
        "fetched_at",
    ),
}
FORMAL_UNIVERSE_COLUMNS = (
    "code",
    "date",
    "exchange",
    "security_type",
    "board_type",
    "listed_date",
    "de_listed_date",
    "listing_age_days",
    "is_st",
    "is_new_listing_60d",
)


class FormalReferenceError(ValueError):
    """Raised when an accepted formal L1 cache contract no longer holds."""


def load_formal_dates(
    cfg: BenchConfig,
    *,
    start_date: str,
    end_date: str,
) -> list[str]:
    """Return accepted L1 trading dates without consulting L2 availability."""

    start = _canonical_date(start_date, label="formal start_date")
    end = _canonical_date(end_date, label="formal end_date")
    if start > end:
        raise ValueError(f"invalid formal date range: {start}..{end}")
    calendar = _read_l1_dataset(
        cfg,
        "trading_calendar",
        required_columns=("date",),
        start_date=start,
        end_date=end,
    )
    dates = _date_series(calendar["date"])
    if dates.eq("").any():
        raise FormalReferenceError("accepted L1 trading_calendar contains invalid dates")
    if dates.duplicated().any():
        raise FormalReferenceError("accepted L1 trading_calendar contains duplicate dates")
    return sorted(day for day in dates.tolist() if start <= day <= end)


def load_formal_universe(
    cfg: BenchConfig,
    dates: Sequence[str],
    *,
    exchanges: Sequence[str] = ("XSHE",),
) -> pd.DataFrame:
    """Build eligible ordinary-A-share rows from the accepted L1 cache."""
    markets = tuple(exchanges)
    if not markets or set(markets).difference({"XSHE", "XSHG"}):
        raise ValueError("formal universe supports XSHE and XSHG only")

    requested = tuple(
        sorted(
            dict.fromkeys(
                _canonical_date(value, label="formal universe date")
                for value in dates
            )
        )
    )
    if not requested:
        return pd.DataFrame(columns=FORMAL_UNIVERSE_COLUMNS)

    if 'XSHG' in markets:
        from .anchors.sse_reference import load_reference, reference_root
        sse = load_reference(reference_root(cfg), requested)
        identity = sse.attrs['xshg_reference_identity']
        result = sse[list(FORMAL_UNIVERSE_COLUMNS)].copy()
        if 'XSHE' in markets:
            result = pd.concat([load_formal_universe(cfg, requested), result], ignore_index=True)
        result = result.sort_values(['date','code'],kind='stable').reset_index(drop=True)
        result.attrs['xshg_reference_identity'] = identity
        return result

    calendar = set(
        load_formal_dates(
            cfg,
            start_date=requested[0],
            end_date=requested[-1],
        )
    )
    missing_dates = sorted(set(requested).difference(calendar))
    if missing_dates:
        raise FormalReferenceError(
            f"formal universe dates are absent from accepted L1 calendar: {missing_dates}"
        )

    instrument_columns = (
        "code",
        "exchange",
        "security_type",
        "board_type",
        "listed_date",
        "de_listed_date",
    )
    instruments = _read_l1_dataset(
        cfg,
        "instruments",
        required_columns=instrument_columns,
    )
    instruments["code"] = instruments["code"].astype("string").str.strip()
    instruments = instruments[
        instruments["exchange"].astype("string").isin(markets)
        & instruments["security_type"].astype("string").eq("CS")
        & ((instruments["exchange"].eq("XSHE") & instruments["code"].str.fullmatch(r"[03]\d{5}", na=False))
           | (instruments["exchange"].eq("XSHG") & instruments["code"].str.fullmatch(r"6\d{5}", na=False)))
    ].copy()
    if instruments.empty:
        raise FormalReferenceError(
            f"accepted L1 instruments contain no {markets} ordinary A-share candidates"
        )
    if instruments["code"].duplicated().any():
        duplicates = sorted(
            instruments.loc[instruments["code"].duplicated(False), "code"]
            .astype(str)
            .unique()
        )
        raise FormalReferenceError(
            f"accepted L1 instruments contain duplicate codes: {duplicates[:10]}"
        )

    listed_text = instruments["listed_date"].fillna("").astype(str).str.strip()
    delisted_text = instruments["de_listed_date"].fillna("").astype(str).str.strip()
    listed = pd.to_datetime(listed_text, errors="coerce")
    delisted = pd.to_datetime(delisted_text, errors="coerce")
    if listed.isna().any():
        raise FormalReferenceError(
            "accepted L1 instruments contain missing or invalid listed_date"
        )
    invalid_delisted = delisted_text.ne("") & delisted.isna()
    if invalid_delisted.any():
        raise FormalReferenceError(
            "accepted L1 instruments contain invalid de_listed_date"
        )

    parts: list[pd.DataFrame] = []
    for day in requested:
        day_ts = pd.Timestamp(day)
        active = listed.le(day_ts) & (delisted.isna() | delisted.ge(day_ts))
        selected = instruments.loc[active, list(instrument_columns)].copy()
        selected["date"] = day
        selected["listing_age_days"] = (
            day_ts - listed.loc[selected.index]
        ).dt.days.astype("Int64")
        selected["is_new_listing_60d"] = (
            selected["listing_age_days"].lt(60).astype("boolean")
        )
        parts.append(selected)
    universe = pd.concat(parts, ignore_index=True)

    st_status = _read_l1_dataset(
        cfg,
        "st_status",
        required_columns=("code", "date", "is_st"),
        start_date=requested[0],
        end_date=requested[-1],
    )
    st_status["code"] = st_status["code"].astype("string").str.strip()
    st_status["date"] = _date_series(st_status["date"])
    st_status = st_status[
        st_status["date"].isin(requested)
        & st_status["code"].isin(instruments["code"])
    ].copy()
    if st_status.duplicated(["code", "date"]).any():
        raise FormalReferenceError(
            "accepted L1 st_status contains duplicate code/date keys"
        )
    try:
        st_status["is_st"] = st_status["is_st"].astype("boolean")
    except (TypeError, ValueError) as exc:
        raise FormalReferenceError(
            f"accepted L1 st_status contains invalid is_st values: {exc}"
        ) from exc

    universe = universe.merge(
        st_status[["code", "date", "is_st"]],
        on=["code", "date"],
        how="left",
        validate="one_to_one",
    )
    # Preserve the existing attention-universe rule: ST is a point-in-time
    # annotation, not an exclusion.  Missing daily status remains explicitly
    # unknown instead of being silently converted to non-ST.
    universe["is_st"] = universe["is_st"].astype("boolean")
    universe = universe[list(FORMAL_UNIVERSE_COLUMNS)]
    universe = universe.sort_values(["date", "code"], kind="mergesort").reset_index(
        drop=True
    )
    if universe.duplicated(["date", "code"]).any():
        raise FormalReferenceError("formal L1 universe contains duplicate code/date keys")
    return universe


def load_formal_turnover(
    cfg: BenchConfig,
    *,
    start_date: str,
    end_date: str,
    exchanges: Sequence[str] = ('XSHE',),
) -> pd.DataFrame:
    """Read locked L1 turnover_rate rows for an explicit historical range."""

    start = _canonical_date(start_date, label="turnover start_date")
    end = _canonical_date(end_date, label="turnover end_date")
    if not exchanges or set(exchanges).difference({'XSHE','XSHG'}):raise ValueError('formal turnover supports XSHE and XSHG only')
    if 'XSHG' in exchanges:
        result=_load_sse_annotations(cfg,start,end,('turnover_rate',))
        if 'XSHE' in exchanges:
            result=pd.concat([load_formal_turnover(cfg,start_date=start,end_date=end),result],ignore_index=True)
        return result.sort_values(['date','code'],kind='stable').reset_index(drop=True)
    if tuple(exchanges)!=('XSHE',):raise ValueError('formal turnover supports XSHE and XSHG only')
    frame = _read_l1_dataset(
        cfg,
        "turnover",
        required_columns=("code", "date", "turnover_rate"),
        start_date=start,
        end_date=end,
    )
    frame["code"] = frame["code"].astype("string").str.zfill(6)
    frame["date"] = _date_series(frame["date"])
    return frame.loc[frame["date"].between(start, end)].reset_index(drop=True)


def load_formal_tradability(
    cfg: BenchConfig,
    *,
    start_date: str,
    end_date: str,
    exchanges: Sequence[str] = ('XSHE',),
) -> pd.DataFrame:
    """Read locked daily suspension state used by the calibration universe."""

    start = _canonical_date(start_date, label="tradability start_date")
    end = _canonical_date(end_date, label="tradability end_date")
    if not exchanges or set(exchanges).difference({'XSHE','XSHG'}):raise ValueError('formal tradability supports XSHE and XSHG only')
    if 'XSHG' in exchanges:
        result=_load_sse_annotations(cfg,start,end,('is_suspended',))
        if 'XSHE' in exchanges:
            result=pd.concat([load_formal_tradability(cfg,start_date=start,end_date=end),result],ignore_index=True)
        return result.sort_values(['date','code'],kind='stable').reset_index(drop=True)
    if tuple(exchanges)!=('XSHE',):raise ValueError('formal tradability supports XSHE and XSHG only')
    frame = _read_l1_dataset(
        cfg,
        "daily_price",
        required_columns=("code", "date", "is_suspended"),
        start_date=start,
        end_date=end,
    )
    frame["code"] = frame["code"].astype("string").str.zfill(6)
    frame["date"] = _date_series(frame["date"])
    return frame.loc[frame["date"].between(start, end)].reset_index(drop=True)


def _load_sse_annotations(cfg,start,end,columns):
    from .anchors.sse_reference import load_reference,reference_root
    dates=load_formal_dates(cfg,start_date=start,end_date=end)
    if not dates:return pd.DataFrame(columns=['code','date',*columns])
    return load_reference(reference_root(cfg),dates)[['code','date',*columns]].copy()


def _read_l1_dataset(
    cfg: BenchConfig,
    dataset: str,
    *,
    required_columns: Sequence[str],
    start_date: str | None = None,
    end_date: str | None = None,
) -> pd.DataFrame:
    reference_root = rqdata_raw_path(cfg.output_root).resolve()
    dataset_root = (reference_root / dataset).resolve()
    records = _latest_dataset_records(cfg, dataset)
    selected = [
        record
        for record in records
        if _record_overlaps(record, start_date=start_date, end_date=end_date)
    ]
    if not selected:
        raise FileNotFoundError(
            f"accepted L1 manifest has no {dataset} shards for "
            f"{start_date or '*'}..{end_date or '*'}"
        )

    try:
        expected_columns = list(FORMAL_L1_DATASET_COLUMNS[dataset])
    except KeyError as exc:
        raise ValueError(f"unsupported formal L1 dataset: {dataset}") from exc
    frames: list[pd.DataFrame] = []
    for record in selected:
        path = _manifest_record_path(record, dataset_root=dataset_root)
        if _sha256_file(path) != str(record.get("content_sha256", "")):
            raise FormalReferenceError(
                f"accepted L1 manifest hash mismatch: {dataset}: {path}"
            )
        names = pq.ParquetFile(path).schema_arrow.names
        if names != expected_columns:
            raise FormalReferenceError(
                f"accepted L1 schema mismatch for {dataset}: "
                f"got={names!r} expected={expected_columns!r}"
            )
        frame = pd.read_parquet(
            path,
            columns=list(
                dict.fromkeys(
                    [*required_columns, "provider", "schema_version"]
                )
            ),
        )
        if not frame.empty:
            providers = set(frame["provider"].dropna().astype(str).unique())
            versions = set(frame["schema_version"].dropna().astype(str).unique())
            if providers != {FORMAL_L1_PROVIDER}:
                raise FormalReferenceError(
                    f"accepted L1 content provider mismatch for {dataset}: "
                    f"{sorted(providers)}"
                )
            if versions != {FORMAL_L1_SCHEMA_VERSION}:
                raise FormalReferenceError(
                    f"accepted L1 content schema mismatch for {dataset}: "
                    f"{sorted(versions)}"
                )
        frames.append(frame[list(required_columns)])
    return pd.concat(frames, ignore_index=True)


def _latest_dataset_records(
    cfg: BenchConfig,
    dataset: str,
) -> list[dict[str, Any]]:
    manifest = rqdata_batch_manifest_path(cfg.output_root)
    if not manifest.exists():
        raise FileNotFoundError(f"accepted L1 batch manifest is required: {manifest}")
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for line_number, line in enumerate(
        manifest.read_text(encoding="utf-8").splitlines(),
        1,
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            key = (str(record["dataset"]), str(record["batch_key"]))
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise FormalReferenceError(
                f"invalid accepted L1 manifest line {manifest}:{line_number}: {exc}"
            ) from exc
        if not isinstance(record, dict):
            raise FormalReferenceError(
                f"accepted L1 manifest record must be an object: {manifest}:{line_number}"
            )
        latest[key] = record

    records = [
        record
        for (record_dataset, _), record in latest.items()
        if record_dataset == dataset
    ]
    if not records:
        raise FileNotFoundError(
            f"accepted L1 dataset is missing from latest manifest: {dataset}"
        )
    for record in records:
        identity = f"{dataset}/{record.get('batch_key', '')}"
        if record.get("status") == "failed":
            raise FormalReferenceError(
                f"accepted L1 manifest contains failed batch {identity}: "
                f"{record.get('error', '')}"
            )
        if str(record.get("provider", "")) != FORMAL_L1_PROVIDER:
            raise FormalReferenceError(
                f"accepted L1 manifest provider mismatch for {identity}: "
                f"{record.get('provider', '')!r}"
            )
        if str(record.get("schema_version", "")) != FORMAL_L1_SCHEMA_VERSION:
            raise FormalReferenceError(
                f"accepted L1 manifest schema mismatch for {identity}: "
                f"{record.get('schema_version', '')!r}"
            )
        if not str(record.get("content_sha256", "")):
            raise FormalReferenceError(
                f"accepted L1 manifest has no content hash for {identity}"
            )
    return sorted(records, key=lambda item: str(item.get("batch_key", "")))


def _manifest_record_path(
    record: Mapping[str, Any],
    *,
    dataset_root: Path,
) -> Path:
    value = str(record.get("path", ""))
    if not value:
        raise FormalReferenceError("accepted L1 manifest record has an empty path")
    path = Path(value).expanduser()
    path = path.resolve() if path.is_absolute() else (dataset_root / path).resolve()
    try:
        path.relative_to(dataset_root)
    except ValueError as exc:
        raise FormalReferenceError(
            f"accepted L1 shard escapes the {dataset_root.name} root: {path}"
        ) from exc
    if not path.is_file():
        raise FileNotFoundError(f"accepted L1 shard is missing: {path}")
    return path


def _record_overlaps(
    record: Mapping[str, Any],
    *,
    start_date: str | None,
    end_date: str | None,
) -> bool:
    lower = _cached_date(record.get("date_min", ""))
    upper = _cached_date(record.get("date_max", ""))
    if not lower or not upper or start_date is None or end_date is None:
        return True
    return not (upper < start_date or lower > end_date)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_date(value: object, *, label: str) -> str:
    text = str(value)
    try:
        parsed = date_type.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD, got {value!r}") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"{label} must be canonical YYYY-MM-DD, got {value!r}")
    return text


def _cached_date(value: object) -> str:
    if value is None or value is pd.NA or str(value).strip() in {"", "NaT"}:
        return ""
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


def _date_series(values: pd.Series) -> pd.Series:
    """Canonicalize one date column without per-row parser dispatch."""

    parsed = pd.to_datetime(values, errors="coerce")
    return parsed.dt.strftime("%Y-%m-%d").fillna("")
