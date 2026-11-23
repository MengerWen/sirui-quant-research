from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import _factor_speed_storage as storage


def test_bounded_task_reserves_its_own_control_and_keeps_the_system_and_failure_margins(monkeypatch):
    base=dict(conservative_peak_bytes=220_000_000_000,admitted=False,
        account={'details':{'quota':{'quota':644_245_094_400}}},
        system_quota={'available_bytes':4*1024**3},hot_bytes=100)
    monkeypatch.setattr(storage,'storage_inventory',lambda *a,**k:base)
    monkeypatch.setattr(storage,'local_bytes',lambda _:1000)
    objects=SimpleNamespace(page=lambda *a,**k:dict(rows=[dict(key='proof.json',bytes=100)],complete=True))
    monkeypatch.setattr(storage,'client',lambda _:objects)
    result=storage.benchmark_storage(storage.HOT_ROOT/'case')
    assert result['admitted'] and result['required_system_free_bytes']==1024**3+storage.CONTROL_LIMIT-1000
    assert result['conservative_peak_bytes']==220_000_000_100
    base['system_quota']['available_bytes']=1024**3
    assert not storage.benchmark_storage(storage.HOT_ROOT/'case')['admitted']
    with pytest.raises(ValueError,match='namespace'):
        storage.benchmark_storage('/unregistered')


def test_structural_admission_counts_retained_packs_and_next_day(tmp_path, monkeypatch):
    from cleanup_wangly_s3 import StorageError
    base = dict(conservative_peak_bytes=300_000_000_000, admitted=True,
        account={'details': {'quota': {'quota': 500_000_000_000}}},
        system_quota={'available_bytes': 5 * 1024**3}, hot_bytes=0)
    held = {'bytes': 587706639}
    monkeypatch.setattr(storage, 'HOT_ROOT', tmp_path/'factor-speed')
    publication = storage.ObjectPublication(str(tmp_path / 'mount'), 'quota/wenjie')
    monkeypatch.setattr(storage, 'ObjectPublication', lambda *a, **k: publication)
    monkeypatch.setattr(storage, 'mc_inventory', lambda *a, **k: dict(complete=False))
    prefix = f'outputs/sirui/{storage.SZSE_TRIAL}/'
    def page(current, *, delimiter=None, **kwargs):
        if delimiter is None:
            raise StorageError(0,'TimeoutError')
        assert delimiter == '/'
        if current == prefix:
            return dict(rows=[], children=[prefix+'prior/'], complete=True)
        assert current == prefix+'prior/'
        return dict(rows=[dict(key=current+'supports', **held)], children=[], complete=True)

    objects = SimpleNamespace(page=page)
    monkeypatch.setattr(storage, 'client', lambda _: objects)
    monkeypatch.setattr(storage, 'storage_inventory', lambda *a, **k: base)
    monkeypatch.setattr(storage, 'local_bytes', lambda path: 0)
    hot = storage.HOT_ROOT.with_name('wenjie-' + storage.SZSE_TRIAL) / 'interval'
    one = storage.benchmark_storage(hot, campaign=storage.SZSE_TRIAL, structural_days=1)
    assert one['admitted'] and one['projected_campaign_bytes'] == held['bytes'] + storage.STRUCTURAL_DAY_BYTES
    held['bytes'] = 5 * storage.STRUCTURAL_DAY_BYTES
    counterpart = storage.benchmark_storage(hot, campaign=storage.SZSE_TRIAL, structural_days=5)
    assert counterpart['admitted'] and counterpart['projected_campaign_bytes'] == 10 * storage.STRUCTURAL_DAY_BYTES
    held['bytes'] = one['persistent_limit_bytes'] - storage.STRUCTURAL_DAY_BYTES + 1
    assert not storage.benchmark_storage(hot, campaign=storage.SZSE_TRIAL, structural_days=1)['admitted']


def test_transient_inventory_read_retries_without_changing_the_accounting(monkeypatch):
    from cleanup_wangly_s3 import StorageError
    import _storage_reads
    monkeypatch.setattr(_storage_reads.time,'sleep',lambda _:None)
    base=dict(conservative_peak_bytes=220_000_000_000,admitted=True,
        account={'details':{'quota':{'quota':644_245_094_400}}},
        system_quota={'available_bytes':4*1024**3},hot_bytes=100)
    calls=[]
    def inventory(*a,**k):
        calls.append('inventory')
        if calls.count('inventory')==1:raise StorageError(0,'TimeoutError')
        return base
    def page(*a,**k):
        calls.append('page')
        if calls.count('page')==1:raise StorageError(503,'Unavailable')
        return dict(rows=[dict(key='proof.json',bytes=100)],complete=True)
    monkeypatch.setattr(storage,'storage_inventory',inventory)
    monkeypatch.setattr(storage,'local_bytes',lambda _:1000)
    monkeypatch.setattr(storage,'client',lambda _:SimpleNamespace(page=page))
    result=storage.benchmark_storage(storage.HOT_ROOT/'case')
    assert result['admitted'] and result['persistent_bytes']==100
    assert calls==['inventory','inventory','page','page']


