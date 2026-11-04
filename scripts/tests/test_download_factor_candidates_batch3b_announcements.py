import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import download_factor_candidates_batch3b_announcements as ann


def test_sample_gate_uses_largest_measured_byte_basis_for_2gib_admission():
    one_day = 2 << 30
    result = ann.sample_projection(rows=100, file_bytes=1000, quota_bytes=one_day,
                                   network_bytes=2000)
    assert not result['full_download_allowed']
    assert result['projected_bytes'] == result['projected_bytes_by_basis']['quota']
    small = ann.sample_projection(rows=100, file_bytes=1000, quota_bytes=2000, network_bytes=3000)
    assert small['full_download_allowed']
    assert small['projected_bytes'] == small['projected_bytes_by_basis']['network']
    with pytest.raises(ValueError, match='empty'):
        ann.sample_projection(rows=0, file_bytes=1000, quota_bytes=0, network_bytes=0)


def test_rice_create_tm_is_retained_without_substituting_for_missing_create_tm():
    summary = dict(rows=1, columns=['title', 'category', 'info_type', 'rice_create_tm'],
        index_names=['order_book_id', 'info_date'], fields={})
    ledger = SimpleNamespace(value=dict(results=[dict(category='announcement_probe', status='sampled', summary=summary)]*5))
    with pytest.raises(ValueError, match='create_tm'):
        ann.source_schema(ledger)


def test_announcement_download_preserves_duplicates_extra_fields_and_native_identity():
    frame = pd.DataFrame(dict(title=['2026年一季度报告']*2, category=[1, 1], info_type=['季度报告']*2,
        create_tm=[pd.Timestamp('2026-04-30 08:00')]*2, extra_vendor=['a', 'b']),
        index=pd.MultiIndex.from_tuples([('600000.XSHG', pd.Timestamp('2026-04-30'))]*2,
                                       names=['order_book_id', 'info_date']))
    result = ann.normalize_response(frame, ['600000.XSHG'], ann.SAMPLE_START, ann.SAMPLE_END, [])
    assert len(result) == 2
    assert result.extra_vendor.tolist() == ['a', 'b']
    assert result.order_book_id.tolist() == ['600000.XSHG']*2
    with pytest.raises(ValueError, match='companies'):
        ann.normalize_response(frame, ['000001.XSHE'], ann.SAMPLE_START, ann.SAMPLE_END, [])


def test_month_requests_are_bounded_and_keep_weekend_publication_dates():
    calls = []
    class Parts:
        def request(self, requests, method, parameters, function, normalize, stage, estimated_rows, admit):
            calls.append(parameters)
    ann.request_month(None, Parts(), ['synthetic']*130, '2026-04-01', '2026-04-30', [], lambda: None)
    assert [len(p['codes']) for p in calls] == [64, 64, 2]
    assert all(p['start'] == '2026-04-01' and p['end'] == '2026-04-30' for p in calls)


def test_full_request_memory_requires_signed_complete_estimation_coverage(tmp_path):
    codes = [str(i) for i in range(130)]
    parts = ann.shared.Downloads(tmp_path, 'synthetic')
    for i in range(0, len(codes), 64):
        parts.store(pd.DataFrame({'title':['合成年报']*20}), str(i),
            dict(codes=codes[i:i+64], start=ann.SAMPLE_START, end=ann.SAMPLE_END), 'announcements')
    proof = ann.full_request_memory(parts, codes)
    assert proof['batch_codes'] == 256 and proof['sample_parts'] == 3 and proof['sample_reused']
    assert proof['estimated_response_peak_bytes'] <= proof['memory_high_bytes']
    parts.value['parts'].pop()
    with pytest.raises(ValueError, match='cover exactly'):
        ann.full_request_memory(parts, codes)
