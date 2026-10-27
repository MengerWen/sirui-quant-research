"""Canonical SSE calibration diagnostics shared by pilot and history runners."""
import hashlib
import math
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
