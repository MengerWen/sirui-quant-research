import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_open5m_002409_source import summarize_source_hashes, source_predicates
from test_szse_visible_tables import DAY, frames
import audit_open5m_002409_source as audit


def test_source_provenance_requires_every_window_row_and_exact_loaded_shard():
    expected = 'a'*64
    assert summarize_source_hashes([expected]*3, expected_hash=expected, expected_rows=3)['matches_manifest']
    for values in ([expected]*2, [expected, expected, 'b'*64], [expected, expected, ''], []):
        assert not summarize_source_hashes(values, expected_hash=expected, expected_rows=3)['matches_manifest']


def test_native_c_predicates_preserve_source_fields_without_assigning_cancel_reason():
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')], [(5, 10, 'B', 100, '09:30:00')])
    result, = source_predicates(source, day=DAY)
    assert result['label'] == 'R_c'
    assert all(v for k, v in result.items() if k != 'label')
    source[2].loc[:, 'side'] = 'S'
    result, = source_predicates(source, day=DAY)
    assert not result['first_cancel_side_matches_order']
    assert result['label'] == 'R_c'


def test_source_predicates_read_the_real_query_projection(monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    source = frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00')], [(5, 10, 'B', 100, '09:30:00')])
    for frame in source:
        frame['data_time'] += pd.Timestamp(audit.DAY)-pd.Timestamp(DAY)
        frame['code'] = audit.CODE

    def gateway(plan, **kwargs):
        projected = {name: frame.loc[:, list(plan.columns_by_table[name])]
                     for name, frame in zip(audit.TABLES, source)}
        yield SimpleNamespace(code=audit.CODE, **projected)

    monkeypatch.setattr(audit, 'iter_raw_day_by_code', gateway)
    result, = audit.source_predicates(audit.read_source([]), day=audit.DAY)
    assert result['first_cancel_side_matches_order']
