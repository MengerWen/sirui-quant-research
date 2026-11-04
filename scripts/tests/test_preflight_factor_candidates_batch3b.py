import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preflight_factor_candidates_batch3b import ADDITIONAL_PEAK_BYTES, check_envelope


def test_capacity_facet_adds_import_and_output_envelope_without_resetting_baseline():
    storage = dict(projected_bytes=100 << 30, account=dict(details=dict(quota=dict(quota=105 << 30))))
    result = check_envelope(storage)
    assert result['projected_peak_bytes'] == (100 << 30)+ADDITIONAL_PEAK_BYTES


def test_capacity_facet_rejects_peak_above_account_quota():
    storage = dict(projected_bytes=102 << 30, account=dict(details=dict(quota=dict(quota=105 << 30))))
    with pytest.raises(ValueError, match='exceeds'):
        check_envelope(storage)
