import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import (
    compute_cancel_phase_directions_stock_day, compute_cancel_phase_stock_day,
)
from algobench.cancel_phase_registry import cancel_phase_columns

DAY = "2026-06-30"


def mixed_events():
    rows = []
    for index, side in enumerate(("B", "S", "B", "S", "B", "S", "B", "S")):
        base = dict(code="000001", channel_no=2014, order_id=index + 1,
                    bid_id=0, ask_id=0, side=side, price_tick=10000, ord_type="L")
        rows.append(dict(base, ts=pd.Timestamp(DAY + " 09:30:00"), etype="order", qty=100))
        if index < 6:
            for lag in (1000 + index * 10, 2000 + index * 10):
                rows.append(dict(base, ts=pd.Timestamp(DAY + " 09:30:00") + pd.Timedelta(milliseconds=lag),
                                 etype="cancel", qty=10, ord_type="", price_tick=0))
    frame = pd.DataFrame(rows).sort_values("ts", kind="stable").reset_index(drop=True)
    frame["seq"] = np.arange(1, len(frame) + 1, dtype=np.int64)
    return frame


def values(row):
    return np.array([row[col] for col in cancel_phase_columns()])


def test_directions_equal_independent_order_streams_and_keep_uncancelled_denominator():
    raw = mixed_events()
    result = compute_cancel_phase_directions_stock_day(raw, day=DAY, code="000001", directions=("total", "buy", "sell"))
    for direction, side in (("buy", "B"), ("sell", "S")):
        reference = compute_cancel_phase_stock_day(raw.loc[raw.side.eq(side)].copy(), day=DAY, code="000001")
        np.testing.assert_array_equal(values(result[direction][0]), values(reference[0]))
        assert result[direction][1]["eligible_orders"] == 4
        assert result[direction][1]["cancel_events"] == 6
        assert result[direction][1]["cancel_orders"] == 3
    pooled = compute_cancel_phase_stock_day(raw, day=DAY, code="000001")
    np.testing.assert_array_equal(values(result["total"][0]), values(pooled[0]))
    assert result["buy"][1]["eligible_orders"] + result["sell"][1]["eligible_orders"] == pooled[1]["eligible_orders"]


def test_empty_side_remains_nan_and_other_side_is_unchanged():
    raw = mixed_events().loc[lambda f: f.side.eq("B")]
    result = compute_cancel_phase_directions_stock_day(raw, day=DAY, code="000001")
    assert np.isnan(values(result["sell"][0])).all()
    assert result["sell"][1]["eligible_orders"] == 0
    np.testing.assert_array_equal(values(result["buy"][0]), values(compute_cancel_phase_stock_day(raw, day=DAY, code="000001")[0]))


def test_directions_build_lifecycle_once(monkeypatch):
    import algobench.cancel_phase_panel as module
    original = module.build_cancel_phase_lifecycle
    calls = []
    def record(windows):
        calls.append(1)
        return original(windows)
    monkeypatch.setattr(module, "build_cancel_phase_lifecycle", record)
    module.compute_cancel_phase_directions_stock_day(mixed_events(), day=DAY, code="000001")
    assert len(calls) == 1


def test_future_events_do_not_affect_either_direction():
    raw = mixed_events()
    expected = compute_cancel_phase_directions_stock_day(raw, day=DAY, code="000001")
    future = raw.copy()
    future["ts"] += pd.Timedelta(minutes=5)
    future["order_id"] += 100
    future["seq"] += len(raw)
    actual = compute_cancel_phase_directions_stock_day(pd.concat([raw, future]), day=DAY, code="000001")
    for side in ("buy", "sell"):
        np.testing.assert_array_equal(values(actual[side][0]), values(expected[side][0]))


def test_direction_uses_original_order_when_cancel_side_is_absent_and_replay_is_required():
    raw = mixed_events()
    raw.loc[raw.etype.eq("cancel"), "side"] = ""
    # A zero child forces the shared replay without changing eligible evidence.
    raw.loc[raw.etype.eq("cancel") & raw.order_id.eq(1), "qty"] = 0
    result = compute_cancel_phase_directions_stock_day(raw, day=DAY, code="000001")
    assert not result["buy"][1]["lifecycle_clean_integer_reduction"]
    assert result["sell"][1]["eligible_orders"] == 4
    assert result["sell"][1]["cancel_events"] == 6


def test_unknown_eligible_order_side_fails():
    raw = mixed_events()
    raw.loc[raw.order_id.eq(7), "side"] = "N"
    with pytest.raises(ValueError, match="known B/S"):
        compute_cancel_phase_directions_stock_day(raw, day=DAY, code="000001")


def test_empty_stock_day_keeps_both_direction_schemas():
    result = compute_cancel_phase_directions_stock_day(mixed_events().iloc[:0], day=DAY, code="000001")
    for side in ("buy", "sell"):
        assert np.isnan(values(result[side][0])).all()
        assert result[side][1]["eligible_orders"] == 0


@pytest.mark.parametrize("directions", [("bid",), ("buy", "buy"), ()])
def test_invalid_direction_contract_fails(directions):
    with pytest.raises(ValueError, match="directions"):
        compute_cancel_phase_directions_stock_day(mixed_events(), day=DAY, code="000001", directions=directions)
