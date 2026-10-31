import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('tail_assessment',Path(__file__).parents[1]/'assess_sse_factor_tail.py')
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_candidate_coverage_rejects_duplicate_stock_and_scientific_error(monkeypatch):
    monkeypatch.setattr(entry,'check_signed',lambda value:None)
    receipt = dict(kernel_summaries=[dict(code='600930',candidate_edge_count=246161884)],
        expected_stock_days=2,passed_stock_days=1,status_counts={'error':0})
    assert entry.candidate_rows(receipt,['600000','600930']) == {'600930':246161884}
    receipt['kernel_summaries'] *= 2
    with pytest.raises(ValueError):entry.candidate_rows(receipt,['600000','600930'])
    receipt['kernel_summaries'] = receipt['kernel_summaries'][:1]
    receipt['status_counts']['error'] = 1
    with pytest.raises(ValueError):entry.candidate_rows(receipt,['600000','600930'])


def test_graph_size_uses_same_side_edges_at_both_endpoints():
    value = dict(positive_candidate_degree_by_side=[dict(episode={'edge_count':123},
        replacement_order={'edge_count':123})],retained_candidates=123)
    assert entry.graph_metrics(value)['f40_maximum_side_edges'] == 123
    value['positive_candidate_degree_by_side'][0]['replacement_order']['edge_count'] = 124
    with pytest.raises(ValueError):entry.graph_metrics(value)


def test_worker_cumulative_rss_cannot_classify_an_unrelated_stock_as_tail():
    row=dict(candidate_edges=100,calibration_f40_peak_rss_bytes=95*1024**3,f40_maximum_side_edges=100)
    assert not entry.is_tail(row,1000)
    row['f40_maximum_side_edges']=100_000_000
    assert entry.is_tail(row,1000)
