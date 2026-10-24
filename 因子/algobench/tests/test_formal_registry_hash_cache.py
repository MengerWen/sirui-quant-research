import hashlib
import json
from pathlib import Path

import pytest
import yaml

from algobench.formal import preregister as module


@pytest.mark.parametrize('payload', [dict(values=[None,True,False,0,-0.0,1.25,float('nan'),float('inf'),'中文']),
    {1:'numeric-key'},dict(values=(1,2)),dict(values={'a':1})])
def test_registry_hash_matches_original_yaml_bytes(payload):
    expected=hashlib.sha256(yaml.safe_dump(payload,allow_unicode=True,sort_keys=True).encode()).hexdigest()
    assert module._count_proxy_registry_hash(payload)==expected


def test_registry_aliases_preserve_original_yaml_anchors():
    shared=[1,2]
    payload=dict(left=shared,right=shared)
    expected=hashlib.sha256(yaml.safe_dump(payload,allow_unicode=True,sort_keys=True).encode()).hexdigest()
    assert module._count_proxy_registry_hash(payload)==expected


def test_same_registry_content_encodes_yaml_once_and_changed_content_rehashes(monkeypatch):
    module._count_proxy_json_hash.cache_clear()
    original=yaml.safe_dump
    calls=[]
    def encode(*args,**kwargs):
        calls.append(True)
        return original(*args,**kwargs)
    monkeypatch.setattr(yaml,'safe_dump',encode)
    first=module._count_proxy_registry_hash(dict(a=[1.,2.]))
    assert module._count_proxy_registry_hash(dict(a=[1.,2.]))==first
    assert len(calls)==1
    assert module._count_proxy_registry_hash(dict(a=[1.,3.]))!=first
    assert len(calls)==2


def test_frozen_registry_retains_authority_hash_and_independent_instances():
    root=Path(__file__).resolve().parents[3]
    source=root/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'
    left=module.load_count_proxy_registry(source,historical_registration=True)
    right=module.load_count_proxy_registry(source,historical_registration=True)
    authority=json.loads((root/'因子/algobench/configs/open5m_corrected_344_scope_v1.json').read_text())
    assert left.registry_hash==right.registry_hash==authority['registry_hashes']['old']
    assert left is not right and left.manifest is not right.manifest