@pytest.mark.parametrize('flat_available', (True, False))
def test_shenzhen_admission_counts_all_601_legacy_shanghai_directories(tmp_path, flat_available):
    from cleanup_wangly_s3 import StorageError
    prefix = storage.LEGACY_SSE_CALIBRATION_PREFIX
    phases = prefix + 'phases/'
    dates = [f'{phases}{day:03}/' for day in range(601)]
    calls = {'flat': 0, 'directories': 0}

    def page(current, *, token, limit, delimiter=None):
        if delimiter is None:
            calls['flat'] += 1
            assert limit == 64 and current == prefix
            if not flat_available and token is not None:
                raise StorageError(0, 'TimeoutError')
            start = int(token or 0)
            stop = start + limit
            rows = [dict(key=date + 'receipt.json', bytes=13) for date in dates[start:stop]]
            return dict(rows=rows, complete=stop >= len(dates), next_token=str(stop))
        calls['directories'] += 1
        assert delimiter == '/'
        if current == prefix:
            return dict(rows=[], children=[phases], complete=True)
        if current == phases:
            start = int(token or 0)
            stop = start + 100
            return dict(rows=[], children=dates[start:stop], complete=stop >= len(dates),
                        next_token=str(stop))
        assert current in dates
        return dict(rows=[dict(key=current + 'receipt.json', bytes=13)], children=[], complete=True)

    objects = SimpleNamespace(page=page)
    assert storage.bounded_directory_inventory(objects, prefix, tmp_path) == dict(bytes=7813, objects=601)
    assert calls['flat'] == (10 if flat_available else 2)
    assert bool(calls['directories']) == (not flat_available)


def test_shenzhen_inventory_accepts_complete_native_listing(tmp_path, monkeypatch):
    import json
    publication = storage.ObjectPublication(str(tmp_path / 'mount'), 'quota/wenjie')
    prefix = storage.LEGACY_SSE_CALIBRATION_PREFIX

    def native(objects, requested, root, **settings):
        assert requested == prefix and settings['publication'] is publication
        root.mkdir()
        rows = [dict(key=f'{prefix}phases/{day:03}/phases.parquet', bytes=17) for day in range(601)]
        (root / 'page-00001.json').write_text(json.dumps({'rows': rows}), encoding='utf-8')
        return dict(complete=True, objects=len(rows), logical_bytes=601*17)

    monkeypatch.setattr(storage, 'mc_inventory', native)
    monkeypatch.setattr(storage, 'inventory', lambda *a, **k: pytest.fail('native list already complete'))
    assert storage.bounded_directory_inventory(object(), prefix, tmp_path, publication=publication) == {
        'objects': 601, 'bytes': 601*17}


def test_shenzhen_campaign_flat_inventory_continues_past_one_thousand_objects(tmp_path, monkeypatch):
    prefix = f'outputs/sirui/{storage.SZSE_TRIAL}/'
    publication = storage.ObjectPublication(str(tmp_path / 'mount'), 'quota/wenjie')
    keys = [f'{prefix}trial-{i:04}/receipt.json' for i in range(1140)]
    calls = []

    def page(current, *, token, limit):
        assert current==prefix and limit==64
        start = int(token or 0)
        calls.append(start)
        stop = start+limit
        return dict(rows=[dict(key=key,bytes=17) for key in keys[start:stop]],
                    complete=stop>=len(keys),next_token=str(stop))

    monkeypatch.setattr(storage,'mc_inventory',lambda *a,**kw:dict(complete=False,error='TimeoutExpired'))
    monkeypatch.setattr(storage,'tree_inventory',lambda *a,**kw:pytest.fail('flat inventory already complete'))
    objects=SimpleNamespace(page=page)
    assert storage.bounded_directory_inventory(objects,prefix,tmp_path,publication=publication)=={
        'objects':1140,'bytes':1140*17}
    assert calls==list(range(0,1140,64))
