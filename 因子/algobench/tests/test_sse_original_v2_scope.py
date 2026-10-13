import importlib.util
import json
from pathlib import Path


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_scope.py'
    spec=importlib.util.spec_from_file_location('order_only_scope',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_ashare_scope_covers_native_stock_prefixes_and_excludes_superset_instruments():
    m=module()
    assert all(m.research_stock('XSHE',c) for c in ('000001','001001','002001','003001','300001',b'302132.XSHE'))
    assert not any(m.research_stock('XSHE',c) for c in ('200521','159001','399001','123001'))
    assert all(m.research_stock('XSHG',c) for c in ('600001','601001','603001','605001','688001','689001'))
    assert not any(m.research_stock('XSHG',c) for c in ('900001','510001','113001'))


def test_superset_failed_stock_receipts_are_excluded_without_modifying_source(tmp_path):
    m=module();p=tmp_path/'XSHE/2026-06-30';p.mkdir(parents=True)
    for code,status in [('000001','complete'),('302132','native_replay_failure'),('200521','mask_failure')]:
        (p/(code+'.json')).write_text(json.dumps(dict(code=code,status=status,input_sha256='source')))
    included,excluded=m.selected_receipts(dict(market='XSHE',date='2026-06-30',stock_days=3,input_sha256='source'),tmp_path)
    assert [r['code'] for r in included]==['000001','302132']
    assert [r['code'] for r in excluded]==['200521']
    assert json.loads((p/'200521.json').read_text())['status']=='mask_failure'
