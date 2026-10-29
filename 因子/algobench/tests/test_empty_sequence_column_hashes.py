import numpy as np
import pandas as pd
import pytest

from algobench.formal_exactness import (
    _canonical_cell, empty_sequence_column_hashes, frame_exactness_identities,
)


@pytest.mark.parametrize('rows', [0, 1, 1024, 32775])
def test_owned_empty_sequences_preserve_v1_cells_and_projected_frame_identities(rows):
    frame = pd.DataFrame(dict(anomaly=[[] for _ in range(rows)], number=np.arange(rows)))
    hashes = empty_sequence_column_hashes(rows)
    expected = pd.util.hash_array(np.asarray([_canonical_cell(value) for value in frame.anomaly], dtype=object))
    np.testing.assert_array_equal(hashes, expected)
    assert hashes.shape == (rows,) and not hashes.flags.writeable
    projections = dict(full=tuple(frame.columns), selected=('anomaly',))
    positions = dict(selected=np.arange(rows)[::3])
    assert frame_exactness_identities(frame, projections, row_positions=positions, _column_hashes={'anomaly': hashes}) == frame_exactness_identities(frame, projections, row_positions=positions)


@pytest.mark.parametrize('rows', [-1, 1.5, True, None, '1'])
def test_owned_empty_sequence_hashes_require_a_valid_row_count(rows):
    with pytest.raises(ValueError, match='nonnegative integer'):
        empty_sequence_column_hashes(rows)
