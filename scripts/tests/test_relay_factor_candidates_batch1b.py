from datetime import datetime
from pathlib import Path
import io
import hashlib
import shutil
import subprocess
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


def test_source_shell_exits_when_request_input_closes():
    bash=shutil.which('bash')
    if not bash or not Path(bash).exists():pytest.skip('bash is unavailable')
    result=subprocess.run([bash,'-s'],input=r.source_script().encode(),capture_output=True,timeout=5)
    assert result.returncode==0,result.stderr
    lines=result.stdout.splitlines()
    assert lines[0].startswith(b'FC_COPY_PID=') and lines[1:]==[b'FC_COMPLETE']


class Input(io.BytesIO):
    def close(self):self.written=self.getvalue();super().close()


class StreamSSH:
    def __init__(self,output):
        self.stdin=Input();self.stdout=io.BytesIO(output);self.code=None
    def poll(self):return self.code
    def wait(self,timeout):self.code=0 if self.code is None else self.code;return self.code
    def terminate(self):self.code=1


def file_row(tmp_path,name,data):
    return dict(id=name,path='/tmp/wangly-fc-round18-a-test/'+name,
                local=str(tmp_path/name),bytes=len(data),sha256=hashlib.sha256(data).hexdigest())


def framed(row,data,offset=0):
    return f"FC_BEGIN\t{offset}\t{row['bytes']}\t{row['path']}\n".encode()+data+b'FC_END\n'


def test_source_stream_reuses_connection_and_resumes_partial(tmp_path,monkeypatch):
    old=file_row(tmp_path,'old.parquet',b'old');Path(old['local']).write_bytes(b'old')
    a=file_row(tmp_path,'a.parquet',b'abc\nxyz');b=file_row(tmp_path,'b.parquet',b'123456')
    Path(b['local']+'.partial').write_bytes(b'12')
    process=StreamSSH(b'FC_COPY_PID=123\n'+framed(a,b'abc\nxyz')+framed(b,b'3456',2)+b'FC_COMPLETE\n')
    calls=[]
    def launch(argv,**kwargs):calls.append(argv);return process
    monkeypatch.setattr(r.subprocess,'Popen',launch)
    r.source_files({'files':[old,a,b]},tmp_path,r.Priority(tmp_path))
    assert len(calls)==1 and calls[0][-1]=='bash -s'
    assert b'0\t7\t/tmp/wangly-fc-round18-a-test/a.parquet\n' in process.stdin.written
    assert b'2\t6\t/tmp/wangly-fc-round18-a-test/b.parquet\n' in process.stdin.written
    assert Path(a['local']).read_bytes()==b'abc\nxyz' and Path(b['local']).read_bytes()==b'123456'
    assert not Path(b['local']+'.partial').exists()


@pytest.mark.parametrize('failure',['sha','truncated','framing','yield'])
def test_source_stream_preserves_unaccepted_payload(tmp_path,monkeypatch,failure):
    row=file_row(tmp_path,'a.parquet',b'abcdef')
    payload={'sha':framed(row,b'xxxxxx'),'truncated':framed(row,b'abc')[:-(len(b'FC_END\n'))],
             'framing':framed(row,b'abcdefX'),'yield':b'FC_YIELD\n'}[failure]
    process=StreamSSH(b'FC_COPY_PID=123\n'+payload)
    monkeypatch.setattr(r.subprocess,'Popen',lambda *a,**k:process)
    with pytest.raises((ValueError,RuntimeError)):
        r.source_files({'files':[row]},tmp_path,r.Priority(tmp_path))
    assert not Path(row['local']).exists()
    assert process.stdin.closed


def test_source_gateway_failures_stop_at_three_without_payload(tmp_path,monkeypatch):
    row=file_row(tmp_path,'a.parquet',b'abcdef');calls=[]
    def launch(*a,**k):
        p=StreamSSH(b'match asset failed: Core API error\n');calls.append(p);return p
    monkeypatch.setattr(r.subprocess,'Popen',launch);monkeypatch.setattr(r.time,'sleep',lambda _:None)
    with pytest.raises(r.SourceConnectionError):r.source_files({'files':[row]},tmp_path,r.Priority(tmp_path))
    assert len(calls)==3 and not Path(row['local']+'.partial').exists()
    assert all(p.poll() is not None for p in calls)
