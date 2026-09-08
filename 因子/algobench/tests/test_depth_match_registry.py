import copy

import pytest

from algobench.depth_match_registry import (
    depth_match_columns, depth_match_contract, depth_match_registry_hash,
    parse_depth_match_column, render_depth_match_column, load_depth_match_config,
)


def test_frozen_columns_round_trip():
    columns = depth_match_columns()
    assert len(columns) == len(set(columns)) == 24
    assert columns[:2] == ('dm01_exact_buy', 'dm01_exact_sell')
    assert columns[-2:] == ('dm12_persistent_buy', 'dm12_persistent_sell')
    assert all(render_depth_match_column(*parse_depth_match_column(c)) == c for c in columns)
    for bad in ('dm01_exact_total', 'dm13_buy', 'f01_buy', 'dm01_exact_buy_extra'):
        with pytest.raises(ValueError):
            parse_depth_match_column(bad)


def test_contract_identity_covers_semantics():
    contract = depth_match_contract()
    assert len(contract['specs']) == 24
    for field, replacement in [('directions', ['buy']), ('denominator', 'side_orders'),
                               ('parameters', {'quantity_grid': 200})]:
        changed = copy.deepcopy(contract)
        changed[field] = replacement
        assert depth_match_registry_hash(changed) != depth_match_registry_hash()
    assert depth_match_contract() == contract
    assert depth_match_registry_hash(dict(reversed(list(contract.items())))) == depth_match_registry_hash()


def test_config_matches_frozen_contract():
    config = load_depth_match_config('configs/open5m_depth_match_2024_2026q2_v1.yaml')
    assert config['factor_count'] == 24
    assert config['runtime']['memory_max'] == '100G'
