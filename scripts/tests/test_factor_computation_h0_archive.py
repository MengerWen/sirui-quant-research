from copy import deepcopy
import io
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_factor_computation_h0 as archive


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX owner and mode contract')
def test_complete_archive_round_trip_preserves_contents_links_and_modes(tmp_path):
    source=tmp_path/'server-version'
    (source/'bin').mkdir(parents=True)
    (source/'bin/node').write_bytes(b'payload')
    (source/'bin/node').chmod(0o755)
    (source/'node').symlink_to('bin/node')
    rows=archive.portable_snapshot(source)
    path=tmp_path/'server.tar'
    archive.create_archive(source,rows,path)
    restored=archive.restore_archive(path,source.name,rows,tmp_path/'restored')
    assert (restored/'node').read_bytes()==b'payload'
    assert archive.content_identity(archive.portable_snapshot(restored))==archive.content_identity(rows)


@pytest.mark.parametrize('fault',['content','missing','duplicate','mode','link'])
def test_archive_rejects_corruption_and_member_contract_changes(tmp_path,fault):
    rows=[dict(path='',kind='d',mode=0o755,uid=1,gid=1),
          dict(path='data',kind='f',mode=0o644,uid=1,gid=1,bytes=3,sha256=archive.hashlib.sha256(b'abc').hexdigest()),
          dict(path='link',kind='l',mode=0o777,uid=1,gid=1,target='data')]
    path=tmp_path/'server.tar'
    with tarfile.open(path,'w') as out:
        for row in rows + ([rows[1]] if fault=='duplicate' else []):
            if row['path']=='data' and fault=='missing':continue
            member=tarfile.TarInfo('server'+('/'+row['path'] if row['path'] else ''))
            member.uid=1;member.gid=1;member.mode=row['mode']
            if row['kind']=='d':member.type=tarfile.DIRTYPE
            elif row['kind']=='l':member.type=tarfile.SYMTYPE;member.linkname='other' if fault=='link' else 'data'
            else:
                member.size=3
                if fault=='mode':member.mode=0o600
            out.addfile(member,io.BytesIO(b'bad' if fault=='content' else b'abc') if row['kind']=='f' else None)
    with pytest.raises(ValueError):archive.verify_archive(path,'server',rows)
