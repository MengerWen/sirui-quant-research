from pathlib import Path

import pandas as pd
import pytest

import _bootstrap
from szse344_d24_inventory import metadata, part_matches, read_development, read_period, signed_sources
from algobench.ml.contracts import ContractError
from run_factor_model_comparison import g2_members, read_test_predictions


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


def test_candidate_identity_keeps_frozen_parameters_and_original_manifest():
    original = dict(seeds=[1], members={'morning':[dict(tree_id='tree', iteration=90,
                    candidate=dict(learning_rate=.1, max_depth=5))]})
    result = g2_members(original, dict(input_hash='dev', categorical_indices=[]), 'full', ['a','b'])
    assert result['members']['morning'][0]['iteration'] == 90
    assert result['members']['morning'][0]['candidate']['learning_rate'] == .1
    assert 'comparison' not in original
    assert 'comparison_columns' not in original['members']['morning'][0]['candidate']
    assert result['comparison']['development_input_hash'] == 'dev'
    assert result['comparison']['full_source_hash'] == 'full'


def test_test_predictions_reject_missing_period_wrong_member_dtype_and_column_order():
    from copy import deepcopy
    import numpy as np
    members = [dict(id=f'm{i}', tree_id=f't{i//5}', seed=i%5, iteration=90) for i in range(25)]
    rows, frames = [], {}
    for horizon in ('morning','close'):
        for segment, day in (('seen','2025-10-09'),('unseen','2026-07-01')):
            key = f'{horizon}-{segment}'
            frames[key] = pd.DataFrame(dict(date=[day], code=['000001'], ensemble=[12.],
                                             **{m['id']: np.array([i],np.float32) for i,m in enumerate(members)}))
            rows.append(dict(horizon=horizon,segment=segment,frozen_hash='frozen',
                             prediction=key,prediction_rows=1,models=members))
    record=dict(status='complete',frozen_hash='frozen',rows=rows)
    kwargs=dict(expected_frozen_hash='frozen',dates=['2025-10-09','2026-07-01'],read_frame=frames.__getitem__)
    assert len(read_test_predictions(record,**kwargs)) == 4
    bad=deepcopy(record);bad['rows'].pop()
    with pytest.raises(ContractError,match='缺失'):
        read_test_predictions(bad,**kwargs)
    bad=deepcopy(record);bad['rows'][0]['models'].pop()
    with pytest.raises(ContractError,match='25 成员'):
        read_test_predictions(bad,**kwargs)
    key='morning-seen';frame=frames[key]
    frames[key]=frame[list(frame.columns)[::-1]]
    with pytest.raises(ContractError,match='列序'):
        read_test_predictions(record,**kwargs)
    frames[key]=frame.astype({'m0':'float64'})
    with pytest.raises(ContractError,match='精度'):
        read_test_predictions(record,**kwargs)
