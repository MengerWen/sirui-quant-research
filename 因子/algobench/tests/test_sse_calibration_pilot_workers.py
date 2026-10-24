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


def test_resident_partition_balances_both_phase_costs(monkeypatch):
    import verify_sse_calibration_pilot as pilot
    codes = [str(i) for i in range(48)]
    weights = {code:[1.,20. if i in (0,16,32) else 1.] for i,code in enumerate(codes)}
    monkeypatch.setattr(pilot, 'WORKLOAD_WEIGHTS', weights)
    buckets = pilot.resident_buckets(codes)
    assert sorted(code for bucket in buckets for code in bucket) == sorted(codes)
    assert max(sum(weights[code][0] for code in bucket) for bucket in buckets) <= 5.
    assert max(sum(weights[code][1] for code in bucket) for bucket in buckets) <= 22.


def test_support_restore_bucket_rejects_changed_weights(tmp_path):
    import hashlib
    import numpy as np
    import verify_sse_calibration_pilot as pilot
    path = tmp_path/'supports.npz'
    values,weights = np.asarray([1.,2.]),np.asarray([.5,.5])
    identity = {'lane':{'sha256':hashlib.sha256(values.tobytes()+weights.tobytes()).hexdigest()}}
    arrays = {'600000__lane__values':values,'600000__lane__weights':weights}
    np.savez_compressed(path,**arrays)
    result = pilot.verify_support_bucket((0,str(path),[('600000',identity)]))
    assert result['status']=='passed' and result['arrays']==2 and result['stocks']==1
    np.savez_compressed(path,**{**arrays,'600000__lane__weights':weights*2})
    with pytest.raises(ValueError,match='support restore differs'):
        pilot.verify_support_bucket((0,str(path),[('600000',identity)]))


def test_failed_control_publication_preserves_recovery_bytes(monkeypatch, tmp_path):
    import json
    import verify_sse_calibration_pilot as pilot
    staging=tmp_path/'control'
    monkeypatch.setattr(pilot,'CONTROL_STAGING_ROOT',staging)
    monkeypatch.setattr(pilot,'ObjectPublication',lambda *args:object())
    def fail(*args,**kwargs):
        raise IOError('publication unavailable')
    monkeypatch.setattr(pilot,'publish_file',fail)
    with pytest.raises(IOError,match='publication unavailable'):
        pilot.save(Path('/home/wenjie/hdd-store/outputs/sirui/test/receipt.json'),{'status':'passed'})
    retained=list(staging.rglob('*.json'))
    assert len(retained)==1 and json.loads(retained[0].read_text())=={'status':'passed'}


def test_hot_cleanup_requires_persisted_plan_before_deleting(monkeypatch,tmp_path):
    import certify_sse_native_replay_r2 as certification
    import audit_sse_native_certification_inputs as audit
    monkeypatch.setattr(audit,'hot_references',lambda path:None)
    day=tmp_path/'2026-06-30'
    day.mkdir()
    source=day/'order.parquet'
    source.write_bytes(b'certified test source')
    def fail(*args,**kwargs):
        raise IOError('plan publication unavailable')
    with pytest.raises(IOError,match='plan publication unavailable'):
        certification.remove_day(day,{'order':[source]},tmp_path/'receipts',write_receipt=fail)
    assert source.read_bytes()==b'certified test source'
