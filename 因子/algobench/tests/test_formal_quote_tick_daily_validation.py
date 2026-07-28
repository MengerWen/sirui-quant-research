from __future__ import annotations

import pandas as pd
import numpy as np
import pytest

from algobench.formal_price_units import (
    QuoteTickContractError,
    resolve_quote_tick_metadata,
)
from algobench.formal_quote_tick_daily_validation import (
    validate_daily_quote_ticks,
)


PRICE_COLUMNS = (
    "prev_close",
    "open",
    "high",
    "low",
    "close",
    "limit_up",
    "limit_down",
)


def _bars(
    *,
    dates: tuple[str, ...] = ("2026-03-25",),
    code: str = "000001",
    values: tuple[float, ...] | None = None,
) -> pd.DataFrame:
    prices = values or (10.00, 10.01, 10.02, 9.99, 10.00, 11.00, 9.00)
    return pd.DataFrame(
        [
            {"date": date, "code": code, **dict(zip(PRICE_COLUMNS, prices))}
            for date in dates
        ]
    )


def _metadata(bars: pd.DataFrame):
    return [
        resolve_quote_tick_metadata(date=row.date, code=row.code)
        for row in bars[["date", "code"]].drop_duplicates().itertuples(index=False)
    ]


def test_daily_validation_passes_aligned_prices_with_rqdata_match() -> None:
    bars = _bars()
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert result.status == "passed"
    assert result.rule_hit_count == 1
    assert result.finer_tick_conflict_count == 0
    assert result.coarser_tick_suspicion_count == 0
    assert result.thin_evidence_count == 1
    assert result.rqdata_match_count == 1


def test_double_rounding_correction_is_audited_not_truncated() -> None:
    bars = _bars(
        values=(
            np.nextafter(99.99, 0.0),
            100.00,
            100.01,
            99.98,
            99.99,
            109.99,
            89.99,
        )
    )
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert result.status == "passed"
    assert result.round_half_up_corrected_count >= 1
    assert result.post_round_tick_alignment_failure_count == 0


def test_finer_tick_conflict_fails_closed() -> None:
    bars = _bars(
        values=(10.001, 10.01, 10.02, 9.99, 10.00, 11.00, 9.00)
    )
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert result.status == "failed"
    assert result.finer_tick_conflict_count == 1
    with pytest.raises(
        QuoteTickContractError, match="daily_quote_tick_validation_failed"
    ):
        result.require_passed()


def test_single_stock_day_on_200_grid_is_only_thin_evidence() -> None:
    bars = _bars(
        values=(10.00, 10.02, 10.04, 9.98, 10.00, 11.00, 9.00)
    )
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert result.status == "passed"
    assert result.thin_evidence_count == 1
    assert result.coarser_tick_suspicion_count == 0


def test_sufficient_multiday_coarser_grid_fails_closed() -> None:
    dates = ("2026-03-23", "2026-03-24", "2026-03-25")
    rows = []
    for day_index, day in enumerate(dates):
        base = 10.0 + day_index * 0.2
        values = tuple(base + offset for offset in (0, 0.02, 0.04, 0.06, 0.08, 1, -1))
        rows.append({"date": day, "code": "000001", **dict(zip(PRICE_COLUMNS, values))})
    bars = pd.DataFrame(rows)
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert result.status == "failed"
    assert result.coarser_tick_suspicion_count == 1


def test_zero_limit_requires_explicit_rule_3315_exemption() -> None:
    bars = _bars(
        values=(10.00, 10.01, 10.02, 9.99, 10.00, 0.0, 0.0)
    )
    unresolved = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    assert unresolved.status == "failed"
    assert unresolved.exemption_unresolved_count == 1
    resolved = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
        exemption_reasons={
            ("2026-03-25", "000001"): "ipo_first_five_days"
        },
    )
    assert resolved.status == "passed"
    assert resolved.exemption_counts["ipo_first_five_days"] == 1


@pytest.mark.parametrize(
    ("tick", "failure"),
    [
        (-1, "rqdata_invalid_tick_size"),
        (0.001, "rqdata_tick_size_mismatch"),
    ],
)
def test_rqdata_invalid_or_mismatch_fails_closed(
    tick: float,
    failure: str,
) -> None:
    bars = _bars()
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date="2026-03-25",
        rqdata_tick_sizes={"000001": tick},
    )
    assert result.status == "failed"
    assert failure in result.failures


def test_sql_contract_requires_all_daily_price_columns() -> None:
    bars = _bars().drop(columns=["prev_close", "limit_up", "limit_down"])
    with pytest.raises(QuoteTickContractError, match="daily_bar_schema_missing"):
        validate_daily_quote_ticks(
            bars,
            [],
            target_date="2026-03-25",
            rqdata_tick_sizes={},
        )
