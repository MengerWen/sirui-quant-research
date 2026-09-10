"""日包归档、稀疏分块守恒、盘口 RV 和重采样完整性验收。"""
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from audit_cancel_phase_prescreen_history import copy_verified_tree,verify_blocks,verify_rv,verify_uncertainty
from algobench.cancel_phase_prescreen import descriptor_names,DIRECTIONS


def test_archive_preserves_source_and_rejects_changed_destination(tmp_path):
    source=tmp_path/'source';target=tmp_path/'target';source.mkdir()
    (source/'empty').mkdir();(source/'output').mkdir()
    (source/'output/data.bin').write_bytes(b'complete evidence')
    receipt=copy_verified_tree(source,target)
    assert copy_verified_tree(source,target)==receipt
    assert (source/'output/data.bin').read_bytes()==b'complete evidence'
    assert (target/'empty').is_dir()
    (target/'output/data.bin').write_bytes(b'changed')
    with pytest.raises(ValueError,match='content differs'):copy_verified_tree(source,target)


def block_fixture():
    hist=np.zeros(900,np.int64);hist[[0,21]]=[2,3]
    buy=np.zeros(900,np.int64);buy[0]=2
    sell=np.zeros(900,np.int64);sell[21]=3
    factors=pd.DataFrame(dict(code=['000001']*3,direction=['total','buy','sell'],eligible_orders=[10,4,6],age_histogram=[hist,buy,sell]))
    rows=[]
    for seconds in (5,10,20):
        rows.extend([dict(code='000001',direction='buy',block_seconds=seconds,eligible_orders=4,
            age_bin_index=np.array([0]),age_bin_count=np.array([2])),
            dict(code='000001',direction='sell',block_seconds=seconds,eligible_orders=6,
            age_bin_index=np.array([21]),age_bin_count=np.array([3]))])
    return pd.DataFrame(rows),factors


@pytest.mark.parametrize('fault',[None,'count','denominator','duplicate','unknown'])
def test_sparse_block_conservation(fault):
    blocks,factors=block_fixture()
    if fault=='count':blocks.at[0,'age_bin_count'][0]=1
    elif fault=='denominator':blocks.at[0,'eligible_orders']=5
    elif fault=='duplicate':
        blocks.at[0,'age_bin_index']=np.array([0,0]);blocks.at[0,'age_bin_count']=np.array([1,1])
    elif fault=='unknown':blocks.at[0,'code']='000002'
    if fault:
        with pytest.raises((ValueError,AssertionError)):verify_blocks(blocks,factors)
    else:verify_blocks(blocks,factors)


def test_rv_uses_only_observed_adjacent_pairs():
    mid=np.array([10.,11.,12.,13.,14.,15.]);mask=np.ones(6,bool)
    squared=np.sum(np.diff(np.log(mid))**2)
    frame=pd.DataFrame(dict(quote_mid_grid=[mid,mid],quote_valid_grid=[mask,np.array([1,1,0,0,1,1],bool)],
                            rv_pair_coverage=[1.,.4],rv_squared=[squared,np.nan],rv=[np.sqrt(squared),np.nan]))
    verify_rv(frame)
    frame.loc[1,'rv']=0
    with pytest.raises(ValueError,match='below required coverage'):verify_rv(frame)


@pytest.mark.parametrize('fault',[None,'duplicate','missing','date','probability','repeats'])
def test_uncertainty_complete_cartesian_keys(tmp_path,fault):
    keys=pd.MultiIndex.from_product([['2024-01-02'],['000001','000002'],DIRECTIONS,[5,10,20],descriptor_names()],
                                    names=['date','code','direction','block_seconds','descriptor'])
    frame=keys.to_frame(index=False);frame['valid_repeats']=128
    for i in range(1,6):frame[f'group_{i}_probability']=.2
    if fault=='duplicate':frame=pd.concat([frame,frame.iloc[[0]]],ignore_index=True)
    elif fault=='missing':frame=frame.iloc[1:]
    elif fault=='date':frame.loc[0,'date']='2024-01-03'
    elif fault=='probability':frame.loc[0,'group_1_probability']=.1
    elif fault=='repeats':frame.loc[0,'valid_repeats']=129
    path=tmp_path/'uncertainty.parquet';frame.to_parquet(path,index=False)
    if fault:
        with pytest.raises((ValueError,AssertionError)):verify_uncertainty(path,['000001','000002'],'2024-01-02')
    else:assert verify_uncertainty(path,['000001','000002'],'2024-01-02')==len(frame)
