from copy import deepcopy
import numpy as np
import pyarrow as pa
import pytest

from benchmark_factor_speed_gate import canonical_science, canonical_derived_table, validate_speed_dates
from compare_production_pair_stock import table_bit_comparison


def test_speed_queue_accepts_strata_without_calendar_adjacency():
    dates = ['2024-03-20', '2026-03-19', '2026-06-15']
    validate_speed_dates(dates, dates)
    for invalid in (dates[:1], dates[::-1], dates + [dates[-1]], ['2024-12-30', '2026-03-19']):
        with pytest.raises(ValueError, match='bounded stratified queue'):
            validate_speed_dates(invalid, [*dates, '2024-12-30'])


def test_science_uses_input_multisets_and_keeps_computed_evidence():
    row = dict(code='000001', input_tables={'order':'raw-order'}, input_tables_sha256='raw', stock_day_sha256='stock',
        input_table_multisets={k:'same rows' for k in ('order', 'trade', 'cancel')}, factor_events={'values':'events'},
        shared_artifacts={'candidate_count':7}, response_winners={'score':1.})
    left = {'exactness':[row], 'candidate_hash':'candidate'}
    right = deepcopy(left)
    right['exactness'][0].update(input_tables={'order':'permuted'}, input_tables_sha256='other', stock_day_sha256='other')
    assert canonical_science(left) == canonical_science(right)
    right['exactness'][0]['input_table_multisets']['order'] = 'different rows'
    assert canonical_science(left) != canonical_science(right)
    right = deepcopy(left)
    right['exactness'][0]['shared_artifacts']['candidate_count'] += 1
    assert canonical_science(left) != canonical_science(right)
    del right['exactness'][0]['input_table_multisets']['trade']
    with pytest.raises(ValueError, match='complete row-order-independent'):
        canonical_science(right)


def test_component_repartition_preserves_stock_internal_rows_and_float_bits():
    def stock(code, values):
        return pa.table(dict(code=[code]*len(values), score=values, ids=[[2**54+1, i] for i in range(len(values))]))
    a, b = stock('000001', [0., -0.]), stock('000002', [np.nan, .5])
    left = canonical_derived_table([a, b])
    right = canonical_derived_table([b, a])
    assert table_bit_comparison(left, right)['passed']
    changed = canonical_derived_table([b, stock('000001', [-0., 0.])])
    assert not table_bit_comparison(left, changed)['passed']
