from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import finalize_sse340_labels as audit
from summarize_szse344_quotes import paired_moments


def test_daily_missing_side_audit_counts_stock_seconds_without_double_counting_both_sides():
    frame = pd.DataFrame(dict(date=['2024-10-08']*4, code=['688615', '600000', '600001', '600002'],
        window=['entry']*4, both_missing_seconds=[60., 5., 0., 60.],
        no_bid_seconds=[60., 10., 4., 60.], no_ask_seconds=[60., 5., 0., 60.],
        no_limit_price=[True, False, True, True]))
    rows, details = audit.window_counts('2024-10-08', frame, {'600002'})
    row, = rows
    assert row['active_stocks'] == 3
    assert (row['both_missing_stocks'], row['both_missing_seconds']) == (2, 65.)
    assert (row['no_limit_price_stocks'], row['no_limit_price_seconds']) == (2, 64.)
    assert row['both_missing_no_limit_price_seconds'] == 60.
    assert len(details) == 3
    with pytest.raises(audit.ContractError, match='键不唯一'):
        audit.window_counts('2024-10-08', pd.concat([frame, frame.iloc[:1]]), set())


def test_full_history_comparison_merges_moments_and_weights_price_bands_by_stock_days():
    days = []
    for n, x, y in [(2, [1., 2.], [2., 4.]), (3, [3., 4., 5.], [6., 8., 10.])]:
        days.append(dict(label_audit=[dict(horizon=h, stocks=n+1, valid=n,
            exclusions={'no_limit_price': 1}, no_long=0, no_short=0, new_listing=1, delisting=0) for h in audit.HORIZONS],
            moments=[dict(horizon=h, **paired_moments(x, y)) for h in audit.HORIZONS],
            returns=[dict(horizon=h, n=n, long_sum=n*.001, mid_sum=n*.002) for h in audit.HORIZONS],
            comparisons=[dict(horizon=h, by_price=[dict(price_band='[0,5)',
                counterparty_minus_mid_bp={'n': n, 'mean': float(n)})]) for h in audit.HORIZONS], capacity=[]))
    result = audit.summarize(days)
    for row in result['comparisons']:
        assert row['paired_rows'] == 5 and row['mid_vwap_correlation'] == pytest.approx(1.)
        assert row['mid_minus_vwap_bp'] == -30000.
        assert row['counterparty_minus_mid_bp'] == pytest.approx(-10.)
    assert all(row['mean_bp'] == pytest.approx(2.6) for row in result['price_bands'])
    assert all(row['exclusions'] == {'no_limit_price': 2} for row in result['label_counts'])


def test_partial_audit_keeps_explicit_gap_and_never_claims_full_acceptance():
    dates = [f'd{i:03d}' for i in range(683)]
    actual = dates[:500]+dates[501:]
    collection = dict(dates=actual, days=[dict(date=d) for d in actual], development=dates[:425],
        complete=False, expected_dates=dates, deferred_days=[dates[500]],
        deferred_reason='undefined valuation', approval_revision=audit.APPROVAL)
    assert audit.validate_collection(collection, dates) == [dates[500]]
    collection['complete'] = True
    with pytest.raises(audit.ContractError, match='覆盖'):
        audit.validate_collection(collection, dates)
