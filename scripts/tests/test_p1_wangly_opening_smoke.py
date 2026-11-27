"""Factor-only opening smoke tests with synthetic publication evidence."""
from pathlib import Path
from types import SimpleNamespace
import json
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


def test_full_study_dry_run_has_72_frozen_dates_without_accessing_live_inputs(monkeypatch, capsys):
    def reject_live_io():
        pytest.fail('dry run accessed the account')

    monkeypatch.setattr(smoke, 'account_sql_limit', reject_live_io)
    smoke.main(['--full-study', '--dry-run'])
    result = json.loads(capsys.readouterr().out)
    assert result['full_pool'] and result['queries'] == 0
    assert len(set(result['days'])) == 72
    assert result['days'][0] == '2024-07-03'
    assert result['days'][-1] == '2026-10-27'
    assert set(result['dispatch_order']) == set(result['days'])
    schedule, _ = smoke.full_schedule()
    gate = [row for row in schedule if row['date'] in result['dispatch_order'][:8]]
    assert len({(row['cohort'], row['stratum'].endswith('/extreme')) for row in gate}) == 8


def test_recover_atomic_daily_receipts_and_reject_modified_payload(monkeypatch, tmp_path):
    schedule, queue = smoke.full_schedule()
    processed = []
    monkeypatch.setattr(smoke, 'VersioningObjects', object)
    monkeypatch.setattr(smoke, 'day_source_hashes', lambda day, _: {'feature': day})
    monkeypatch.setattr(smoke, 'cgroup_sample', lambda: {
        'scope': 'guard-fake.scope', 'current_bytes': smoke.GIB,
        'memory_events': {}, 'cpu_seconds': 20,
    })
    monkeypatch.setattr(smoke, 'ProcessPoolExecutor', lambda **_: DummyPool())

    def compute(day, *args):
        if len(processed) == 9:
            raise KeyboardInterrupt
        processed.append(day)
        return dict(source_sha256={'feature': day}, sample_stocks=3, pool_stocks=3,
                    day_seconds=25, sql_queries=2)

    monkeypatch.setattr(smoke, 'compute_day', compute)
    args = (tmp_path, schedule, queue, ({'features': 'sentinel'},), 12, {'abi': 3})
    with pytest.raises(KeyboardInterrupt):
        smoke.run_full_study(*args, smoke.active_monotonic())
    assert len(list((tmp_path / 'daily_receipts').glob('*.json'))) == 9
    assert json.loads((tmp_path / 'study.json').read_bytes())['speed_gate']['passed']

    reused = processed.copy()
    monkeypatch.setattr(smoke, 'compute_day', lambda day, *args: {
        'source_sha256': {'feature': day}, 'pool_stocks': 3, 'sample_stocks': 3,
        'day_seconds': 25, 'sql_queries': 2,
    } if day not in reused else pytest.fail('recomputed an already verified date'))
    smoke.run_full_study(*args, smoke.active_monotonic())
    study = json.loads((tmp_path / 'study.json').read_bytes())
    assert study['complete'] and study['reused_days'] == sorted(reused)
    assert len(study['receipt_sha256']) == 72
    path = tmp_path / 'daily_receipts' / f'{reused[0]}.json'
    receipt = json.loads(path.read_bytes())
    receipt['summary']['sql_queries'] += 1
    path.write_text(json.dumps(receipt), encoding='utf-8')
    with pytest.raises(ValueError, match='checkpoint integrity'):
        smoke.run_full_study(*args, smoke.active_monotonic())


class DummyPool:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


def test_eight_day_gate_stops_on_wall_clock_or_growing_residency():
    def evaluate(seconds, last_bytes):
        receipts = [dict(day_seconds=seconds, scoped_cpu_seconds=100,
                         cgroup=dict(current_bytes=smoke.GIB if i < 4 else last_bytes,
                                     memory_events={})) for i in range(8)]
        return smoke.speed_gate(receipts, 72, {}, 30)

    assert evaluate(100, smoke.GIB)['passed']
    assert not evaluate(165, smoke.GIB)['passed']
    assert evaluate(100, 3 * smoke.GIB)['sustained_growth']
    assert not evaluate(100, 3 * smoke.GIB)['passed']
