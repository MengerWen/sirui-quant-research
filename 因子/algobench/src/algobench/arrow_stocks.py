"""Stock runs over Arrow buffers, retaining each stock's source row order."""
from __future__ import annotations

import numpy as np


def stock_row_runs(table):
    codes = table['code'].combine_chunks().dictionary_encode()
    if codes.null_count:
        raise ValueError('stock coverage contains a null code')
    if not len(codes):
        return {}
    indices = codes.indices.to_numpy()
    boundaries = np.r_[0, np.flatnonzero(indices[1:] != indices[:-1]) + 1, len(indices)]
    names = codes.dictionary.to_pylist()
    ranges = {}
    for start, stop in zip(boundaries[:-1], boundaries[1:]):
        ranges.setdefault(names[indices[start]], []).append((int(start), int(stop-start)))
    return ranges


def stock_tables(table):
    import pyarrow as pa
    for code, ranges in stock_row_runs(table).items():
        pieces = [table.slice(start, length) for start, length in ranges]
        yield code, pieces[0] if len(pieces) == 1 else pa.concat_tables(pieces)
