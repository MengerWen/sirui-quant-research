from __future__ import annotations

import pytest

from algobench.formal_price_tick_telemetry import (
    PriceTickTelemetry,
    tick_distance_histogram,
)
from algobench.formal_price_units import QuoteTickContractError


def test_exact_tick_histogram_has_bounded_bins() -> None:
    assert tick_distance_histogram([0, 1, 2, 3, 4, 5, 6, 10, 11, 99]) == {
        "0": 1,
        "1": 1,
        "2": 1,
        "3": 1,
        "4": 1,
        "5": 1,
        "6-10": 2,
        "11+": 2,
    }


def test_telemetry_reconciles_checked_observable_and_histogram_rows() -> None:
    telemetry = PriceTickTelemetry()
    telemetry.consume_raw_gaps([0, 100, 200, 1100], raw_units_per_tick=100)
    telemetry.unobservable_rows += 2
    telemetry.checked_rows += 2
    payload = telemetry.as_payload(
        quote_metadata_hash="a" * 64,
        quote_rule_sha256="b" * 64,
        lane="ordinary",
    )
    assert payload["checked_rows"] == 6
    assert sum(payload["normalized_tick_distance_histogram"].values()) == 4
    assert payload["normalized_tick_distance_histogram"]["1"] == 1
    assert payload["normalized_tick_distance_histogram"]["11+"] == 1
    assert payload["raw_price_distance_histogram"]["100"] == 1
    assert payload["raw_price_distance_histogram"]["1100+"] == 1


def test_telemetry_fails_on_alignment_or_scalar_vector_mismatch() -> None:
    telemetry = PriceTickTelemetry()
    with pytest.raises(
        QuoteTickContractError, match="non_integral_tick_distance"
    ):
        telemetry.consume_raw_gaps([50], raw_units_per_tick=100)
    telemetry = PriceTickTelemetry(
        checked_rows=1,
        observable_rows=1,
        scalar_vector_mismatch_count=1,
    )
    telemetry.tick_histogram["0"] = 1
    with pytest.raises(
        QuoteTickContractError, match="scalar_vector_tick_mismatch"
    ):
        telemetry.as_payload(
            quote_metadata_hash="a" * 64,
            quote_rule_sha256="b" * 64,
            lane="ordinary",
        )
