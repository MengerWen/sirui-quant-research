import hashlib
import io
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import project_factor_candidates_batch1b as p


def source():
    frame=pd.DataFrame({'date':['2024-01-02','2024-01-02'],'code':['000001','000002'],
                        **{name:[1.,float('nan')] for name in p.FACTORS},'unused':[4.,5.]})
    stream=io.BytesIO();frame.to_parquet(stream,index=False)
    return frame,stream.getvalue(),{name:name for name in p.FACTORS}


def test_complete_source_hash_precedes_column_projection():
    frame,raw,mapping=source()
    expected=hashlib.sha256(raw).hexdigest()
    result=p.checked_projection(raw,expected,mapping)
    pd.testing.assert_frame_equal(result,frame[['date','code',*p.FACTORS]])
    with pytest.raises(ValueError,match='full source checksum'):
        p.checked_projection(raw[:-1]+bytes([raw[-1]^1]),expected,mapping)


def test_receipt_mapping_and_duplicate_keys_fail_closed():
    frame,raw,mapping=source()
    renamed=frame.rename(columns={name:'old__'+name for name in p.FACTORS})
    result=p.project_frame(renamed,{'old__'+name:name for name in p.FACTORS})
    pd.testing.assert_frame_equal(result,frame[['date','code',*p.FACTORS]])
    with pytest.raises(ValueError,match='unique'):
        p.project_frame(pd.concat([frame,frame.iloc[:1]]),mapping)
    with pytest.raises(ValueError,match='required projection'):
        p.project_frame(frame.drop(columns=[p.FACTORS[0]]),mapping)


def test_resume_checks_saved_bytes_and_source_identity(tmp_path):
    frame,raw,mapping=source()
    row=p.write_projected(p.project_frame(frame,mapping),tmp_path/'out.parquet')
    row.update(source_sha256=hashlib.sha256(raw).hexdigest(),request_sha256='a'*64)
    assert p.recover_record(row,source_sha256=row['source_sha256'],request_sha256='a'*64)==row
    with pytest.raises(ValueError,match='input identity'):
        p.recover_record(row,source_sha256='b'*64,request_sha256='a'*64)
    Path(row['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='completed projection'):
        p.recover_record(row,source_sha256=row['source_sha256'],request_sha256='a'*64)


def test_window_needs_both_scope_exit_and_stage1_completion(tmp_path,monkeypatch):
    import json
    control=tmp_path/'control';control.mkdir()
    cgroup=tmp_path/'cgroup';cgroup.mkdir()
    monkeypatch.setattr(p,'CONTROL',control);monkeypatch.setattr(p,'CGROUP',cgroup)
    (control/'progress.json').write_text(json.dumps(dict(completed=8,expected=182)))
    with pytest.raises(ValueError,match='did not complete'):
        p.stage1_finished()
    (control/'complete.json').write_text(json.dumps(dict(status='await_stage2_approval')))
    p.stage1_finished()
    (control/'progress.json').unlink()
    p.stage1_finished()
    (cgroup/'guard-sz344-b6-stage1-r02-6c665cd4.scope').mkdir()
    with pytest.raises(ValueError,match='scope still exists'):
        p.stage1_finished()


def test_projection_stops_for_stage2_or_deadline(tmp_path,monkeypatch):
    import time
    monkeypatch.setattr(p,'CGROUP',tmp_path);monkeypatch.setattr(p,'_STOP',False)
    assert not p.stop_requested(time.monotonic()+10)
    assert p.stop_requested(time.monotonic()-1)
    scope=tmp_path/'guard-sz344-b6-stage2-example.scope';scope.mkdir()
    (scope/'cgroup.procs').write_text('123\n')
    assert p.stop_requested(time.monotonic()+10)


def test_window_rejects_a_resumed_model_scope(tmp_path,monkeypatch):
    import json
    monkeypatch.setattr(p,'CONTROL',tmp_path);monkeypatch.setattr(p,'CGROUP',tmp_path)
    (tmp_path/'progress.json').write_text(json.dumps(dict(completed=182,expected=182)))
    scope=tmp_path/'guard-sz344-b6-stage1-r03-other.scope';scope.mkdir()
    (scope/'cgroup.procs').write_text('123\n')
    with pytest.raises(ValueError,match='another B6 scope'):
        p.stage1_finished()
