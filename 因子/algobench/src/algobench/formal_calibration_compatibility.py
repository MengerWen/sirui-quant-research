"""Pinned evidence for explicitly declared calibration identity transitions."""
import hashlib
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCHEMA = 'open5m-calibration-compatibility-v1'


def load_compatibility_declaration(path, expected_sha256):
    path = Path(path)
    if not path.is_absolute():
        path = REPO/path
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('compatibility declaration SHA-256 differs')
    document = json.loads(raw)
    if document.get('schema_version') != SCHEMA or not document.get('pairs'):
        raise ValueError('invalid compatibility declaration')
    pairs = []
    for row in document['pairs']:
        key = (row.get('source_scientific_code_sha256'), row.get('target_scientific_code_sha256'))
        if any(not isinstance(value, str) or len(value) != 64 for value in key):
            raise ValueError('invalid declared scientific identities')
        if set(row.get('proofs', {})) != {'logical', 'empirical'}:
            raise ValueError('compatibility declaration needs logical and empirical proofs')
        for evidence in row['proofs'].values():
            location = Path(evidence['path'])
            if not location.is_absolute():
                location = REPO/location
            if hashlib.sha256(location.read_bytes()).hexdigest() != evidence['sha256']:
                raise ValueError('compatibility proof SHA-256 differs')
        pairs.append(key)
    if len(set(pairs)) != len(pairs):
        raise ValueError('duplicate declared compatibility pair')
    return dict(document=document, path=str(Path(path).resolve()), sha256=expected_sha256)


def compatibility_reference(declaration):
    path = Path(declaration['path'])
    try:
        location = path.relative_to(REPO).as_posix()
    except ValueError:
        location = str(path)
    return dict(path=location, sha256=declaration['sha256'])


def require_declared_compatibility(declaration, source, target, *, config_hash, feature_scope_identity,
                                   source_calculation_contract_hash=None, target_calculation_contract_hash=None):
    if declaration is None:
        raise ValueError('scientific identity pair has no compatibility declaration')
    matches = [row for row in declaration['document']['pairs']
        if row['source_scientific_code_sha256'] == source and row['target_scientific_code_sha256'] == target]
    if (len(matches) != 1 or matches[0].get('config_hash') != config_hash
            or matches[0].get('feature_scope_identity') != feature_scope_identity):
        raise ValueError('scientific identity pair or contract is not declared compatible')
    contracts = dict(source_calculation_contract_hash=source_calculation_contract_hash,
        target_calculation_contract_hash=target_calculation_contract_hash)
    if any(value is not None for value in contracts.values()) and any(
            not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value)
            or matches[0].get(name) != value for name, value in contracts.items()):
        raise ValueError('structural calculation contracts are not declared compatible')
    return matches[0]


def structural_compatibility(declaration, receipt, *, target_scientific_code_sha256,
        target_calculation_contract_hash, feature_scope_identity, target_replay_options):
    """保留来源收据，以证据同时绑定科学身份、配置、回放和计算合同。"""
    lineage = receipt.get('calibration_lineage') or {}
    source = lineage.get('scientific_code_sha256')
    contract = receipt.get('calculation_contract_hash')
    if source == target_scientific_code_sha256 and contract == target_calculation_contract_hash:
        return {}
    pair = require_declared_compatibility(declaration, source, target_scientific_code_sha256,
        config_hash=receipt.get('config_hash'), feature_scope_identity=feature_scope_identity,
        source_calculation_contract_hash=contract,
        target_calculation_contract_hash=target_calculation_contract_hash)
    if (pair.get('source_replay_options') != lineage.get('replay_options')
            or pair.get('target_replay_options') != target_replay_options):
        raise ValueError('structural replay options are not declared compatible')
    names = ('source_scientific_code_sha256', 'target_scientific_code_sha256',
        'source_calculation_contract_hash', 'target_calculation_contract_hash',
        'config_hash', 'feature_scope_identity', 'source_replay_options', 'target_replay_options')
    return {**{name: pair[name] for name in names},
        'compatibility_declaration': compatibility_reference(declaration)}
