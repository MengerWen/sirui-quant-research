"""手算预期覆盖公共盘口消费者，测试不读取真实数据或运行因子。"""
import sys
from pathlib import Path
import pandas as pd
import pytest
from test_native_replay_migration import afternoon_market, DAY
from test_szse_replay_book import normalized, sweeping_limit
from algobench.paths import WORKSPACE_ROOT, ensure_reuse_paths
ensure_reuse_paths()
sys.path.insert(0,str(WORKSPACE_ROOT/'因子/clusterlob/src'))


def test_event_l1_and_lowlat_use_matching_completion_and_market_remainders():
    from algobench.bars import build_l1_series
    from lowlat.book_replay import replay_best_quotes
    source = normalized(afternoon_market())
    l1 = build_l1_series(source)
    low = replay_best_quotes(source)
    assert l1.loc[l1.seq.eq(4),'bidqty'].tolist() == [300]
    assert l1.loc[l1.seq.eq(5),'bidqty'].tolist() == [500]
    assert low.loc[low.seq.eq(5),'best_bid_before'].tolist() == [100100]
    sweep = build_l1_series(normalized(sweeping_limit()))
    assert sweep.loc[sweep.seq.eq(4),'bid'].tolist() == [99900]


def test_lifecycle_quote_metadata_observes_the_correct_own_best():
    from algobench.data import extend_lifecycle
    from lowlat.lifecycle import build_lifecycle
    events = normalized(afternoon_market())
    result = extend_lifecycle(events,build_lifecycle(events))
    assert result.loc[result.order_id.eq(20),'best_same_side_tick'].tolist() == [100100]
    assert result.loc[result.order_id.eq(20),'depth_rank'].tolist() == [1]


def test_cluster_historical_book_and_trade_prices_use_native_semantics():
    from clusterlob.book_state import replay_day
    source = normalized(afternoon_market()).rename(columns={'etype':'evtype','price_tick':'price_i'})
    result = replay_day(snapshot_engine_root=str(WORKSPACE_ROOT/'lv2_snapshot_workspace'),
        events=source,code='000001',date=DAY)
    assert result.midpoints.loc[result.midpoints.seq.eq(5),'best_bid_tick'].tolist() == [100100]
    assert result.quality['native_replay_contract'] == 'native-corrected-v1'
    sweep = normalized(sweeping_limit()).rename(columns={'etype':'evtype','price_tick':'price_i'})
    result = replay_day(snapshot_engine_root=str(WORKSPACE_ROOT/'lv2_snapshot_workspace'),
        events=sweep,code='000001',date=DAY)
    assert result.event_records.loc[result.event_records.seq.eq(5) & result.event_records.event_type.eq('trade'),'price_tick'].tolist() == [100000,100000]
    assert result.midpoints.loc[result.midpoints.seq.eq(5),'best_ask_tick'].tolist() == [100100]


def test_second_grid_never_reads_the_later_part_of_its_second():
    from test_szse_visible_tables import frames
    from algobench.bars import sample_bars
    source = frames([(1,1,'B',100,10.,'L','09:30:00'),
        (2,2,'S',100,10.02,'L','09:30:00'),
        (3,3,'B',100,10.01,'L','09:30:00.900')])
    bars = sample_bars(normalized(source),seconds=1)
    assert bars.loc[bars.bucket_ts.eq(pd.Timestamp(DAY+' 09:30:00')),'bid_1s'].tolist() == [100000]
    assert bars.loc[bars.bucket_ts.eq(pd.Timestamp(DAY+' 09:30:01')),'bid_1s'].tolist() == [100100]


def test_native_historical_replay_rejects_counterfactual_book_mutations():
    from clusterlob.book_state import replay_day
    source = normalized(afternoon_market()).rename(columns={'etype':'evtype','price_tick':'price_i'})
    with pytest.raises(ValueError,match='simulation'):
        replay_day(snapshot_engine_root=str(WORKSPACE_ROOT/'lv2_snapshot_workspace'),events=source,
            code='000001',date=DAY,synthetic_orders=pd.DataFrame({'data_time':[DAY+' 13:31:00']}))
