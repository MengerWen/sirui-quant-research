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
from algobench.formal_quote_tick_evidence import (
    RQDataTickSizeEvidence,
    build_formal_quote_tick_daily_validations,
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


def test_formal_daily_evidence_binds_doris_rule_and_rqdata_provenance() -> None:
    universe = pd.DataFrame(
        [
            {
                "date": "2026-03-25",
                "code": "000001",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
            }
        ]
    )
    bars = _bars().rename(columns={"code": "order_book_id"})
    observed_sql: list[str] = []

    def query(sql: str) -> pd.DataFrame:
        observed_sql.append(sql)
        return bars

    def rqdata(codes):
        assert tuple(codes) == ("000001",)
        return RQDataTickSizeEvidence(
            tick_sizes={"000001": 0.01},
            version="3.5.3.1",
            basic_path="/runtime/rqdatac/services/basic.py",
            basic_sha256=(
                "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
            ),
            license_source="server_secure_runtime",
            credential_present=True,
        )

    payload = build_formal_quote_tick_daily_validations(
        universe,
        ("2026-03-25",),
        query_runner=query,
        rqdata_loader=rqdata,
    )["2026-03-25"]

    assert len(observed_sql) == 1
    assert "prev_close" in observed_sql[0]
    assert "limit_up" in observed_sql[0]
    assert "limit_down" in observed_sql[0]
    assert payload["status"] == "passed"
    assert payload["expected_stock_count"] == 1
    assert payload["metadata_covered_count"] == 1
    assert payload["rule_hit_count"] == 1
    assert payload["rqdata_match_count"] == 1
    assert payload["rqdatac_version"] == "3.5.3.1"
    assert payload["rqdatac_basic_sha256"].startswith("e4d7ecc")
    assert payload["rqdata_license_source"] == "server_secure_runtime"
    assert payload["credential_present"] is True
    assert payload["source_evidence"]["daily_bar_source"] == "DorisL1.daily_bar"
    assert len(payload["validation_hash"]) == 64


def test_formal_daily_evidence_rejects_missing_target_bar() -> None:
    universe = pd.DataFrame(
        [
            {
                "date": "2026-03-25",
                "code": "000001",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
            }
        ]
    )
    bars = _bars(dates=("2026-03-24",)).rename(
        columns={"code": "order_book_id"}
    )
    rqdata = lambda _codes: RQDataTickSizeEvidence(
        tick_sizes={"000001": 0.01},
        version="3.5.3.1",
        basic_path="/runtime/basic.py",
        basic_sha256=(
            "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
        ),
        license_source="server_secure_runtime",
        credential_present=False,
    )

    with pytest.raises(
        QuoteTickContractError,
        match="target_daily_bar_universe_mismatch",
    ):
        build_formal_quote_tick_daily_validations(
            universe,
            ("2026-03-25",),
            query_runner=lambda _sql: bars,
            rqdata_loader=rqdata,
        )


def test_formal_daily_evidence_audits_delisting_date_bar_absence() -> None:
    universe = pd.DataFrame(
        [
            {
                "date": "2026-03-25",
                "code": "000001",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
                "de_listed_date": "",
            },
            {
                "date": "2026-03-25",
                "code": "000002",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
                "de_listed_date": "2026-03-25",
            },
        ]
    )
    bars = pd.concat(
        [
            _bars(code="000001"),
            _bars(dates=("2026-03-24",), code="000002"),
        ],
        ignore_index=True,
    ).rename(columns={"code": "order_book_id"})

    def rqdata(_codes):
        return RQDataTickSizeEvidence(
            tick_sizes={"000001": 0.01, "000002": 0.01},
            version="3.5.3.1",
            basic_path="/runtime/basic.py",
            basic_sha256=(
                "e4d7ecc7186fc7d16ce86e4365d1a9cb"
                "5fad854426bc893ba566f4e2a7cc3372"
            ),
            license_source="server_secure_runtime",
            credential_present=False,
        )

    payload = build_formal_quote_tick_daily_validations(
        universe,
        ("2026-03-25",),
        query_runner=lambda _sql: bars,
        rqdata_loader=rqdata,
    )["2026-03-25"]

    assert payload["status"] == "passed"
    assert payload["expected_stock_count"] == 2
    assert payload["target_daily_bar_observed_count"] == 1
    assert payload["target_daily_bar_missing_count"] == 1
    assert payload["target_daily_bar_missing_reason_counts"] == {
        "delisted_on_target_date": 1
    }
    assert payload["target_daily_bar_missing_unresolved_count"] == 0
    assert payload["metadata_covered_count"] == 2
    assert payload["rule_hit_count"] == 2
    assert payload["rqdata_match_count"] == 2
    assert payload["source_evidence"][
        "target_daily_bar_absence_reasons"
    ] == {"000002": "delisted_on_target_date"}
