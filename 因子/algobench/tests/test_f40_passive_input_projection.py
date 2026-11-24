import numpy as np
import pandas as pd
import pytest

from algobench import formal_structural_calibration as calibration


def inputs():
    sequence = np.arange(9, dtype=np.int64) + 1
    order_id = np.array([1, 2, 0, 3, 4, 0, 5, 6, 0], dtype=np.int64) + 2**54
    order_id[sequence % 3 == 0] = 0
    base = 2**54
    events = pd.DataFrame(dict(formal_view='evidence', etype=['order', 'order', 'trade'] * 3,
        event_pos=np.arange(9), seq=sequence,
        ts=pd.Timestamp('2026-03-19 09:30') + pd.to_timedelta(sequence, unit='ms'), qty=10,
        price_tick=100, order_id=order_id, bid_id=[0, 0, base+2, 0, 0, base+4, 0, 0, base+6],
        ask_id=[0, 0, base+1, 0, 0, base+3, 0, 0, base+5]))
    life = pd.DataFrame(dict(ord_type='L', order_id=np.arange(6) + base + 1,
        submit_seq=sequence[sequence % 3 != 0], side=['S', 'B'] * 3,
        submit_price_tick=[101, 99] * 3, pre_best_bid_tick=99., pre_best_ask_tick=101.))
    events['unused_raw'] = [[9, 8, 7]] * len(events)
    life['trade_events'] = [[dict(seq=1, qty=1)]] * len(life)
    events.attrs['diagnostic'] = ['retained']
    life.attrs['diagnostic'] = ['retained']
    return life, events


@pytest.mark.parametrize('layout', ['ordered', 'shuffled', 'future', 'no_limits', 'empty', 'duplicates'])
def test_passive_projection_preserves_complete_episode_consumer(monkeypatch, layout):
    life, events = inputs()
    if layout == 'shuffled':
        events = events.sample(frac=1, random_state=83)
    elif layout == 'future':
        events.loc[events.etype.eq('trade'), 'formal_view'] = 'future_forbidden'
    elif layout == 'no_limits':
        life['ord_type'] = 'M'
    elif layout == 'empty':
        events = events.iloc[:0]
        life = pd.DataFrame()
    elif layout == 'duplicates':
        events = pd.concat([events, events.iloc[[2]]])
    before_life, before_events = life.copy(deep=True), events.copy(deep=True)
    options = dict(episode_wall_seconds=1., episode_event_gap=5)
    actual = calibration.build_f40_trade_episodes(life, canonical_events=events, **options)
    with monkeypatch.context() as patch:
        patch.setattr(calibration, '_f40_passive_inputs', lambda life, events: (life, events))
        expected = calibration.build_f40_trade_episodes(life, canonical_events=events, **options)
    pd.testing.assert_frame_equal(actual[0], expected[0], check_exact=True)
    for left, right in zip(actual[1:], expected[1:], strict=True):
        np.testing.assert_array_equal(left.view(np.uint64), right.view(np.uint64))
    pd.testing.assert_frame_equal(life, before_life)
    pd.testing.assert_frame_equal(events, before_events)
    assert life.attrs == before_life.attrs and events.attrs == before_events.attrs


def test_projection_keeps_missing_event_contract_before_empty_lifecycle():
    life, events = inputs()
    with pytest.raises(KeyError, match='canonical events missing f40 columns'):
        calibration.build_f40_trade_episodes(pd.DataFrame(), canonical_events=events.drop(columns='qty'),
            episode_wall_seconds=1., episode_event_gap=5)


def test_projection_keeps_duplicate_order_rejection():
    life, events = inputs()
    with pytest.raises(ValueError, match='lifecycle order_id must be unique'):
        calibration.build_f40_trade_episodes(pd.concat([life, life.iloc[:1]]), canonical_events=events,
            episode_wall_seconds=1., episode_event_gap=5)


def test_immediate_passive_classification_respects_gaps_in_visible_coordinates():
    life, events = inputs()
    life.loc[life.side.eq('B'), 'submit_price_tick'] = 101
    events.loc[events.event_pos.ge(5), 'event_pos'] += 1
    result = calibration._f40_passive_trade_frame(life, events)
    assert result.order_id.to_list() == [2**54 + order for order in (4, 1, 3, 5)]
    assert result.trade_seq.to_list() == [6, 3, 6, 9]


def test_generated_episodes_preserve_identity_suffix_order_for_tied_trades():
    life, events = inputs()
    same_trade = events.iloc[[2]].loc[lambda frame: frame.index.repeat(23)].copy()
    same_trade['qty'] = np.resize([1e16, .1, 1., 2., 3.5, 13., .025], len(same_trade))
    events = pd.concat([events, same_trade], ignore_index=True)
    opts = dict(episode_wall_seconds=1., episode_event_gap=5)
    retained_trades = calibration._f40_passive_trade_frame(life, events)
    expected = calibration.build_f40_trade_episodes(life, passive_trades=retained_trades, **opts)
    actual = calibration.build_f40_trade_episodes(life, canonical_events=events, **opts)
    pd.testing.assert_frame_equal(actual[0], expected[0], check_exact=True)
    for actual_support, expected_support in zip(actual[1:], expected[1:], strict=True):
        assert actual_support.tobytes() == expected_support.tobytes()
