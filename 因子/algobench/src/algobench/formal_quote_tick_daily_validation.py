"""Daily full-universe falsification for exchange quote-tick metadata."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from math import gcd
from typing import Mapping, Sequence

import pandas as pd

from .formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QuoteTickContractError,
    QuoteTickMetadata,
    decimal_round_half_up_to_raw,
    validate_quote_metadata_identities,
)


DAILY_VALIDATION_SCHEMA_VERSION = "formal_quote_tick_daily_validation_v1"
DAILY_PRICE_COLUMNS = (
    "prev_close",
    "open",
    "high",
    "low",
    "close",
    "limit_up",
    "limit_down",
)
DAILY_ACTIVITY_COLUMNS = ("volume", "total_turnover", "num_trades")
PRECOMPUTED_TRADE_ACTIVITY_COLUMN = "quote_tick_has_trades"
RULE_3315_EXEMPTIONS = frozenset(
    {
        "ipo_first_five_days",
        "relisting_first_day",
        "delisting_consolidation_first_day",
        "other_rule_3_3_15",
    }
)
TARGET_BAR_ABSENCE_REASONS = frozenset(
    {"delisted_on_target_date", "suspended_no_l1_events"}
)


def daily_bar_row_has_trades(row: object) -> bool:
    """Return whether a daily bar contains real trading activity.

    Doris emits zero-activity placeholder bars while a security is suspended.
    Their repeated OHLC values are not observations of the executable price
    grid and must not enter the coarse-tick falsification window.
    """

    if hasattr(row, PRECOMPUTED_TRADE_ACTIVITY_COLUMN):
        return bool(getattr(row, PRECOMPUTED_TRADE_ACTIVITY_COLUMN))
    present = tuple(hasattr(row, column) for column in DAILY_ACTIVITY_COLUMNS)
    if not any(present):
        # Backwards-compatible direct validator use.  The formal evidence
        # builder requires and validates all three activity columns.
        return True
    if not all(present):
        raise QuoteTickContractError(
            "daily_bar_activity_schema_incomplete",
            f"required={DAILY_ACTIVITY_COLUMNS}",
        )
    values: list[float] = []
    for column in DAILY_ACTIVITY_COLUMNS:
        try:
            value = float(getattr(row, column))
        except (TypeError, ValueError) as exc:
            raise QuoteTickContractError(
                "daily_bar_activity_invalid",
                f"{column}={getattr(row, column)!r}",
            ) from exc
        if not math.isfinite(value) or value < 0.0:
            raise QuoteTickContractError(
                "daily_bar_activity_invalid",
                f"{column}={value!r}",
            )
        values.append(value)
    positive = tuple(value > 0.0 for value in values)
    if any(positive) and not all(positive):
        raise QuoteTickContractError(
            "daily_bar_activity_inconsistent",
            f"values={dict(zip(DAILY_ACTIVITY_COLUMNS, values))}",
        )
    return all(positive)


@dataclass(frozen=True)
class DailyQuoteTickValidation:
    target_date: str
    expected_stock_count: int
    target_daily_bar_observed_count: int
    target_daily_bar_missing_count: int
    target_daily_bar_missing_reason_counts: Mapping[str, int]
    target_daily_bar_missing_unresolved_count: int
    metadata_covered_count: int
    metadata_missing_count: int
    metadata_conflicting_count: int
    rule_hit_count: int
    rule_uncovered_count: int
    finer_tick_conflict_count: int
    coarser_tick_suspicion_count: int
    thin_evidence_count: int
    exemption_counts: Mapping[str, int]
    exemption_unresolved_count: int
    round_half_up_applied_count: int
    round_half_up_corrected_count: int
    pre_round_scaled_fractional_count: int
    post_round_tick_alignment_failure_count: int
    rqdata_match_count: int
    rqdata_mismatch_count: int
    rqdata_invalid_tick_size_count: int
    rqdata_unavailable_count: int
    rule_source_sha256: tuple[str, ...]
    rule_clauses: tuple[str, ...]
    failures: tuple[str, ...]
    schema_version: str = DAILY_VALIDATION_SCHEMA_VERSION
    price_unit_semantics: str = PRICE_UNIT_SEMANTICS
    rqdatac_version: str = ""
    rqdatac_basic_sha256: str = ""
    rqdata_license_source: str = ""
    credential_present: bool = False
    source_evidence: Mapping[str, object] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return "passed" if not self.failures else "failed"

    @property
    def validation_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(
                self.as_payload(include_hash=False),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def as_payload(self, *, include_hash: bool = True) -> dict[str, object]:
        payload = asdict(self)
        payload["status"] = self.status
        if include_hash:
            payload["validation_hash"] = self.validation_hash
        return payload

    def require_passed(self) -> "DailyQuoteTickValidation":
        if self.failures:
            raise QuoteTickContractError(
                "daily_quote_tick_validation_failed",
                f"date={self.target_date}: " + ", ".join(self.failures),
            )
        return self


def validate_daily_quote_ticks(
    bars: pd.DataFrame,
    metadata: (
        Mapping[tuple[str, str], QuoteTickMetadata]
        | Sequence[QuoteTickMetadata]
    ),
    *,
    target_date: str,
    rqdata_tick_sizes: Mapping[str, object] | None,
    exemption_reasons: Mapping[tuple[str, str], str] | None = None,
    expected_codes: Sequence[str] | None = None,
    target_bar_absence_reasons: Mapping[str, str] | None = None,
    history_trading_days: int = 20,
    minimum_valid_stock_days: int = 3,
    minimum_distinct_positive_prices: int = 8,
) -> DailyQuoteTickValidation:
    """Validate one target day using a target-inclusive bounded history."""

    required = {"date", "code", *DAILY_PRICE_COLUMNS}
    missing_columns = sorted(required.difference(bars.columns))
    if missing_columns:
        raise QuoteTickContractError(
            "daily_bar_schema_missing",
            f"missing columns: {missing_columns}",
        )
    target = pd.Timestamp(target_date).date().isoformat()
    if history_trading_days <= 0:
        raise ValueError("history_trading_days must be positive")
    # Bulk interval validation shares one immutable metadata mapping across
    # every target day.  Copying that mapping here would turn an otherwise
    # bounded daily check back into O(days * interval_stock_days) work.
    metadata_map = (
        metadata
        if isinstance(metadata, Mapping)
        else validate_quote_metadata_identities(metadata)
    )
    normalised = bars.copy()
    normalised["date"] = pd.to_datetime(
        normalised["date"], errors="raise"
    ).dt.date.astype(str)
    normalised["code"] = (
        normalised["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    )
    normalised = normalised.loc[normalised["date"] <= target].copy()
    target_rows = normalised.loc[normalised["date"].eq(target)].copy()
    if target_rows.empty:
        raise QuoteTickContractError(
            "target_daily_bar_missing", f"no rows for {target}"
        )
    if target_rows["code"].duplicated().any():
        raise QuoteTickContractError(
            "duplicate_daily_bar_identity", f"duplicate code on {target}"
        )

    observed_target_codes = set(target_rows["code"].astype(str))
    canonical_expected_codes = tuple(
        sorted(
            {
                str(value).split(".", 1)[0].zfill(6)
                for value in (
                    expected_codes
                    if expected_codes is not None
                    else observed_target_codes
                )
            }
        )
    )
    expected_code_set = set(canonical_expected_codes)
    extra_target_codes = sorted(observed_target_codes - expected_code_set)
    missing_target_codes = sorted(expected_code_set - observed_target_codes)
    absence_reasons = {
        str(code).split(".", 1)[0].zfill(6): str(reason).strip()
        for code, reason in dict(target_bar_absence_reasons or {}).items()
    }
    invalid_absence_reasons = sorted(
        (code, reason)
        for code, reason in absence_reasons.items()
        if reason not in TARGET_BAR_ABSENCE_REASONS
    )
    observed_absence_reasons = sorted(
        code for code in absence_reasons if code in observed_target_codes
    )
    unexpected_absence_codes = sorted(
        set(absence_reasons).difference(expected_code_set)
    )
    if (
        invalid_absence_reasons
        or observed_absence_reasons
        or unexpected_absence_codes
    ):
        raise QuoteTickContractError(
            "target_daily_bar_absence_reason_invalid",
            f"{target}: invalid={invalid_absence_reasons} "
            f"observed={observed_absence_reasons} "
            f"unexpected={unexpected_absence_codes}",
        )
    unresolved_target_bar_missing = sorted(
        code
        for code in missing_target_codes
        if absence_reasons.get(code) not in TARGET_BAR_ABSENCE_REASONS
    )
    if extra_target_codes or unresolved_target_bar_missing:
        raise QuoteTickContractError(
            "target_daily_bar_universe_mismatch",
            f"{target}: missing={missing_target_codes} "
            f"unresolved_missing={unresolved_target_bar_missing} "
            f"extra={extra_target_codes}",
        )
    missing_reason_counts = {
        reason: count
        for reason in sorted(TARGET_BAR_ABSENCE_REASONS)
        if (
            count := sum(
                absence_reasons.get(code) == reason
                for code in missing_target_codes
            )
        )
    }

    covered = 0
    metadata_missing = 0
    conflicting = 0
    rule_hits = 0
    rule_uncovered = 0
    finer = 0
    coarser = 0
    thin = 0
    exemption_unresolved = 0
    round_applied = 0
    round_corrected = 0
    pre_fractional = 0
    post_alignment = 0
    rq_match = 0
    rq_mismatch = 0
    rq_invalid = 0
    rq_unavailable = 0
    exemption_counts = {reason: 0 for reason in sorted(RULE_3315_EXEMPTIONS)}
    rule_hashes: set[str] = set()
    rule_clauses: set[str] = set()
    positive_prices_by_code: dict[str, list[tuple[str, int]]] = {}
    reasons = dict(exemption_reasons or {})

    for code in canonical_expected_codes:
        quote = metadata_map.get((target, code))
        if quote is None:
            metadata_missing += 1
            rule_uncovered += 1
            continue
        if quote.date != target or quote.code != code:
            conflicting += 1
            rule_uncovered += 1
            continue
        covered += 1
        rule_hits += 1
        rule_hashes.add(quote.source_sha256)
        rule_clauses.add(quote.rule_clause)

    for row in normalised.itertuples(index=False):
        if not daily_bar_row_has_trades(row):
            continue
        code = str(row.code)
        key = (str(row.date), code)
        quote = metadata_map.get(key)
        if quote is None:
            continue
        if quote.date != str(row.date) or quote.code != code:
            continue

        row_prices: list[int] = []
        zero_limit = False
        for column in DAILY_PRICE_COLUMNS:
            value = getattr(row, column)
            if value is None or pd.isna(value):
                continue
            raw = decimal_round_half_up_to_raw(value, quote.price_scale)
            round_applied += int(str(row.date) == target)
            try:
                scaled = Decimal(str(value)) * Decimal(quote.price_scale)
            except (InvalidOperation, TypeError, ValueError):
                scaled = Decimal("NaN")
            scaled_fractional = (
                scaled.is_finite() and scaled != scaled.to_integral_value()
            )
            if scaled_fractional:
                pre_fractional += int(str(row.date) == target)
            try:
                truncated = int(float(value) * quote.price_scale)
            except (TypeError, ValueError, OverflowError):
                truncated = raw
            if truncated != raw or scaled_fractional:
                round_corrected += int(str(row.date) == target)
            if raw == 0 and column in {"limit_up", "limit_down"}:
                zero_limit = True
                continue
            if raw <= 0:
                continue
            row_prices.append(raw)
            if raw % quote.raw_units_per_tick:
                if str(row.date) == target:
                    finer += 1
                    post_alignment += 1
        if zero_limit:
            reason = str(
                reasons.get(key, getattr(row, "exemption_reason", ""))
            ).strip()
            if reason in RULE_3315_EXEMPTIONS:
                if str(row.date) == target:
                    exemption_counts[reason] += 1
                row_prices = []
            elif str(row.date) == target:
                exemption_unresolved += 1
        if row_prices:
            positive_prices_by_code.setdefault(code, []).extend(
                (str(row.date), value) for value in row_prices
            )

    for code in canonical_expected_codes:
        quote = metadata_map.get((target, code))
        if quote is None:
            continue
        observations = positive_prices_by_code.get(code, [])
        dates = sorted({day for day, _ in observations})
        selected_dates = set(dates[-history_trading_days:])
        values = [
            value for day, value in observations if day in selected_dates
        ]
        distinct = sorted(set(values))
        if (
            len(selected_dates) < minimum_valid_stock_days
            or len(distinct) < minimum_distinct_positive_prices
        ):
            thin += 1
        else:
            observed_gcd = 0
            for value in distinct:
                observed_gcd = gcd(observed_gcd, value)
            if observed_gcd > quote.raw_units_per_tick and (
                observed_gcd % quote.raw_units_per_tick == 0
            ):
                coarser += 1

        if rqdata_tick_sizes is None or code not in rqdata_tick_sizes:
            rq_unavailable += 1
            continue
        try:
            corroborated = float(rqdata_tick_sizes[code])
        except (TypeError, ValueError):
            corroborated = math.nan
        if not math.isfinite(corroborated) or corroborated <= 0:
            rq_invalid += 1
        elif math.isclose(
            corroborated,
            float(quote.minimum_quote_increment),
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            rq_match += 1
        else:
            rq_mismatch += 1

    failures: list[str] = []
    if metadata_missing:
        failures.append("quote_metadata_missing")
    if conflicting:
        failures.append("quote_metadata_conflicting")
    if rule_uncovered:
        failures.append("quote_rule_uncovered")
    if finer:
        failures.append("finer_tick_conflict")
    if coarser:
        failures.append("coarser_tick_suspicion")
    if exemption_unresolved:
        failures.append("exemption_unresolved")
    if post_alignment:
        failures.append("post_round_tick_alignment_failure")
    if rq_mismatch:
        failures.append("rqdata_tick_size_mismatch")
    if rq_invalid:
        failures.append("rqdata_invalid_tick_size")
    if rq_unavailable:
        failures.append("rqdata_unavailable")
    if (
        covered + metadata_missing + conflicting
        != len(canonical_expected_codes)
    ):
        failures.append("metadata_reconciliation_mismatch")
    if rule_hits + rule_uncovered != len(canonical_expected_codes):
        failures.append("rule_coverage_reconciliation_mismatch")
    if (
        rq_match + rq_mismatch + rq_invalid + rq_unavailable
        != len(canonical_expected_codes)
    ):
        failures.append("rqdata_reconciliation_mismatch")

    return DailyQuoteTickValidation(
        target_date=target,
        expected_stock_count=len(canonical_expected_codes),
        target_daily_bar_observed_count=len(observed_target_codes),
        target_daily_bar_missing_count=len(missing_target_codes),
        target_daily_bar_missing_reason_counts=missing_reason_counts,
        target_daily_bar_missing_unresolved_count=len(
            unresolved_target_bar_missing
        ),
        metadata_covered_count=covered,
        metadata_missing_count=metadata_missing,
        metadata_conflicting_count=conflicting,
        rule_hit_count=rule_hits,
        rule_uncovered_count=rule_uncovered,
        finer_tick_conflict_count=finer,
        coarser_tick_suspicion_count=coarser,
        thin_evidence_count=thin,
        exemption_counts=exemption_counts,
        exemption_unresolved_count=exemption_unresolved,
        round_half_up_applied_count=round_applied,
        round_half_up_corrected_count=round_corrected,
        pre_round_scaled_fractional_count=pre_fractional,
        post_round_tick_alignment_failure_count=post_alignment,
        rqdata_match_count=rq_match,
        rqdata_mismatch_count=rq_mismatch,
        rqdata_invalid_tick_size_count=rq_invalid,
        rqdata_unavailable_count=rq_unavailable,
        rule_source_sha256=tuple(sorted(rule_hashes)),
        rule_clauses=tuple(sorted(rule_clauses)),
        failures=tuple(dict.fromkeys(failures)),
    )
