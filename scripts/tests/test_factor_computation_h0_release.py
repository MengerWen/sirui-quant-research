from pathlib import Path
import json
import shutil
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_factor_computation_h0 as release


@pytest.fixture
def case(tmp_path, monkeypatch):
    source = tmp_path / 'old-installation'
    source.mkdir()
    row = dict(source=str(source), archive='retained.tar', archive_sha256='archive-sha',
               allocated_bytes=4096, manifest=[dict(path='data', kind='f', sha256='file-sha')])
    receipt = dict(targets={})
    monkeypatch.setattr(release, 'TARGETS', (source,))
    monkeypatch.setattr(release, 'canonical', Mock())
    monkeypatch.setattr(release, 'no_references', Mock())
    monkeypatch.setattr(release, 'portable_snapshot', Mock(return_value=row['manifest']))
    monkeypatch.setattr(release, 'snapshot', Mock(return_value=row['manifest']))
    monkeypatch.setattr(release, 'persist', Mock())
    monkeypatch.setattr(release, 'remove_target', Mock(side_effect=lambda p, _: p.rmdir()))
    publication = Mock()
    publication.readback_sha256.return_value = 'archive-sha'
    return source, row, receipt, publication


def test_verified_release_persists_intent_and_rechecks_archive(case):
    source, row, receipt, publication = case
    def remove(path, expected):
        assert receipt['targets'][str(source)]['status'] == 'prepared'
        assert release.persist.call_count == 1
        path.rmdir()
    release.remove_target.side_effect = remove
    release.release_one(publication, row, receipt)
    assert not source.exists()
    assert receipt['targets'][str(source)]['status'] == 'removed'
    assert publication.readback_sha256.call_count == 2
    assert release.persist.call_count == 2


@pytest.mark.parametrize('fault', ['archive', 'source', 'reference', 'whitelist', 'snapshot'])
def test_invalid_release_preserves_installation(case, fault, monkeypatch):
    source, row, receipt, publication = case
    if fault == 'archive': publication.readback_sha256.return_value = 'wrong'
    if fault == 'source': release.portable_snapshot.return_value = []
    if fault == 'reference': release.no_references.side_effect = ValueError('active reference')
    if fault == 'whitelist': monkeypatch.setattr(release, 'TARGETS', ())
    if fault == 'snapshot': release.snapshot.return_value = []
    with pytest.raises(ValueError): release.release_one(publication, row, receipt)
    release.remove_target.assert_not_called()
    assert source.exists()


def test_missing_source_requires_prepared_receipt(case):
    source, row, receipt, publication = case
    source.rmdir()
    with pytest.raises(ValueError, match='without a prepared'): release.release_one(publication, row, receipt)
    receipt['targets'][str(source)] = dict(status='prepared', archive_sha256='archive-sha')
    release.release_one(publication, row, receipt)
    release.remove_target.assert_not_called()
    assert receipt['targets'][str(source)]['archive_readback_after']


def test_failed_post_release_readback_preserves_prepared_recovery_state(case):
    source, row, receipt, publication = case
    publication.readback_sha256.side_effect = ['archive-sha', 'wrong']
    with pytest.raises(ValueError): release.release_one(publication, row, receipt)
    assert not source.exists()
    assert receipt['targets'][str(source)]['status'] == 'prepared'


@pytest.mark.parametrize('extra', [False, True])
def test_hot_cleanup_requires_exact_inventory_and_retains_neighbor(tmp_path, monkeypatch, extra):
    hot, control, neighbor = tmp_path/'hot', tmp_path/'control', tmp_path/'keep'
    hot.mkdir(); control.mkdir(); neighbor.write_bytes(b'keep')
    restore = hot/'RESTORE.md'; restore.write_bytes(b'restore')
    if extra: (hot/'unregistered').write_bytes(b'new work')
    receipt = dict(manifest_sha256=release.MANIFEST_SHA, complete=True)
    (control/'release-receipt.json').write_text(json.dumps(receipt))
    monkeypatch.setattr(release, 'HOT', hot)
    monkeypatch.setattr(release, 'CONTROL', control)
    monkeypatch.setattr(release, 'canonical', Mock())
    monkeypatch.setattr(release, 'no_references', Mock())
    monkeypatch.setattr(release, 'snapshot', Mock(return_value=[dict(kind='f', bytes=7, allocated_bytes=4096)]))
    monkeypatch.setattr(release, 'quota', Mock(return_value={}))
    publication = Mock()
    publication.readback_sha256.return_value = release.digest(restore)
    publication.read_json.side_effect = lambda p: json.loads((control/p.name).read_text(encoding='utf-8'))
    def native_remove(argv, **kwargs):
        assert argv == ['rm', '-r', '--one-file-system', '--preserve-root=all', '--', str(hot)]
        assert json.loads((control/'hot-cleanup-receipt.json').read_text(encoding='utf-8'))['complete'] is False
        shutil.rmtree(hot)
    remove = Mock(side_effect=native_remove)
    monkeypatch.setattr(release.subprocess, 'run', remove)
    if extra:
        with pytest.raises(ValueError, match='unregistered'): release.clean_hot(publication, dict(sources=[]))
        remove.assert_not_called()
        assert hot.exists()
    else:
        release.clean_hot(publication, dict(sources=[]))
        assert not hot.exists()
        assert json.loads((control/'hot-cleanup-receipt.json').read_text(encoding='utf-8'))['complete']
    assert neighbor.read_bytes() == b'keep'
