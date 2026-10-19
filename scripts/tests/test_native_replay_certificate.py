"""认证口径独立检查，不连接数据库或调用因子。"""
import numpy as np
import pandas as pd
import pytest
from test_native_replay_migration import afternoon_market
from test_szse_replay_production import numeric_kernel
from test_szse_replay_book import normalized
import certify_native_replay_foundation as cert


def test_independent_raw_ledger_reports_both_sides_and_exact_remaining():
    source = afternoon_market()
    result, remaining = cert.raw_ledger(source)
    assert result['submitted_quantity'] == 2500
    assert result['executed_legs_quantity'] == 1000
    assert result['remaining_quantity'] == 1500
    assert remaining[10] == 300
    assert result['unknown_references'] == result['negative_remaining_orders'] == 0


def test_independent_raw_ledger_detects_unrecorded_reference_and_overfill():
    source = tuple(frame.copy() for frame in afternoon_market())
    source[1]['bid_id'] = 999
    source[1]['qty'] = 1000
    result, _ = cert.raw_ledger(source)
    assert result['unknown_references'] == 1
    assert result['negative_remaining_orders'] == 1


def test_clock_fit_never_uses_quote_values_and_heldout_is_disjoint():
    positions = [dict(snapshot_ns=t, volume_position=0, interval_low=i, interval_high=i)
        for i,t in enumerate((0,3_000_000_000,6_000_000_000,9_000_000_000))]
    stamps = np.array((100_000_000,3_100_000_000,6_100_000_000,9_100_000_000,12_100_000_000))
    fit, heldout = cert.offset_fit(positions,stamps,start=0,end=12_000_000_000)
    assert fit['status'] == 'fitted'
    assert fit['training'] == fit['heldout'] == 2
    assert [index for index,_ in heldout] == [1,3]


def test_full_day_certificate_uses_public_entry_and_no_factor_consumer(monkeypatch):
    key = ('2026-06-30','000001')
    monkeypatch.setitem(cert.INPUTS,key,(afternoon_market(),pd.DataFrame()))
    result = cert.certify_stock(key)
    assert result['status'] == 'invariants_passed'
    assert result['independent_ledger_state_differences'] == 0
    assert result['public_full_day']['different_full_books'] == 0
    # 本机没有 Numba 时明确拒绝该项；不能把 Python 降级算作实核认证。
    assert result['numeric_open5m']['status'] in ('exact','rejected')


def test_quote_consumer_certificate_requires_actual_numeric_kernel(monkeypatch,numeric_kernel):
    from test_szse_replay_production import market_source
    key = ('2026-06-30','000001')
    monkeypatch.setitem(cert.INPUTS,key,(market_source(),pd.DataFrame()))
    result = cert.certify_quote_consumer(key)
    if cert.event_prestate_accel.njit is None:
        assert result['status'] == 'rejected'
        assert 'actual Numba' in result['error']
    else:
        assert result['status'] == 'exact'
        assert result['checked_event_states'] > 0
