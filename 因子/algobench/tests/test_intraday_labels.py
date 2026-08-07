from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pathlib import Path

from algobench.formal_evaluation_specs import (
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
import algobench.intraday_labels as intraday_labels_module
from algobench.intraday_labels import (
    aggregate_trade_vwap,
    assemble_intraday_labels,
    build_intraday_price_primitives,
    extract_last_valid_trade_before,
)


DAY = "2026-04-01"
OPEN5M_EVALUATION_CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)


@pytest.fixture(scope="module")
def spec() -> IntradayLabelSpec:
    value = load_formal_evaluation_specs().label_families[
        "intraday_vwap_0944_0945_from_0933_v1"
    ]
    assert isinstance(value, IntradayLabelSpec)
    return value


@pytest.fixture(scope="module")
def open5m_spec() -> IntradayLabelSpec:
    value = load_formal_evaluation_specs(OPEN5M_EVALUATION_CONFIG).label_families[
        "intraday_vwap_0944_0945_from_0935_v1"
    ]
    assert isinstance(value, IntradayLabelSpec)
    return value


def test_open5m_anchor_is_strictly_before_0935(open5m_spec: IntradayLabelSpec) -> None:
    trades = pd.DataFrame(
        {
            "data_time": [
                f"{DAY} 09:34:59.999",
                f"{DAY} 09:35:00.000",
                f"{DAY} 09:44:00.000",
                f"{DAY} 09:44:30.000",
                f"{DAY} 09:45:00.000",
            ],
            "price": [10.0, 999.0, 11.0, 13.0, 888.0],
            "qty": [100.0, 100.0, 100.0, 300.0, 100.0],
        }
    )

    payload = build_intraday_price_primitives(trades, DAY, open5m_spec)
    labels = assemble_intraday_labels(
        {"code": "000001", "date": DAY, **payload}, open5m_spec
    )

    assert payload["price_d1_0935_last_raw"] == 10.0
    assert payload["price_d1_vwap_0944_0945_raw"] == 12.5
    assert payload["boundary_audit"]["anchor"]["anchor_at_cutoff_count"] == 1
    assert payload["boundary_audit"]["target"]["target_at_end_count"] == 1
    assert labels.loc[
        0, "ret_intraday_vwap_0944_0945_from_d1_0935_last"
    ] == 0.25


