from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compare_formal_window_outputs import scientific_exactness_evidence, _stable_artifact_payload
from algobench.formal_accepted_detail_retention import summarize


def full_telemetry():
    return dict(available_codes=['000001','000002'],available_stock_count=2,
        stock_day_exactness_evidence=[dict(code=code,input_tables_sha256='a'*64,
            factor_telemetry_sha256='b'*64,response_winners_sha256='c'*64,
            stock_day_sha256='d'*64,successful_detail={'accepted':True})
            for code in ['000001','000002']])


def test_retained_science_compares_the_complete_signed_per_stock_hashes():
    full=full_telemetry()
    assert scientific_exactness_evidence(full) is full['stock_day_exactness_evidence']
    summary=summarize(full,'telemetry',original_sha256='e'*64)
    expected=[{key:value for key,value in row.items() if key=='code' or key.endswith('_sha256')}
        for row in full['stock_day_exactness_evidence']]
    assert scientific_exactness_evidence(summary,retained=True)==expected
    assert scientific_exactness_evidence(summary)==[]


@pytest.mark.parametrize('fault',['missing_stock','duplicate_stock','different_stock','missing_hash',
    'bad_hash','wrong_count','wrong_schema'])
def test_retained_science_rejects_incomplete_or_changed_identity_contracts(fault):
    summary=summarize(full_telemetry(),'telemetry',original_sha256='e'*64)
    rows=summary['stock_day_exactness_identities']
    if fault=='missing_stock':rows.pop()
    elif fault=='duplicate_stock':rows[1]=deepcopy(rows[0])
    elif fault=='different_stock':rows[1]['code']='000003'
    elif fault=='missing_hash':rows[0].pop('response_winners_sha256')
    elif fault=='bad_hash':rows[0]['stock_day_sha256']='unverified'
    elif fault=='wrong_count':summary['detail_retention']['retired_fields']['stock_day_exactness_evidence']=1
    else:summary['detail_retention']['schema']='other'
    with pytest.raises(ValueError,match='科学摘要'):
        scientific_exactness_evidence(summary,retained=True)


def test_retained_calibration_inventory_keeps_stock_keys_and_reconciles_component_rows():
    from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION
    manifest=dict(artifact_schema_version=DAY_BUCKET_SCHEMA_VERSION,
        metadata=dict(entries_summary={'calibration':dict(stocks=2,rows=7,codes=['000001','000002'])}),
        components=[dict(row_count=7)])
    evidence=_stable_artifact_payload(manifest)
    assert evidence['row_count']==7 and evidence['entries_summary']==manifest['metadata']['entries_summary']
    changed=deepcopy(manifest)
    changed['metadata']['entries_summary']['calibration']['codes'][1]='000003'
    assert _stable_artifact_payload(changed)!=evidence
    changed['components'][0]['row_count']=6
    with pytest.raises(ValueError,match='组件总行数'):
        _stable_artifact_payload(changed)
