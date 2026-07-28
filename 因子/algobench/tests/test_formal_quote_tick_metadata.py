from __future__ import annotations

from dataclasses import replace

import pytest

from algobench.formal_price_units import (
    QuoteTickContractError,
    load_quote_tick_rules,
    resolve_quote_tick_metadata,
    validate_quote_metadata_identities,
)


def test_study_dates_resolve_2023_rule_and_2026_revision_starts_july_6() -> None:
    june = resolve_quote_tick_metadata(date="2026-06-30", code="000001")
    july = resolve_quote_tick_metadata(date="2026-07-06", code="000001")
    assert june.source_version == "2023-02-17"
    assert june.effective_end == "2026-07-05"
    assert june.source_sha256 == (
        "7018114a6e11deb239c2a72e71e49defc"
        "6e8841b3e2c093b3bbf809282c67222"
    )
    assert july.source_version == "2026-04-24"
    assert july.source_sha256 == (
        "9b66f8b0db70f84a25ef1ccb4ee23510"
        "01724e408117552d75f6d8993483c586"
    )


def test_unknown_security_type_and_uncovered_date_fail_closed() -> None:
    with pytest.raises(QuoteTickContractError, match="quote_rule_uncovered"):
        resolve_quote_tick_metadata(
            date="2026-03-25",
            code="159001",
            security_type="ETF",
        )
    with pytest.raises(QuoteTickContractError, match="quote_rule_uncovered"):
        resolve_quote_tick_metadata(date="2023-04-09", code="000001")


def test_runtime_price_scale_must_match_rule() -> None:
    with pytest.raises(
        QuoteTickContractError, match="runtime_price_scale_mismatch"
    ):
        resolve_quote_tick_metadata(
            date="2026-03-25",
            code="000001",
            runtime_price_scale=1000,
        )


def test_conflicting_duplicate_date_code_metadata_fails_closed() -> None:
    first = resolve_quote_tick_metadata(date="2026-03-25", code="000001")
    conflicting = replace(first, source="conflicting source")
    with pytest.raises(
        QuoteTickContractError, match="conflicting_quote_metadata"
    ):
        validate_quote_metadata_identities([first, conflicting])


def test_rule_catalog_has_unique_non_overlapping_identities() -> None:
    rules = load_quote_tick_rules()
    assert len(rules) == 2
    assert {rule.expected_raw_units_per_tick for rule in rules} == {100}
    assert all(rule.document_sha256 != "pending" for rule in rules)
