import pytest

from algobench import formal_f40_stages as module


@pytest.mark.parametrize('changed', [False, True])
def test_verified_source_cache_reuses_exact_object_identity_and_rejects_changes(tmp_path,monkeypatch,changed):
    identity={'etag':'original','bytes':3}
    validated=[]
    def extract(path,manifest,root):
        validated.append(path)
        (root/'stock').write_bytes(b'abc')
    monkeypatch.setattr(module,'_archive_object_identity',lambda *a:dict(identity))
    monkeypatch.setattr(module,'_extract_f40_archive',extract)
    monkeypatch.setattr(module,'file_sha256',lambda *a,**k:pytest.fail('已完整核对的本地副本复用对象身份'))
    cache=module.ValidatedF40SourceCache(tmp_path/'cache',8)
    manifest={'archive':{'file':'facts.tar','bytes':3},'sources':[{'bytes':3}]}
    path=tmp_path/'manifest.json'
    with cache.acquire(path,manifest) as root:assert (root/'stock').read_bytes()==b'abc'
    if changed:
        identity['etag']='changed'
        with pytest.raises(ValueError,match='identity changed'):
            with cache.acquire(path,manifest,verify_archive_on_hit=True):pass
    else:
        with cache.acquire(path,manifest,verify_archive_on_hit=True) as root:
            assert (root/'stock').read_bytes()==b'abc'
    assert validated==[path]
    assert all(entry['pins']==0 for entry in cache.entries.values())


def test_changed_source_during_initial_validation_is_not_cached(tmp_path,monkeypatch):
    identity={'etag':'original','bytes':3}
    monkeypatch.setattr(module,'_archive_object_identity',lambda *a:dict(identity))
    def extract(*args):identity['etag']='changed'
    monkeypatch.setattr(module,'_extract_f40_archive',extract)
    cache=module.ValidatedF40SourceCache(tmp_path/'cache',8)
    manifest={'archive':{'file':'facts.tar','bytes':3},'sources':[{'bytes':3}]}
    with pytest.raises(ValueError,match='changed during complete'):
        with cache.acquire(tmp_path/'manifest.json',manifest):pass
    assert not cache.entries and cache.bytes==0


def test_verified_prepared_members_reuse_persisted_identity_and_cache_budget(tmp_path, monkeypatch):
    cache = module.ValidatedF40SourceCache(tmp_path/'cache', 5)
    manifest = {'archive': {'file': 'episodes.tar', 'bytes': 40}, 'sources': [{'bytes': 3}]}
    object_identity = {'etag': 'accepted', 'bytes': 40}
    monkeypatch.setattr(module, '_archive_object_identity', lambda *args: dict(object_identity))
    monkeypatch.setattr(module, '_extract_f40_archive', lambda *args: pytest.fail('cache must reuse the verified members'))
    directory = tmp_path/'prepared'
    directory.mkdir()
    (directory/'stock').write_bytes(b'abc')
    assert cache.adopt_verified_members(directory, manifest, dict(object_identity))
    assert not directory.exists()
    assert cache.telemetry()['adopted'] == 1

    other = tmp_path/'other'
    other.mkdir()
    other_manifest = {'archive': {'file': 'other.tar', 'bytes': 50}, 'sources': [{'bytes': 3}]}
    path = tmp_path/'manifest.json'
    with cache.acquire(path, manifest, verify_archive_on_hit=True) as root:
        assert (root/'stock').read_bytes() == b'abc'
        assert not cache.adopt_verified_members(other, other_manifest, dict(object_identity))
        assert other.is_dir()
        assert cache.telemetry()['retained_bytes'] == 3

    object_identity['etag'] = 'changed'
    with pytest.raises(ValueError, match='identity changed'):
        with cache.acquire(path, manifest, verify_archive_on_hit=True):
            pass
    assert all(entry['pins'] == 0 for entry in cache.entries.values())
