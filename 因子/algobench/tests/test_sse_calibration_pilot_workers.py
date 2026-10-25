import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='pilot imports the production Linux runtime')


def test_closeout_reports_retired_payloads_explicitly(monkeypatch, tmp_path):
    import json
    import verify_sse_calibration_pilot as pilot
    (tmp_path/'retirement.json').write_text(json.dumps(dict(
        schema_version='sse-p75-performance-retirement-v1', state='retired')))
    class LocalPublication:
        def __init__(self, *args):
            pass
        def read_json(self, path,**kwargs):
            return json.loads(path.read_text())
    monkeypatch.setattr(pilot, 'ObjectPublication', LocalPublication)
    with pytest.raises(RuntimeError, match='STOP_MATERIALS_RETIRED'):
        pilot.verify_closeout(tmp_path, tmp_path/'hot')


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
