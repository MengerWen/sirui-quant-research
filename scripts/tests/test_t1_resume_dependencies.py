import hashlib
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_t1_progress_archives as preparation


def test_resume_identity_matches_the_production_kernel_binding(tmp_path, monkeypatch):
    kernel = tmp_path/'kernel.json'
    kernel.write_bytes(b'{"frozen":"six-kernels"}\n')
    expected_sha = hashlib.sha256(kernel.read_bytes()).hexdigest()
    monkeypatch.setattr(preparation, 'KERNEL_SHA', expected_sha)
    monkeypatch.setattr(preparation.selected, '_load_context', lambda *args: (object(), preparation.DATES))
    monkeypatch.setattr(preparation.selected, '_expected_day_identity', lambda **args: (
        dict(date=args['day'], business_revision=args['revision'], calculation_contract_hash='collector'), {}))
    identities = preparation.target_day_identities('execution', kernel_path=kernel)
    for day in preparation.DATES:
        production = dict(date=day, business_revision='execution', calculation_contract_hash='collector')
        preparation.daily.bind_calibration_dependencies(production, kernel, None)
        assert identities[day] == production
        assert identities[day]['calculation_contract_hash'] != 'collector'
    kernel.write_bytes(b'{"frozen":"different"}\n')
    with pytest.raises(ValueError, match='六核'):
        preparation.target_day_identities('execution', kernel_path=kernel)
