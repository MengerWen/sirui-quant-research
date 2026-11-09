"""原生分箱接口的行身份、字段覆盖与有界生命周期。"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.ml.open5m_330_runtime import DayBlock,assemble_training_block
from algobench.ml.szse344_contract import load_contract
from algobench.ml.szse344_dataset_cache import DatasetCache
import algobench.ml.szse344_dataset_cache as cache_module
from algobench.ml.contracts import ContractError


@pytest.fixture(scope='module')
def contract():return load_contract()


def blocks():
    return [DayBlock(d.date(),np.arange(10,dtype=float).reshape(5,2),np.array([-.03,.01,.02,.04,.05]),
        np.array([True,True,False,True,True]),np.array([True,False,False,False,False]),
        np.zeros(5,bool),np.array(['000001','000002','000003','000004','000005']))
        for d in pd.bdate_range('2024-01-02',periods=4)]


def candidate(contract,target='R1',alpha=0.,history='full_no_decay'):
    method=next(m for m in contract.science.methods.method_candidates() if m['target_id']==target
        and m['date_weight_alpha']==alpha and m['history_id']==history)
    return dict(method,candidate_id='synthetic-cache',num_leaves=7,max_depth=-1,min_data_in_leaf=20,
        max_bin=63,learning_rate=.1,lambda_l1=0.,lambda_l2=0.,feature_fraction=1.,bagging_fraction=1.,
        bagging_freq=0,bagging_by_query=False,max_boost_round=1000,device_type='cpu',seed=20260918)


@pytest.mark.parametrize('target,alpha,history',[('R3',.5,'full_hl60'),('R5',1.,'rolling_120'),('LONG20',0.,'full_hl20')])
def test_training_payload_can_reuse_features_without_changing_supervision(contract,target,alpha,history):
    c=candidate(contract,target,alpha,history)
    full=assemble_training_block(contract.science,c,blocks())
    thin=assemble_training_block(contract.science,c,blocks(),include_features=False)
    assert thin['features'] is None
    for key in ('target','weight','group'):
        np.testing.assert_array_equal(full[key],thin[key])
    assert full['row_dates']==thin['row_dates']
    assert full['max_daily_cross_section']==thin['max_daily_cross_section']


class DatasetDouble:
    def __init__(self,data,label=None,weight=None,group=None,params=None,**kwargs):
        self.params=params or {}
        source=json.loads(Path(data).read_text()) if isinstance(data,str) else {}
        self.x=np.asarray(source['x'] if source else data) if data is not None else np.empty((0,0))
        self.y=np.asarray(label if label is not None else source.get('y',[]),np.float32)
        actual_weight=weight if weight is not None else source.get('weight')
        self.weight=None if actual_weight is None or np.equal(actual_weight,1).all() else np.asarray(actual_weight,np.float32)
        actual_group=group if group is not None else source.get('group')
        self.group=None if actual_group is None else np.asarray(actual_group,np.int32)
    def get_params(self):return {k:v for k,v in self.params.items() if k in ('max_bin','data_random_seed','feature_pre_filter')}
    def _update_params(self,params):self.params.update(params)
    def construct(self):return self
    def num_data(self):return self.x.shape[0]
    def num_feature(self):return self.x.shape[1]
    def get_label(self):return self.y
    def get_weight(self):return self.weight
    def get_group(self):return self.group
    def save_binary(self,path):
        Path(path).write_text(json.dumps(dict(x=self.x.tolist(),y=self.y.tolist(),
            weight=None if self.weight is None else self.weight.tolist(),
            group=None if self.group is None else self.group.tolist())))


@pytest.fixture
def native_double(tmp_path,monkeypatch):
    library=tmp_path/'native.so';library.write_bytes(b'native-interface-double')
    monkeypatch.setitem(sys.modules,'lightgbm',SimpleNamespace(Dataset=DatasetDouble,__version__='interface-double',
        basic=SimpleNamespace(_LIB=SimpleNamespace(_name=str(library)))))
    def build(spec,features,target,weight,*,group=None):
        return DatasetDouble(features,label=target,weight=weight,group=group,params=dict(spec.parameters))
    monkeypatch.setattr(cache_module,'build_dataset',build)


def test_bin_identity_omits_targets_weights_but_binds_rows_threads_and_seed(tmp_path,contract,native_double):
    cache=DatasetCache(tmp_path/'bins','signed-input',budget_bytes=100_000,entry_limit=100_000)
    data=blocks();first=candidate(contract)
    try:
        binding=cache.bind(contract,first,data,threads=2)
        from algobench.ml.szse344_runtime import training_spec
        full=assemble_training_block(contract.science,first,data)
        cache.dataset(binding,training_spec(contract,first,threads=2,maximum=4),full)
        second=candidate(contract,'R5',1.,'full_hl60')
        hit=cache.bind(contract,second,data,threads=2)
        assert hit['hit'] and hit['key']==binding['key']
        thin=assemble_training_block(contract.science,second,data,include_features=False)
        dataset=cache.dataset(hit,training_spec(contract,second,threads=2,maximum=4),thin)
        np.testing.assert_array_equal(dataset.get_label(),thin['target'].astype(np.float32))
        np.testing.assert_array_equal(dataset.get_weight(),thin['weight'].astype(np.float32))
        assert cache.bind(contract,first,data,threads=4)['key']!=binding['key']
        assert cache.bind(contract,first,data,threads=2,seed=1)['key']!=binding['key']
        changed=[replace(data[0],label_valid=np.ones(5,bool)),*data[1:]]
        assert cache.bind(contract,first,changed,threads=2)['key']!=binding['key']
        assert cache.bind(contract,candidate(contract,'LONG20'),data,threads=1)['key']!=binding['key']
        with pytest.raises(ContractError,match='固定每模型1线程'):
            cache.bind(contract,candidate(contract,'LONG20'),data,threads=2)
    finally:cache.close()


def test_bin_cache_reloads_receipts_evicts_within_budget_and_rejects_corruption(tmp_path,contract,native_double):
    from algobench.ml.szse344_runtime import training_spec
    root=tmp_path/'bounded'
    cache=DatasetCache(root,'signed-input',budget_bytes=2500,entry_limit=2500)
    c=candidate(contract);data=blocks();training=assemble_training_block(contract.science,c,data)
    try:
        for seed in range(12):
            binding=cache.bind(contract,c,data,threads=2,seed=seed)
            cache.dataset(binding,training_spec(contract,c,threads=2,maximum=4,seed=seed),training)
        assert cache.bytes<=cache.budget and cache.evictions>0
        key=binding['key']
    finally:cache.close()
    reopened=DatasetCache(root,'signed-input',budget_bytes=2500,entry_limit=2500)
    try:
        assert reopened.bind(contract,c,data,threads=2,seed=11)['hit']
        (root/(key+'.bin')).write_bytes(b'corrupt')
        with pytest.raises(ContractError,match='字节不同'):
            reopened.bind(contract,c,data,threads=2,seed=11)
    finally:reopened.close()


def test_bin_write_requires_peak_space_before_materialization(tmp_path,contract,native_double):
    from algobench.ml.szse344_runtime import training_spec
    root=tmp_path/'capacity'
    cache=DatasetCache(root,'signed-input',budget_bytes=1_000_000,entry_limit=1_000_000,temporary_budget=50_000)
    c=candidate(contract);data=blocks()
    try:
        binding=cache.bind(contract,c,data,threads=2)
        training=assemble_training_block(contract.science,c,data)
        with pytest.raises(ContractError,match='热目录'):
            cache.dataset(binding,training_spec(contract,c,threads=2,maximum=4),training)
        assert not list(root.glob('*.partial')) and not list(root.glob('*.bin'))
    finally:cache.close()


def test_transient_binning_constructs_same_fields_without_writing_payload(tmp_path, contract, native_double):
    from algobench.ml.szse344_runtime import training_spec

    root = tmp_path/'transient'
    cache = DatasetCache(root, 'signed-input', bin_threads=4, transient=True)
    c = candidate(contract)
    data = blocks()
    try:
        binding = cache.bind(contract, c, data, threads=1)
        training = assemble_training_block(contract.science, c, data)
        dataset = cache.dataset(binding, training_spec(contract, c, threads=1, maximum=4), training)
        np.testing.assert_array_equal(dataset.get_label(), training['target'].astype(np.float32))
        assert dataset.params['num_threads'] == 4
        assert {path.name for path in root.iterdir()} == {'identity.json', 'cache.lock'}
    finally:
        cache.close()


def test_bin_execution_identity_is_bound_and_immutable(tmp_path,native_double):
    cache=DatasetCache(tmp_path/'identity','signed-input',bin_threads=16)
    try:
        observed=cache.execution_identity()
        assert observed['identity']['input_hash']=='signed-input'
        assert observed['identity']['bin_threads']==16
        path=cache.root/'identity.json'
        changed=json.loads(path.read_text());changed['bin_threads']=8;path.write_text(json.dumps(changed))
        with pytest.raises(ContractError,match='执行身份'):
            cache.execution_identity()
    finally:cache.close()
