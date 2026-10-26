from pathlib import Path
import json

from algobench.formal_corrected344_manifest import (
    REPO,CURRENT_METHOD_REGISTRY,CURRENT_METHOD_SCOPE,load_corrected344_manifest,
)
from algobench.formal_model328_manifest import validate_feature_manifest,content_hash
from algobench.formal_preregister_loader import load_count_proxy_registry,load_yaml_document
from algobench.formal_engine import PreregisterCatalog


def test_v2_registry_uses_frozen_structure_and_retains_member_inventory():
    value=load_yaml_document(CURRENT_METHOD_REGISTRY)
    registry=load_count_proxy_registry(CURRENT_METHOD_REGISTRY,historical_registration=True)
    old=load_count_proxy_registry(REPO/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml',historical_registration=True)
    assert registry.scorers==old.scorers and len(registry.formal_factor_ids)==len(old.formal_factor_ids)
    assert len(set(registry.formal_factor_ids)-set(old.formal_factor_ids))==4
    for number in (26,27):
        records=[r for r in value['records'] if r['base_factor_id']==f'f{number}']
        assert len(records)==1 and records[0]['score_version']=='score_v2'
        assert records[0]['specification_id']==f'f{number}_adjacent_v2'
        assert records[0]['matching']=='match_na'
        assert records[0]['params_set_id']==f'params_set{number}c'
        assert value['parameter_sets'][f'params_set{number}c']==dict(p=1.,theta_chain_length=1.,
            c_depth_consumption=1.,c_state_response_ratio=1.,cluster_link_seconds=3.11,quantity_gate_fraction=.1,observation='strict_lt_fixed_3.11_seconds')
    catalog=PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY)
    assert len([r for r in catalog.specifications if r.base_logic in ('aggressive_burst','child_execution_sequence')])==2


def test_new_scope_has_344_unique_columns_and_versioned_cluster_dependencies():
    current=load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    assert validate_feature_manifest(current)==current
    old=load_corrected344_manifest()
    assert len(current['features'])==len(old['features'])==344
    assert current['schema_version']=='open5m-corrected-344-scope-v3'
    for new,previous in zip(current['features'],old['features']):
        if previous['original_column'].startswith(('f26_','f27_')):
            assert '__score_v2__' in new['original_column'] and new['original_column']!=previous['original_column']
        else:
            assert new==previous
    assert current['source_counts']==old['source_counts']


def test_sse_scope_retains_public_input_v5_and_registers_v2_method():
    from algobench.formal_sse_calibration import scope_manifest
    value=json.loads((REPO/'因子/algobench/configs/sse_public_340_scope_v3.json').read_text(encoding='utf-8'))
    old=scope_manifest()
    assert len(value['columns'])==len(old['columns'])==340
    assert len(value['registrations'])==len(old['registrations'])==518
    assert value['public_definition']=='v5' and value['factor_method_version']=='adjacent_v2'
    assert value['marketability_method']=='sse-public-entry-marketability-v1'
    assert value['content_sha256']==content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    for row in value['registrations']:
        payload=json.loads(row['definition_json'])
        if row['logical_factor'] in ('f26','f27'):
            assert payload['matching']=='match_na' and payload['score_version']=='score_v2'
            assert '__score_v2__' in row['column']
