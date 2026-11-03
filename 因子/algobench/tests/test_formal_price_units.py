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


@pytest.mark.parametrize('code',['600000','688001'])
def test_sse_quote_rule_covers_the_2026_effective_date_and_incremental_period(code):
    old=resolve_quote_tick_metadata(date='2026-07-05',code=code,exchange='XSHG')
    assert old.source_version=='2023-02-17' and old.effective_end=='2026-07-05'
    for day in ('2026-07-06','2026-11-02'):
        current=resolve_quote_tick_metadata(date=day,code=code,exchange='XSHG')
        assert current.raw_units_per_tick==old.raw_units_per_tick==100
        assert current.source_version=='2026-04-24'
        assert current.source_sha256=='fc922c433438b2636cb631eab25cca405209712acbb6aaded768c45456ff8888'


def test_quote_rule_cache_revalidates_complete_content_and_missing_files(tmp_path):
    import os
    import yaml
    from dataclasses import FrozenInstanceError
    from algobench.formal_price_units import DEFAULT_RULE_CATALOG, load_quote_tick_rules
    document = yaml.safe_load(DEFAULT_RULE_CATALOG.read_text(encoding="utf-8"))
    path = tmp_path / "rules.yaml"
    def write():
        path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    write()
    original = load_quote_tick_rules(path)
    assert load_quote_tick_rules(path) is original
    with pytest.raises(FrozenInstanceError):
        original[0].source_title = "changed"
    document["rules"][0]["source_title"] = "source-a"
    write()
    first = load_quote_tick_rules(path)
    stat = path.stat()
    document["rules"][0]["source_title"] = "source-b"
    write()
    assert path.stat().st_size == stat.st_size
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    second = load_quote_tick_rules(path)
    assert second[0].source_title == "source-b" and first[0].identity_hash != second[0].identity_hash
    document["schema_version"] = "invalid"
    write()
    with pytest.raises(QuoteTickContractError, match="schema"):
        load_quote_tick_rules(path)
    path.unlink()
    with pytest.raises(QuoteTickContractError, match="not found"):
        load_quote_tick_rules(path)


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
