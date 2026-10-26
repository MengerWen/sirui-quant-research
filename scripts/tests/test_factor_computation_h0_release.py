from pathlib import Path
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
