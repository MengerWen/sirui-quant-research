"""六核持久发布复用原生对象传输和完整哈希回读。"""
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel


@pytest.mark.parametrize('kind', ['json', 'parquet', 'file'])
def test_persistent_publication_uses_owned_local_encoding_and_verified_object_upload(tmp_path, monkeypatch, kind):
    source, target = tmp_path/'source', tmp_path/'remote'/'result'
    source.write_bytes(b'complete-data')
    uploads = []
    publication = object()
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: publication if Path(path)==target else None, raising=False)
    def publish(local, persistent, **options):
        assert persistent == target
        assert options['object_publication'] is publication and options['prepare_parent'] is False
        assert local != target and local.exists()
        uploads.append(local.read_bytes())
        return hashlib.sha256(uploads[-1]).hexdigest()
    monkeypatch.setattr(kernel, '_publish_object_file', publish, raising=False)
    if kind == 'json':kernel.atomic_write_json(target, {'status':'complete'})
    elif kind == 'parquet':kernel._atomic_write_parquet(pd.DataFrame({'x':[1,2]}), target)
    else:kernel._publish_large_file(source, target)
    assert len(uploads)==1 and not target.parent.exists()
    if kind == 'json':assert json.loads(uploads[0]) == {'status':'complete'}
    if kind == 'file':assert uploads[0] == source.read_bytes()


def test_native_completion_absence_is_decided_by_the_object_reader(tmp_path, monkeypatch):
    target=tmp_path/'unmounted'/'receipt.json'
    class Publication:
        def read_json(self, path, *, optional):
            assert path == target and optional
            return None
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: Publication(), raising=False)
    assert kernel.load_completed_date_receipt(target,{}) is None


def test_native_readback_failure_keeps_source_uncommitted(tmp_path, monkeypatch):
    source, target = tmp_path/'source', tmp_path/'remote'/'result'
    source.write_bytes(b'complete-data')
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: object(), raising=False)
    def reject(*args, **kwargs):raise ValueError('publication readback mismatch')
    monkeypatch.setattr(kernel, '_publish_object_file', reject, raising=False)
    with pytest.raises(ValueError, match='readback mismatch'):
        kernel._publish_large_file(source,target)
    assert source.read_bytes()==b'complete-data' and not target.exists()


def test_parquet_identity_reuses_the_verified_publication_hash(tmp_path, monkeypatch):
    target = tmp_path/'remote'/'result.parquet'
    payloads = []
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: object())
    def publish(source, destination, **kwargs):
        assert destination == target
        payloads.append(source.read_bytes())
        return hashlib.sha256(payloads[-1]).hexdigest()
    monkeypatch.setattr(kernel, '_publish_object_file', publish)
    monkeypatch.setattr(kernel, 'sha256_file', lambda path: pytest.fail('verified object must not be downloaded twice'))
    size, digest = kernel._atomic_write_parquet(pd.DataFrame({'x': [1, 2]}), target, with_identity=True)
    assert (size, digest) == (len(payloads[0]), hashlib.sha256(payloads[0]).hexdigest())


def test_committed_components_and_import_do_not_require_mount_read_permissions(tmp_path, monkeypatch):
    source = tmp_path/'unmounted-source.parquet'
    target = tmp_path/'unmounted-target.parquet'
    encoded = pd.DataFrame({'date': ['2026-04-22'], 'code': ['000001'], 'value': [1.]}).to_parquet(index=False)
    digest = hashlib.sha256(encoded).hexdigest()
    class Publication:
        def stage_verified(self, path, destination, *, expected_sha256, maximum_bytes):
            assert path == source and expected_sha256 == digest and len(encoded) <= maximum_bytes
            destination.write_bytes(encoded)
    publication = Publication()
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: publication
        if Path(path) in (source, target) else None)
    frame = kernel.read_committed_parquet(source, expected_sha256=digest)
    assert frame.value.tolist() == [1.]
    uploads = []
    def publish(local, persistent, **options):
        assert persistent == target and options['expected_sha256'] == digest
        assert options['object_publication'] is publication
        uploads.append(local.read_bytes())
        return digest
    monkeypatch.setattr(kernel, '_publish_object_file', publish)
    kernel._atomic_copy_verified(source, target, digest)
    assert uploads == [encoded] and not source.exists() and not target.exists()
