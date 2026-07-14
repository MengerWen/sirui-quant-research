from __future__ import annotations

import pandas as pd

from algobench.evalv2.events import EventSpec, build_event_tests
from algobench.evalv2.registry import FactorEntry, Registry


def test_event_sign_passes_when_active_factor_declines_after_event():
    panel = _panel_for_market_break()
    event = EventSpec(
        id="rule_test",
        date="2024-01-03",
        window_start="2024-01-03",
        window_end="2024-01-04",
        type="regulation",
        description="synthetic rule",
        expected={"active": "down"},
        window_days=1,
        treated_rule="pre_event_factor_p75",
    )

    sign, curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={"min_event_days": 1})
    row = sign.iloc[0]

    assert row["expected_direction"] == "down"
    assert row["observed_direction"] == "down"
    assert bool(row["sign_hit"])
    assert row["effect"] < 0
    assert not curves.empty


def test_did_treated_group_uses_only_pre_event_values():
    panel = _panel_for_pre_event_did()
    event = EventSpec(
        id="did_test",
        date="2024-01-03",
        window_start="2024-01-03",
        window_end="2024-01-04",
        type="regulation",
        description="synthetic did",
        expected={"active": "neutral"},
        window_days=1,
        treated_rule="pre_event_factor_p75",
    )

    sign, _curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={"min_event_days": 1})
    row = sign.iloc[0]

    assert row["did_n_obs"] == 8
    assert row["did_coef"] < 0


def test_insufficient_event_window_outputs_reason_without_crashing():
    panel = _panel_for_market_break()
    event = EventSpec(
        id="future_event",
        date="2024-02-01",
        window_start="2024-02-01",
        window_end="2024-02-02",
        type="regulation",
        description="missing window",
        expected={"active": "down"},
        window_days=2,
        treated_rule="pre_event_factor_p75",
    )

    sign, curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={})

    assert sign.iloc[0]["reason"] == "insufficient_event_window"
    assert pd.isna(sign.iloc[0]["effect"])
    assert curves.iloc[0]["reason"] == "insufficient_event_window"


def test_future_single_day_event_does_not_clamp_to_panel_tail():
    panel = _panel_for_market_break()
    event = EventSpec(
        id="short_selling_2024_07",
        date="2024-07-11",
        window_start="2024-07-11",
        window_end="2024-07-11",
        type="regulation",
        description="future event outside smoke panel",
        expected={"active": "down"},
        window_days=2,
        treated_rule="pre_event_factor_p75",
    )

    sign, curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={"min_event_days": 1})

    assert sign.iloc[0]["reason"] == "insufficient_event_window"
    assert pd.isna(sign.iloc[0]["sign_hit"])
    assert curves.iloc[0]["reason"] == "insufficient_event_window"


def test_event_on_panel_last_day_with_insufficient_post_window_is_insufficient():
    panel = _panel_for_market_break()
    event = EventSpec(
        id="last_day_event",
        date="2024-01-04",
        window_start="2024-01-04",
        window_end="2024-01-04",
        type="regulation",
        description="last panel day",
        expected={"active": "down"},
        window_days=2,
        treated_rule="pre_event_factor_p75",
    )

    sign, _curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={"min_event_days": 2})

    assert sign.iloc[0]["reason"] == "insufficient_event_window"
    assert pd.isna(sign.iloc[0]["sign_hit"])


def test_disabled_event_is_not_included():
    panel = _panel_for_market_break()
    event = EventSpec(
        id="disabled",
        date="2024-01-03",
        window_start="2024-01-03",
        window_end="2024-01-04",
        type="regulation",
        description="disabled",
        expected={"active": "down"},
        window_days=1,
        treated_rule="pre_event_factor_p75",
        enabled=False,
    )

    sign, curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={})

    assert sign.empty
    assert curves.empty


def test_event_window_uses_trading_day_offsets_across_weekend():
    rows = []
    for i, date in enumerate(["2024-01-04", "2024-01-05", "2024-01-08", "2024-01-09"]):
        for code in ["000001", "000002"]:
            rows.append(_row(code, date, float(i)))
    panel = pd.DataFrame(rows)
    event = EventSpec(
        id="weekend_event",
        date="2024-01-08",
        window_start="2024-01-08",
        window_end="2024-01-08",
        type="regulation",
        description="synthetic weekend event",
        expected={"active": "down"},
        window_days=1,
        treated_rule="pre_event_factor_p75",
    )

    _sign, curves = build_event_tests(panel, pd.DataFrame(), pd.DataFrame(), _registry(), [event], params={"min_event_days": 1})

    assert curves["event_day"].dropna().astype(int).tolist() == [-1, 0, 1]


def _registry() -> Registry:
    return Registry(
        entries=(
            FactorEntry(
                name="active_factor",
                method_family="fixture",
                claimed_class="active",
                claimed_mechanism="synthetic active rule response",
                scale="stock_day",
                direction="high_is_more",
                features_used=("cancel_lifetime",),
                cost_tier="lite",
            ),
        )
    )


def _panel_for_market_break() -> pd.DataFrame:
    rows = []
    for date, value in [("2024-01-01", 10.0), ("2024-01-02", 10.0), ("2024-01-03", 4.0), ("2024-01-04", 4.0)]:
        for i in range(4):
            rows.append(_row(code=f"00000{i + 1}", date=date, active_factor=value + i * 0.1))
    return pd.DataFrame(rows)


def _panel_for_pre_event_did() -> pd.DataFrame:
    rows = []
    for date in ["2024-01-01", "2024-01-02"]:
        rows.extend(
            [
                _row("000001", date, 10.0),
                _row("000002", date, 9.0),
                _row("000003", date, 1.0),
                _row("000004", date, 1.5),
            ]
        )
    for date in ["2024-01-03", "2024-01-04"]:
        rows.extend(
            [
                _row("000001", date, 5.0),
                _row("000002", date, 5.5),
                _row("000003", date, 100.0),
                _row("000004", date, 99.0),
            ]
        )
    return pd.DataFrame(rows)


def _row(code: str, date: str, active_factor: float) -> dict[str, object]:
    return {
        "code": code,
        "date": date,
        "active_factor": active_factor,
        "lite__message_count": 1000.0,
        "lite__event_count": 1200.0,
        "lite__order_count": 600.0,
        "lite__trade_count": 100.0,
        "lite__avg_order_size": 1000.0,
        "lite__daily_net_traded_ratio": 0.0,
        "lite__closure_ratio": 0.8,
        "lite__round_lot_share": 1.0,
    }
