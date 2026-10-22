"""Exact source failures retained as unavailable members of calibration universes."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path
import re

SCHEMA = 'open5m-calibration-source-gaps-v1'
IDENTITY_FIELDS = ('date', 'code', 'source_identity', 'rejection_reason')


@lru_cache(maxsize=8)
def calibration_replay_context(config_json):
    """Resolve explicit calibration policy while retaining historical defaults."""
    from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
    config = json.loads(config_json)
    section = config.get('structural_calibration', {})
    version = section.get('replay_version', DEFAULT_REPLAY_OPTIONS.version)
    options = ReplayOptions(version, True)
    reference = section.get('source_gap_registry')
    registry = None
    if reference is not None:
        from .formal_calibration_lineage import REPO
        path = Path(reference['path'])
        registry = load_source_gap_registry(path if path.is_absolute() else REPO / path, reference['sha256'])
    return options, registry


def classify_source_failure(item, error, registry):
    """Certify a failure against the canonical source identity of the same input."""
    if not registered_source_candidate(registry, item.date, item.code):
        raise error
    from snapshot.replay.szse import replay_source_identity
    from snapshot.events import build_event_stream
    from .event_windows import canonicalize_event_block
    from .formal_evaluation_specs import load_formal_evaluation_specs
    from .formal_calibration_lineage import REPO
    window = load_formal_evaluation_specs(REPO / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    block = canonicalize_event_block(build_event_stream(item.order, item.trade, item.cancel), window_spec=window)
    gap = match_source_gap(registry, date=item.date, code=item.code,
        source_identity=replay_source_identity(block.frame), rejection_reason=str(error))
    if gap is None:
        raise error
    return gap


def bundle_source_registry(bundle):
    digest = bundle.get('source_gap_registry_sha256')
    if digest is None:
        return None
    from .formal_calibration_lineage import REPO
    return load_source_gap_registry(REPO / '因子/algobench/configs/open5m_calibration_source_gaps_v1.json', digest)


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
