from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from recover_open5m_t1_staged_day import next_staged_date, source_identity, FULL_DATES_SHA256
from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY


def sample():
    replay = ReplayOptions(CUTOFF_REPLAY, True).metadata()
    target = dict(date='2025-08-27', business_revision='new', universe_hash='universe',
                  input_fingerprint='input', config_hash='config', kernel_sha256='kernel',
                  calculation_contract_hash='b'*64)
    receipt = dict(target, business_revision='old', calculation_contract_hash='a'*64,
                   calibration_lineage=dict(scientific_code_sha256='c'*64,
                       feature_scope_identity={'scope': 'T1'}, replay_options=replay))
    pair = dict(source_scientific_code_sha256='c'*64, target_scientific_code_sha256='d'*64,
        source_calculation_contract_hash='a'*64, target_calculation_contract_hash='b'*64,
        config_hash='config', feature_scope_identity={'scope': 'T1'},
        source_replay_options=replay, target_replay_options=replay)
    declaration = dict(document={'pairs': [pair]}, path=str(Path(__file__).resolve()), sha256='e'*64)
    return receipt, target, declaration


def test_recovery_keeps_source_revision_contract_and_lineage():
    receipt, target, declaration = sample()
    original = deepcopy(receipt)
    identity = source_identity(receipt, target, declaration, 'old', 'd'*64)
    assert receipt == original
    assert identity == {key: receipt[key] for key in target}


@pytest.mark.parametrize('field', ['date', 'universe_hash', 'input_fingerprint', 'config_hash', 'kernel_sha256', 'business_revision'])
def test_recovery_rejects_other_inputs_and_dependencies(field):
    receipt, target, declaration = sample()
    receipt[field] = 'different'
    with pytest.raises(ValueError, match='source identity'):
        source_identity(receipt, target, declaration, 'old', 'd'*64)


@pytest.mark.parametrize('field', ['scientific_code_sha256', 'replay_options'])
def test_recovery_requires_declared_scientific_and_replay_identity(field):
    receipt, target, declaration = sample()
    receipt['calibration_lineage'][field] = 'unknown'
    with pytest.raises(ValueError, match='compatible'):
        source_identity(receipt, target, declaration, 'old', 'd'*64)


def test_recovery_only_accepts_next_date_in_full_manifest():
    dates = ('a', 'b', 'c')
    manifest = dict(selected_dates_sha256=FULL_DATES_SHA256, files=[{'date': 'a'}])
    assert next_staged_date(manifest, dates, 'b') == {'a': {'date': 'a'}}
    for rows, day in [([], 'a'), ([{'date': 'b'}], 'c'), ([{'date': 'a'}], 'c'),
                       ([{'date': 'a'}, {'date': 'b'}, {'date': 'c'}], 'c')]:
        with pytest.raises(ValueError, match='canonical'):
            next_staged_date(dict(manifest, files=rows), dates, day)
