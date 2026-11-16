from pathlib import Path

import pandas as pd
import pytest

import _bootstrap
from szse344_d24_inventory import metadata, part_matches, read_development, read_period, signed_sources


def test_test_sources_are_explicit_and_development_contract_is_preserved(tmp_path):
    path = tmp_path / 'candidate.parquet'
    pd.DataFrame(dict(date=['2025-09-30', '2025-10-09', '2026-10-30'], value=[1., 2., 3.])).to_parquet(path)
    assert read_development(path, ['date', 'value']).column('value').to_pylist() == [1.]
    with pytest.raises(ValueError, match='Development'):
        read_development(path, ['date'], last='2026-10-30')
    assert read_period(path, ['date', 'value'], first='2025-10-09', last='2026-10-30').column('value').to_pylist() == [2., 3.]
    with pytest.raises(ValueError, match='calendar'):
        read_period(path, ['date'], first='2024-01-02', last='2026-11-02')
    assert not part_matches('/values/szse-2026.parquet', 'stock')
    assert part_matches('/values/szse-2026.parquet', 'stock', include_test=True)
    assert not part_matches('/values/sse-2026.parquet', 'stock', include_test=True)


def test_full_g2_inventory_preserves_development_object_identity():
    inventory = metadata()
    inventory['candidates'] = [r for r in inventory['candidates'] if r['group'] == 'G2']
    old = signed_sources(inventory)
    full = signed_sources(inventory, include_test=True)
    assert set(old) == set(full)
    assert len(full) >= 34
    for vid, source in old.items():
        full_by_path = {r['path']: r for r in full[vid]['objects']}
        assert all(full_by_path[r['path']] == r for r in source['objects'])
        assert any(Path(r['path']).name == 'szse-2026.parquet' for r in full[vid]['objects'])
