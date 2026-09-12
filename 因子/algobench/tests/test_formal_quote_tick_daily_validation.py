from __future__ import annotations

import json
from pathlib import Path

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
    HISTORY_TRADING_DAYS,
    RQDataTickSizeEvidence,
    _build_bounded_history_index,
    _select_bounded_history_bars,
    build_formal_quote_tick_daily_validations,
    load_rule_3315_exemption_catalog,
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
            {
                "date": date,
                "code": code,
                **dict(zip(PRICE_COLUMNS, prices)),
                "volume": 1_000,
                "total_turnover": 10_000.0,
                "num_trades": 100,
            }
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


def test_bounded_interval_history_is_exactly_equivalent_to_exhaustive_scan() -> None:
    dates = tuple(
        day.date().isoformat()
        for day in pd.bdate_range("2026-01-05", periods=36)
    )
    frames = []
    for code, offset in (("000001", 0.0), ("000002", 2.0)):
        rows = []
        for index, day in enumerate(dates):
            base = 10.0 + offset + index * 0.01
            values = (
                base,
                base + 0.01,
                base + 0.03,
                base - 0.02,
                base + 0.02,
                base + 1.0,
                base - 1.0,
            )
            if code == "000002" and index == 9:
                values = (*values[:5], 0.0, 0.0)
            rows.append(
                {
                    "date": day,
                    "code": code,
                    **dict(zip(PRICE_COLUMNS, values)),
                    "volume": 1_000,
                    "total_turnover": 10_000.0,
                    "num_trades": 100,
                }
            )
        frames.append(pd.DataFrame(rows))
    bars = (
        pd.concat(frames, ignore_index=True)
        .sort_values(["code", "date"], kind="stable")
        .reset_index(drop=True)
    )
    metadata = {
        (quote.date, quote.code): quote for quote in _metadata(bars)
    }
    exemptions = {
        (dates[9], "000002"): "ipo_first_five_days",
    }
    eligible, target_rows = _build_bounded_history_index(
        bars,
        metadata=metadata,
        exemption_reasons=exemptions,
    )
    target = dates[-1]
    codes = ("000001", "000002")
    bounded = _select_bounded_history_bars(
        bars,
        target_date=target,
        expected_codes=codes,
        eligible_by_code=eligible,
        target_rows=target_rows,
    )

    exhaustive_result = validate_daily_quote_ticks(
        bars,
        metadata,
        target_date=target,
        rqdata_tick_sizes={code: 0.01 for code in codes},
        exemption_reasons=exemptions,
        expected_codes=codes,
    )
    bounded_result = validate_daily_quote_ticks(
        bounded,
        metadata,
        target_date=target,
        rqdata_tick_sizes={code: 0.01 for code in codes},
        exemption_reasons=exemptions,
        expected_codes=codes,
    )

    assert bounded_result.as_payload() == exhaustive_result.as_payload()
    assert len(bounded) <= len(codes) * HISTORY_TRADING_DAYS
    assert len(bounded) < len(bars)


def test_zero_activity_placeholder_bars_do_not_supply_grid_evidence() -> None:
    dates = tuple(
        day.date().isoformat()
        for day in pd.bdate_range("2025-08-01", periods=40)
    )
    rows = []
    for index, day in enumerate(dates):
        if index < 25:
            base = 0.31 + index * 0.01
            values = (
                base,
                base + 0.01,
                base + 0.03,
                base - 0.02,
                base + 0.02,
                base + 0.05,
                base - 0.05,
            )
            activity = (1_000, 10_000.0, 100)
        else:
            values = (0.56, 0.56, 0.56, 0.56, 0.56, 0.58, 0.54)
            activity = (0, 0.0, 0)
        rows.append(
            {
                "date": day,
                "code": "000001",
                **dict(zip(PRICE_COLUMNS, values)),
                **dict(
                    zip(
                        ("volume", "total_turnover", "num_trades"),
                        activity,
                    )
                ),
            }
        )
    bars = pd.DataFrame(rows)

    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date=dates[-1],
        rqdata_tick_sizes={"000001": 0.01},
    )

    assert result.status == "passed"
    assert result.coarser_tick_suspicion_count == 0
    assert result.thin_evidence_count == 0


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


def test_formal_daily_evidence_accepts_proven_no_event_stock_day() -> None:
    universe = pd.DataFrame(
        [
            {
                "date": "2026-07-17",
                "code": "000001",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
                "daily_bar_absence_reason": "",
            },
            {
                "date": "2026-07-17",
                "code": "002898",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "2017-01-06",
                "daily_bar_absence_reason": "suspended_no_l1_events",
            },
        ]
    )
    bars = pd.concat(
        [
            _bars(dates=("2026-07-17",), code="000001"),
            _bars(dates=("2026-07-16",), code="002898"),
        ],
        ignore_index=True,
    ).rename(columns={"code": "order_book_id"})

    def rqdata(_codes):
        return RQDataTickSizeEvidence(
            tick_sizes={"000001": 0.01, "002898": 0.01},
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
        ("2026-07-17",),
        query_runner=lambda _sql: bars,
        rqdata_loader=rqdata,
    )["2026-07-17"]

    assert payload["status"] == "passed"
    assert payload["expected_stock_count"] == 2
    assert payload["target_daily_bar_observed_count"] == 1
    assert payload["target_daily_bar_missing_count"] == 1
    assert payload["target_daily_bar_missing_reason_counts"] == {
        "suspended_no_l1_events": 1,
    }
    assert payload["source_evidence"][
        "target_daily_bar_absence_reasons"
    ] == {"002898": "suspended_no_l1_events"}


