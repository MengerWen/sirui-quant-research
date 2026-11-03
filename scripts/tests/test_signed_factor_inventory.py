from copy import deepcopy
from pathlib import Path

import pytest

import run_corrected344_factor_production as production
from cleanup_wangly_s3 import StorageError


@pytest.fixture
def inventory(monkeypatch):
    root=Path(production.PRODUCTION_BANK)
    class Store:
        identity_hash='run';record=None
        def receipt_hash(self,*a):return 'a'*64
        def read_json(self,path,**k):
            return deepcopy(self.record) if Path(path).name == 'inventory.json' else None
        def write_json(self,path,value):
            self.record=deepcopy(value)
            return production.content_hash(value)
    store=Store();store.root=root
    class Publisher:
        def read_json(self,path,*,with_sha256=False):
            return (deepcopy(store.record),production.content_hash(store.record))
    store.publisher=Publisher()
    class Objects:
        overrides={};calls=[]
        def head(self,key):
            self.calls.append(key)
            if key in self.overrides:
                if self.overrides[key] is None:raise StorageError(404,'NoSuchKey')
                return deepcopy(self.overrides[key])
            if key.endswith('/absent') or '/attempts/r02/' in key:
                raise StorageError(404,'NoSuchKey')
            return dict(key=key,bytes=11 if key.endswith('/inventory.json') else 7,
                etag='"original"',modified='Tue, 27 Oct 2026 04:00:00 GMT',uid='1007',mode=str(0o100644))
    objects=Objects()
    monkeypatch.setattr(production,'registered_day_paths',lambda *a:({root/'a',root/'absent'},{root/'absent'},{}))
    expected=production.registered_day_inventory(objects,store,'2026-03-19',['r01'])
    objects.calls.clear()
    def no_science_reload(*a):
        raise AssertionError('periodic reconciliation must use the signed inventory')
    monkeypatch.setattr(production,'registered_day_paths',no_science_reload)
    return store,objects,expected


def test_full_reconciliation_checks_every_signed_identity_and_absence(inventory):
    store,objects,expected=inventory
    production.reconcile_inventories(objects,store,{'2026-03-19':expected},['r01'])
    assert set(objects.calls)=={r['key'] for r in store.record['artifacts']}|{
        expected['record_identity']['key'],*store.record['optional_absent']}
    assert expected['bytes']==sum(r['bytes'] for r in store.record['artifacts'])+11


@pytest.mark.parametrize('change',[dict(etag='"replacement"'),dict(modified='later'),dict(uid='1005'),
    dict(mode=str(0o40755)),dict(bytes=8),None])
def test_reconciliation_rejects_changed_or_missing_objects(inventory,change):
    store,objects,expected=inventory
    row=next(r for r in store.record['artifacts'] if r['key'].endswith('/a'))
    objects.overrides[row['key']]=None if change is None else {**row,**change}
    with pytest.raises((ValueError,StorageError)):
        production.reconcile_inventories(objects,store,{'2026-03-19':expected},['r01'])


def test_reconciliation_rejects_changed_inventory_and_new_execution_state(inventory):
    store,objects,expected=inventory
    original=deepcopy(store.record)
    store.record['artifacts'][0]['etag']='"changed"'
    with pytest.raises(ValueError,match='signed inventory identity'):
        production.reconcile_inventories(objects,store,{'2026-03-19':expected},['r01'])
    store.record=original
    production.reconcile_inventories(objects,store,{'2026-03-19':expected},['r01','r02'])
    key=next(k for k in objects.calls if '/attempts/r02/' in k)
    objects.overrides[key]=dict(bytes=7,etag='"new"',modified='later',uid='1007',mode=str(0o100644))
    with pytest.raises(ValueError,match='accepted object identity'):
        production.reconcile_inventories(objects,store,{'2026-03-19':expected},['r01','r02'])


def test_new_empty_attempt_keeps_the_accepted_inventory_immutable(inventory,monkeypatch):
    store,objects,expected=inventory
    original=deepcopy(store.record)
    monkeypatch.setattr(production,'registered_day_paths',lambda *a:(
        {store.root/'a',store.root/'absent'},{store.root/'absent'},{}))
    assert production.registered_day_inventory(objects,store,'2026-03-19',['r01','r02'])==expected
    assert store.record==original


def test_legacy_inventory_keeps_full_revalidation(monkeypatch):
    expected=dict(method='accepted-artifact-head-v1',bytes=7)
    calls=[]
    monkeypatch.setattr(production,'registered_day_inventory',lambda *a:calls.append(a) or expected)
    production.reconcile_inventories(object(),object(),{'2026-03-19':expected},['r01'])
    assert len(calls)==1
