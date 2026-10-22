"""沪市认证准入的内容身份与外部证据要求。"""
import hashlib
from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_sse_native_certification_inputs as audit


def item_for(path, **extra):
    return dict(path=str(path), bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(), **extra)


def test_readable_hash_conflict_never_uses_recovery(tmp_path):
    path = tmp_path / 'source'
    path.write_bytes(b'expected')
    item = item_for(path)
    path.write_bytes(b'changed!')
    def forbidden(*args):
        pytest.fail('hash conflict must not invoke object recovery')
    with pytest.raises(audit.CacheIntegrityError, match='readable registered page differs'):
        audit.read_verified(item, tmp_path, recover=forbidden)


def test_missing_mount_uses_recovery_and_checks_returned_bytes(tmp_path):
    recovered = tmp_path / 'restored-source.bin'
    recovered.write_bytes(b'official')
    item = item_for(recovered)
    item['path'] = str(tmp_path / 'absent')
    def recover(*args):
        return recovered, 'verified_object_restore'
    assert audit.read_verified(item, tmp_path, recover=recover)[0] == recovered
    recovered.write_bytes(b'corrupt!')
    with pytest.raises(audit.CacheIntegrityError, match='restored page differs'):
        audit.read_verified(item, tmp_path, recover=recover)


def test_cumulative_pair_cannot_substitute_for_external_triple():
    result = audit.snapshot_requirements(audit.SNAPSHOT_COLUMNS, 93000000, 93459000)
    assert result['cumulative_count_present'] and result['cumulative_volume_present']
    assert result['ten_level_columns_present']
    assert not result['last_price_present']
    assert not result['contains_0925']


def test_empty_snapshot_page_does_not_fabricate_auction_coverage():
    result = audit.snapshot_requirements(audit.SNAPSHOT_COLUMNS | {'lastprice'}, None, None)
    assert result['last_price_present']
    assert not result['contains_0925']


def test_actual_parquet_metadata_and_row_counts_are_checked(tmp_path):
    path = tmp_path / 'snapshot.parquet'
    pq.write_table(pa.table(dict(nescsecurityid=['600000.SH'], mdtime=['93000000'])), path)
    item = item_for(path, rows=2)
    with pytest.raises(audit.CacheIntegrityError, match='schema or row count'):
        audit.inspect_page(('2024-01-02', 'snapshot', item, ['nescsecurityid', 'mdtime']), tmp_path)


def test_recovery_cleanup_cannot_remove_persistent_source(tmp_path):
    path = tmp_path / 'source.parquet'
    path.write_bytes(b'original')
    with pytest.raises(ValueError, match='outside task boundary'):
        audit.remove_restored(path, item_for(path), tmp_path)
    assert path.read_bytes() == b'original'


def test_hot_inventory_rejects_unregistered_members(tmp_path):
    (tmp_path / 'unrelated-result').write_bytes(b'preserve')
    with pytest.raises(ValueError, match='unexpected hot root member'):
        audit.hot_inventory(tmp_path)
    assert (tmp_path / 'unrelated-result').is_file()


def test_hot_inventory_rejects_external_symlink(tmp_path):
    root = tmp_path / 'task'
    root.mkdir()
    (root / 'guard').mkdir()
    (root / 'guard' / 'outside').symlink_to(tmp_path)
    with pytest.raises(ValueError, match='outside task'):
        audit.hot_inventory(root)
