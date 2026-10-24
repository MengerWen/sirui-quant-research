"""研究回放适配与原生状态机的兼容入口。"""
from __future__ import annotations
from contextlib import contextmanager
import numpy as np
import pandas as pd
from .paths import ensure_reuse_paths
ensure_reuse_paths()
from snapshot.replay.szse import (
    REPLAY_VERSION, TEMPORAL_STATE_CONTRACT, replay_source_identity,
    ReplayPlan, ChannelClosureEvidence, SZSEReplayBook, initial_queue_evidence,
)


def observable_factor_windows(windows, prestate):
    """下游生命周期、候选及窗口支持复用前态同一次原生回放的公开投影。"""
    projection = prestate.attrs.get('szse_observable_projection')
    if not projection or windows.evidence_events.attrs.get('szse_observable_projection') == projection:
        return windows
    from .event_windows import EventWindows, CanonicalEventBlock
    from snapshot.replay.visible import project_observable_frame
    context = project_observable_frame(windows.context_events, projection)
    evidence = project_observable_frame(windows.evidence_events, projection)
    block = None
    if windows.canonical_block is not None:
        frame = pd.concat([context, evidence], ignore_index=True)
        block = CanonicalEventBlock(frame=frame,
            context_positions=np.arange(len(context), dtype=np.int64),
            evidence_positions=np.arange(len(context), len(frame), dtype=np.int64),
            future_positions=np.empty(0, dtype=np.int64), window_spec=windows.window_spec)
    return EventWindows(context, evidence, windows.future_forbidden, block, windows.window_spec)


def original_accelerator_frame(windows, serial, *, top_n=5, trade_lookback_ms=1000,
                               emitted_event_legs=('order','trade_bid','trade_ask','cancel')):
    """原B输入沿用加速前态，并与后态回放同时产生的前态逐值精确核对。"""
    from .event_prestate_accel import build_event_prestate_accelerated
    from .replay_options import ReplayOptions
    if windows.canonical_block is None:raise ValueError('accelerator certification requires canonical events')
    block=windows.canonical_block
    accelerated=build_event_prestate_accelerated(windows,block.frame.iloc[block.replay_positions],
        top_n=top_n,trade_lookback_ms=trade_lookback_ms,event_prestate_columns=tuple(serial.columns),
        emitted_event_legs=tuple(emitted_event_legs), replay_options=ReplayOptions())
    if accelerated is None:raise ValueError('original accelerator unavailable for exactness certification')
    accelerated.attrs=serial.attrs.copy()
    try:pd.testing.assert_frame_equal(accelerated,serial,check_exact=True)
    except AssertionError:
        columns=[column for column in accelerated if column not in serial or not accelerated[column].equals(serial[column])]
        raise ValueError('original accelerator parity differs: '+str(columns)) from None
    return accelerated,dict(passed=True,rows=len(serial),column_count=len(serial.columns))


@contextmanager
def replay_context(plan, *, fix_a, fix_c, post_state=False, certify_original=False):
    """显式替换本次引擎的前态入口；退出后恢复所有函数。"""
    from unittest.mock import patch
    from contextlib import ExitStack
    from . import (event_prestate, formal_engine, formal_window_states_v2,
                   formal_event_replay, formal_open5m_observation, depth_match_panel, algorithm_purpose_factors)
    native = event_prestate.build_event_prestate
    from .replay_options import ReplayOptions, MATCHING_EPISODES_REPLAY, LIMIT_EPISODES_REPLAY, ORIGINAL_REPLAY
    options = ReplayOptions(MATCHING_EPISODES_REPLAY if fix_c else
        LIMIT_EPISODES_REPLAY if fix_a else ORIGINAL_REPLAY, post_state)
    books = []
    def build(*args, **kwargs):
        book = SZSEReplayBook(plan, fix_a=fix_a, fix_c=fix_c, validate=False)
        books.append(book)
        kwargs.update(accelerated=False, _replay_book=book, _capture_post=post_state, replay_options=options)
        result=native(*args, **kwargs)
        if certify_original:
            if fix_a or fix_c:raise ValueError('original certification requires the original book')
            windows=args[0] if args else kwargs['windows']
            result,book.original_accelerator_parity=original_accelerator_frame(windows,result,
                top_n=int(kwargs.get('top_n',5)),trade_lookback_ms=int(kwargs.get('trade_lookback_ms',1000)),
                emitted_event_legs=kwargs.get('emitted_event_legs') or ('order','trade_bid','trade_ask','cancel'))
        return result
    original_window = formal_window_states_v2.build_window_states_v2
    original_grid = formal_open5m_observation.grid_from_causal_quote_rows
    original_depth = depth_match_panel.project_depth_match_events
    original_cancel_association = algorithm_purpose_factors._cancel_price_association
    def window(frame, **kwargs):
        if post_state:
            kwargs['_temporal_quote_rows'] = frame.attrs['szse_post_state_frame'].frame
        return original_window(frame, **kwargs)
    def grid(rows, **kwargs):
        holder = rows.attrs.get('szse_post_state_frame')
        if post_state and holder is not None:
            post = holder.frame.drop_duplicates('event_pos').set_index('event_pos')
            rows = post.loc[rows.event_pos].reset_index()
        return original_grid(rows, **kwargs)
    def cancel_association(lifecycle,frame,**kwargs):
        if post_state:
            kwargs['_endpoint_quote_rows']=frame.attrs['szse_post_state_frame'].frame
        return original_cancel_association(lifecycle,frame,**kwargs)
    def depth_replay(windows, *, top_n, event_prestate_columns, emitted_event_legs,
                     include_future=False, numeric_order_prestate=False, **kwargs):
        from .event_prestate_accel import CompactDepthCheckpoints
        book = SZSEReplayBook(plan, fix_a=fix_a, fix_c=fix_c, validate=False)
        book.capture_checkpoints = True
        pre = native(windows, top_n=top_n, projected_columns=event_prestate_columns,
            emitted_event_legs=emitted_event_legs, accelerated=False, _replay_book=book, replay_options=options)
        times = np.asarray([r[0] for r in book.checkpoints], dtype=np.int64)
        seq = np.asarray([r[1] for r in book.checkpoints], dtype=np.int64)
        states = np.asarray([r[2] for r in book.checkpoints], dtype=np.int64)
        return pre, CompactDepthCheckpoints(times, seq, states)
    def depth(events, **kwargs):
        kwargs['compact'] = False
        return original_depth(events, **kwargs)
    with ExitStack() as stack:
        stack.enter_context(patch.object(formal_engine, 'build_event_prestate', build))
        stack.enter_context(patch.object(formal_event_replay, 'build_event_prestate', build))
        stack.enter_context(patch.object(formal_window_states_v2, 'build_window_states_v2', window))
        stack.enter_context(patch.object(formal_open5m_observation, 'grid_from_causal_quote_rows', grid))
        stack.enter_context(patch.object(algorithm_purpose_factors, '_cancel_price_association', cancel_association))
        stack.enter_context(patch.object(depth_match_panel, 'build_event_prestate_with_depth_accelerated', depth_replay))
        stack.enter_context(patch.object(depth_match_panel, 'project_depth_match_events', depth))
        yield books
