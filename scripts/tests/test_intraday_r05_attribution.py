from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_baseline_base_position import logical_digest
from run_intraday_r05_attribution import (
    ObjectPublication, adjusted, interval, prior_controls, read_signed_checkpoint, spread, tail_members,
)


def test_price_attribution_removes_industry_and_within_industry_size():
    cap = np.exp([1., 2., 3., 1., 2., 3.])
    beta = np.array([.5, 1., 1.5, 1.5, 1., .5])
    alpha = np.array([.001, -.002, .001, -.001, .002, -.001])
    panel = pd.DataFrame(dict(raw=.02*beta + .005*np.log(cap) + np.repeat([.03, -.03], 3) + alpha,
                              beta=beta, cap=cap, industry=['A']*3 + ['B']*3, score=range(6)))
    tail = tail_members(panel)
    result = adjusted(panel, .02)
    np.testing.assert_allclose(result['size'], alpha, atol=1e-14)
    assert np.isclose(spread(result.raw, tail) - spread(result.market, tail),
                      .02*spread(panel.beta, tail))
    assert np.isclose(spread(result['size'], tail), -.002)


def test_future_reference_does_not_change_predecision_controls():
    dates = pd.bdate_range('2024-01-01', periods=90).strftime('%Y-%m-%d').tolist()
    rng = np.random.default_rng(5)
    panel = pd.DataFrame(dict(date=np.repeat(dates, 3), code=['000001', '000002', '000003']*90,
                              close=rng.uniform(9.5, 10.5, size=270), prev_close=10.,
                              volume=rng.integers(1000, 2000, size=270), circulation_a=1e8))
    first = prior_controls(panel.copy(), dates)
    panel.loc[panel.date.ge(dates[-3]), ['close', 'volume']] = [20., 10000.]
    second = prior_controls(panel, dates)
    for left, right in zip(first, second, strict=True):
        np.testing.assert_allclose(left.loc[dates[-3]], right.loc[dates[-3]])
    assert first[1].loc[dates[-3]].notna().all()


def test_paired_interval_keeps_missing_date_lag():
    receipt = interval([1., 2., np.nan, 4.], [1., 4., 5., 7.])
    assert receipt['n'] == 3
    assert receipt['lags']['1']['overlaps'] == [3, 1]


def test_month_readback_preserves_the_receipt_for_the_index(monkeypatch):
    identity = {'revision': 'frozen'}
    value = {'identity': identity, 'dates': ['2024-07-01']}
    checkpoint = dict(value=value, payload_sha256=logical_digest(value))

    class Publication:
        def read_json(self, path, *, optional, with_sha256):
            assert optional and with_sha256
            return checkpoint, 'checksum'

        def object_size(self, path):
            return 123

    monkeypatch.setattr(ObjectPublication, 'for_path', lambda _: Publication())
    path = Path('attribution/2024-07.json')
    assert read_signed_checkpoint(path, identity) == (
        value, dict(path=str(path), sha256='checksum', bytes=123))
    with pytest.raises(ValueError, match='Checkpoint identity'):
        read_signed_checkpoint(path, {'revision': 'other'})
