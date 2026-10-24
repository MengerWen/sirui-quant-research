"""未读取后态的消费者共用数值回放；读取时仍获得完整同值后态。"""
from pathlib import Path
import sys
import pickle

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_szse_replay_production import numeric_kernel, market_source
from test_szse_visible_tables import b_case
from test_szse_replay_book import normalized
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate, _PostStateFrame
from algobench.replay_options import ReplayOptions


@pytest.mark.parametrize('source', [market_source, b_case])
def test_projected_replay_materializes_complete_post_only_when_read(numeric_kernel, monkeypatch, source):
    from algobench import event_prestate_accel
    from algobench.event_prestate import PAIR_CANDIDATE_PRESTATE_COLUMNS, PAIR_CANDIDATE_PRESTATE_LEGS
    windows = split_event_windows(canonicalize_event_block(normalized(source())))
    calls = []
    materialize = event_prestate_accel._materialize
    def observe(*args, **kwargs):
        calls.append(True)
        return materialize(*args, **kwargs)
    monkeypatch.setattr(event_prestate_accel, '_materialize', observe)
    actual = build_event_prestate(windows, replay_options=ReplayOptions.corrected(),
        projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS, emitted_event_legs=PAIR_CANDIDATE_PRESTATE_LEGS)
    assert len(calls) == 1
    holder = actual.attrs['szse_post_state_frame']
    assert holder == holder
    assert len(calls) == 1
    post = holder.frame
    assert len(calls) == 2
    assert holder.frame is post
    with monkeypatch.context() as eager:
        eager.setattr(_PostStateFrame, 'deferred', classmethod(
            lambda cls, factory, *args, projection_factory=None, **kwargs: cls(factory(*args, **kwargs))))
        reference = build_event_prestate(windows, replay_options=ReplayOptions.corrected(),
            projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS,
            emitted_event_legs=PAIR_CANDIDATE_PRESTATE_LEGS)
    pd.testing.assert_frame_equal(post, reference.attrs['szse_post_state_frame'].frame, check_exact=True)


def test_post_holder_keeps_pickle_and_equality_contract():
    original = _PostStateFrame(pd.DataFrame({'x': [1, 2]}))
    restored = pickle.loads(pickle.dumps(original))
    assert original == restored
    restored.frame.loc[0, 'x'] = 3
    assert not original == restored
    deferred = _PostStateFrame.deferred(pd.DataFrame, {'x': [1, 2]})
    assert pickle.loads(pickle.dumps(deferred)) == original
    legacy = _PostStateFrame.__new__(_PostStateFrame)
    legacy.__setstate__({'frame': original.frame})
    assert legacy == original


def test_calibration_defers_numeric_post_until_requested_and_keeps_the_input_snapshot(numeric_kernel, monkeypatch):
    from dataclasses import replace
    from algobench import event_prestate_accel
    from algobench.event_prestate import PAIR_CANDIDATE_PRESTATE_COLUMNS, PAIR_CANDIDATE_PRESTATE_LEGS
    from run_open5m_kernel_calibration_szse_history import build_calibration_event_block
    raw = market_source()
    block = build_calibration_event_block(*raw, date='2026-06-30', code='000001', include_preopen_context=True)
    calls = []
    fifo_modes = []
    replay = event_prestate_accel._compiled_replay
    def observe(*args):
        calls.append(bool(args[-1]))
        fifo_modes.append(args[-2])
        return replay(*args)
    monkeypatch.setattr(event_prestate_accel, '_compiled_replay', observe)
    kwargs = dict(replay_options=ReplayOptions.corrected(),
        projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS, emitted_event_legs=PAIR_CANDIDATE_PRESTATE_LEGS)
    reference = build_event_prestate(split_event_windows(replace(block, deferred_post_state=False)), **kwargs)
    actual = build_event_prestate(split_event_windows(block), **kwargs)
    assert calls == [True, False]
    assert fifo_modes == [True, False]
    block.frame['qty'] = block.frame.qty + 10
    pd.testing.assert_frame_equal(actual, reference, check_exact=True)
    pd.testing.assert_frame_equal(actual.attrs['szse_post_state_frame'].frame,
        reference.attrs['szse_post_state_frame'].frame, check_exact=True)
    # 两个完整读取分别补齐未保留的TopN列表，数值后态仍逐值一致。
    assert calls == [True, False, True, True]
    assert fifo_modes == [True, False, True, True]
