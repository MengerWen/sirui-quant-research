"""Pinned evidence for explicitly declared calibration identity transitions."""
import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCHEMA = 'open5m-calibration-compatibility-v1'


def load_compatibility_declaration(path, expected_sha256):
    raw = Path(path).read_bytes()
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


def require_declared_compatibility(declaration, source, target, *, config_hash, feature_scope_identity):
    if declaration is None:
        raise ValueError('scientific identity pair has no compatibility declaration')
    matches = [row for row in declaration['document']['pairs']
        if row['source_scientific_code_sha256'] == source and row['target_scientific_code_sha256'] == target]
    if (len(matches) != 1 or matches[0].get('config_hash') != config_hash
            or matches[0].get('feature_scope_identity') != feature_scope_identity):
        raise ValueError('scientific identity pair or contract is not declared compatible')
    return matches[0]
