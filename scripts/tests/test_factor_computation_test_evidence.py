from copy import deepcopy
import hashlib
import io
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import archive_factor_computation_test_evidence as evidence


@pytest.mark.parametrize('fault',[None,'bytes','mode'])
def test_compressed_evidence_checks_original_bytes_and_permissions(tmp_path,fault):
    body=b'synthetic fixture evidence'*20
    row=dict(path='test_example0/input.json',kind='f',mode=0o644,uid=1,gid=1,
             bytes=len(body),sha256=hashlib.sha256(body).hexdigest())
    package=tmp_path/'evidence.tar.gz'
    with tarfile.open(package,'w:gz') as out:
        member=tarfile.TarInfo('test-evidence/'+row['path'])
        member.mode=0o600 if fault=='mode' else row['mode']
        member.uid=1;member.gid=1;member.size=len(body)
        out.addfile(member,io.BytesIO(b'x'*len(body) if fault=='bytes' else body))
    if fault:
        with pytest.raises(ValueError):evidence.verify_archive(package,'test-evidence',[row])
    else:evidence.verify_archive(package,'test-evidence',[row])


def test_selection_rejects_outside_fixture_paths(tmp_path):
    row=dict(path=str(tmp_path/'real.json'),relative='.pytest_tmp/a/../real.json',symlink=False)
    with pytest.raises(ValueError,match='outside'):
        evidence.select_sources(dict(new_files=[row]),tmp_path)


@pytest.mark.skipif(sys.platform=='win32',reason='POSIX inode and allocation contract')
@pytest.mark.parametrize('suffix',['','/output/daily_supports/date=2024-10-08'])
def test_selection_preserves_exact_identity_and_rejects_changed_evidence(tmp_path,suffix):
    parent=tmp_path/('test_runtime0'+suffix);parent.mkdir(parents=True)
    source=parent/'input.json';source.write_text('{"synthetic":true}')
    actual=evidence.portable_snapshot(source)[0]
    row={key:actual[key] for key in ('bytes','allocated_bytes','mtime_ns','uid','device','inode')}
    row.update(path=str(source),relative='.pytest_tmp/a/test_runtime0'+suffix+'/input.json',symlink=False)
    selected=evidence.select_sources(dict(new_files=[row]),tmp_path)
    assert selected[0]['row']['sha256']==evidence.digest(source)
    changed=deepcopy(row);changed['inode']+=1
    with pytest.raises(ValueError,match='changed'):
        evidence.select_sources(dict(new_files=[changed]),tmp_path)
