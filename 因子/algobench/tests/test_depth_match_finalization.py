import sys
from pathlib import Path

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
from finalize_open5m_depth_match_run import load_guard,guard_correct,seal
from algobench.depth_match_run import atomic_json,file_hash,read_json


def test_finalized_guard_pointer(tmp_path):
    source=tmp_path/'source.json';pointer=tmp_path/'pointer.json'
    atomic_json(source,{'exit_code':None,'end_ts':None})
    pointer.write_text(str(source))
    with pytest.raises(ValueError,match='finalized'):load_guard(pointer)
    atomic_json(source,{'exit_code':0,'end_ts':'2026-09-08T00:00:00Z'})
    assert load_guard(pointer)[0]['exit_code']==0
    assert not guard_correct(load_guard(pointer)[0])


def test_seal_hashes_and_immutability(tmp_path):
    (tmp_path/'artifact.csv').write_text('x\n1\n')
    seal(tmp_path,{'status':'performance_failed'})
    record=read_json(tmp_path/'RUN_SEAL.json')
    assert record['result_hash']==file_hash(tmp_path/'DM_RESULT.json')
    assert record['inventory_hash']==file_hash(tmp_path/'evidence/SHA256SUMS')
    assert 'RUN_SEAL.json' not in (tmp_path/'evidence/SHA256SUMS').read_text()
    with pytest.raises(FileExistsError):seal(tmp_path,{'status':'accepted'})
