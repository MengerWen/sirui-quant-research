"""Authoritative, date-aware conversion between raw L2 prices and quote ticks.

The L2 order price is an integer in ``price_scale`` units.  Formal candidate
gates and scorers operate in exchange quote ticks, never directly in those raw
units.  This module is the sole conversion boundary for that contract.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
from datetime import date as Date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import numpy as np
import yaml


PRICE_UNIT_SEMANTICS = "normalized_quote_tick_v1"
QUOTE_METADATA_SCHEMA_VERSION = "formal_quote_tick_metadata_v1"
QUOTE_RULE_CATALOG_SCHEMA_VERSION = "formal_quote_tick_rule_catalog_v1"
DEFAULT_RULE_CATALOG = (
    Path(__file__).resolve().parents[2] / "configs" / "szse_quote_tick_rules_v1.yaml"
)
SSE_RULE_CATALOG = DEFAULT_RULE_CATALOG.with_name('sse_quote_tick_rules_v1.yaml')
_HEX = frozenset("0123456789abcdef")


class QuoteTickContractError(ValueError):
    """Fail-closed quote-unit error with a stable machine-readable reason."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = str(reason_code)
        super().__init__(f"{self.reason_code}: {message}")


@dataclass(frozen=True)
class QuoteTickMetadata:
    date: str
    code: str
    exchange: str
    security_type: str
    price_scale: int
    minimum_quote_increment: str
    raw_units_per_tick: int
    source: str
    source_version: str
    source_url: str
    source_sha256: str
    rule_clause: str
    effective_start: str
    effective_end: str | None
    schema_version: str = QUOTE_METADATA_SCHEMA_VERSION
    price_unit_semantics: str = PRICE_UNIT_SEMANTICS

    def __post_init__(self) -> None:
        day = _iso_date(self.date, "date")
        code = str(self.code).strip().upper()
        if "." in code:
            code = code.split(".", 1)[0]
        if not code:
            raise QuoteTickContractError("missing_code", "code is required")
        exchange = str(self.exchange).strip().upper()
        security_type = str(self.security_type).strip()
        if not exchange or not security_type:
            raise QuoteTickContractError(
                "missing_quote_metadata",
                "exchange and security_type are required",
            )
        scale = _positive_integer(self.price_scale, "price_scale")
        raw_units = _positive_integer(
            self.raw_units_per_tick, "raw_units_per_tick"
        )
        increment = _positive_decimal(
            self.minimum_quote_increment,
            "minimum_quote_increment",
        )
        derived = increment * Decimal(scale)
        if derived != derived.to_integral_value():
            raise QuoteTickContractError(
                "non_integral_raw_units_per_tick",
                "minimum_quote_increment × price_scale is not an integer",
            )
        if int(derived) != raw_units:
            raise QuoteTickContractError(
                "raw_units_per_tick_mismatch",
                f"derived={int(derived)} declared={raw_units}",
            )
        digest = str(self.source_sha256).strip().lower()
        if len(digest) != 64 or any(character not in _HEX for character in digest):
            raise QuoteTickContractError(
                "invalid_quote_rule_hash", "source_sha256 must be SHA-256"
            )
        if self.schema_version != QUOTE_METADATA_SCHEMA_VERSION:
            raise QuoteTickContractError(
                "quote_metadata_schema_mismatch",
                f"expected {QUOTE_METADATA_SCHEMA_VERSION}",
            )
        if self.price_unit_semantics != PRICE_UNIT_SEMANTICS:
            raise QuoteTickContractError(
                "price_unit_semantics_mismatch",
                f"expected {PRICE_UNIT_SEMANTICS}",
            )
        object.__setattr__(self, "date", day)
        object.__setattr__(self, "code", code.zfill(6))
        object.__setattr__(self, "exchange", exchange)
        object.__setattr__(self, "security_type", security_type)
        object.__setattr__(self, "price_scale", scale)
        object.__setattr__(
            self, "minimum_quote_increment", format(increment, "f")
        )
        object.__setattr__(self, "raw_units_per_tick", raw_units)
        object.__setattr__(self, "source_sha256", digest)
        object.__setattr__(
            self, "effective_start", _iso_date(self.effective_start, "effective_start")
        )
        if self.effective_end is not None:
            object.__setattr__(
                self, "effective_end", _iso_date(self.effective_end, "effective_end")
            )

    @property
    def metadata_hash(self) -> str:
        return _mapping_hash(asdict(self))

    def as_payload(self) -> dict[str, object]:
        payload = asdict(self)
        payload["metadata_hash"] = self.metadata_hash
        return payload


