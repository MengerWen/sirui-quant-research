from __future__ import annotations

from dataclasses import replace
import math

import numpy as np
import pytest

from algobench.formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QuoteTickContractError,
    QuoteTickMetadata,
    decimal_round_half_up_to_raw,
    raw_gap_to_ticks,
    raw_gaps_to_ticks,
    reconcile_tick_distances,
    resolve_quote_tick_metadata,
)


def _metadata() -> QuoteTickMetadata:
    return resolve_quote_tick_metadata(
        date="2026-03-25",
        code="000001",
    )


def test_raw_gap_is_normalized_to_true_quote_ticks() -> None:
    assert raw_gap_to_ticks(100100 - 100000, 100) == 1.0
    assert raw_gap_to_ticks(100000 - 100000, 100) == 0.0
    assert raw_gap_to_ticks(100000 - 100100, 100, absolute=False) == -1.0
    assert raw_gaps_to_ticks(
        np.array([0, 100, -200], dtype=np.int64),
        100,
        absolute=False,
    ).tolist() == [0.0, 1.0, -2.0]


@pytest.mark.parametrize(
    ("gap", "units", "reason"),
    [
        (1, 100, "non_integral_tick_distance"),
        (100, 0, "invalid_quote_metadata"),
        (100, -1, "invalid_quote_metadata"),
        (100, math.nan, "invalid_quote_metadata"),
        (100, math.inf, "invalid_quote_metadata"),
        (math.nan, 100, "invalid_raw_gap"),
    ],
)
def test_tick_conversion_fails_closed(
    gap: object,
    units: object,
    reason: str,
) -> None:
    with pytest.raises(QuoteTickContractError) as raised:
        raw_gap_to_ticks(gap, units)
    assert raised.value.reason_code == reason


def test_scalar_vector_reconciliation_is_exact() -> None:
    raw = [0, 100, 500]
    scalar = [raw_gap_to_ticks(value, 100) for value in raw]
    vector = raw_gaps_to_ticks(np.asarray(raw, dtype=np.int64), 100)
    reconcile_tick_distances(scalar, vector)
    with pytest.raises(QuoteTickContractError, match="scalar_vector_tick_mismatch"):
        reconcile_tick_distances(scalar, [0, 1, 4])


def test_decimal_reference_prices_use_round_half_up() -> None:
    assert decimal_round_half_up_to_raw(99.98999999999999, 10000) == 999900
    assert decimal_round_half_up_to_raw("1.23445", 10000) == 12345
    assert decimal_round_half_up_to_raw("1.23455", 10000) == 12346
    assert decimal_round_half_up_to_raw("0.00005", 10000) == 1


def test_metadata_contract_rejects_missing_invalid_and_conflicting_values() -> None:
    metadata = _metadata()
    assert metadata.raw_units_per_tick == 100
    assert metadata.price_unit_semantics == PRICE_UNIT_SEMANTICS
    with pytest.raises(
        QuoteTickContractError, match="raw_units_per_tick_mismatch"
    ):
        replace(metadata, raw_units_per_tick=10)
    with pytest.raises(QuoteTickContractError, match="invalid_quote_rule_hash"):
        replace(metadata, source_sha256="pending")
    with pytest.raises(
        QuoteTickContractError, match="price_unit_semantics_mismatch"
    ):
        replace(metadata, price_unit_semantics="raw_price_difference_v0")
