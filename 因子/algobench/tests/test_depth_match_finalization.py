import sys
from pathlib import Path

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
from finalize_open5m_depth_match_run import load_guard,guard_correct,seal,compare_panels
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


def test_complete_panel_comparison_checks_values_counts_and_ties(tmp_path):
    import pandas as pd
    from algobench.depth_match_registry import depth_match_columns
    day='2026-04-01';roots=[tmp_path/'left',tmp_path/'right']
    for root in roots:
        atomic_json(root/'config.json',{'parameters':{'grid':100},'runtime':{'memory_max':'100G','shards':2}})
        atomic_json(root/'panel/run_manifest.json',{'dates':[day]})
        directory=root/'panel/days'/day
        atomic_json(directory/'manifest.json',{'identity':dict(codes=['000001','000002'],input_hash='i',registry_hash='r',config_hash='c',resource_hash='p')})
        p=pd.DataFrame([dict(date=day,code=c,**dict.fromkeys(depth_match_columns(),.1)) for c in ('000001','000002')])
        p.to_parquet(directory/'factors.parquet',index=False)
        pd.DataFrame([dict(date=day,code=c,N=10,buy_orders=5,sell_orders=5) for c in ('000001','000002')]).to_parquet(directory/'diagnostics.parquet',index=False)
    assert compare_panels(*roots)['passed']
    atomic_json(roots[1]/'config.json',{'parameters':{'grid':100},'runtime':{'memory_max':'100G','shards':4}})
    assert compare_panels(*roots)['passed']
    atomic_json(roots[1]/'config.json',{'parameters':{'grid':200},'runtime':{'memory_max':'100G','shards':4}})
    with pytest.raises(ValueError,match='research configuration'):compare_panels(*roots)
    atomic_json(roots[1]/'config.json',{'parameters':{'grid':100},'runtime':{'memory_max':'100G','shards':4}})
    p.loc[0,'dm01_exact_buy']=.2;p.to_parquet(roots[1]/'panel/days'/day/'factors.parquet',index=False)
    result=compare_panels(*roots)
    assert not result['passed']
    assert not result['ties_exact']