@dataclass(frozen=True)
class QuoteTickRule:
    exchange: str
    security_type: str
    effective_start: str
    effective_end: str | None
    minimum_quote_increment: str
    price_scale: int
    expected_raw_units_per_tick: int
    source_title: str
    source_notice_date: str
    source_url: str
    document_bytes: int
    document_sha256: str
    rule_clause: str
    document_pages: int | None = None
    source_notice_id: str = ""
    archive_url: str | None = None
    archive_capture_timestamp: str | None = None
    archive_wayback_digest: str | None = None
    currency: str = "CNY"
    related_clauses: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "QuoteTickRule":
        required = {
            "exchange",
            "security_type",
            "effective_start",
            "minimum_quote_increment",
            "price_scale",
            "expected_raw_units_per_tick",
            "source_title",
            "source_notice_date",
            "source_url",
            "document_bytes",
            "document_sha256",
            "rule_clause",
        }
        missing = sorted(required.difference(value))
        if missing:
            raise QuoteTickContractError(
                "quote_rule_missing_fields", f"missing={missing}"
            )
        return cls(
            exchange=str(value["exchange"]).strip().upper(),
            security_type=str(value["security_type"]).strip(),
            effective_start=_iso_date(
                value["effective_start"], "effective_start"
            ),
            effective_end=(
                None
                if value.get("effective_end") in (None, "")
                else _iso_date(value["effective_end"], "effective_end")
            ),
            minimum_quote_increment=format(
                _positive_decimal(
                    value["minimum_quote_increment"],
                    "minimum_quote_increment",
                ),
                "f",
            ),
            price_scale=_positive_integer(value["price_scale"], "price_scale"),
            expected_raw_units_per_tick=_positive_integer(
                value["expected_raw_units_per_tick"],
                "expected_raw_units_per_tick",
            ),
            source_title=str(value["source_title"]).strip(),
            source_notice_date=_iso_date(
                value["source_notice_date"], "source_notice_date"
            ),
            source_url=str(value["source_url"]).strip(),
            document_bytes=_positive_integer(
                value["document_bytes"], "document_bytes"
            ),
            document_sha256=_sha256(
                value["document_sha256"], "document_sha256"
            ),
            rule_clause=str(value["rule_clause"]).strip(),
            document_pages=(
                None
                if value.get("document_pages") is None
                else _positive_integer(value["document_pages"], "document_pages")
            ),
            source_notice_id=str(value.get("source_notice_id", "")).strip(),
            archive_url=(
                None
                if value.get("archive_url") in (None, "")
                else str(value["archive_url"]).strip()
            ),
            archive_capture_timestamp=(
                None
                if value.get("archive_capture_timestamp") in (None, "")
                else str(value["archive_capture_timestamp"]).strip()
            ),
            archive_wayback_digest=(
                None
                if value.get("archive_wayback_digest") in (None, "")
                else str(value["archive_wayback_digest"]).strip()
            ),
            currency=str(value.get("currency", "CNY")).strip().upper(),
            related_clauses=tuple(
                str(item) for item in value.get("related_clauses", ())
            ),
        )

    def __post_init__(self) -> None:
        increment = _positive_decimal(
            self.minimum_quote_increment, "minimum_quote_increment"
        )
        derived = increment * Decimal(self.price_scale)
        if derived != derived.to_integral_value():
            raise QuoteTickContractError(
                "non_integral_raw_units_per_tick",
                "rule increment does not align with raw price scale",
            )
        if int(derived) != self.expected_raw_units_per_tick:
            raise QuoteTickContractError(
                "raw_units_per_tick_mismatch",
                "rule expected value does not match derived value",
            )
        if self.effective_end is not None and (
            Date.fromisoformat(self.effective_end)
            < Date.fromisoformat(self.effective_start)
        ):
            raise QuoteTickContractError(
                "invalid_quote_rule_interval", "effective_end precedes start"
            )
        if not self.source_title or not self.source_url or not self.rule_clause:
            raise QuoteTickContractError(
                "quote_rule_missing_provenance",
                "title, URL, and rule clause are required",
            )

    @property
    def identity_hash(self) -> str:
        return _mapping_hash(asdict(self))

    def covers(self, day: str) -> bool:
        value = Date.fromisoformat(_iso_date(day, "date"))
        return (
            value >= Date.fromisoformat(self.effective_start)
            and (
                self.effective_end is None
                or value <= Date.fromisoformat(self.effective_end)
            )
        )


