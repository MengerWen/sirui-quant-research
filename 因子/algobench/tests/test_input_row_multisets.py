import numpy as np
import pandas as pd
import pytest

from algobench.formal_exactness import frame_input_identities, frame_exactness_identity


def test_multiset_preserves_complete_rows_duplicates_types_and_missing():
    frame = pd.DataFrame(dict(seq=[4, 2, 4, 7], side=['B', None, 'B', 'S'], price=[0., -0., 0., np.nan]))
    actual = frame_input_identities(frame)
    shuffled = frame_input_identities(frame.iloc[[3, 2, 1, 0]])
    assert actual['ordered'] == frame_exactness_identity(frame)
    assert actual['ordered'] != shuffled['ordered']
    assert actual['multiset'] == shuffled['multiset']
    for changed in (frame.drop(index=2), frame.assign(seq=frame.seq.astype(float)),
                    frame.assign(side=['B', None, 'S', 'B']), frame.assign(price=[-0., -0., 0., np.nan])):
        assert frame_input_identities(changed)['multiset'] != actual['multiset']


@pytest.mark.parametrize('rows', [0, 1, 21])
def test_input_ordered_identity_matches_original_for_numeric_time_and_object(rows):
    frame = pd.DataFrame(dict(seq=np.arange(rows, dtype=np.int64), time=pd.to_datetime(['2026-03-19'] * rows),
        object=pd.Series([{'x': [1, 2]}] * rows, dtype=object)))
    assert frame_input_identities(frame)['ordered'] == frame_exactness_identity(frame)


def test_full_row_identity_detects_reassignment_between_columns():
    before = pd.DataFrame({'a': [1, 2], 'b': [3, 4]})
    after = pd.DataFrame({'a': [1, 2], 'b': [4, 3]})
    assert frame_input_identities(before)['multiset'] != frame_input_identities(after)['multiset']
