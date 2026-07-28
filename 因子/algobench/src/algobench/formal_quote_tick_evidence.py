"""Build formal daily quote-tick evidence from authoritative reference data.

This is a preflight-only adapter.  It reads the company Doris ``l1`` daily
bars once for the requested run, resolves the date-aware SZSE rule for every
observed stock-day, and corroborates the rule with the installed rqdatac
implementation.  The formal factor and evaluation paths consume only the
resulting immutable payloads.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
import hashlib
import importlib
import importlib.metadata
import inspect
import os
from pathlib import Path
from typing import Callable, Mapping, Sequence

import pandas as pd

from .anchors import l1_io
from .formal_price_units import (
    QuoteTickContractError,
    load_quote_tick_rules,
    resolve_quote_tick_metadata,
)
from .formal_quote_tick_daily_validation import (
    DAILY_PRICE_COLUMNS,
    DailyQuoteTickValidation,
    validate_daily_quote_ticks,
)


EXPECTED_RQDATAC_VERSION = "3.5.3.1"
EXPECTED_RQDATAC_BASIC_SHA256 = (
    "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
)
RQDATA_LICENSE_SOURCE = "server_secure_runtime"
DAILY_BAR_SOURCE = "DorisL1.daily_bar"
HISTORY_CALENDAR_DAYS = 45


@dataclass(frozen=True)
class RQDataTickSizeEvidence:
    tick_sizes: Mapping[str, float]
    version: str
    basic_path: str
    basic_sha256: str
    license_source: str
    credential_present: bool


def load_rqdata_tick_size_evidence(
    codes: Sequence[str],
) -> RQDataTickSizeEvidence:
    """Corroborate ordinary A-share ticks from the pinned local code branch.

    ``Instrument.tick_size()`` returns the local constant 0.01 for ``CS``.
    The exact package version and implementation hash are checked before that
    branch is used, so no remote RQData query or credential value is needed.
    """

    try:
        rqdatac = importlib.import_module("rqdatac")
        basic = importlib.import_module("rqdatac.services.basic")
    except ImportError as exc:
        raise QuoteTickContractError(
            "rqdata_unavailable", "rqdatac or rqdatac.services.basic is unavailable"
        ) from exc
    version = str(
        getattr(rqdatac, "__version__", "")
        or importlib.metadata.version("rqdatac")
    ).strip()
    basic_source = inspect.getsourcefile(basic)
    if not basic_source:
        raise QuoteTickContractError(
            "rqdata_unavailable", "cannot locate rqdatac.services.basic"
        )
    basic_path = Path(basic_source).expanduser().resolve()
    if not basic_path.is_file():
        raise QuoteTickContractError(
            "rqdata_unavailable", f"rqdatac basic.py is absent: {basic_path}"
        )
    basic_sha256 = hashlib.sha256(basic_path.read_bytes()).hexdigest()
    if version != EXPECTED_RQDATAC_VERSION:
        raise QuoteTickContractError(
            "rqdatac_version_mismatch",
            f"expected={EXPECTED_RQDATAC_VERSION} observed={version}",
        )
    if basic_sha256 != EXPECTED_RQDATAC_BASIC_SHA256:
        raise QuoteTickContractError(
            "rqdatac_basic_sha256_mismatch",
            "installed rqdatac tick_size implementation differs from evidence",
        )
    canonical_codes = tuple(
        sorted(
            dict.fromkeys(
                str(code).strip().split(".", 1)[0].zfill(6)
                for code in codes
            )
        )
    )
    credential_present = str(
        os.environ.get("SIRUI_RQDATA_CREDENTIAL_PRESENT", "false")
    ).strip().lower() in {"1", "true", "yes"}
    return RQDataTickSizeEvidence(
        tick_sizes={code: 0.01 for code in canonical_codes},
        version=version,
        basic_path=str(basic_path),
        basic_sha256=basic_sha256,
        license_source=RQDATA_LICENSE_SOURCE,
        credential_present=credential_present,
    )


def build_formal_quote_tick_daily_validations(
    universe: pd.DataFrame,
    target_dates: Sequence[str],
    *,
    query_runner: Callable[[str], pd.DataFrame] | None = None,
    rqdata_loader: (
        Callable[[Sequence[str]], RQDataTickSizeEvidence] | None
    ) = None,
    history_calendar_days: int = HISTORY_CALENDAR_DAYS,
) -> dict[str, dict[str, object]]:
    """Return one passed, hash-bound validation payload per target date."""

    required_universe = {
        "date",
        "code",
        "exchange",
        "security_type",
        "listed_date",
    }
    missing_universe = sorted(required_universe.difference(universe.columns))
    if missing_universe:
        raise QuoteTickContractError(
            "quote_validation_universe_schema_missing",
            f"missing columns: {missing_universe}",
        )
    dates = tuple(
        sorted(
            dict.fromkeys(
                pd.Timestamp(value).date().isoformat() for value in target_dates
            )
        )
    )
    if not dates:
        raise ValueError("target_dates must be non-empty")
    days = universe.copy()
    days["date"] = pd.to_datetime(days["date"], errors="raise").dt.date.astype(str)
    days["code"] = (
        days["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    )
    days = days.loc[days["date"].isin(dates)].copy()
    if days.duplicated(["date", "code"]).any():
        raise QuoteTickContractError(
            "duplicate_quote_validation_universe_identity",
            "universe contains duplicate (date, code)",
        )
    missing_dates = sorted(set(dates).difference(days["date"].unique()))
    if missing_dates:
        raise QuoteTickContractError(
            "quote_validation_universe_date_missing",
            f"missing dates: {missing_dates}",
        )
    exchange_values = {
        str(value).strip().upper() for value in days["exchange"].dropna()
    }
    security_types = {
        str(value).strip().upper() for value in days["security_type"].dropna()
    }
    if exchange_values != {"XSHE"} or not security_types.issubset(
        {"CS", "A股".upper()}
    ):
        raise QuoteTickContractError(
            "rqdata_unknown_security_type",
            f"exchange={sorted(exchange_values)} security_type={sorted(security_types)}",
        )

    start = (
        pd.Timestamp(dates[0]).date() - timedelta(days=int(history_calendar_days))
    ).isoformat()
    sql = l1_io.sql_daily_bar(start=start, end=dates[-1])
    runner = query_runner or l1_io.run_l1_query
    bars = runner(sql).copy()
    required_bars = {"order_book_id", "date", *DAILY_PRICE_COLUMNS}
    missing_bars = sorted(required_bars.difference(bars.columns))
    if missing_bars:
        raise QuoteTickContractError(
            "daily_bar_schema_missing", f"missing columns: {missing_bars}"
        )
    bars = bars.rename(columns={"order_book_id": "code"})
    bars["date"] = pd.to_datetime(bars["date"], errors="raise").dt.date.astype(str)
    bars["code"] = (
        bars["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    )
    requested_codes = set(days["code"])
    bars = bars.loc[
        bars["code"].isin(requested_codes)
        & bars["date"].between(start, dates[-1])
    ].copy()
    if bars.duplicated(["date", "code"]).any():
        raise QuoteTickContractError(
            "duplicate_daily_bar_identity",
            "Doris daily_bar contains duplicate (date, code)",
        )
    if bars.empty:
        raise QuoteTickContractError(
            "target_daily_bar_missing", "Doris daily_bar query returned no rows"
        )

    rqdata = (rqdata_loader or load_rqdata_tick_size_evidence)(
        sorted(requested_codes)
    )
    rules = load_quote_tick_rules()
    listed_dates = {
        str(row.code): pd.Timestamp(row.listed_date).date().isoformat()
        for row in days.sort_values(["code", "date"])
        .drop_duplicates("code", keep="last")
        .itertuples(index=False)
    }
    trading_days_by_code = {
        str(code): tuple(sorted(group["date"].astype(str).unique()))
        for code, group in bars.groupby("code", sort=True)
    }
    exemptions: dict[tuple[str, str], str] = {}
    for code, trading_days in trading_days_by_code.items():
        listed = listed_dates.get(code)
        if not listed or listed < start:
            continue
        first_five = tuple(day for day in trading_days if day >= listed)[:5]
        for day in first_five:
            exemptions[(day, code)] = "ipo_first_five_days"

    query_sha256 = hashlib.sha256(sql.encode("utf-8")).hexdigest()
    payloads: dict[str, dict[str, object]] = {}
    for target in dates:
        expected_codes = tuple(
            sorted(days.loc[days["date"].eq(target), "code"].astype(str).unique())
        )
        target_bars = bars.loc[bars["code"].isin(expected_codes)].copy()
        observed_target_codes = set(
            target_bars.loc[target_bars["date"].eq(target), "code"].astype(str)
        )
        missing_target_codes = sorted(
            set(expected_codes) - observed_target_codes
        )
        extra_target_codes = sorted(
            observed_target_codes - set(expected_codes)
        )
        target_universe_columns = ["code"]
        if "de_listed_date" in days.columns:
            target_universe_columns.append("de_listed_date")
        target_universe = days.loc[
            days["date"].eq(target),
            target_universe_columns,
        ].copy()
        if "de_listed_date" not in target_universe.columns:
            target_universe["de_listed_date"] = pd.NaT
        target_universe["de_listed_date"] = pd.to_datetime(
            target_universe["de_listed_date"],
            errors="coerce",
        ).dt.date.astype("string")
        target_bar_absence_reasons = {
            str(row.code): "delisted_on_target_date"
            for row in target_universe.itertuples(index=False)
            if str(row.code) in missing_target_codes
            and str(row.de_listed_date) == target
        }
        unresolved_missing_target_codes = sorted(
            set(missing_target_codes)
            - set(target_bar_absence_reasons)
        )
        if extra_target_codes or unresolved_missing_target_codes:
            raise QuoteTickContractError(
                "target_daily_bar_universe_mismatch",
                f"{target}: missing={missing_target_codes} "
                f"unresolved_missing={unresolved_missing_target_codes} "
                f"extra={extra_target_codes}",
            )
        metadata_identities = {
            (str(row.date), str(row.code))
            for row in target_bars[["date", "code"]]
            .drop_duplicates()
            .itertuples(index=False)
        }
        metadata_identities.update(
            (target, str(code)) for code in expected_codes
        )
        metadata = [
            resolve_quote_tick_metadata(
                date=date,
                code=code,
                rules=rules,
            )
            for date, code in sorted(metadata_identities)
        ]
        result = validate_daily_quote_ticks(
            target_bars,
            metadata,
            target_date=target,
            rqdata_tick_sizes={
                code: rqdata.tick_sizes[code]
                for code in expected_codes
                if code in rqdata.tick_sizes
            },
            exemption_reasons=exemptions,
            expected_codes=expected_codes,
            target_bar_absence_reasons=target_bar_absence_reasons,
        )
        result = replace(
            result,
            rqdatac_version=rqdata.version,
            rqdatac_basic_sha256=rqdata.basic_sha256,
            rqdata_license_source=rqdata.license_source,
            credential_present=rqdata.credential_present,
            source_evidence={
                "daily_bar_source": DAILY_BAR_SOURCE,
                "daily_bar_history_start": start,
                "daily_bar_history_end": target,
                "daily_bar_query_sha256": query_sha256,
                "daily_bar_history_row_count": int(len(target_bars)),
                "target_daily_bar_observed_count": len(
                    observed_target_codes
                ),
                "target_daily_bar_missing_count": len(
                    missing_target_codes
                ),
                "target_daily_bar_missing_codes": missing_target_codes,
                "target_daily_bar_absence_reasons": (
                    target_bar_absence_reasons
                ),
                "rqdatac_basic_path": rqdata.basic_path,
            },
        )
        result.require_passed()
        payloads[target] = result.as_payload()
    return payloads
