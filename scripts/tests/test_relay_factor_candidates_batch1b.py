from datetime import datetime
from pathlib import Path
import io
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import relay_factor_candidates_batch1b as r


def test_source_connection_header_rejects_gateway_errors_before_payload():
    class SSH:
        def __init__(self,line):self.stdout=io.BytesIO(line);self.code=None
        def poll(self):return self.code
        def terminate(self):self.code=1
        def wait(self,timeout):return self.code
    good=SSH(b'FC_COPY_PID=12345\npayload')
    assert r.source_pid(good)==12345 and good.stdout.read()==b'payload'
    failed=SSH(b'match asset failed: Core API error\n')
    with pytest.raises(r.SourceConnectionError,match='copy protocol'):r.source_pid(failed)
    assert failed.code==1


def test_protected_window_and_shared_serial_transfer_rate():
    moment=lambda t:datetime.fromisoformat('2026-11-06T'+t+'+08:00')
    assert r.transfer_window(moment('08:49:59'))==(0,None)
    assert r.transfer_window(moment('08:50:00'))==(2700,None)
    assert r.transfer_window(moment('09:35:00'))==(0,600_000)
    assert r.transfer_window(moment('15:00:00'))==(0,None)
    assert r.transfer_window(datetime.fromisoformat('2026-11-07T09:00:00+08:00'))==(0,None)


def test_relay_inventory_binds_only_completed_projection_files(tmp_path):
    records=[dict(id=str(i),path='/tmp/wangly-fc-round18-a-test/'+str(i)+'.parquet',bytes=10,sha256='a'*64) for i in range(683)]
    request=dict(copy_files=[],already_transferred_unique_bytes=100)
    inventory=r.inventory_from_projection(dict(complete=True,records=records),request,tmp_path)
    assert len(inventory['files'])==683
    assert inventory['files'][0]['target']==r.TARGET+'/0.parquet'
    records[0]['path']='/home/wangly/hdd-store/original.parquet'
    with pytest.raises(ValueError,match='prepared task files'):
        r.inventory_from_projection(dict(complete=True,records=records),request,tmp_path)
