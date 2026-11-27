"""Full scientific fingerprints distinguish schema, missingness and bit changes."""
from pathlib import Path
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_sse_production_efficiency import digest, frame_digest, reconstruction_digest
from test_sse_cutoff_closure import tail
from certify_sse_native_replay_r2 import SPEC
from algobench.sse_reconstruction import reconstruct_sse_orders


def test_frame_hash_covers_order_dtype_attrs_nulls_and_float_bits():
    frame = pd.DataFrame({'a': [0.0, np.nan], 'b': pd.array([1, None], dtype='Int64')})
    reference = frame_digest(frame)
    assert reference == frame_digest(frame.copy(deep=True))
    changed = frame.copy()
    changed.attrs['contract'] = 'v1'
    assert reference != frame_digest(changed)
    assert reference != frame_digest(frame[['b', 'a']])
    assert reference != frame_digest(frame.astype({'b':'Float64'}))
    changed = frame.copy()
    changed.loc[0,'a'] = -0.0
    assert reference != frame_digest(changed)
    changed = frame.copy()
    changed['b'] = pd.array([None,1],dtype='Int64')
    assert reference != frame_digest(changed)


def test_nested_hash_ignores_object_sharing_and_keeps_container_types():
    stamp = pd.Timestamp('2026-06-30 09:30:00')
    assert digest([stamp,stamp]) == digest([pd.Timestamp(stamp),pd.Timestamp(str(stamp))])
    assert digest([1,2]) != digest((1,2))


def test_reconstruction_hash_includes_every_order_field_and_diagnostic():
    value = reconstruct_sse_orders(tail(),window_spec=SPEC)
    before = reconstruction_digest(value)
    value.orders[2].observed_qty += 1
    after = reconstruction_digest(value)
    assert before['orders'] != after['orders']
    assert before['checkpoints'] == after['checkpoints']


def test_prestate_hash_covers_nested_post_state_attrs():
    from algobench.event_prestate import build_event_prestate
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    windows = split_event_windows(canonicalize_event_block(tail(),window_spec=SPEC))
    value = build_event_prestate(windows,top_n=10,trade_lookback_ms=1000,accelerated=True)
    before = frame_digest(value)
    assert before == frame_digest(value.copy())
    post = value.attrs['szse_post_state_frame'].frame
    post.iloc[0,0] = 'different-day'
    assert before != frame_digest(value)


def test_complete_quote_timer_preserves_every_reconstruction_field():
    import inspect
    import itertools
    import algobench.sse_reconstruction as reconstruction
    from verify_sse_production_efficiency import timed_quote_function
    accumulator = [0,0]
    namespace = dict(vars(reconstruction),_quote_clock=itertools.count().__next__,_quote_acc=accumulator)
    timed_quote_function(inspect.getsource(reconstruction.reconstruct_sse_orders),namespace)
    expected = reconstruct_sse_orders(tail(),window_spec=SPEC,accelerated=False)
    actual = namespace['reconstruct_sse_orders'](tail(),window_spec=SPEC,accelerated=False)
    assert reconstruction_digest(expected) == reconstruction_digest(actual)
    assert accumulator[0] > 0 and accumulator[1] == 2*(len(actual.events)+1)


def test_default_checkpoint_is_exact_two_level_projection_of_top_ten():
    from algobench.event_prestate import build_depth_checkpoints
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    windows = split_event_windows(canonicalize_event_block(tail(),window_spec=SPEC))
    default = build_depth_checkpoints(windows)
    ten = build_depth_checkpoints(windows,top_n=10)
    assert default.attrs['top_n'] == 2 and ten.attrs['top_n'] == 10
    ten.attrs['top_n'] = 2
    assert frame_digest(default) == frame_digest(ten)