def test_formal_daily_evidence_rejects_absence_for_observed_bar() -> None:
    universe = pd.DataFrame(
        [
            {
                "date": "2026-07-17",
                "code": "002898",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "2017-01-06",
                "daily_bar_absence_reason": "suspended_no_l1_events",
            }
        ]
    )
    bars = _bars(dates=("2026-07-17",), code="002898").rename(
        columns={"code": "order_book_id"}
    )

    with pytest.raises(
        QuoteTickContractError,
        match="target_daily_bar_absence_reason_invalid",
    ):
        build_formal_quote_tick_daily_validations(
            universe,
            ("2026-07-17",),
            query_runner=lambda _sql: bars,
            rqdata_loader=lambda _codes: RQDataTickSizeEvidence(
                tick_sizes={"002898": 0.01},
                version="3.5.3.1",
                basic_path="/runtime/basic.py",
                basic_sha256=(
                    "e4d7ecc7186fc7d16ce86e4365d1a9cb"
                    "5fad854426bc893ba566f4e2a7cc3372"
                ),
                license_source="server_secure_runtime",
                credential_present=False,
            ),
        )


def test_rule_3315_catalog_binds_audited_delisting_first_days() -> None:
    catalog = load_rule_3315_exemption_catalog()

    assert catalog.reasons == {
        ("2024-03-26", "002089"): "delisting_consolidation_first_day",
        ("2024-06-06", "000996"): "delisting_consolidation_first_day",
        ("2024-06-06", "002087"): "delisting_consolidation_first_day",
        ("2024-06-14", "002433"): "delisting_consolidation_first_day",
        ("2024-06-27", "300282"): "delisting_consolidation_first_day",
        ("2024-07-01", "300742"): "delisting_consolidation_first_day",
        ("2024-07-08", "300799"): "delisting_consolidation_first_day",
        ("2025-04-28", "300630"): "delisting_consolidation_first_day",
        ("2025-06-06", "002750"): "delisting_consolidation_first_day",
        ("2025-06-13", "002336"): "delisting_consolidation_first_day",
        ("2025-06-20", "000584"): "delisting_consolidation_first_day",
        ("2025-06-25", "000622"): "delisting_consolidation_first_day",
        ("2025-06-30", "300208"): "delisting_consolidation_first_day",
        ("2025-09-15", "300280"): "delisting_consolidation_first_day",
        ("2025-12-30", "300379"): "delisting_consolidation_first_day",
        ("2026-03-20", "300391"): "delisting_consolidation_first_day",
        ("2026-03-31", "300344"): "delisting_consolidation_first_day",
        ("2026-06-18", "300029"): "delisting_consolidation_first_day",
        ("2026-06-23", "000004"): "delisting_consolidation_first_day",
        ("2026-06-23", "002808"): "delisting_consolidation_first_day",
        ("2026-06-26", "002898"): "delisting_consolidation_first_day",
    }
    assert len(catalog.source_sha256) == 64
    assert all(
        row["rule_clause"] == "3.3.15"
        and row["source_url"].startswith("https://")
        for row in catalog.evidence.values()
    )


def test_formal_daily_evidence_applies_source_bound_rule_3315_catalog(
    tmp_path,
) -> None:
    target = "2026-06-23"
    universe = pd.DataFrame(
        [
            {
                "date": target,
                "code": "000004",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1990-12-01",
            }
        ]
    )
    bars = _bars(
        dates=(target,),
        code="000004",
        values=(2.76, 0.27, 0.44, 0.26, 0.31, 0.0, 0.0),
    ).rename(columns={"code": "order_book_id"})
    catalog_path = tmp_path / "exemptions.yaml"
    catalog_path.write_text(
        """
schema_version: formal_quote_tick_exemption_catalog_v1
catalog_id: test
rule_clause: "3.3.15"
entries:
  - date: "2026-06-23"
    code: "000004"
    reason: delisting_consolidation_first_day
    source_title: test official termination notice
    source_notice_date: "2026-06-12"
    source_url: https://www.szse.cn/test
""".strip()
        + "\n",
        encoding="utf-8",
    )

    def rqdata(_codes):
        return RQDataTickSizeEvidence(
            tick_sizes={"000004": 0.01},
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
        (target,),
        query_runner=lambda _sql: bars,
        rqdata_loader=rqdata,
        exemption_catalog_path=catalog_path,
    )[target]

    assert payload["status"] == "passed"
    assert payload["exemption_counts"][
        "delisting_consolidation_first_day"
    ] == 1
    source = payload["source_evidence"]
    assert source["rule_3315_explicit_exemption_count"] == 1
    assert source["rule_3315_explicit_exemptions"] == [
        {
            "date": target,
            "code": "000004",
            "reason": "delisting_consolidation_first_day",
            "rule_clause": "3.3.15",
            "source_title": "test official termination notice",
            "source_notice_date": "2026-06-12",
            "source_url": "https://www.szse.cn/test",
        }
    ]
    assert len(source["rule_3315_exemption_catalog_sha256"]) == 64