def test_price_primitive_bank_prepares_trade_rows_once(
    open5m_spec: IntradayLabelSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trades = pd.DataFrame(
        {
            "data_time": pd.to_datetime(
                [
                    f"{DAY} 09:34:59.999",
                    f"{DAY} 09:44:00.000",
                ]
            ),
            "price": [10.0, 11.0],
            "qty": [100.0, 200.0],
        }
    )
    original = intraday_labels_module._prepare_trades
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(
        intraday_labels_module, "_prepare_trades", counted
    )
    payload = build_intraday_price_primitives(trades, DAY, open5m_spec)
    assert calls == 1
    assert payload["price_d1_0935_last_raw"] == 10.0
    assert payload["price_d1_vwap_0944_0945_raw"] == 11.0


def test_exact_boundaries_and_quantity_weighted_return(spec):
    trades = pd.DataFrame(
        {
            "data_time": [
                f"{DAY} 09:32:59.999",
                f"{DAY} 09:33:00.000",
                f"{DAY} 09:44:00.000",
                f"{DAY} 09:44:30.000",
                f"{DAY} 09:45:00.000",
            ],
            "price": [10.0, 99.0, 11.0, 13.0, 88.0],
            "qty": [100, 100, 100, 300, 100],
        }
    )

    anchor = extract_last_valid_trade_before(trades, DAY, spec.anchor_time)
    vwap = aggregate_trade_vwap(
        trades,
        DAY,
        spec.target_start_inclusive,
        spec.target_end_exclusive,
    )
    payload = build_intraday_price_primitives(trades, DAY, spec)
    labels = assemble_intraday_labels(
        {"code": "000001", "date": DAY, **payload}, spec
    )

    assert anchor == 10.0
    assert vwap == 12.5
    assert payload["anchor_valid_trade_count"] == 1
    assert payload["target_valid_trade_count"] == 2
    assert payload["target_valid_qty"] == 400.0
    assert payload["boundary_audit"]["anchor"]["anchor_at_cutoff_count"] == 1
    assert payload["boundary_audit"]["target"]["target_at_start_count"] == 1
    assert payload["boundary_audit"]["target"]["target_at_end_count"] == 1
    assert labels.loc[0, spec.price_columns[0]] == 10.0
    assert labels.loc[0, spec.price_columns[1]] == 12.5
    assert labels.loc[0, spec.return_columns[0]] == 0.25


def test_anchor_and_target_are_causally_isolated_at_every_boundary(spec):
    trades = pd.DataFrame(
        {
            "seq": range(1, 9),
            "data_time": pd.to_datetime(
                [
                    f"{DAY} 09:29:59.999",
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:32:59.999",
                    f"{DAY} 09:33:00.000",
                    f"{DAY} 09:43:59.999",
                    f"{DAY} 09:44:00.000",
                    f"{DAY} 09:44:59.999",
                    f"{DAY} 09:45:00.000",
                ]
            ),
            "price": [8.0, 9.0, 10.0, 999.0, 888.0, 12.0, 14.0, 777.0],
            "qty": [100.0] * 8,
        }
    )

    base = build_intraday_price_primitives(trades, DAY, spec)
    assert base[spec.price_columns[0]] == 10.0
    assert base[spec.price_columns[1]] == 13.0

    after_anchor = trades.copy()
    after_anchor.loc[after_anchor["seq"].eq(4), "price"] = 1_999.0
    assert build_intraday_price_primitives(after_anchor, DAY, spec)[
        spec.price_columns[0]
    ] == base[spec.price_columns[0]]

    before_target = trades.copy()
    before_target.loc[before_target["seq"].eq(5), "price"] = 1_888.0
    assert build_intraday_price_primitives(before_target, DAY, spec)[
        spec.price_columns[1]
    ] == base[spec.price_columns[1]]

    inside_target = trades.copy()
    inside_target.loc[inside_target["seq"].eq(6), "price"] = 22.0
    assert build_intraday_price_primitives(inside_target, DAY, spec)[
        spec.price_columns[1]
    ] != base[spec.price_columns[1]]

    at_target_end = trades.copy()
    at_target_end.loc[at_target_end["seq"].eq(8), "price"] = 1_777.0
    assert build_intraday_price_primitives(at_target_end, DAY, spec)[
        spec.price_columns[1]
    ] == base[spec.price_columns[1]]


def test_invalid_values_and_duplicate_trade_identity_are_excluded(spec):
    trades = pd.DataFrame(
        {
            "channel_no": [1, 1, 1, 1, 1, 1, 1],
            "seq": [1, 1, 2, 3, 4, 5, 6],
            "data_time": [
                f"{DAY} 09:32:00",
                f"{DAY} 09:32:01",
                f"{DAY} 09:44:01",
                f"{DAY} 09:44:02",
                f"{DAY} 09:44:03",
                f"{DAY} 09:44:04",
                f"{DAY} 09:44:05",
            ],
            "price": [9.0, 10.0, -1.0, 0.0, np.inf, 12.0, 14.0],
            "qty": [100, 100, 100, 100, 100, 0.0, 200.0],
        }
    )

    payload = build_intraday_price_primitives(trades, DAY, spec)

    assert payload[spec.price_columns[0]] == 10.0
    assert payload[spec.price_columns[1]] == 14.0
    assert payload["target_valid_trade_count"] == 1
    assert payload["target_valid_qty"] == 200.0
    assert payload["boundary_audit"]["target"]["duplicate_trade_count"] == 1
    assert payload["boundary_audit"]["target"]["invalid_price_or_qty_count"] == 4


def test_missing_anchor_or_target_produces_nan(spec):
    no_anchor = pd.DataFrame(
        {
            "data_time": [f"{DAY} 09:44:30"],
            "price": [12.0],
            "qty": [100.0],
        }
    )
    no_target = pd.DataFrame(
        {
            "data_time": [f"{DAY} 09:32:30", f"{DAY} 09:44:30"],
            "price": [10.0, 12.0],
            "qty": [100.0, 0.0],
        }
    )

    assert np.isnan(extract_last_valid_trade_before(no_anchor, DAY, spec.anchor_time))
    assert np.isnan(
        aggregate_trade_vwap(
            no_target,
            DAY,
            spec.target_start_inclusive,
            spec.target_end_exclusive,
        )
    )
    labels = assemble_intraday_labels(
        [
            {
                "code": "000001",
                "date": DAY,
                spec.price_columns[0]: np.nan,
                spec.price_columns[1]: 12.0,
            },
            {
                "code": "000002",
                "date": DAY,
                spec.price_columns[0]: 10.0,
                spec.price_columns[1]: np.nan,
            },
        ],
        spec,
    )
    assert labels[spec.return_columns[0]].isna().all()


def test_naive_and_timezone_aware_inputs_use_shanghai_wall_time(spec):
    trades = pd.DataFrame(
        {
            "data_time": [
                f"{DAY} 09:32:59",
                pd.Timestamp(f"{DAY} 01:44:00", tz="UTC"),
                pd.Timestamp(f"{DAY} 01:44:30", tz="UTC"),
            ],
            "price": [10.0, 11.0, 13.0],
            "qty": [100.0, 100.0, 300.0],
        }
    )

    payload = build_intraday_price_primitives(trades, DAY, spec)

    assert payload[spec.price_columns[0]] == 10.0
    assert payload[spec.price_columns[1]] == 12.5


def test_out_of_bounds_timestamp_is_audited_instead_of_breaking_dtype(spec):
    trades = pd.DataFrame(
        {
            "data_time": [
                f"{DAY} 09:32:59",
                f"{DAY} 09:44:00",
                f"{DAY} 09:44:30",
                "2300-01-01 09:44:15",
            ],
            "price": [10.0, 11.0, 13.0, 999.0],
            "qty": [100.0, 100.0, 300.0, 100.0],
        }
    )

    payload = build_intraday_price_primitives(trades, DAY, spec)

    assert payload[spec.price_columns[0]] == 10.0
    assert payload[spec.price_columns[1]] == 12.5
    assert payload["boundary_audit"]["anchor"]["invalid_timestamp_count"] == 1
    assert payload["boundary_audit"]["target"]["invalid_timestamp_count"] == 1


def test_empty_untyped_trade_frame_produces_missing_prices(spec):
    trades = pd.DataFrame(columns=["data_time", "price", "qty"])

    payload = build_intraday_price_primitives(trades, DAY, spec)

    assert np.isnan(payload[spec.price_columns[0]])
    assert np.isnan(payload[spec.price_columns[1]])
    assert payload["anchor_valid_trade_count"] == 0
    assert payload["target_valid_trade_count"] == 0
    assert payload["boundary_audit"]["anchor"]["input_trade_count"] == 0
    assert payload["boundary_audit"]["target"]["input_trade_count"] == 0


def test_assembly_rejects_duplicate_stock_day_keys(spec):
    frame = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "date": [DAY, DAY],
            spec.price_columns[0]: [10.0, 10.0],
            spec.price_columns[1]: [12.0, 12.0],
        }
    )

    with pytest.raises(ValueError, match="duplicate code-date"):
        assemble_intraday_labels(frame, spec)
