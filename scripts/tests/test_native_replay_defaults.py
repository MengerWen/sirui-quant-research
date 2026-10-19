"""默认合同在公开回放与正式引擎中的传播。"""
import pytest
import pandas as pd
from types import SimpleNamespace
from algobench.replay_options import ReplayOptions
from test_native_replay_migration import (
    numeric_kernel, EngineConfig, build_event_prestate,
    split_event_windows, canonicalize_event_block, normalized, sweeping_limit,
)


def test_formal_engine_default_enables_correct_post_holding_and_execution_prices():
    options = EngineConfig().replay_options
    assert options.post_event_hold and options.execution_prices
    assert options.version != 'original'



@pytest.mark.parametrize('accelerated', [False, True])
def test_public_prestate_default_corrects_the_actual_trade_prestate(numeric_kernel, accelerated):
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    result = build_event_prestate(windows, accelerated=accelerated)
    trade = result.loc[result.seq.eq(5) & result.event_leg.eq('trade_bid')].iloc[0]
    assert trade.best_bid_tick_pre == 99900
    assert trade.trade_price_tick == 100000
    assert result.attrs['szse_post_event_hold'] is True


@pytest.mark.parametrize('mode', ['legacy', 'fused', 'shadow'])
def test_explicit_original_survives_the_shared_replay_wrapper(numeric_kernel, mode):
    from algobench.formal_event_replay import build_formal_event_replay
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    result = build_formal_event_replay(windows, mode=mode, replay_options=ReplayOptions()).event_prestate
    assert result.loc[result.seq.eq(5), 'best_bid_tick_pre'].eq(100100).all()
    assert 'trade_price_tick' not in result


def test_worker_cache_separates_native_default_and_explicit_original(monkeypatch, tmp_path):
    from algobench import formal_panel, formal_scorers
    monkeypatch.setattr(formal_panel.PreregisterCatalog, 'from_path', lambda *a, **kw: object())
    monkeypatch.setattr(formal_scorers, 'build_formal_scorer_registry', lambda: {})
    monkeypatch.setattr(formal_panel, 'FormalFactorEngine', lambda **kw: SimpleNamespace(**kw))
    formal_panel._cached_engine.cache_clear()
    try:
        args = (str(tmp_path), 'registry', None, 'evaluation', 'sufficient')
        native = formal_panel._cached_engine(*args)
        original = formal_panel._cached_engine(*args, replay_options=ReplayOptions())
        assert native.config.replay_options.execution_prices
        assert original.config.replay_options == ReplayOptions()
        assert native.config.config_hash != original.config.config_hash
    finally:
        formal_panel._cached_engine.cache_clear()


def test_worker_payload_keeps_the_explicit_replay_contract_after_pickle(monkeypatch, tmp_path):
    import pickle
    from algobench import formal_panel
    monkeypatch.setattr(formal_panel, 'persisted_artifacts', lambda *args: frozenset())
    consumer = formal_panel.FormalPanelConsumer(cfg=SimpleNamespace(), output_root=tmp_path,
        replay_options=ReplayOptions('szse-matching-episodes-v2', True))
    assert pickle.loads(pickle.dumps(consumer)).replay_options == consumer.replay_options


@pytest.mark.parametrize('accelerated', [False, True])
def test_native_replay_rejects_a_plan_built_from_different_source_values(numeric_kernel, accelerated):
    from test_szse_replay_production import market_source
    from algobench.szse_replay import ReplayPlan
    original = market_source()
    plan = ReplayPlan.from_tables(*original, day='2026-06-30')
    changed = tuple(frame.copy() for frame in original)
    for frame in changed[:2]:
        frame.loc[frame.price.gt(0), 'price'] += .01
    windows = split_event_windows(canonicalize_event_block(normalized(changed)))
    with pytest.raises(ValueError, match='source.*identity'):
        build_event_prestate(windows, accelerated=accelerated, replay_plan=plan)


def test_native_replay_requires_a_cutoff_matching_block_closure(numeric_kernel):
    from test_szse_visible_tables import frames
    from algobench.szse_replay import ReplayPlan, ChannelClosureEvidence
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    plan = ReplayPlan.from_tables(*source, day='2026-06-30')
    with pytest.raises(ValueError, match='terminal|closure'):
        build_event_prestate(windows, replay_plan=plan)
    witness = frames([(4, 40, 'B', 100, 9.9, 'L', '09:34:59.950')])[0]
    witness['code'] = '000002'
    evidence = ChannelClosureEvidence.from_tables(pd.concat([source[0], witness]), source[1], source[2])
    result = build_event_prestate(windows, replay_plan=plan.with_channel_closures(evidence))
    assert result.attrs['szse_post_state_frame'].frame.bid_prices_topn_pre.iloc[-1] == [100000]


def test_channel_closure_proof_is_bound_to_the_same_trading_day():
    from test_szse_visible_tables import frames
    from algobench.szse_replay import ReplayPlan, ChannelClosureEvidence
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])
    plan = ReplayPlan.from_tables(*source, day='2026-06-30')
    witness = frames([(4, 40, 'B', 100, 9.9, 'L', '09:34:59.950')])[0]
    for frame in (*source, witness):
        frame['data_time'] = pd.to_datetime(frame.data_time) + pd.Timedelta(days=1)
    evidence = ChannelClosureEvidence.from_tables(pd.concat([source[0], witness]), source[1], source[2])
    with pytest.raises(ValueError, match='closure.*date|date.*closure'):
        plan.with_channel_closures(evidence)


@pytest.mark.parametrize('accelerated',[False,True])
def test_native_default_validates_limit_prices_during_opening_match(numeric_kernel,accelerated):
    from test_szse_visible_tables import frames
    source = frames([(1,1,'B',100,10.,'L','09:24:00'),
        (2,2,'S',100,9.,'L','09:24:00')],[(3,1,2,100,11.,'N','09:25:00')])
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    with pytest.raises(ValueError,match='limit_price'):
        build_event_prestate(windows,accelerated=accelerated)
