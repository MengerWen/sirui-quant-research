"""从公开入口核对全天盘口、默认合同与源身份。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames
from test_szse_replay_book import normalized, sweeping_limit
from test_szse_replay_production import numeric_kernel
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_engine import EngineConfig
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream
from snapshot.sessions import iter_time_grid
from snapshot.snapshot import build_snapshots


DAY = '2026-06-30'


def afternoon_market():
    return frames([(1, 1, 'B', 1000, 10., 'L', '09:24:00'),
        (2, 2, 'S', 500, 10.01, 'L', '09:24:00'),
        (3, 10, 'B', 800, 0., 'M', '13:30:00'),
        (5, 20, 'B', 200, 0., 'U', '13:30:01')],
        [(4, 10, 2, 500, 10.01, 'N', '13:30:00')])


def test_public_snapshot_keeps_afternoon_market_remainder_and_following_own_best(monkeypatch):
    times = pd.to_datetime([DAY+' 13:30:00', DAY+' 13:30:01'])
    monkeypatch.setattr('snapshot.snapshot.trading_grid', lambda *args, **kw: times)
    result = build_snapshots(build_event_stream(*afternoon_market()), code='000001', date=DAY)
    assert result.b1.tolist() == [100100, 100100]
    assert result.b1_v.tolist() == [300, 500]
    assert result.attrs['snapshot_replay_contract'] == 'native-corrected-v1'


def test_full_day_plan_does_not_classify_closing_auction_as_initial_aggression():
    source = frames([(1, 1, 'B', 100, 12., 'L', '14:58:00'),
        (2, 2, 'S', 100, 11., 'L', '14:58:00')],
        [(3, 1, 2, 100, 11.5, 'N', '15:00:00.050')])
    plan = ReplayPlan.from_tables(*source, day=DAY, cutoff=pd.Timestamp(DAY)+pd.Timedelta(days=1))
    assert all(row.initial_quantity == 0 for row in plan.orders.values())
    book = SZSEReplayBook(plan)
    for e in normalized(source).itertuples(index=False):
        book.begin_event(e)
        if e.etype == 'order':
            book.apply_order(e.order_id, e.side, e.price_tick, e.qty, e.ord_type)
        else:
            book.apply_trade(e.bid_id, e.ask_id, e.qty)
        book.finish_event()
    assert not book.counts
    assert book.totals() == (0, 0)


def test_snapshot_default_includes_observed_closing_match_without_retiming_it(monkeypatch):
    source = frames([(1, 1, 'B', 100, 12., 'L', '14:58:00'),
        (2, 2, 'S', 100, 11., 'L', '14:58:00')],
        [(3, 1, 2, 100, 11.5, 'N', '15:00:00.050')])
    monkeypatch.setattr('snapshot.snapshot.trading_grid',
        lambda *args, **kw: pd.DatetimeIndex([DAY+' 15:00:00']))
    result = build_snapshots(build_event_stream(*source), code='000001', date=DAY)
    assert result.iloc[0].cum_vol == 0
    assert result.iloc[-1]['dt'] == pd.Timestamp(DAY+' 15:00:00.050')
    assert result.iloc[-1].cum_vol == 100


@pytest.mark.parametrize('grid_ms', [0, -100])
def test_nonpositive_grid_is_rejected_before_first_yield(grid_ms):
    with pytest.raises(ValueError, match='positive'):
        next(iter_time_grid(DAY, grid_ms=grid_ms))


@pytest.mark.parametrize('field', ['code', 'date'])
def test_snapshot_rejects_mislabelled_source_identity(monkeypatch, field):
    events = build_event_stream(*sweeping_limit())
    monkeypatch.setattr('snapshot.snapshot.trading_grid',
        lambda *args, **kw: pd.DatetimeIndex([DAY+' 09:30:01']))
    args = dict(code='000001', date=DAY)
    args[field] = '000002' if field == 'code' else '2026-06-29'
    with pytest.raises(ValueError, match='identity|date|security'):
        build_snapshots(events, **args)






def test_explicit_original_retains_its_historical_identity():
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    result = build_event_prestate(windows, replay_options=ReplayOptions(), accelerated=False)
    assert result.loc[result.seq.eq(5), 'best_bid_tick_pre'].eq(100100).all()
    assert 'trade_price_tick' not in result


def test_resume_rejects_legacy_or_unidentified_snapshots(tmp_path):
    from snapshot.snapshot import read_snapshot_for_resume
    path = tmp_path / 'old.parquet'
    pd.DataFrame({'dt': [pd.Timestamp(DAY+' 09:30:00')], 'b1': [100000]}).to_parquet(path)
    with pytest.raises(ValueError, match='contract|identity'):
        read_snapshot_for_resume(path, code='000001', date=DAY, grid_ms=100, top_n=5, price_scale=10000)


def test_cli_skip_existing_rejects_an_old_snapshot_before_any_data_read(tmp_path, monkeypatch):
    from snapshot import cli
    path = tmp_path / 'legacy.parquet'
    pd.DataFrame(dict(dt=[pd.Timestamp(DAY+' 09:30:00')], phase=['cont'],
        b1=[100000], a1=[100100], b1_v=[100], a1_v=[100])).to_parquet(path)
    monkeypatch.setattr(cli, '_sample_path', lambda *args: path)
    monkeypatch.setattr(cli, 'build_day_snapshots', lambda *a, **kw: pytest.fail('cannot query or rebuild during resume identity rejection'))
    with pytest.raises(ValueError, match='contract|identity'):
        cli.main(['--output-root', str(tmp_path), 'build-day', '--code', '000001', '--date', DAY, '--skip-existing'])


def test_reference_compatibility_replays_the_correct_afternoon_book():
    from snapshot.validate import validate_against_ref_eventwise
    reference = dict(dt=pd.Timestamp(DAY+' 13:30:01'), volume=500)
    for side in ('a', 'b'):
        for level in range(1, 6):
            reference[f'{side}{level}_i'] = 0
            reference[f'{side}{level}_v'] = 0
    reference.update(b1_i=100100, b1_v=500, b2_i=100000, b2_v=1000)
    detail, summary = validate_against_ref_eventwise(build_event_stream(*afternoon_market()),
        pd.DataFrame([reference]), window_ms=0)
    assert detail.matched.tolist() == [True]
    assert summary['replay_contract'] == 'native-corrected-v1'
    assert summary['proof_kind'] == 'reference-event-cut-compatibility'


def test_resume_binds_native_code_and_sampling_identity(tmp_path):
    from snapshot.snapshot import read_snapshot_for_resume, write_snapshots
    from snapshot.paths import DEFAULT_OUTPUT_ROOT
    path = DEFAULT_OUTPUT_ROOT / 'sample' / (tmp_path.name+'-native.parquet')
    result = build_snapshots(build_event_stream(*afternoon_market()), code='000001', date=DAY,
        grid_ms=3000, sample_times=pd.DatetimeIndex([DAY+' 13:30:01']))
    try:
        write_snapshots(result, path)
        found = read_snapshot_for_resume(path, code='000001', date=DAY, grid_ms=3000, top_n=5, price_scale=10000,
            sample_times=pd.DatetimeIndex([DAY+' 13:30:01']))
        assert found.b1_v.tolist() == [500]
        with pytest.raises(ValueError, match='identity'):
            read_snapshot_for_resume(path, code='000002', date=DAY, grid_ms=3000, top_n=5, price_scale=10000,
                sample_times=pd.DatetimeIndex([DAY+' 13:30:01']))
        result.attrs['snapshot_code_identity'] = 'wrong-source'
        result.to_parquet(path, index=False)
        with pytest.raises(ValueError, match='identity'):
            read_snapshot_for_resume(path, code='000001', date=DAY, grid_ms=3000, top_n=5, price_scale=10000,
                sample_times=pd.DatetimeIndex([DAY+' 13:30:01']))
    finally:
        path.unlink(missing_ok=True)


def test_full_day_source_pages_disjoint_intervals_and_preserves_every_native_row(monkeypatch):
    from snapshot import query_plan
    from snapshot.snapshot import read_snapshot_source_day
    source = afternoon_market()
    plans = []
    def loader(plan, **kwargs):
        plans.append(plan)
        interval = plan.data_time_intervals_by_table['order'][0]
        lo,hi = interval.start_inclusive,interval.end_exclusive
        frames = {name:{'000001':frame.loc[pd.to_datetime(frame.data_time).ge(pd.Timestamp(lo)) &
            pd.to_datetime(frame.data_time).lt(pd.Timestamp(hi))].copy()}
            for name,frame in zip(('order','trade','cancel'),source)}
        return query_plan.RawDaySlice(plan=plan,table_frames=frames)
    monkeypatch.setattr(query_plan,'load_raw_day',loader)
    found = read_snapshot_source_day(DAY,('000001',)).for_code('000001')
    assert len(plans) == 5
    for actual,expected in zip(found,source):
        pd.testing.assert_frame_equal(actual.sort_values('seq').reset_index(drop=True),expected.sort_values('seq').reset_index(drop=True))


def test_call_auction_execution_cannot_violate_either_order_limit():
    source = frames([(1,1,'B',100,10.,'L','09:24:00'),
        (2,2,'S',100,9.,'L','09:24:00')],[(3,1,2,100,11.,'N','09:25:00')])
    with pytest.raises(ValueError,match='limit_price'):
        build_snapshots(build_event_stream(*source),code='000001',date=DAY,
            sample_times=pd.DatetimeIndex([DAY+' 09:25:00']))


def test_snapshot_resume_checks_the_requested_auction_reference(tmp_path):
    from snapshot.snapshot import read_snapshot_for_resume
    times = pd.DatetimeIndex([DAY+' 13:30:01'])
    result = build_snapshots(build_event_stream(*afternoon_market()),code='000001',date=DAY,
        sample_times=times,prev_close_i=100000)
    path = tmp_path/'reference.parquet'
    result.to_parquet(path,index=False)
    with pytest.raises(ValueError,match='prev_close_i'):
        read_snapshot_for_resume(path,code='000001',date=DAY,grid_ms=100,top_n=5,
            price_scale=10000,sample_times=times,prev_close_i=90000)


def test_universe_entry_forwards_each_security_auction_reference(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from snapshot import cli, snapshot as module
    source = afternoon_market()
    raw = SimpleNamespace(codes=('000001','300750'),for_code=lambda code:source)
    monkeypatch.setattr(module,'read_snapshot_source_day',lambda *args,**kwargs:raw)
    monkeypatch.setattr(cli,'_resolve_prev_close_i',lambda code,*args,**kwargs:100000 if code == '000001' else 200000)
    received = {}
    def build(*args,code,prev_close_i,**kwargs):
        received[code] = prev_close_i
        return pd.DataFrame()
    monkeypatch.setattr(cli,'build_snapshots_from_tables',build)
    monkeypatch.setattr(cli,'write_snapshots',lambda *args:None)
    assert cli.main(['--output-root',str(tmp_path),'build-day-universe','--date',DAY,
        '--codes','000001,300750']) == 0
    assert received == {'000001':100000,'300750':200000}
