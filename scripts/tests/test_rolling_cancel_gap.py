import numpy as np
import pandas as pd
import pytest

from algobench.durable_control import durable_bytes, durable_json
from algobench.rolling_cancel_gap import CancelGapScan, MINUTE, SECOND, window_grid
from probe_intraday_rolling_cancel_gap import naive, parquet_bytes, validate_checkpoint


def test_incremental_windows_match_naive_with_data_gaps_and_partial_day():
    am, lunch, pm, close = (570*MINUTE, 690*MINUTE, 780*MINUTE, 897*MINUTE)
    heartbeat = np.r_[np.arange(am, lunch, 3*SECOND), np.arange(pm, pm+6*MINUTE, 3*SECOND)]
    heartbeat = heartbeat[(heartbeat < am+6*MINUTE) | (heartbeat >= am+7*MINUTE)]
    exchange = np.r_[am-SECOND, am, am, am+SECOND, am+2_480_000_000,
                     am+3_501_000_000, am+13_501_000_000, am+3*MINUTE,
                     lunch-SECOND, lunch, pm, pm+SECOND, close-SECOND, close]
    left, right, widths = window_grid(0)
    scan = CancelGapScan(exchange[::-1], heartbeat[::-1])
    actual = scan.measure(left, right)
    expected = np.asarray([naive(exchange, heartbeat, a, b) for a, b in zip(left, right)]).T
    np.testing.assert_allclose(np.asarray(actual), expected, atol=0, rtol=0, equal_nan=True)
    counts, hits, covered, ratio = actual
    anchor = (right == am+3*MINUTE) & (widths == 3)
    assert counts[anchor].item() == 3
    assert hits[anchor].item() == 2
    assert ratio[anchor].item() == 2/3
    assert covered[right == am+7*MINUTE].sum() == 0
    assert covered[right == lunch].all()
    assert covered[right == pm+3*MINUTE].all()
    assert not covered[right == close].any()
    assert not np.any((left < pm) & (right > lunch))
    assert len(right) == 462
    assert set(widths[right == am+3*MINUTE]) == {3}

    prefix = exchange[exchange < am+3*MINUTE]
    quotes = heartbeat[heartbeat < am+3*MINUTE]
    as_of = CancelGapScan(prefix, quotes).measure(left[anchor], right[anchor])
    for truncated, full in zip(as_of, actual, strict=True):
        np.testing.assert_array_equal(truncated, full[anchor])


def test_empty_observed_low_support_and_unobserved_have_distinct_diagnostics():
    left = np.array([0], dtype=np.int64)
    right = left + 3*MINUTE
    for snapshot, expected in ((np.arange(0, right[0], 3*SECOND), True),
                               (np.array([], dtype=np.int64), False)):
        counts, hits, covered, value = CancelGapScan(left[:0], snapshot).measure(left, right)
        assert counts.item() == hits.item() == 0
        assert covered.item() is expected
        assert np.isnan(value.item())


def test_resume_requires_identity_and_content(tmp_path):
    from hashlib import sha256

    identity = dict(codes=['000001'], day='2024-07-02')
    panel = pd.DataFrame(dict(code=['000001'], date=['2024-07-02'], market=['XSHE'],
                             cutoff=[pd.Timestamp('2024-07-02 09:35')], width_minutes=[5]))
    body = parquet_bytes(panel)
    receipt = dict(identity=identity, output=dict(bytes=len(body),
        sha256=sha256(body).hexdigest(), rows=len(panel)))
    durable_bytes(tmp_path / 'full.parquet', body)
    durable_json(tmp_path / 'checkpoint.json', receipt)
    assert validate_checkpoint(tmp_path, identity) == receipt
    with pytest.raises(ValueError, match='identity'):
        validate_checkpoint(tmp_path, {**identity, 'day': '2026-06-30'})
    durable_bytes(tmp_path / 'full.parquet', b'!' + body[1:])
    with pytest.raises(ValueError, match='hash'):
        validate_checkpoint(tmp_path, identity)
