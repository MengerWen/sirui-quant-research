"""Build formal daily quote-tick evidence from authoritative reference data.

This is a preflight-only adapter.  It reads the company Doris ``l1`` daily
bars once for the requested run, resolves the date-aware SZSE rule for every
observed stock-day, and corroborates the rule with the installed rqdatac
implementation.  The formal factor and evaluation paths consume only the
resulting immutable payloads.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta
import hashlib
import importlib
import importlib.metadata
import inspect
import os
from pathlib import Path
from typing import Callable, Mapping, Sequence

import numpy as np
import pandas as pd
import yaml

from .anchors import l1_io
from .formal_price_units import (
    QuoteTickContractError,
    decimal_round_half_up_to_raw,
    load_quote_tick_rules,
    resolve_quote_tick_metadata,
)
from .formal_quote_tick_daily_validation import (
    DAILY_ACTIVITY_COLUMNS,
    DAILY_PRICE_COLUMNS,
    PRECOMPUTED_TRADE_ACTIVITY_COLUMN,
    RULE_3315_EXEMPTIONS,
    DailyQuoteTickValidation,
    daily_bar_row_has_trades,
    validate_daily_quote_ticks,
)


EXPECTED_RQDATAC_VERSION = "3.5.3.1"
EXPECTED_RQDATAC_BASIC_SHA256 = (
    "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
)
RQDATA_LICENSE_SOURCE = "server_secure_runtime"
DAILY_BAR_SOURCE = "DorisL1.daily_bar"
HISTORY_CALENDAR_DAYS = 45
HISTORY_TRADING_DAYS = 20
EXEMPTION_CATALOG_SCHEMA_VERSION = (
    "formal_quote_tick_exemption_catalog_v1"
)
DEFAULT_EXEMPTION_CATALOG = (
    Path(__file__).resolve().parents[2]
    / "configs"
    / "szse_quote_tick_exemptions_v1.yaml"
)


@dataclass(frozen=True)
class RQDataTickSizeEvidence:
    tick_sizes: Mapping[str, float]
    version: str
    basic_path: str
    basic_sha256: str
    license_source: str
    credential_present: bool


@dataclass(frozen=True)
class Rule3315ExemptionCatalog:
    reasons: Mapping[tuple[str, str], str]
    evidence: Mapping[tuple[str, str], Mapping[str, str]]
    source_path: str
    source_sha256: str


def _has_positive_history_evidence(
    row: object,
    *,
    metadata: object,
    exemption_reasons: Mapping[tuple[str, str], str],
) -> bool:
    """Match the history-row inclusion rule used by the daily validator."""

    day = str(getattr(row, "date"))
    code = str(getattr(row, "code"))
    if not daily_bar_row_has_trades(row):
        return False
    if (
        metadata is None
        or getattr(metadata, "date", None) != day
        or getattr(metadata, "code", None) != code
    ):
        return False
    has_positive_price = False
    zero_limit = False
    for column in DAILY_PRICE_COLUMNS:
        value = getattr(row, column)
        if value is None or pd.isna(value):
            continue
        raw = decimal_round_half_up_to_raw(
            value,
            int(getattr(metadata, "price_scale")),
        )
        if raw == 0 and column in {"limit_up", "limit_down"}:
            zero_limit = True
            continue
        has_positive_price = has_positive_price or raw > 0
    if zero_limit and str(exemption_reasons.get((day, code), "")).strip() in (
        RULE_3315_EXEMPTIONS
    ):
        return False
    return has_positive_price


def _build_bounded_history_index(
    bars: pd.DataFrame,
    *,
    metadata: Mapping[tuple[str, str], object],
    exemption_reasons: Mapping[tuple[str, str], str],
) -> tuple[
    dict[str, tuple[tuple[str, ...], tuple[int, ...]]],
    dict[tuple[str, str], int],
]:
    """Index the exact rows that can affect a 20-trading-day validation."""

    eligible: defaultdict[str, list[tuple[str, int]]] = defaultdict(list)
    target_rows: dict[tuple[str, str], int] = {}
    for index, row in enumerate(bars.itertuples(index=False)):
        identity = (str(row.date), str(row.code))
        target_rows[identity] = index
        quote = metadata.get(identity)
        if _has_positive_history_evidence(
            row,
            metadata=quote,
            exemption_reasons=exemption_reasons,
        ):
            eligible[identity[1]].append((identity[0], index))
    by_code = {
        code: (
            tuple(day for day, _ in rows),
            tuple(index for _, index in rows),
        )
        for code, rows in eligible.items()
    }
    return by_code, target_rows


def _select_bounded_history_bars(
    bars: pd.DataFrame,
    *,
    target_date: str,
    expected_codes: Sequence[str],
    eligible_by_code: Mapping[
        str,
        tuple[tuple[str, ...], tuple[int, ...]],
    ],
    target_rows: Mapping[tuple[str, str], int],
    history_trading_days: int = HISTORY_TRADING_DAYS,
) -> pd.DataFrame:
    """Select only rows capable of changing the exact daily result.

    The daily validator ultimately retains the last ``history_trading_days``
    rows with positive price evidence per stock.  Target rows are added even
    when they have no positive evidence so all target-day failure checks stay
    fail-closed and bit-for-bit equivalent to the exhaustive history scan.
    """

    selected: set[int] = set()
    for code in expected_codes:
        days, indices = eligible_by_code.get(str(code), ((), ()))
        stop = bisect_right(days, target_date)
        start = max(0, stop - int(history_trading_days))
        selected.update(indices[start:stop])
        target_index = target_rows.get((target_date, str(code)))
        if target_index is not None:
            selected.add(target_index)
    return bars.iloc[sorted(selected)].copy()


def load_rule_3315_exemption_catalog(
    path: str | Path = DEFAULT_EXEMPTION_CATALOG,
) -> Rule3315ExemptionCatalog:
    """Load the frozen, source-bound non-IPO rule 3.3.15 inventory."""

    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise QuoteTickContractError(
            "missing_quote_exemption_catalog", f"not found: {source}"
        )
    source_bytes = source.read_bytes()
    document = yaml.safe_load(source_bytes.decode("utf-8"))
    if not isinstance(document, Mapping):
        raise QuoteTickContractError(
            "invalid_quote_exemption_catalog",
            "catalog must contain a mapping",
        )
    if (
        document.get("schema_version")
        != EXEMPTION_CATALOG_SCHEMA_VERSION
    ):
        raise QuoteTickContractError(
            "quote_exemption_catalog_schema_mismatch",
            f"expected={EXEMPTION_CATALOG_SCHEMA_VERSION}",
        )
    if str(document.get("rule_clause", "")).strip() != "3.3.15":
        raise QuoteTickContractError(
            "quote_exemption_catalog_rule_mismatch",
            "catalog must bind rule clause 3.3.15",
        )
    values = document.get("entries")
    if not isinstance(values, list):
        raise QuoteTickContractError(
            "invalid_quote_exemption_catalog",
            "entries must be a list",
        )
    required = {
        "date",
        "code",
        "reason",
        "source_title",
        "source_notice_date",
        "source_url",
    }
    reasons: dict[tuple[str, str], str] = {}
    evidence: dict[tuple[str, str], dict[str, str]] = {}
    for index, value in enumerate(values):
        if not isinstance(value, Mapping):
            raise QuoteTickContractError(
                "invalid_quote_exemption_catalog",
                f"entry {index} must be a mapping",
            )
        missing = sorted(required.difference(value))
        if missing:
            raise QuoteTickContractError(
                "quote_exemption_catalog_entry_missing",
                f"entry {index} missing={missing}",
            )
        try:
            day = pd.Timestamp(value["date"]).date().isoformat()
            notice_day = pd.Timestamp(
                value["source_notice_date"]
            ).date().isoformat()
        except (TypeError, ValueError) as exc:
            raise QuoteTickContractError(
                "invalid_quote_exemption_catalog_date",
                f"entry {index}",
            ) from exc
        code = str(value["code"]).strip().split(".", 1)[0].zfill(6)
        reason = str(value["reason"]).strip()
        title = str(value["source_title"]).strip()
        url = str(value["source_url"]).strip()
        if (
            len(code) != 6
            or not code.isdigit()
            or not code.startswith(("0", "3"))
        ):
            raise QuoteTickContractError(
                "invalid_quote_exemption_catalog_code",
                f"entry {index} code={code!r}",
            )
        if reason not in RULE_3315_EXEMPTIONS:
            raise QuoteTickContractError(
                "invalid_quote_exemption_catalog_reason",
                f"entry {index} reason={reason!r}",
            )
        if (
            not title
            or not url.startswith("https://")
            or notice_day > day
        ):
            raise QuoteTickContractError(
                "invalid_quote_exemption_catalog_provenance",
                f"entry {index}",
            )
        identity = (day, code)
        if identity in reasons:
            raise QuoteTickContractError(
                "duplicate_quote_exemption_catalog_identity",
                f"identity={identity}",
            )
        reasons[identity] = reason
        evidence[identity] = {
            "date": day,
            "code": code,
            "reason": reason,
            "rule_clause": "3.3.15",
            "source_title": title,
            "source_notice_date": notice_day,
            "source_url": url,
        }
    return Rule3315ExemptionCatalog(
        reasons=reasons,
        evidence=evidence,
        source_path=str(source),
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
    )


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
    daily_bar_provider: Callable[[str, str, Sequence[str]], pd.DataFrame] | None = None,
    rqdata_loader: (
        Callable[[Sequence[str]], RQDataTickSizeEvidence] | None
    ) = None,
    history_calendar_days: int = HISTORY_CALENDAR_DAYS,
    exemption_catalog_path: str | Path = DEFAULT_EXEMPTION_CATALOG,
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
    if daily_bar_provider is not None:
        if query_runner is not None:
            raise ValueError("quote validation requires one daily-bar source")
        bars = daily_bar_provider(start, dates[-1], sorted(days.code.unique())).copy()
        query_evidence = bars.attrs.get("bounded_query_evidence")
        if not query_evidence or query_evidence.get("policy") != "single-date-code-range-v1":
            raise ValueError("quote daily-bar provider requires bounded source evidence")
        import json
        query_sha256 = hashlib.sha256(json.dumps(query_evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    else:
        sql = l1_io.sql_daily_bar(start=start, end=dates[-1])
        runner = query_runner or l1_io.run_l1_query
        bars = runner(sql).copy()
        query_evidence = None
        query_sha256 = hashlib.sha256(sql.encode("utf-8")).hexdigest()
    required_bars = {
        "order_book_id",
        "date",
        *DAILY_PRICE_COLUMNS,
        *DAILY_ACTIVITY_COLUMNS,
    }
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
    activity = bars.loc[:, list(DAILY_ACTIVITY_COLUMNS)].apply(
        pd.to_numeric,
        errors="coerce",
    )
    finite_activity = pd.Series(
        np.isfinite(activity.to_numpy(dtype=float)).all(axis=1),
        index=activity.index,
    )
    invalid_activity = (
        activity.isna().any(axis=1)
        | ~finite_activity
        | activity.lt(0.0).any(axis=1)
    )
    activity_positive = activity.gt(0.0)
    inconsistent_activity = activity_positive.any(axis=1) & ~activity_positive.all(
        axis=1
    )
    if invalid_activity.any():
        raise QuoteTickContractError(
            "daily_bar_activity_invalid",
            f"row_count={int(invalid_activity.sum())}",
        )
    if inconsistent_activity.any():
        raise QuoteTickContractError(
            "daily_bar_activity_inconsistent",
            f"row_count={int(inconsistent_activity.sum())}",
        )
    bars[PRECOMPUTED_TRADE_ACTIVITY_COLUMN] = activity_positive.all(axis=1)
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
    exemption_catalog = load_rule_3315_exemption_catalog(
        exemption_catalog_path
    )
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
    explicit_exemptions = {
        identity: reason
        for identity, reason in exemption_catalog.reasons.items()
        if identity[0] in dates and identity[1] in requested_codes
    }
    missing_explicit_identities = sorted(
        set(explicit_exemptions).difference(
            set(
                days[["date", "code"]]
                .drop_duplicates()
                .itertuples(index=False, name=None)
            )
        )
    )
    if missing_explicit_identities:
        raise QuoteTickContractError(
            "quote_exemption_catalog_universe_mismatch",
            f"missing identities={missing_explicit_identities}",
        )
    for identity, reason in explicit_exemptions.items():
        existing = exemptions.get(identity)
        if existing is not None and existing != reason:
            raise QuoteTickContractError(
                "quote_exemption_catalog_conflict",
                f"identity={identity} derived={existing} explicit={reason}",
            )
        exemptions[identity] = reason

    # Resolve each stock-day rule once for the whole interval.  The previous
    # per-target construction repeatedly resolved all preceding stock-days and
    # was quadratic in the number of requested dates.
    metadata_identities = {
        (str(row.date), str(row.code))
        for row in bars[["date", "code"]]
        .drop_duplicates()
        .itertuples(index=False)
    }
    metadata_identities.update(
        (str(row.date), str(row.code))
        for row in days[["date", "code"]]
        .drop_duplicates()
        .itertuples(index=False)
    )
    metadata = {
        (day, code): resolve_quote_tick_metadata(
            date=day,
            code=code,
            rules=rules,
        )
        for day, code in sorted(metadata_identities)
    }
    bars = bars.sort_values(["code", "date"], kind="stable").reset_index(
        drop=True
    )
    eligible_by_code, target_rows = _build_bounded_history_index(
        bars,
        metadata=metadata,
        exemption_reasons=exemptions,
    )
    bar_row_counts = bars.groupby("code", sort=False).size().to_dict()

    payloads: dict[str, dict[str, object]] = {}
    for target in dates:
        expected_codes = tuple(
            sorted(days.loc[days["date"].eq(target), "code"].astype(str).unique())
        )
        target_bars = _select_bounded_history_bars(
            bars,
            target_date=target,
            expected_codes=expected_codes,
            eligible_by_code=eligible_by_code,
            target_rows=target_rows,
        )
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
        if "daily_bar_absence_reason" in days.columns:
            target_universe_columns.append("daily_bar_absence_reason")
        target_universe = days.loc[
            days["date"].eq(target),
            target_universe_columns,
        ].copy()
        if "de_listed_date" not in target_universe.columns:
            target_universe["de_listed_date"] = pd.NaT
        if "daily_bar_absence_reason" not in target_universe.columns:
            target_universe["daily_bar_absence_reason"] = ""
        target_universe["de_listed_date"] = pd.to_datetime(
            target_universe["de_listed_date"],
            errors="coerce",
        ).dt.date.astype("string")
        target_universe["daily_bar_absence_reason"] = (
            target_universe["daily_bar_absence_reason"]
            .fillna("")
            .astype(str)
            .str.strip()
        )
        declared_absence_reasons = {
            str(row.code): str(row.daily_bar_absence_reason)
            for row in target_universe.itertuples(index=False)
            if str(row.daily_bar_absence_reason)
        }
        invalid_declared_reasons = sorted(
            (code, reason)
            for code, reason in declared_absence_reasons.items()
            if reason != "suspended_no_l1_events"
        )
        declared_observed_codes = sorted(
            set(declared_absence_reasons).intersection(observed_target_codes)
        )
        if invalid_declared_reasons or declared_observed_codes:
            raise QuoteTickContractError(
                "target_daily_bar_absence_reason_invalid",
                f"{target}: invalid={invalid_declared_reasons} "
                f"observed={declared_observed_codes}",
            )
        target_bar_absence_reasons = {
            str(row.code): "delisted_on_target_date"
            for row in target_universe.itertuples(index=False)
            if str(row.code) in missing_target_codes
            and str(row.de_listed_date) == target
        }
        for code, reason in declared_absence_reasons.items():
            existing_reason = target_bar_absence_reasons.get(code)
            if existing_reason is not None and existing_reason != reason:
                raise QuoteTickContractError(
                    "target_daily_bar_absence_reason_conflict",
                    f"{target} {code}: {existing_reason} != {reason}",
                )
            if code in missing_target_codes:
                target_bar_absence_reasons[code] = reason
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
            history_trading_days=HISTORY_TRADING_DAYS,
        )
        target_explicit_evidence = [
            dict(exemption_catalog.evidence[identity])
            for identity in sorted(explicit_exemptions)
            if identity[0] == target
        ]
        expected_explicit_counts = {
            reason: sum(
                row["reason"] == reason
                for row in target_explicit_evidence
            )
            for reason in sorted(RULE_3315_EXEMPTIONS)
        }
        mismatched_explicit_counts = {
            reason: {
                "expected": count,
                "observed": int(result.exemption_counts.get(reason, 0)),
            }
            for reason, count in expected_explicit_counts.items()
            if count
            and int(result.exemption_counts.get(reason, 0)) != count
        }
        if mismatched_explicit_counts:
            raise QuoteTickContractError(
                "quote_exemption_catalog_daily_mismatch",
                f"{target}: {mismatched_explicit_counts}",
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
                **({"bounded_query_evidence": query_evidence} if query_evidence is not None else {}),
                "daily_bar_history_row_count": int(
                    sum(
                        int(bar_row_counts.get(code, 0))
                        for code in expected_codes
                    )
                ),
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
                "rule_3315_exemption_catalog_path": (
                    exemption_catalog.source_path
                ),
                "rule_3315_exemption_catalog_sha256": (
                    exemption_catalog.source_sha256
                ),
                "rule_3315_explicit_exemption_count": len(
                    target_explicit_evidence
                ),
                "rule_3315_explicit_exemptions": (
                    target_explicit_evidence
                ),
                "rqdatac_basic_path": rqdata.basic_path,
            },
        )
        result.require_passed()
        payloads[target] = result.as_payload()
    return payloads
