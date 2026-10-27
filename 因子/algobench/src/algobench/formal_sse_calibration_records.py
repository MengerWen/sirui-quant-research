"""Canonical SSE calibration diagnostics shared by pilot and history runners."""
import hashlib
import math
from functools import lru_cache
from pathlib import Path
import numpy as np


def cleaned(value):
    if isinstance(value, dict):
        return {str(k): cleaned(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [cleaned(v) for v in value]
    if isinstance(value, (np.integer, np.floating)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def support_identity(run):
    return dict(observations=run.eligible_observations, unique_values=len(run.values),
        sha256=hashlib.sha256(run.values.tobytes()+run.weights.tobytes()).hexdigest())


@lru_cache(maxsize=32)
def daily_control_codec(publication,root):
    identity=publication.read_json(Path(root)/'run_identity.json')
    return identity.get('daily_control_codec','json')


def read_day_receipt(publication,root,phase,day,*,optional=False):
    codec=daily_control_codec(publication,str(root))
    if codec not in ('json','gzip-v1'):
        raise ValueError('unknown SSE daily control codec')
    name='receipt.json.gz' if codec=='gzip-v1' else 'receipt.json'
    return publication.read_json(Path(root)/phase/day/name,optional=optional)
