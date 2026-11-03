from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3a as m

DAY = '2026-10-22'


def sample():
    rows = []
    for stamp in pd.date_range(DAY+' 09:19:57', DAY+' 09:34:57', freq='3s'):
        row = dict.fromkeys(m.COLUMNS, 0)
        row.update(code='000001', source_event_time=stamp, source_time_basis='x', run_id='y',
                   open_price=10., last_price=10., high_price=10.1, low_price=9.9, total_volume=1000., num_trades=1.)
        auction = stamp < pd.Timestamp(DAY+' 09:25')
        for i in range(1, 6):
            row.update({f'bid_price_{i}':10. if auction else 10.-i*.01,
                        f'ask_price_{i}':10. if auction else 10.+i*.01,
                        f'bid_qty_{i}':100., f'ask_qty_{i}':100.})
        if auction: row.update(bid_qty_2=30., ask_qty_2=10.)
        rows.append(row)
    return pd.DataFrame(rows)


def test_auction_and_book_units_and_future_cutoff():
    raw = sample()
    got, arrays = m.opening(raw, DAY, 9., 11.)
    assert got['U'] == 20 and got['M'] == 100
    assert got['auction_open'] == 10 and got['auction_volume'] == 1000
    assert got['flips'] == got['wiggle'] == got['efficiency'] == 0
    assert got['book_valid'] == 100
    assert got['depth_qty'] == 1000
    assert got['depth'] == pytest.approx(10000)
    assert got['spread'] == pytest.approx(20)
    future = raw.tail(1).copy()
    future['source_event_time'] = pd.Timestamp(DAY+' 09:35')
    future.loc[:, list(m.NUMERIC)] = 123456.
    actual, changed = m.opening(pd.concat([raw, future]), DAY, 9., 11.)
    assert actual == got
    for k in arrays: np.testing.assert_array_equal(arrays[k], changed[k])


def test_real_empty_side_differs_from_missing_quote():
    f = sample().tail(1)
    f.loc[:, ['bid_price_1', 'bid_qty_1']] = 0.
    visible, bp, ap, be, ae = m.bbo(f)
    assert visible[0] and be[0] and ap[0]
    f.loc[:, 'bid_qty_1'] = np.nan
    assert not m.bbo(f)[0][0]


def test_simultaneous_contradictory_states_fail_closed():
    f = sample().tail(1)
    other = f.copy()
    other['bid_qty_1'] += 1
    with pytest.raises(ValueError, match='conflicting simultaneous'):
        m.canonical(pd.concat([f, other]), DAY, '09:15:00', '09:35:00')


def test_closing_uses_volume_price_and_real_empty_side():
    f = sample().tail(1).copy()
    f['source_event_time'] = pd.Timestamp(DAY+' 15:00:01')
    f.loc[:, ['bid_price_1', 'bid_qty_1']] = 0.
    r = m.closing(f, DAY, 10., 1000., 200.)
    assert r['close_reason'] == 'qualified' and r['close_U'] == -100.
    assert m.closing(f, DAY, 10., 999., 200.)['close_reason'] == 'volume'
    assert m.closing(f, DAY, 10., np.nan, 200.)['close_reason'] == 'minute_contract_unavailable'


def test_strict_grid_and_staleness():
    f = m.canonical(sample(), DAY, '09:15:00', '09:25:00')
    q, good = m.grid(f, DAY, '09:20:00', 5, 60, 15, strict=True)
    assert (q.loc[good, 'source_event_time'].to_numpy() < pd.date_range(DAY+' 09:20', periods=60, freq='5s').to_numpy()[good]).all()
    old = f.iloc[:1]
    assert m.grid(old, DAY, '09:24:00', 5, 12, 15, strict=True)[1].sum() == 0


def test_acquisition_projection_cannot_approve_unmeasured_stages():
    from run_factor_candidates_batch3a import acquisition_projection
    dates = [str(i) for i in range(5)]
    pilot = dict(dates=dates, pool_rows=764*5000, all_turnover=764., turnover={d:1. for d in dates})
    def rows(seconds):
        return [dict(date=d, pool_rows=5000, wall_seconds=seconds, cpu_seconds=seconds*.8,
                     events=[dict(elapsed_seconds=seconds*.2, wall_seconds=seconds*.9)]) for d in dates]
    slow = acquisition_projection(pilot, rows(180.))
    assert slow['status'] == 'stopped_over_12h'
    assert slow['acquisition_estimates']['fastest_observed_stock_day_seconds'] == 68760.
    fast = acquisition_projection(pilot, rows(10.))
    assert fast['status'] == 'remaining_stages_required' and not fast['full_admission']
    with pytest.raises(ValueError, match='five completed'):
        acquisition_projection(pilot, rows(10.)[:-1])


def test_signed_eight_hour_native_predicate_and_event_normalization():
    import run_factor_candidates_batch3a as r
    from snapshot import io as gateway
    from snapshot.external_snapshot import external_gateway
    from algobench.factor_candidates_gap import normalized_snapshots
    key = 'SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP|66b36c8d15da442894799a5058209f90'
    with external_gateway(DAY, m.COLUMNS, history=False, date_column='date', physical={}, clock_rules={key:8}):
        p = r.QueryPlan.for_research(DAY, ['000001'], tables=('snapshot',), columns_by_table={'snapshot':m.COLUMNS},
            data_time_intervals_by_table={'snapshot':(r.DataTimeInterval(DAY+' 09:15:00', DAY+' 09:35:00'),)})
        sql = gateway.build_select_sql(p.code_range_spec('snapshot', ['000001']))
    assert "date = '2026-10-22'" in sql
    assert "source_event_time >= '2026-10-22 17:15:00'" in sql
    assert "source_event_time < '2026-10-22 17:35:00'" in sql
    assert "code >= '000001' AND code <= '000001'" in sql
    assert ' OFFSET ' not in sql and ' ORDER BY ' not in sql
    f = sample().head(1).copy()
    f['source_time_basis'], f['run_id'] = key.split('|')
    expected = f.source_event_time.copy()
    f['source_event_time'] += pd.Timedelta(hours=8)
    pd.testing.assert_series_equal(normalized_snapshots(f, {key:8}).source_event_time, expected)
