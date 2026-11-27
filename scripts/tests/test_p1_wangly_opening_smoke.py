"""Factor-only opening smoke tests with synthetic publication evidence."""
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_p1_wangly_opening_smoke as smoke


def test_sample_preserves_size_and_source_order():
    codes = tuple(f'00{i:04}' for i in range(61))
    for n in (1, 3, 15, 60, 61, 70):
        sample = smoke.sample_codes(codes, n)
        assert len(sample) == min(n, len(codes))
        assert sample == tuple(sorted(set(sample)))
        assert set(sample) <= set(codes)


def test_public_arms_share_depth_and_pure_t_excludes_visible_add(monkeypatch):
    day = pd.Timestamp('2024-12-30')
    stamp = day + pd.Timedelta(hours=9, minutes=30)
    replay = SimpleNamespace(day=day, window_spec=smoke.PUBLIC_WINDOW)
    monkeypatch.setattr(smoke, 'score_public_depth', lambda _, **kwargs:
                        ({'dm01_exact_buy': {'strict': np.nan, 'public_qv': .3}[kwargs['depth_mode']]}, {}))
    monkeypatch.setattr(smoke, 'public_order_facts', lambda _: pd.DataFrame(
        dict(first_time=[stamp, stamp], side=['B', 'S'], initial_quantity=[5, 0])))
    monkeypatch.setattr(smoke, 'public_aggressiveness_orders',
                        lambda _: pd.DataFrame(dict(order_id=[10, 20])))

    def reduce(orders, *, tick_size, high_legs):
        assert (tick_size, high_legs) == (100, 3)
        assert orders.order_id.tolist() == [20]
        return {'orders_buy': 1}

    monkeypatch.setattr(smoke, 'aggregate_public_aggressiveness', reduce)
    arms = smoke.public_columns(replay, pd.DataFrame(dict(order_id=[10])))
    assert np.isnan(arms['b']['depth__dm01_exact_buy'])
    assert arms['c']['depth__dm01_exact_buy'] == arms['d']['depth__dm01_exact_buy'] == .3
    assert arms['b']['visible_initial_execution_share_buy'] == arms['c']['visible_initial_execution_share_buy'] == 1
    assert arms['d']['pure_t__orders_buy'] == 1


def test_whitelist_rejects_unknown_change_and_does_not_count_missing_as_a_difference():
    left = pd.DataFrame({'shared': [1., np.nan], 'depth': [.1, np.nan]})
    right = pd.DataFrame({'shared': [1., np.nan], 'depth': [np.nan, .3]})
    assert smoke.whitelist(left, right, {'depth'}) == dict(changed=['depth'], identical=['shared'])
    with pytest.raises(ValueError, match='shared'):
        smoke.whitelist(left, right.assign(shared=[2., np.nan]), {'depth'})
