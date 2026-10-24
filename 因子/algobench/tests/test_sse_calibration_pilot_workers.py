import multiprocessing
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='pilot imports the production Linux runtime')


def resident_stock(code):
    import verify_sse_calibration_pilot as pilot
    if pilot.PHASE == 'kernel':
        pilot.RESIDENT_INPUTS[code] = (os.getpid(), code)
    else:
        assert pilot.RESIDENT_INPUTS.pop(code) == (os.getpid(), code)
        assert pilot.SCALES == {'theta': 2.}
    return dict(code=code, status='passed', worker_pid=os.getpid())


def test_persistent_workers_keep_stock_ownership_across_global_binding(monkeypatch, tmp_path):
    import verify_sse_calibration_pilot as pilot
    codes = [str(i) for i in range(48)]
    monkeypatch.setattr(pilot, 'GROUPS', {'order': {code: range(i+1) for i,code in enumerate(codes)}})
    monkeypatch.setattr(pilot, 'ROOT', tmp_path)
    monkeypatch.setattr(pilot, 'STOCK_GC', 'stock_boundary')
    monkeypatch.setattr(pilot, 'worker', resident_stock)
    context = multiprocessing.get_context('fork')
    monkeypatch.setattr(pilot, 'BARRIER', context.Barrier(16))
    with pilot.a.ProcessPoolExecutor(max_workers=16, mp_context=context) as pool:
        monkeypatch.setattr(pilot, 'RESIDENT_POOL', pool)
        first, _ = pilot.checked_bucket_pool('kernel', codes)
        second, _ = pilot.checked_bucket_pool('structure', codes, {'theta': 2.})
    assert first == second
    assert len({row['worker_pid'] for row in first}) == 16


def test_closeout_reports_retired_payloads_explicitly(monkeypatch, tmp_path):
    import json
    import verify_sse_calibration_pilot as pilot
    (tmp_path/'retirement.json').write_text(json.dumps(dict(
        schema_version='sse-p75-performance-retirement-v1', state='retired')))
    class LocalPublication:
        def __init__(self, *args):
            pass
        def read_json(self, path):
            return json.loads(path.read_text())
    monkeypatch.setattr(pilot, 'ObjectPublication', LocalPublication)
    with pytest.raises(RuntimeError, match='STOP_MATERIALS_RETIRED'):
        pilot.verify_closeout(tmp_path, tmp_path/'hot')
