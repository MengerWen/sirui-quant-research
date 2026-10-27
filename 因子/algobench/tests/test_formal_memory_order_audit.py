from copy import deepcopy
import json

import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_bank_diagnostics import verify_in_memory_order_audits, verify_published_order_audits
from algobench.formal_derived_fragments import prepare_raw_bank_audit, write_raw_bank_audit_fragments
from algobench.formal_day_buckets import merge_day_fragments, read_day_bucket_table
from algobench.formal_raw_consensus_audit import maximum_audit
from algobench.formal_model328_manifest import content_hash

DAY, CODE, WINDOW = '2026-01-13', '000001', 'win_0930_0935'


def audit_case():
    from test_formal_f63_scale_audit import example as scale_example
    from test_formal_response_audit import example as response_example
    scale, scale_summary = scale_example('U')
    response, response_summary = response_example()
    pieces = []
    audit = maximum_audit(np.array([3, 1, 2]), ['a', 'b'],
        dict(a=[.5, 0., np.nan], b=[.5, 0., .7]), dict(a=[True]*3, b=[True]*3), [True]*3,
        dict(buy=[True, False, True], sell=[False, True, False], unknown=[False]*3), evidence_sink=pieces.append)
    tables = dict(raw_consensus_orders=pd.DataFrame(dict(mechanism_group=np.zeros(3, dtype=np.int8), **pieces[0])),
        f63_scale_comparison=scale, response_template_winners=response,
        f40_matching_edges=pd.DataFrame(dict(episode_id=[7], source_order_id=[1], replacement_order_id=[3],
            W=[.8], episode_end_seq=[10], replacement_submit_seq=[12])))
    stock = dict(code=CODE, mechanism_audit=dict(order_audit_group_order=['all'], directional_maxima={'all': audit}),
        f63_scale_comparison=scale_summary, response_template_winners=response_summary,
        f40_matching=[dict(matched_edge_count=1)])
    return tables, stock


@pytest.mark.parametrize('already_prepared', [False, True])
def test_memory_and_persisted_audits_have_identical_counts_and_logical_hashes(tmp_path, already_prepared):
    tables, stock = audit_case()
    if already_prepared:
        tables = {kind: prepare_raw_bank_audit(kind, table, date=DAY, code=CODE)[0]
                  for kind, table in tables.items()}
    prepared, summary = verify_in_memory_order_audits(tables, stock, date=DAY, code=CODE, window_token=WINDOW)
    assert summary['passed'] and all(row['anomaly_count'] == 0 for row in summary['tables'].values())
    assert summary['content_sha256'] == content_hash({k: v for k, v in summary.items() if k != 'content_sha256'})
    fragments = write_raw_bank_audit_fragments(tmp_path / 'hot', run_id='audit', date=DAY,
        code=CODE, tables=prepared, metadata={})
    merge_day_fragments(fragments, output_root=tmp_path / 'out', scratch_root=tmp_path / 'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[stock])
    persisted = verify_published_order_audits(tmp_path / 'out', manifest)
    assert persisted['row_counts'] == summary['row_counts']
    assert persisted['evidence_sha256'] == summary['evidence_sha256']
    for kind in prepared:
        table, entry = read_day_bucket_table(tmp_path / 'out', kind=kind, date=DAY, code=CODE, window_token=WINDOW)
        assert table.num_rows == summary['tables'][kind]['row_count']
        assert entry['logical_fingerprint'] == summary['tables'][kind]['logical_fingerprint']
    # The retained summary contains no per-order observations.
    assert 'order_id' not in json.dumps(summary)


@pytest.mark.parametrize('kind', ['raw_consensus_orders', 'f63_scale_comparison',
    'response_template_winners', 'f40_matching_edges'])
def test_both_paths_reject_the_same_changed_scientific_counts(tmp_path, kind):
    tables, stock = audit_case()
    prepared, _ = verify_in_memory_order_audits(tables, stock, date=DAY, code=CODE, window_token=WINDOW)
    fragments = write_raw_bank_audit_fragments(tmp_path / 'hot', run_id='audit', date=DAY,
        code=CODE, tables=prepared, metadata={})
    merge_day_fragments(fragments, output_root=tmp_path / 'out', scratch_root=tmp_path / 'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    changed = deepcopy(stock)
    if kind == 'raw_consensus_orders':
        changed['mechanism_audit']['directional_maxima']['all']['by_side']['buy']['order_count'] += 1
    elif kind == 'f40_matching_edges':
        changed['f40_matching'][0]['matched_edge_count'] += 1
    else:
        changed[kind]['order_count'] += 1
    with pytest.raises(ValueError):
        verify_in_memory_order_audits(prepared, changed, date=DAY, code=CODE, window_token=WINDOW)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[changed])
    with pytest.raises(ValueError):
        verify_published_order_audits(tmp_path / 'out', manifest)
