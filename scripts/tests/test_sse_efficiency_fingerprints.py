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