def load_quote_tick_rules(
    path: str | Path = DEFAULT_RULE_CATALOG,
) -> tuple[QuoteTickRule, ...]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise QuoteTickContractError(
            "missing_quote_rule_catalog", f"not found: {source}"
        )
    return _parse_quote_tick_rules(source.read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def _parse_quote_tick_rules(content: str) -> tuple[QuoteTickRule, ...]:
    # Content-keyed reuse retains full validation of each distinct document.
    document = yaml.safe_load(content)
    if not isinstance(document, Mapping):
        raise QuoteTickContractError(
            "invalid_quote_rule_catalog", "catalog must be a mapping"
        )
    if document.get("schema_version") != QUOTE_RULE_CATALOG_SCHEMA_VERSION:
        raise QuoteTickContractError(
            "quote_rule_catalog_schema_mismatch",
            f"expected {QUOTE_RULE_CATALOG_SCHEMA_VERSION}",
        )
    values = document.get("rules")
    if not isinstance(values, list) or not values:
        raise QuoteTickContractError(
            "invalid_quote_rule_catalog", "catalog rules must be non-empty"
        )
    rules = tuple(
        QuoteTickRule.from_mapping(value)
        for value in values
        if isinstance(value, Mapping)
    )
    if len(rules) != len(values):
        raise QuoteTickContractError(
            "invalid_quote_rule_catalog", "every rule must be a mapping"
        )
    identities: set[tuple[str, str, str, str | None]] = set()
    for rule in rules:
        identity = (
            rule.exchange,
            rule.security_type,
            rule.effective_start,
            rule.effective_end,
        )
        if identity in identities:
            raise QuoteTickContractError(
                "duplicate_quote_rule", f"duplicate identity={identity}"
            )
        identities.add(identity)
    for left_index, left in enumerate(rules):
        for right in rules[left_index + 1 :]:
            if (
                left.exchange == right.exchange
                and left.security_type == right.security_type
                and _intervals_overlap(left, right)
            ):
                raise QuoteTickContractError(
                    "conflicting_quote_rules",
                    f"overlap between {left.identity_hash} and {right.identity_hash}",
                )
    return rules


def resolve_quote_tick_metadata(
    *,
    date: object,
    code: object,
    exchange: object = "XSHE",
    security_type: object = "A股",
    runtime_price_scale: object = 10000,
    catalog_path: str | Path = DEFAULT_RULE_CATALOG,
    rules: Sequence[QuoteTickRule] | None = None,
) -> QuoteTickMetadata:
    day = _iso_date(date, "date")
    resolved_exchange = str(exchange).strip().upper()
    if resolved_exchange == 'XSHG' and Path(catalog_path) == DEFAULT_RULE_CATALOG:
        catalog_path = SSE_RULE_CATALOG
    resolved_type = str(security_type).strip()
    if not resolved_exchange or not resolved_type:
        raise QuoteTickContractError(
            "missing_quote_metadata", "exchange/security_type are required"
        )
    candidates = [
        rule
        for rule in (tuple(rules) if rules is not None else load_quote_tick_rules(catalog_path))
        if rule.exchange == resolved_exchange
        and rule.security_type == resolved_type
        and rule.covers(day)
    ]
    if not candidates:
        raise QuoteTickContractError(
            "quote_rule_uncovered",
            f"no rule for {(resolved_exchange, resolved_type, day)}",
        )
    if len(candidates) != 1:
        raise QuoteTickContractError(
            "conflicting_quote_rules",
            f"multiple rules for {(resolved_exchange, resolved_type, day)}",
        )
    rule = candidates[0]
    scale = _positive_integer(runtime_price_scale, "runtime_price_scale")
    increment = _positive_decimal(
        rule.minimum_quote_increment, "minimum_quote_increment"
    )
    derived = increment * Decimal(scale)
    if derived != derived.to_integral_value():
        raise QuoteTickContractError(
            "non_integral_raw_units_per_tick",
            "runtime scale cannot represent the quote increment exactly",
        )
    raw_units = int(derived)
    if scale != rule.price_scale or raw_units != rule.expected_raw_units_per_tick:
        raise QuoteTickContractError(
            "runtime_price_scale_mismatch",
            "runtime price scale disagrees with the applicable rule",
        )
    return QuoteTickMetadata(
        date=day,
        code=str(code),
        exchange=resolved_exchange,
        security_type=resolved_type,
        price_scale=scale,
        minimum_quote_increment=rule.minimum_quote_increment,
        raw_units_per_tick=raw_units,
        source=rule.source_title,
        source_version=rule.source_notice_date,
        source_url=rule.source_url,
        source_sha256=rule.document_sha256,
        rule_clause=rule.rule_clause,
        effective_start=rule.effective_start,
        effective_end=rule.effective_end,
    )


def validate_quote_metadata_identities(
    values: Iterable[QuoteTickMetadata],
) -> dict[tuple[str, str], QuoteTickMetadata]:
    result: dict[tuple[str, str], QuoteTickMetadata] = {}
    for value in values:
        if not isinstance(value, QuoteTickMetadata):
            raise QuoteTickContractError(
                "invalid_quote_metadata", "expected QuoteTickMetadata"
            )
        key = (value.date, value.code)
        previous = result.get(key)
        if previous is not None and previous.metadata_hash != value.metadata_hash:
            raise QuoteTickContractError(
                "conflicting_quote_metadata", f"conflict for {key}"
            )
        result[key] = value
    return result


def raw_gap_to_ticks(
    raw_gap: object,
    raw_units_per_tick: object,
    *,
    absolute: bool = True,
) -> float:
    units = _positive_integer(raw_units_per_tick, "raw_units_per_tick")
    gap = _exact_integer(raw_gap, "raw_gap")
    if gap % units:
        raise QuoteTickContractError(
            "non_integral_tick_distance",
            f"raw_gap={gap} is not divisible by raw_units_per_tick={units}",
        )
    value = gap / units
    return float(abs(value) if absolute else value)


def raw_gaps_to_ticks(
    raw_gaps: object,
    raw_units_per_tick: object,
    *,
    absolute: bool = True,
) -> np.ndarray:
    units = _positive_integer(raw_units_per_tick, "raw_units_per_tick")
    values = np.asarray(raw_gaps)
    if values.dtype.kind not in "iu":
        try:
            numeric = values.astype(np.float64, copy=False)
        except (TypeError, ValueError) as exc:
            raise QuoteTickContractError(
                "invalid_raw_gap", "raw gaps must be finite integers"
            ) from exc
        if np.any(~np.isfinite(numeric)) or np.any(numeric != np.rint(numeric)):
            raise QuoteTickContractError(
                "invalid_raw_gap", "raw gaps must be finite integers"
            )
        integers = np.rint(numeric).astype(np.int64)
    else:
        integers = values.astype(np.int64, copy=False)
    if np.any(np.remainder(integers, units) != 0):
        raise QuoteTickContractError(
            "non_integral_tick_distance",
            "one or more raw gaps are not aligned to quote ticks",
        )
    result = integers.astype(np.float64) / float(units)
    return np.abs(result) if absolute else result


def raw_prices_to_ticks(
    raw_prices: object,
    raw_units_per_tick: object,
) -> np.ndarray:
    return raw_gaps_to_ticks(
        raw_prices,
        raw_units_per_tick,
        absolute=False,
    )


def decimal_round_half_up_to_raw(
    value: object,
    price_scale: object,
) -> int:
    scale = _positive_integer(price_scale, "price_scale")
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise QuoteTickContractError(
            "invalid_reference_price", f"cannot decode {value!r}"
        ) from exc
    if not decimal_value.is_finite() or decimal_value < 0:
        raise QuoteTickContractError(
            "invalid_reference_price", "reference price must be finite and non-negative"
        )
    return int(
        (decimal_value * Decimal(scale)).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
    )


def reconcile_tick_distances(
    scalar: Sequence[object],
    vectorized: object,
    *,
    atol: float = 0.0,
) -> None:
    left = np.asarray([float(value) for value in scalar], dtype=np.float64)
    right = np.asarray(vectorized, dtype=np.float64)
    if left.shape != right.shape or not np.allclose(
        left, right, rtol=0.0, atol=float(atol), equal_nan=True
    ):
        raise QuoteTickContractError(
            "scalar_vector_tick_mismatch",
            f"shape/value mismatch: scalar={left.shape} vector={right.shape}",
        )


def _intervals_overlap(left: QuoteTickRule, right: QuoteTickRule) -> bool:
    left_end = (
        Date.max if left.effective_end is None else Date.fromisoformat(left.effective_end)
    )
    right_end = (
        Date.max
        if right.effective_end is None
        else Date.fromisoformat(right.effective_end)
    )
    return (
        Date.fromisoformat(left.effective_start) <= right_end
        and Date.fromisoformat(right.effective_start) <= left_end
    )


def _mapping_hash(value: Mapping[str, object]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _iso_date(value: object, name: str) -> str:
    try:
        return Date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError) as exc:
        raise QuoteTickContractError(
            "invalid_quote_date", f"{name} must be YYYY-MM-DD"
        ) from exc


def _positive_decimal(value: object, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise QuoteTickContractError(
            "invalid_quote_metadata", f"{name} must be finite and positive"
        ) from exc
    if not result.is_finite() or result <= 0:
        raise QuoteTickContractError(
            "invalid_quote_metadata", f"{name} must be finite and positive"
        )
    return result


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise QuoteTickContractError(
            "invalid_quote_metadata", f"{name} must be a positive integer"
        )
    try:
        numeric = float(value)
        result = int(numeric)
    except (TypeError, ValueError, OverflowError) as exc:
        raise QuoteTickContractError(
            "invalid_quote_metadata", f"{name} must be a positive integer"
        ) from exc
    if not math.isfinite(numeric) or numeric != result or result <= 0:
        raise QuoteTickContractError(
            "invalid_quote_metadata", f"{name} must be a positive integer"
        )
    return result


def _exact_integer(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise QuoteTickContractError(
            "invalid_raw_gap", f"{name} must be a finite integer"
        )
    try:
        numeric = float(value)
        result = int(numeric)
    except (TypeError, ValueError, OverflowError) as exc:
        raise QuoteTickContractError(
            "invalid_raw_gap", f"{name} must be a finite integer"
        ) from exc
    if not math.isfinite(numeric) or numeric != result:
        raise QuoteTickContractError(
            "invalid_raw_gap", f"{name} must be a finite integer"
        )
    return result


def _sha256(value: object, name: str) -> str:
    digest = str(value).strip().lower()
    if len(digest) != 64 or any(character not in _HEX for character in digest):
        raise QuoteTickContractError(
            "invalid_quote_rule_hash", f"{name} must be SHA-256"
        )
    return digest
