from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_t1_execution_resume import compatibility_pairs


def receipt(source='a'):
    return dict(config_hash='config', calculation_contract_hash='old-contract',
        calibration_lineage=dict(scientific_code_sha256=source,
            feature_scope_identity={'scope': 'T1'}, replay_options={'version': 'v7'}))


def call(receipts):
    return compatibility_pairs(receipts, known_sources={'a', 'b'}, target='target',
        contract='new-contract', config_hash='config', proofs={'logical': {}, 'empirical': {}})


def test_resume_keeps_both_source_identities_without_editing_receipts():
    originals = [receipt(), receipt(), receipt('b')]
    saved = deepcopy(originals)
    result = call(originals)
    assert len(result) == 2
    assert originals == saved
    assert {row['source_scientific_code_sha256'] for row in result} == {'a', 'b'}
    assert all(row['source_calculation_contract_hash'] == 'old-contract' for row in result)
    assert all(row['target_calculation_contract_hash'] == 'new-contract' for row in result)


@pytest.mark.parametrize('field,value', [('config_hash', 'other'), ('calculation_contract_hash', 'other')])
def test_resume_rejects_mixed_contracts(field, value):
    changed = receipt()
    changed[field] = value
    with pytest.raises(ValueError):
        call([receipt(), changed])


def test_resume_rejects_unknown_scientific_source():
    with pytest.raises(ValueError, match='scientific identity'):
        call([receipt('unknown')])
