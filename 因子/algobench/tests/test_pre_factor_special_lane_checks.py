import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))

import pre_factor_special_lane_checks as checks
from algobench.formal_pairing import PairCandidateBatchView
from algobench.formal_corrected344_manifest import CURRENT_METHOD_REGISTRY,CURRENT_METHOD_SCOPE
from algobench.formal_engine import PreregisterCatalog
from test_formal_pair_reducers import _store


@pytest.mark.parametrize('gap,changed',[(0.,False),(2.,True)])
def test_comparison_reads_historical_audit_m_and_uses_formal_matching(tmp_path,gap,changed):
    checks.prepare_historical()
    _,_,store,_ = _store(tmp_path,replacements=3,include_groups=False)
    batch = next(store.iter_record_batches())
    for name,values in {'price_gate_lane':['special_or_marketable']*batch.num_rows,
        'special_marketability_tick_gap':[gap]*batch.num_rows,'replacement_marketability':[1.]*batch.num_rows}.items():
        batch=batch.set_column(batch.schema.get_field_index(name),name,pa.array(values))
    sink=checks.CandidateComparison(dict(theta_wall_seconds=1.,theta_events=1.,theta_qty=1.,
        theta_price_ticks=1.,theta_marketability_ticks=2.))
    sink.metadata={}
    sink.consume_view(PairCandidateBatchView.create(batch,metadata={}))
    result=sink.result()
    assert result['candidate_edges']==batch.num_rows
    assert result['special_positive_gap_edges']==(batch.num_rows if changed else 0)
    assert result['score_changed_edges']==(batch.num_rows if changed else 0)
    assert all(v['stocks']==0 for v in result['matching_changes'].values())
    assert all(row['revision']==checks.BEFORE for row in checks.PROVENANCE.values())


def test_new_scope_catalog_retains_historical_shared_definition_mapping():
    catalog=PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY,feature_manifest_path=CURRENT_METHOD_SCOPE,
        frozen_parameters_path=None)
    assert len(catalog.count_proxy_registry.formal_factor_ids)==272
    assert {s.specification_id for s in catalog.specifications if s.base_logic in {'aggressive_burst','child_execution_sequence'}}=={
        'f26_adjacent_v2','f27_adjacent_v2'}


def test_public_candidate_comparison_uses_certified_input_projection(monkeypatch):
    from types import SimpleNamespace
    from test_sse_public_adapter import adapt_tables
    from test_sse_order_flow import tables,book
    from certify_sse_native_replay_r2 import SPEC
    value,_=adapt_tables(tables(book(),[(5,'09:30:00',10,2,'B',100,10.)]))
    monkeypatch.setattr(checks,'R',SimpleNamespace(DAY='2026-06-30',pilot=SimpleNamespace(SPEC=SPEC)))
    checks.prepare_historical()
    sink=checks.CandidateComparison(dict(theta_wall_seconds=1.,theta_events=1.,theta_qty=1.,
        theta_price_ticks=1.,theta_marketability_ticks=2.))
    checks.candidate_only(value.events,None,sink,value=value,market='XSHG')
    assert sink.result()['score_changed_edges']==0


def test_positive_gap_can_change_each_matching_winner():
    checks.prepare_historical()
    arrays=dict(cancel_order_id=np.array([1,1]),cancel_seq=np.array([10,10]),
        replacement_order_id=np.array([20,21]),replacement_submit_seq=np.array([11,12]),
        abs_delta_t_seconds=np.array([0.,1.]),abs_delta_event_count=np.zeros(2),qty_log_distance_best=np.zeros(2),
        price_gate_lane=np.array(['special_or_marketable']*2),price_gate_distance_ticks=np.full(2,np.nan),
        replacement_marketability=np.array([np.exp(-2.),1.]),special_marketability_tick_gap=np.array([2.,0.]))
    sink=checks.CandidateComparison(dict(theta_wall_seconds=1.,theta_events=1.,theta_qty=1.,
        theta_price_ticks=1.,theta_marketability_ticks=10.))
    sink.consume_view(PairCandidateBatchView.from_arrays(arrays,metadata={}))
    result=sink.result()
    assert result['score_changed_edges']==1
    assert all(r['stocks']==1 and r['changed_edges']==2 for r in result['matching_changes'].values())


def test_sse_zero_gap_comparison_keeps_no_matching_projection(tmp_path):
    checks.prepare_historical()
    _,_,store,_=_store(tmp_path,replacements=3,include_groups=False)
    sink=checks.CandidateComparison(dict(theta_wall_seconds=1.,theta_events=1.,theta_qty=1.,
        theta_price_ticks=1.,theta_marketability_ticks=2.),retain_matching=False)
    sink.consume_view(PairCandidateBatchView.create(next(store.iter_record_batches()),metadata={}))
    assert not sink.frames and sink.bytes==0
    assert sink.result()['score_changed_edges']==0
