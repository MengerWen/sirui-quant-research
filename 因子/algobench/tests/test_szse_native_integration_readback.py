from pathlib import Path
import json
import sys

import pyarrow as pa
import pandas as pd
import pytest

from algobench.formal_derived_fragments import write_derived_fragment, RAW_BANK_AUDIT_SCHEMAS, prepare_raw_bank_audit, write_raw_bank_audit_fragments, ORDER_AUDIT_SUMMARY_SCHEMA

sys.path.insert(0,str(Path(__file__).parents[3]/'scripts'))
import benchmark_szse_native_integration as harness


def test_native_comparison_reads_complete_arrow_audits(tmp_path):
    schema = RAW_BANK_AUDIT_SCHEMAS['response_template_winners']
    table = pa.Table.from_pylist([],schema=schema)
    fragments = [write_derived_fragment(tmp_path/mode, run_id='native-readback', kind='response_template_winners',
        date='2026-03-19',code='300164',table=table,schema_version='test',logical_fingerprint='fingerprint')
        for mode in ('python','native')]
    result = harness.compare_details(*[dict(derived_fragments=[fragment.as_payload()]) for fragment in fragments])
    assert len(result) == 1 and result[0]['passed']


def test_consensus_tie_is_reported_without_automatic_acceptance():
    left = pd.DataFrame([dict(order_id=10,mechanism_group=2,tied_member_bits=1,maximum=1.,runner_up=1.-1e-16)])
    right = left.copy()
    right.loc[0,'tied_member_bits'] = 3
    right.loc[0,'runner_up'] = 1.
    result = harness.counterfactual_audit_comparison('raw_consensus_orders',left,right)
    assert not result['passed'] and result['status'] == 'review_required'
    assert len(result['boundary_flips']) == 1
    left.loc[0,'runner_up'] = .2
    result = harness.counterfactual_audit_comparison('raw_consensus_orders',left,right)
    assert result['status'] == 'defect'


def test_counterfactual_reuses_prepared_audits_and_keeps_readback_inventory(tmp_path):
    tables = {kind:prepare_raw_bank_audit(kind,pa.Table.from_pylist([],schema=schema).to_pandas(),
        date='2026-03-19',code='300164')[0] for kind,schema in RAW_BANK_AUDIT_SCHEMAS.items()}
    reference = write_raw_bank_audit_fragments(tmp_path/'reference',run_id='prepared',date='2026-03-19',code='300164',
        tables=tables,metadata={})
    result = harness.compare_counterfactual_details([row.as_payload() for row in reference],tables,
        root=tmp_path/'comparison',date='2026-03-19',code='300164')
    assert len(result) == 4 and all(row['passed'] for row in result)
    assert (tmp_path/'comparison/fragment-inventory.json').is_file()


def test_equal_persisted_corruption_cannot_match_memory_summary(tmp_path):
    frame = pd.DataFrame([dict(mechanism_group=0,order_id=1,side_code=1,tied_member_bits=1,
        maximum=1.,runner_up=0.,observed_member_count=1)])
    prepared = prepare_raw_bank_audit('raw_consensus_orders',frame,date='2026-03-19',code='300164')[0]
    changed = prepared.table.to_pandas()
    changed.loc[0,'maximum'] = .5
    table = pa.Table.from_pandas(changed,schema=prepared.table.schema,preserve_index=False)
    detail = write_derived_fragment(tmp_path,run_id='corruption',kind='raw_consensus_orders',date='2026-03-19',
        code='300164',table=table,schema_version='test',logical_fingerprint=prepared.logical_fingerprint)
    summary = dict(passed=True,tables=dict(raw_consensus_orders=dict(row_count=1,
        logical_fingerprint=prepared.logical_fingerprint)))
    row = pa.Table.from_pylist([dict(date='2026-03-19',code='300164',verification_json=json.dumps(summary))],
        schema=ORDER_AUDIT_SUMMARY_SCHEMA)
    verification = write_derived_fragment(tmp_path,run_id='corruption',kind='order_audit_summary',date='2026-03-19',
        code='300164',table=row,schema_version='test',logical_fingerprint='summary',metadata=dict(memory_verification=summary))
    payload = dict(derived_fragments=[detail.as_payload(),verification.as_payload()])
    with pytest.raises(ValueError,match='persisted native audit values'):
        harness.compare_details(payload,payload)
