from pathlib import Path
import subprocess
import sys
import numpy as np
import pandas as pd
import pytest
from algobench.cancel_phase_panel import WINDOW, compute_cancel_phase_stock_day
from algobench.cancel_phase_factors import build_cancel_phase_event_table, compute_cancel_phase_bank
from algobench.cancel_phase_registry import cancel_phase_columns
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_lifecycle import build_formal_lifecycle

DAY = "2026-06-30"


def events(lags=(1000, 1500, 2010, 10000)):
    rows = []
    for i in range(3):
        rows.append(dict(channel_no=2014, seq=len(rows)+1, ts=pd.Timestamp(DAY+" 09:30:00")+pd.Timedelta(milliseconds=i),
                         etype="order", code="000001", side="B", price_tick=10000, qty=100,
                         order_id=i+1, bid_id=0, ask_id=0, ord_type="L"))
    for i, lag in enumerate(lags):
        order = i % 3 + 1
        rows.append(dict(channel_no=2014, seq=len(rows)+1, ts=pd.Timestamp(DAY+" 09:30:00")+pd.Timedelta(milliseconds=lag+order-1),
                         etype="cancel", code="000001", side="B", price_tick=0, qty=10,
                         order_id=order, bid_id=0, ask_id=0, ord_type=""))
    return pd.DataFrame(rows)


@pytest.mark.parametrize("lags", [(), (1000,), (1000,1500,2000,2500), (990,1000,10010), (299990,300000)])
def test_phase_entry_matches_formal_lifecycle_and_frozen_core(lags):
    raw = events(lags)
    canonical = canonicalize_event_block(raw, window_spec=WINDOW)
    lifecycle = build_formal_lifecycle(split_event_windows(canonical))
    table = build_cancel_phase_event_table(lifecycle, canonical.frame, window_spec=WINDOW)
    expected = compute_cancel_phase_bank(lag_ns=table.lag_ns, order_index=table.order_index, all_order_count=table.all_order_count)
    actual, diagnostics, _ = compute_cancel_phase_stock_day(raw, day=DAY, code="000001")
    values = np.array([actual[c] for c in cancel_phase_columns()])
    np.testing.assert_array_equal(np.isnan(values), np.isnan(expected))
    np.testing.assert_allclose(values, expected, rtol=1e-12, atol=1e-12, equal_nan=True)
    assert diagnostics["eligible_orders"] == table.all_order_count


@pytest.mark.parametrize("lags", [(999,1000,10001),(1017,1519)])
def test_off_grid_events_fail_with_the_frozen_core_error(lags):
    raw = events(lags)
    canonical = canonicalize_event_block(raw, window_spec=WINDOW)
    lifecycle = build_formal_lifecycle(split_event_windows(canonical))
    with pytest.raises(ValueError, match="10ms grid"):
        build_cancel_phase_event_table(lifecycle, canonical.frame, window_spec=WINDOW)
    with pytest.raises(ValueError, match="10ms grid"):
        compute_cancel_phase_stock_day(raw, day=DAY, code="000001")


def test_empty_stock_day_keeps_all_columns():
    row, diag, _ = compute_cancel_phase_stock_day(events().iloc[:0], day=DAY, code="000001")
    assert tuple(row) == ("date", "code", *cancel_phase_columns())
    assert diag["cancel_events"] == 0


def test_nanosecond_and_microsecond_timestamp_inputs_are_equivalent():
    raw = events()
    expected, _, _ = compute_cancel_phase_stock_day(raw, day=DAY, code="000001")
    raw["ts"] = raw["ts"].astype("datetime64[us]")
    actual, _, _ = compute_cancel_phase_stock_day(raw, day=DAY, code="000001")
    np.testing.assert_allclose([actual[c] for c in cancel_phase_columns()],
                               [expected[c] for c in cancel_phase_columns()], equal_nan=True)


def test_phase_path_builds_event_table_and_bank_once(monkeypatch):
    import algobench.cancel_phase_panel as module
    counts = {"table": 0, "bank": 0}
    table, bank = module.build_cancel_phase_event_table, module.compute_cancel_phase_bank
    def wrapped_table(*a, **k):
        counts["table"] += 1
        return table(*a, **k)
    def wrapped_bank(*a, **k):
        counts["bank"] += 1
        return bank(*a, **k)
    monkeypatch.setattr(module, "build_cancel_phase_event_table", wrapped_table)
    monkeypatch.setattr(module, "compute_cancel_phase_bank", wrapped_bank)
    module.compute_cancel_phase_stock_day(events(), day=DAY, code="000001")
    assert counts == {"table": 1, "bank": 1}


def test_phase_import_does_not_load_formal_engine_or_old_scorers():
    root = Path(__file__).resolve().parents[1]
    code = f"import sys;sys.path.insert(0,{str(root / 'src')!r});import algobench.cancel_phase_panel;assert not any(m.endswith(('formal_engine','formal_scorers','formal_preregister_loader')) for m in sys.modules)"
    subprocess.run([sys.executable, "-c", code], check=True)
