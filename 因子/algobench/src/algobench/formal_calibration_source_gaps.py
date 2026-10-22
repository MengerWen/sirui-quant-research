"""Exact source failures retained as unavailable members of calibration universes."""
import hashlib
import json
from pathlib import Path
import re

SCHEMA = 'open5m-calibration-source-gaps-v1'
IDENTITY_FIELDS = ('date', 'code', 'source_identity', 'rejection_reason')


def load_source_gap_registry(path, expected_sha256):
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError('source gap registry SHA-256 differs')
    document = json.loads(raw)
    if document.get('schema_version') != SCHEMA or not isinstance(document.get('entries'), list):
        raise ValueError('invalid source gap registry')
    keys = []
    for row in document['entries']:
        if (not re.fullmatch(r'\d{4}-\d{2}-\d{2}', row.get('date', ''))
                or not re.fullmatch(r'\d{6}', row.get('code', ''))
                or not re.fullmatch(r'[0-9a-f]{64}', row.get('source_identity', ''))
                or not row.get('rejection_reason') or not row.get('status') or not row.get('evidence')):
            raise ValueError('invalid source gap identity or evidence')
        keys.append(tuple(row[k] for k in IDENTITY_FIELDS))
    if len(set(keys)) != len(keys):
        raise ValueError('duplicate source gap identity')
    return dict(document=document, sha256=digest, path=str(Path(path).resolve()))


def match_source_gap(registry, *, date, code, source_identity, rejection_reason):
    if registry is None:
        return None
    identity = dict(date=str(date), code=str(code), source_identity=str(source_identity),
                    rejection_reason=str(rejection_reason))
    matches = [row for row in registry['document']['entries']
               if all(row[k] == identity[k] for k in IDENTITY_FIELDS)]
    if len(matches) != 1:
        return None
    return {**identity, 'status': 'data_source_gap_unavailable',
            'registry_sha256': registry['sha256']}


def registered_source_candidate(registry, date, code):
    if registry is None:
        return False
    return any(row['date'] == str(date) and row['code'] == str(code)
               for row in registry['document']['entries'])
