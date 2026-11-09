"""按已签收输入与实际行集合复用有界原生分箱。"""
from collections import OrderedDict
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re

import numpy as np

from .contracts import ContractError, logical_hash
from .open5m_330_data import history_policy_from_method, training_dates_for_policy
from .open5m_330_ranking import build_dataset, dataset_parameters
from .open5m_330_runtime import _training_rows
from .szse344_contract import immutable_json


class DatasetCache:
    def __init__(self, root, input_hash, *, budget_bytes=4*1024**3, entry_limit=2*1024**3, bin_threads=None,
                 temporary_root=None, temporary_budget=16*1024**3, transient=False):
        import lightgbm as lgb
        from .szse344_runtime import sha256
        raw=Path(root).absolute()
        if any(p.is_symlink() for p in (raw,*raw.parents)):
            raise ContractError('分箱缓存目录不能经过链接')
        self.root=raw.resolve()
        if ('hdd-store' in self.root.parts or min(budget_bytes,entry_limit)<=0 or not input_hash
                or bin_threads is not None and not 1<=bin_threads<=16):
            raise ContractError('分箱缓存只用有界本地热目录')
        self.root.mkdir(parents=True,exist_ok=True)
        self.lock=(self.root/'cache.lock').open('a+b')
        if self.lock.seek(0,2)==0:self.lock.write(b'\0');self.lock.flush()
        self.lock.seek(0)
        if os.name=='posix':
            import fcntl
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        else:
            import msvcrt
            msvcrt.locking(self.lock.fileno(),msvcrt.LK_NBLCK,1)
        self.input_hash=input_hash
        self.budget,self.entry_limit=budget_bytes,entry_limit
        self.bin_threads=bin_threads
        self.transient=transient
        self.claim_binning=nullcontext
        self.temporary_root=Path(temporary_root).resolve() if temporary_root else self.root
        self.temporary_budget=temporary_budget
        if self.root!=self.temporary_root and self.temporary_root not in self.root.parents:
            raise ContractError('分箱缓存不在登记热目录内')
        backend=dict(lightgbm=lgb.__version__,library_sha256=sha256(lgb.basic._LIB._name))
        self._identity=dict(schema='szse344-bin-cache-v1',input_hash=input_hash,
            backend=backend,budget_bytes=budget_bytes,entry_limit=entry_limit,bin_threads=bin_threads)
        if transient:
            self._identity['transient'] = True
        immutable_json(self.root/'identity.json',self._identity)
        self.entries=OrderedDict()
        self.bytes=0
        self.hits=self.misses=self.evictions=0
        self.contracts={}
        for path in sorted(self.root.iterdir(),key=lambda p:(p.stat().st_mtime_ns,p.name)):
            if path.name in ('identity.json','cache.lock'):continue
            if path.suffix=='.bin' and re.fullmatch(r'[0-9a-f]{64}',path.stem):continue
            if path.suffix!='.json' or not re.fullmatch(r'[0-9a-f]{64}',path.stem) or path.is_symlink():
                raise ContractError('分箱缓存有未签收材料，先核对归属与容量')
            row=json.loads(path.read_text())
            binary=self.root/(path.stem+'.bin')
            if row['key']!=path.stem or binary.is_symlink() or not binary.is_file() or binary.stat().st_size!=row['bytes']:
                raise ContractError('分箱缓存清单或载荷不同')
            self.entries[path.stem]=row
            self.bytes+=row['bytes']
        for path in self.root.glob('*.bin'):
            if path.stem not in self.entries:raise ContractError('分箱缓存缺少签收收据')
        if self.bytes>self.budget:raise ContractError('已有分箱缓存超过预算')

    def bind(self,contract,candidate,blocks,*,threads,seed=None):
        if self.lock.closed:raise ContractError('分箱缓存已关闭')
        if candidate['family']=='ranking' and threads!=1:
            raise ContractError('排名分箱复用固定每模型1线程')
        if self.transient:
            return dict(hit=False, categories=tuple(candidate.get('categorical_indices', ())),
                        bin_threads=self.bin_threads or threads)
        import lightgbm as lgb
        from .szse344_runtime import training_spec,sha256
        admitted=set(training_dates_for_policy([b.trade_date for b in blocks],history_policy_from_method(candidate)))
        rows=[]
        for block in blocks:
            if block.trade_date not in admitted:continue
            mask=_training_rows(contract.science,candidate,block)
            if not mask.any():continue
            rows.append(dict(date=str(block.trade_date),size=block.size,count=int(mask.sum()),
                columns=int(block.features.shape[1]),mask_sha256=hashlib.sha256(np.packbits(mask).tobytes()).hexdigest()))
        if not rows:raise ContractError('分箱缓存没有训练行')
        spec=training_spec(contract,candidate,threads=threads,maximum=max(r['count'] for r in rows),seed=seed)
        params={**dataset_parameters(spec),**spec.parameters}
        params['num_threads']=self.bin_threads or threads
        bin_params=lgb.Dataset(None,params=params).get_params()
        categories=tuple(candidate.get('categorical_indices', ()))
        # feature_pre_filter=false时，官方Dataset.get_params不含叶子限制。
        if params.get('feature_pre_filter',False):raise ContractError('分箱复用要求禁用特征预过滤')
        if id(contract) not in self.contracts:self.contracts[id(contract)]=(contract,contract.contract_hash())
        identity=self.contracts[id(contract)][1]
        key_fields=dict(input_hash=self.input_hash,contract_hash=identity,rows=rows,
            parameters=bin_params,threads=threads,bin_threads=params['num_threads'],ranking=spec.is_ranking)
        if candidate.get('comparison_input_hash'):
            key_fields['comparison_input_hash'] = candidate['comparison_input_hash']
        if categories:
            key_fields['categorical_indices']=categories
        key=logical_hash(key_fields)
        row=self.entries.get(key)
        if row:
            path=self.root/(key+'.bin')
            if path.stat().st_size!=row['bytes'] or sha256(path)!=row['sha256']:
                raise ContractError('已签收分箱缓存字节不同')
            self.entries.move_to_end(key)
            self.hits+=1
        else:self.misses+=1
        return dict(key=key,hit=row is not None,rows=sum(r['count'] for r in rows),categories=categories,
            columns=rows[0]['columns'],parameters=bin_params,bin_threads=params['num_threads'])

    @staticmethod
    def check_fields(dataset,training,binding):
        if dataset.num_data()!=binding['rows'] or dataset.num_feature()!=binding['columns']:
            raise ContractError('分箱缓存维度不同')
        np.testing.assert_array_equal(dataset.get_label(),np.asarray(training['target'],np.float32))
        weight=dataset.get_weight()
        expected=np.asarray(training['weight'],np.float32)
        if weight is None:
            if not np.equal(expected,1).all():raise ContractError('分箱读取后缺少当前权重')
        else:np.testing.assert_array_equal(weight,expected)
        if training['group'] is None:
            if dataset.get_group() is not None:raise ContractError('回归缓存含排序分组')
        else:np.testing.assert_array_equal(dataset.get_group(),training['group'])

    def dataset(self,binding,spec,training):
        if self.lock.closed:raise ContractError('分箱缓存已关闭')
        import lightgbm as lgb
        from .szse344_runtime import sha256
        if binding['hit']:
            path=self.root/(binding['key']+'.bin')
            dataset=lgb.Dataset(str(path),label=training['target'],weight=training['weight'],group=training['group'],
                params={**dataset_parameters(spec),**spec.parameters,'num_threads':binding['bin_threads']},free_raw_data=True)
            dataset.construct()
            self.check_fields(dataset,training,binding)
            return dataset
        categories=binding.get('categories')
        dataset=build_dataset(spec,training['features'],training['target'],training['weight'],group=training['group'],
            **({'categorical_feature': categories} if categories else {}))
        dataset.free_raw_data=True
        dataset._update_params({**spec.parameters,'num_threads':binding['bin_threads']})
        with self.claim_binning():
            dataset.construct()
        if self.transient:
            binding = dict(binding, rows=training['features'].shape[0], columns=training['features'].shape[1])
            self.check_fields(dataset,training,binding)
            return dataset
        self.check_fields(dataset,training,binding)
        path=self.root/(binding['key']+'.bin')
        temporary=self.root/(binding['key']+'.partial')
        usage=sum(p.stat().st_size for p in self.temporary_root.rglob('*') if p.is_file())
        reserve=min(self.entry_limit,binding['rows']*(4*binding['columns']+16)+64*1024**2)
        if usage+reserve>self.temporary_budget:
            raise ContractError('热目录不足以容纳分箱写入峰值')
        dataset.save_binary(str(temporary))
        size=temporary.stat().st_size
        if size>self.entry_limit or size>self.budget:
            raise ContractError('单个分箱载荷超过已登记包络')
        while self.bytes+size>self.budget:
            key,row=next(iter(self.entries.items()))
            binary,receipt=self.root/(key+'.bin'),self.root/(key+'.json')
            if (binary.is_symlink() or receipt.is_symlink() or sha256(binary)!=row['sha256']
                    or json.loads(receipt.read_text())!=row):
                raise ContractError('待淘汰分箱身份不同，保留现场')
            if os.name=='posix':
                if str(binary) in Path('/proc/self/maps').read_text() or any(
                        str(p.resolve())==str(binary) for p in Path('/proc/self/fd').iterdir()):
                    raise ContractError('待淘汰分箱仍有运行引用')
            binary.unlink()
            receipt.unlink()
            self.entries.pop(key)
            self.bytes-=row['bytes'];self.evictions+=1
        row=dict(key=binding['key'],bytes=size,sha256=sha256(temporary),rows=binding['rows'],
            columns=binding['columns'],parameters=binding['parameters'])
        temporary.rename(path)
        immutable_json(self.root/(binding['key']+'.json'),row)
        if sha256(path)!=row['sha256']:raise ContractError('分箱发布回读不同')
        self.entries[binding['key']]=row
        self.bytes+=size
        return dataset

    def summary(self):
        return dict(hits=self.hits,misses=self.misses,evictions=self.evictions,bytes=self.bytes,
            logical_bytes=sum(p.stat().st_size for p in self.root.iterdir() if p.is_file()),
            budget_bytes=self.budget,entry_limit=self.entry_limit,bin_threads=self.bin_threads,
            **({'transient': True} if self.transient else {}))

    def execution_identity(self):
        identity=json.loads((self.root/'identity.json').read_text())
        if identity!=self._identity:raise ContractError('分箱执行身份在运行中改变')
        return dict(root=str(self.root),identity=identity)

    def close(self):
        self.lock.close()