def test_rule_3315_catalog_entry_requires_matching_zero_limit_row(
    tmp_path,
) -> None:
    target = "2026-06-23"
    universe = pd.DataFrame(
        [
            {
                "date": target,
                "code": "000004",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1990-12-01",
            }
        ]
    )
    bars = _bars(dates=(target,), code="000004").rename(
        columns={"code": "order_book_id"}
    )
    catalog_path = tmp_path / "exemptions.yaml"
    catalog_path.write_text(
        """
schema_version: formal_quote_tick_exemption_catalog_v1
catalog_id: test
rule_clause: "3.3.15"
entries:
  - date: "2026-06-23"
    code: "000004"
    reason: delisting_consolidation_first_day
    source_title: test official termination notice
    source_notice_date: "2026-06-12"
    source_url: https://www.szse.cn/test
""".strip()
        + "\n",
        encoding="utf-8",
    )
    rqdata = lambda _codes: RQDataTickSizeEvidence(
        tick_sizes={"000004": 0.01},
        version="3.5.3.1",
        basic_path="/runtime/basic.py",
        basic_sha256=(
            "e4d7ecc7186fc7d16ce86e4365d1a9cb"
            "5fad854426bc893ba566f4e2a7cc3372"
        ),
        license_source="server_secure_runtime",
        credential_present=False,
    )

    with pytest.raises(
        QuoteTickContractError,
        match="quote_exemption_catalog_daily_mismatch",
    ):
        build_formal_quote_tick_daily_validations(
            universe,
            (target,),
            query_runner=lambda _sql: bars,
            rqdata_loader=rqdata,
            exemption_catalog_path=catalog_path,
        )


def test_rule_3315_catalog_is_scoped_to_requested_codes(tmp_path) -> None:
    target = "2026-06-23"
    universe = pd.DataFrame(
        [
            {
                "date": target,
                "code": "000001",
                "exchange": "XSHE",
                "security_type": "CS",
                "listed_date": "1991-04-03",
            }
        ]
    )
    bars = _bars(dates=(target,), code="000001").rename(
        columns={"code": "order_book_id"}
    )
    catalog_path = tmp_path / "exemptions.yaml"
    catalog_path.write_text(
        """
schema_version: formal_quote_tick_exemption_catalog_v1
catalog_id: test
rule_clause: "3.3.15"
entries:
  - date: "2026-06-23"
    code: "000004"
    reason: delisting_consolidation_first_day
    source_title: unrelated official termination notice
    source_notice_date: "2026-06-12"
    source_url: https://www.szse.cn/test
""".strip()
        + "\n",
        encoding="utf-8",
    )
    rqdata = lambda _codes: RQDataTickSizeEvidence(
        tick_sizes={"000001": 0.01},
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
        (target,),
        query_runner=lambda _sql: bars,
        rqdata_loader=rqdata,
        exemption_catalog_path=catalog_path,
    )[target]

    assert payload["status"] == "passed"
    assert payload["source_evidence"][
        "rule_3315_explicit_exemption_count"
    ] == 0


@pytest.mark.parametrize(
    "row",
    json.loads(
        (Path(__file__).parent / "fixtures" / "quote_tick_2024_delisting_first_days.json")
        .read_text(encoding="utf-8")
    ),
    ids=lambda row: f"{row['date']}-{row['code']}",
)
def test_2024_delisting_daily_prices_bind_official_exemptions(row) -> None:
    bars = pd.DataFrame([row])
    catalog = load_rule_3315_exemption_catalog()
    result = validate_daily_quote_ticks(
        bars,
        _metadata(bars),
        target_date=row["date"],
        rqdata_tick_sizes={row["code"]: 0.01},
        exemption_reasons=catalog.reasons,
    )
    assert result.require_passed().status == "passed"
    assert result.exemption_counts["delisting_consolidation_first_day"] == 1
    evidence = catalog.evidence[(row["date"], row["code"])]
    assert evidence["source_notice_date"] <= row["date"]
    assert evidence["source_url"].startswith("https://www.szse.cn/disclosure/notice/company/t")


def test_daily_quote_tick_failure_identifies_target_date() -> None:
    bars = _bars(values=(10, 10.01, 10.02, 9.99, 10, 0, 0))
    result = validate_daily_quote_ticks(
        bars, _metadata(bars), target_date="2026-03-25",
        rqdata_tick_sizes={"000001": 0.01},
    )
    with pytest.raises(QuoteTickContractError, match="2026-03-25.*exemption_unresolved"):
        result.require_passed()
