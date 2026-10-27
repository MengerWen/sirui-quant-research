import hashlib
import os
from pathlib import Path

import pytest
from algobench.artifact_io import ObjectPublication
from algobench import formal_f40_stages as facts

pytestmark=pytest.mark.skipif(os.name!='posix',reason='canonical company mounts are POSIX paths')


def test_account_mapping_keeps_existing_wangly_native_reader():
    sse=ObjectPublication.for_path('/home/wenjie/hdd-store/outputs/owned/data.json')
    szse=ObjectPublication.for_path('/home/wangly/hdd-store/outputs/owned/data.json')
    assert sse.prefix=='quota/wenjie' and not sse.native_control_reads
    assert szse.prefix=='sirui-wangly/wangly' and szse.native_control_reads
    assert ObjectPublication.for_path('/home/wenjie/hdd-store-other/data') is None


def test_sse_archive_stages_signed_bytes_with_a_size_limit(tmp_path,monkeypatch):
    data=b'bounded-derived-support'
    digest=hashlib.sha256(data).hexdigest()
    staged=[]
    class Publication:
        def object_size(self,path): return len(data)
        def stage_verified(self,path,destination,*,expected_sha256,maximum_bytes):
            assert expected_sha256==digest and maximum_bytes>=len(data)
            staged.append(destination)
            destination.write_bytes(data)
    monkeypatch.setattr(ObjectPublication,'for_path',lambda path:Publication())
    monkeypatch.setenv('SIRUI_F40_TEMP_ROOT',str(tmp_path))
    path=Path('/home/wenjie/hdd-store/outputs/owned/facts.tar')
    with facts._archive_reader(path,expected_sha256=digest,maximum_bytes=len(data)) as handle:
        assert handle.read()==data
        assert Path(handle.name).parent.is_relative_to(tmp_path)
    assert not staged[0].exists()
    with pytest.raises(ValueError,match='bounded'):
        with facts._archive_reader(path,expected_sha256=digest,maximum_bytes=len(data)-1):
            pass


def test_f40_fork_pool_preserves_all_four_stage_arrays(tmp_path):
    import json,sys
    import numpy as np
    scripts=Path(__file__).resolve().parents[3]/'scripts'
    sys.path.insert(0,str(scripts))
    from calibrate_open5m_f40_stages import calibrate_f40_stages
    from test_formal_f40_stages import write_source
    day='2026-04-22'
    inputs=tmp_path/'inputs'
    source_root=inputs/'daily_supports'/('date='+day)
    _,source=write_source(source_root/'f40_sources')
    manifest=dict(date=day,business_revision='rev',universe_hash='u',expected_stock_days=1,
        no_evidence_codes=[],sources=[source])
    manifest['archive']=facts.archive_f40_sources(source_root/'f40_sources',source_root/'facts.tar',[source])
    path=source_root/'f40_sources.json'
    path.write_text(json.dumps(manifest))
    (source_root/'receipt.json').write_text(json.dumps(dict(universe_hash='u',
        f40_sources_sha256=hashlib.sha256(path.read_bytes()).hexdigest())))
    outputs=[]
    measurements={}
    for context in (None,'fork'):
        destination=tmp_path/('default' if context is None else 'fork')
        result=calibrate_f40_stages(output_root=destination,source_root=inputs,dates=[day],
            revision='rev',dates_sha256='dates',workers=1,process_context=context,
            stage_measurements=measurements if context else None)
        outputs.append(result)
    assert outputs[0]['parameters']==outputs[1]['parameters']
    assert outputs[0]['theta40_L']==outputs[1]['theta40_L']
    assert set(measurements)=={'episode','anchor','cost','match_1'}
    assert all(value['startup_wall_seconds']>=0 for value in measurements.values())
    for stage in measurements:
        prefix=Path('f40_stages')/stage/('date='+day)/'supports.npz'
        with np.load(tmp_path/'default'/prefix) as left,np.load(tmp_path/'fork'/prefix) as right:
            assert set(left.files)==set(right.files)
            assert all(left[key].dtype==right[key].dtype and left[key].tobytes()==right[key].tobytes() for key in left.files)
