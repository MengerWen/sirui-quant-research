from dataclasses import fields
import json
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench import formal_bbo_checkpoint as cache
from algobench.formal_pairing import PairCandidateBuildStats


def test_complete_side_receipt_requires_intact_payload_and_commits_last(tmp_path):
    source=dict(bbo_checkpoint_identity='a'*64,bbo_checkpoint_root=str(tmp_path/'saved'),
        bbo_checkpoint_scratch=str(tmp_path/'hot'))
    stats=PairCandidateBuildStats(**{field.name:0 for field in fields(PairCandidateBuildStats)})
    row=dict(stats=stats,matches=pd.DataFrame(dict(side=['B'],W=[.125],replacement_order_id=[1])),
        best_positive=np.array([np.nan,.125]),telemetry=dict(response_seconds=8.,matching_seconds=2.),
        wall_seconds=12.,cpu_seconds=11.,response_seconds=8.,matching_seconds=2.,pid=1)
    assert cache.load_side(source,(0,0)) is None
    cache.save_side(source,(0,0),row)
    actual=cache.load_side(source,(0,0))
    pd.testing.assert_frame_equal(actual['matches'],row['matches'],check_exact=True)
    assert actual['checkpoint_reused'] and actual['historical_cost']['wall_seconds']==12.
    assert cache.load_side(dict(source,bbo_checkpoint_identity='b'*64),(0,0)) is None
    receipt=next((tmp_path/'saved').glob('*/receipt.json'))
    payload=receipt.parent/'best.npy'
    payload.write_bytes(payload.read_bytes()+b'corrupt')
    with pytest.raises(ValueError,match='differs'):
        cache.load_side(source,(0,0))


def test_identity_seals_input_sequence_dtype_code_contract_and_parameters(tmp_path,monkeypatch):
    context=SimpleNamespace(date='2025-07-16',code='600930')
    source=dict(context=context,lifecycle=pd.DataFrame(dict(a=[1,2])),prestate=pd.DataFrame(),
        kwargs=dict(gate=2.),bbo_specs=())
    first=cache.source_identity(source,'contract')
    assert cache.source_identity(source,'contract')==first
    assert cache.source_identity(source,'changed')!=first
    source['lifecycle']=source['lifecycle'].iloc[::-1]
    assert cache.source_identity(source,'contract')!=first
    source['lifecycle']=pd.DataFrame(dict(a=[1.,2.]))
    assert cache.source_identity(source,'contract')!=first
    source['lifecycle']=pd.DataFrame(dict(a=[1,2]))
    sha=cache.sha256_file
    monkeypatch.setattr(cache,'sha256_file',lambda path:'f'*64 if path.name=='formal_f40_cache.py' else sha(path))
    assert cache.source_identity(source,'contract')==first
    monkeypatch.setattr(cache,'sha256_file',lambda path:'f'*64 if path.name=='formal_sparse_assignment.py' else sha(path))
    assert cache.source_identity(source,'contract')!=first
