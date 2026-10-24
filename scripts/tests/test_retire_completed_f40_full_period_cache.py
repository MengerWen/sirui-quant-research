from copy import deepcopy
import stat
from pathlib import Path

import pytest

from retire_completed_f40_full_period_cache import validate_target, PREFIX
import retire_completed_f40_full_period_cache as retirement
from calibrate_open5m_f40_stages import _canonical
import hashlib


def target():
    parent=PREFIX+'date=2025-04-02/'+'a'*64
    return dict(date='2025-04-02', target=dict(key=parent+'/episodes.tar',uid='1007',
        mode=str(stat.S_IFREG|0o600),bytes=123), manifest=dict(key=parent+'/manifest.json'), sha256='b'*64)


def test_accepts_owned_archive_with_its_same_day_manifest():
    row=target()
    assert validate_target(row)[1]=='2025-04-02'


@pytest.mark.parametrize('field', ['source_root','other_run','date','owner','symlink','manifest','sha'])
def test_rejects_archive_outside_fixed_retirement_contract(field):
    row=target()
    if field=='source_root': row['target']['key']=row['target']['key'].replace('f40_episode_cache','daily_supports')
    if field=='other_run': row['target']['key']=row['target']['key'].replace('f40-full-period-20261024','f40-p75-20261024')
    if field=='date': row['date']='2025-04-03'
    if field=='owner': row['target']['uid']='1006'
    if field=='symlink': row['target']['mode']=str(stat.S_IFLNK|0o777)
    if field=='manifest': row['manifest']['key']+='/other.json'
    if field=='sha': row['sha256']='bad'
    with pytest.raises(ValueError): validate_target(row)


def setup_retirement(monkeypatch):
    dates=(Path(__file__).resolve().parents[2]/'因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt').read_text().splitlines()
    rows=[]
    for day in dates:
        row=target()
        row['date']=day
        row['target']['key']=row['target']['key'].replace('2025-04-02',day)
        row['manifest']['key']=row['manifest']['key'].replace('2025-04-02',day)
        rows.append(row)
    proof={'terminal':'accepted'}
    plan=dict(schema='completed-f40-full-period-cache-retirement-v1',
        terminal_proof=proof,entries=rows,max_delete_bytes=123*601)
    saved={str(retirement.ROOT/'cache_retirement/plan.json'):plan}
    monkeypatch.setattr(retirement,'terminal_proof',lambda:proof)
    monkeypatch.setattr(retirement,'retained',lambda objects,row:None)
    monkeypatch.setattr(retirement,'no_references',lambda paths:None)
    monkeypatch.setattr(retirement,'_read_stage_record',lambda path,**kwargs:deepcopy(saved.get(str(path))))
    monkeypatch.setattr(retirement,'_publish_stage_record',lambda path,record:saved.__setitem__(str(path),deepcopy(record)))
    class Objects:
        def __init__(self):self.deleted=set();self.fail_once=False;self.calls=[]
        def account(self):return {'details':dict(versioning=False,versioningSuspended=False)}
        def absent(self,key):return key in self.deleted
        def delete(self,identity):
            key=identity['key'];self.calls.append(key);self.deleted.add(key)
            if self.fail_once:
                self.fail_once=False
                raise RuntimeError('connection lost after deletion')
    return Objects(),hashlib.sha256(_canonical(plan)).hexdigest(),rows


def test_interrupted_delete_resumes_from_persisted_prepared_target(monkeypatch):
    objects,digest,rows=setup_retirement(monkeypatch)
    objects.fail_once=True
    with pytest.raises(RuntimeError,match='connection lost'):
        retirement.retire(objects,digest)
    receipt=retirement.retire(objects,digest)
    assert receipt['complete'] and len(receipt['removed'])==601
    assert objects.calls.count(rows[0]['target']['key'])==1
    assert receipt['removed_bytes']==123*601


def test_missing_archive_without_prepared_receipt_stops_deletion(monkeypatch):
    objects,digest,rows=setup_retirement(monkeypatch)
    objects.deleted.add(rows[0]['target']['key'])
    with pytest.raises(ValueError,match='without a prepared receipt'):
        retirement.retire(objects,digest)
    assert not objects.calls
