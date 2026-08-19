"""Build the frozen XSHG ordinary-A-share cache for the cancel-lag study."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Callable, Mapping

import pandas as pd

from . import l1_io


SCHEMA_VERSION = "l1-v1"
PROVIDER = "DorisL1"
SOURCE = "company Doris l1.instrument_daily"
INSTRUMENT_COLUMNS = (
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
)


class SSEInstrumentCacheError(ValueError):
    """Raised when the XSHG instrument source or cache fails its contract."""


def normalize_sse_instruments(
    raw: pd.DataFrame, *, end: str, fetched_at: str
) -> pd.DataFrame:
    """Normalize XSHG common-stock rows without inferring from L2 activity."""

    required = (
        "order_book_id",
        "name",
        "exchange",
        "status",
        "board_type",
        "special_type",
        "listed_date",
        "de_listed_date",
    )
    missing = [column for column in required if column not in raw.columns]
    if missing:
        raise SSEInstrumentCacheError(
            f"l1 instrument_daily schema drift; missing columns: {missing}"
        )
    if raw.empty:
        raise SSEInstrumentCacheError("l1 instrument_daily returned no XSHG rows")

    identifiers = raw["order_book_id"].astype("string").str.strip()
    exchanges = raw["exchange"].astype("string").str.strip()
    source_is_xshg = exchanges.eq("XSHG")
    if not source_is_xshg.all():
        bad = sorted(exchanges.loc[~source_is_xshg].astype(str).unique())[:5]
        raise SSEInstrumentCacheError(f"XSHG query returned other exchanges: {bad}")

    # 6xxxxx is the explicit Shanghai A-share security-code family. This
    # excludes B shares (900xxx), ETFs/funds (5xxxxx), bonds and indices.
    ordinary_a = identifiers.str.fullmatch(r"6\d{5}\.XSHG", na=False)
    source = raw.loc[ordinary_a].copy()
    identifiers = identifiers.loc[ordinary_a]
    if source.empty:
        raise SSEInstrumentCacheError("XSHG query contains no ordinary A shares")

    listed = pd.to_datetime(source["listed_date"], errors="coerce")
    if listed.isna().any() or listed.gt(pd.Timestamp(end)).any():
        raise SSEInstrumentCacheError("XSHG instruments contain invalid listing dates")
    delisted_text = (
        source["de_listed_date"].fillna("").astype(str).str.strip()
        .replace({"0000-00-00": "", "None": "", "NaT": ""})
    )
    delisted = pd.to_datetime(delisted_text, errors="coerce")
    if (delisted_text.ne("") & delisted.isna()).any():
        raise SSEInstrumentCacheError("XSHG instruments contain invalid delisting dates")

    result = pd.DataFrame(
        {
            "code": identifiers.str.slice(0, 6).astype(str),
            "rq_code": identifiers.astype(str),
            "symbol": source["name"].fillna("").astype(str),
            "exchange": "XSHG",
            "security_type": "CS",
            "board_type": source["board_type"].fillna("").astype(str),
            "special_type": source["special_type"].fillna("").astype(str),
            "status": source["status"].fillna("").astype(str),
            "listed_date": listed.dt.strftime("%Y-%m-%d"),
            "de_listed_date": delisted.dt.strftime("%Y-%m-%d").fillna(""),
            "source": SOURCE,
            "provider": PROVIDER,
            "schema_version": SCHEMA_VERSION,
            "fetched_at": fetched_at,
        }
    )
    if result["code"].duplicated().any() or result["rq_code"].duplicated().any():
        raise SSEInstrumentCacheError("XSHG instruments contain duplicate identifiers")
    return result.loc[:, INSTRUMENT_COLUMNS].sort_values(
        "code", kind="mergesort"
    ).reset_index(drop=True)


def build_sse_instrument_cache(
    output_path: str | Path,
    *,
    end: str,
    runner: Callable[[str], pd.DataFrame] = l1_io.run_l1_query,
    fetched_at: str | None = None,
) -> dict[str, object]:
    """Run one SELECT and atomically persist the XSHG cache and receipt."""

    target = Path(output_path).expanduser().resolve()
    manifest_path = target.with_suffix(target.suffix + ".manifest.json")
    if target.exists() or manifest_path.exists():
        return validate_sse_instrument_cache(target, end=end)

    timestamp = fetched_at or datetime.now(timezone.utc).isoformat()
    sql = l1_io.sql_instruments_latest(end=end, exchange="XSHG")
    frame = normalize_sse_instruments(runner(sql), end=end, fetched_at=timestamp)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    payload: dict[str, object] = {
        "schema_version": "open5m-cancel-lag-sse-instruments-v1",
        "status": "complete",
        "end": end,
        "row_count": int(len(frame)),
        "path": str(target),
        "sha256": _sha256_file(target),
        "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        "fetched_at": timestamp,
        "provider": PROVIDER,
        "source": SOURCE,
    }
    _atomic_write_json(manifest_path, payload)
    return payload


def validate_sse_instrument_cache(
    output_path: str | Path, *, end: str
) -> dict[str, object]:
    target = Path(output_path).expanduser().resolve()
    manifest_path = target.with_suffix(target.suffix + ".manifest.json")
    if not target.is_file() or not manifest_path.is_file():
        raise SSEInstrumentCacheError("XSHG cache and manifest must both exist")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SSEInstrumentCacheError("XSHG cache manifest is unreadable") from exc
    if not isinstance(payload, dict):
        raise SSEInstrumentCacheError("XSHG cache manifest must be an object")
    if payload.get("status") != "complete" or payload.get("end") != end:
        raise SSEInstrumentCacheError("XSHG cache manifest contract mismatch")
    digest = _sha256_file(target)
    if payload.get("sha256") != digest:
        raise SSEInstrumentCacheError("XSHG cache hash mismatch")
    frame = pd.read_parquet(target)
    missing = [column for column in INSTRUMENT_COLUMNS if column not in frame.columns]
    if missing or frame.empty or int(payload.get("row_count", -1)) != len(frame):
        raise SSEInstrumentCacheError("XSHG cache schema or row count mismatch")
    if not frame["exchange"].astype(str).eq("XSHG").all():
        raise SSEInstrumentCacheError("XSHG cache contains another exchange")
    if not frame["code"].astype(str).str.fullmatch(r"6\d{5}").all():
        raise SSEInstrumentCacheError("XSHG cache contains non-A-share codes")
    return dict(payload)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
