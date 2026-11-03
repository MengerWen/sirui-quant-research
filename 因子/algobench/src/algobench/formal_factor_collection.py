"""以签收批次组成按日期读取的沪深结果集合，不复制历史面板。"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

from .formal_factor_production_scope import checked_dates
from .formal_model328_manifest import content_hash


SSE_CAMPAIGN_ACCEPTANCE='sse-factor-campaign-final-acceptance-v1'


def verify_sse_campaign_reference(store,document,dates,exchange):
    """复用沪市联合完整回读凭证；逐日收据在实际读取时绑定。"""
    accepted=list(checked_dates(document.get('accepted_dates',[])))
    rows=document.get('days',[]);months=document.get('months',{})
    if (exchange!='XSHG' or document.get('passed') is not True
            or document.get('scientific_complete') is not True or document.get('gaps')!=[]
            or document.get('content_sha256')!=content_hash({k:v for k,v in document.items() if k!='content_sha256'})
            or document.get('expected_dates')!=len(accepted) or not accepted
            or not set(dates)<=set(store.identity['canonical_dates'])<=set(accepted)
            or [row.get('date') for row in rows]!=accepted
            or document.get('runtime_sha256')!=store.identity.get('runtime_sha256')
            or document.get('scope_sha256')!=store.identity.get('scope_sha256')
            or document.get('columns')!=len(store.manifest['features'])
            or document.get('all_source_artifacts_readback_exact') is not True
            or any(type(row.get('stock_days')) is not int or row['stock_days']<=0 for row in rows)
            or document.get('stock_days')!=sum(row['stock_days'] for row in rows)
            or document.get('expected_stock_days')!=document.get('stock_days')
            or set(months)!={day[:7] for day in accepted}
            or any(row.get('censoring',{}).get('passed') is not True
                or row.get('special_positive_gap_edges')!=0 for row in months.values())):
        raise ValueError('沪市历史联合凭证的完整覆盖或冻结身份不一致')
    for row in rows:
        if (row.get('all_source_artifacts_readback_exact') is not True
                or row.get('special_positive_gap_edges')!=0
                or any(len(str(row.get(key,'')))!=64 or any(c not in '0123456789abcdef'
                    for c in str(row.get(key,''))) for key in ('receipt_sha256','panel_sha256'))):
            raise ValueError('沪市历史联合凭证缺少逐日原生收据和面板身份')
    return document


def verify_bank_reference(store,reference,dates,exchange):
    from .ml.artifacts import sha256_file
    path=Path(reference['path'])
    pub=store.publisher
    if pub is not None and Path(pub.mount_root) in path.parents:
        document,digest=pub.read_json(path,with_sha256=True)
    else:
        document=json.loads(path.read_text(encoding='utf-8'));digest=sha256_file(path)
    if digest!=reference['sha256']:raise ValueError('结果批次验收凭证原字节改变')
    if document.get('schema_version')==SSE_CAMPAIGN_ACCEPTANCE:
        return verify_sse_campaign_reference(store,document,dates,exchange)
    canonical=store.identity['canonical_dates']
    accepted=checked_dates(document.get('canonical_dates',[]))
    if (not set(dates)<=set(accepted) or not set(accepted)<=set(canonical) or digest!=reference['sha256']
            or document.get('run_identity_sha256')!=store.identity_hash
            or document.get('controller_exit',{}).get('exit_codes')!=[0]):
        raise ValueError('结果批次验收凭证的字节、日期或运行身份不一致')
    if document.get('schema_version') in ('factor-bank-acceptance-v1','corrected344-incremental-bank-acceptance-v1'):
        body={k:v for k,v in document.items() if k!='content_sha256'}
        if (document.get('content_sha256')!=content_hash(body) or document.get('status')!='accepted'
                or document.get('scientific_identity')!=scientific_identity(store,exchange)
                or document.get('model_columns')!=[row['model_column'] for row in store.manifest['features']]
                or any(document.get(key) is not True for key in ('all_sources_and_merged_native_verified',
                    'monthly_scientific_audits_passed','guard_accepted','scope_absent_after_exit'))):
            raise ValueError('结果批次缺少完整正式验收')
    else:
        progress=document.get('progress',{})
        if (exchange!='XSHE' or document.get('scope_absent_after_normal_exit') is not True
                or progress.get('status')!='complete' or progress.get('accepted_dates')!=accepted
                or not document.get('monthly_audits') or not all(row['passed'] for row in document['monthly_audits'])):
            raise ValueError('历史父批次缺少完整验收')
        native=store.read_json('production_progress.json')
        if native!=progress or store._hash(store.root/'production_progress.json')!=document['native_progress_sha256']:
            raise ValueError('历史父批次原生进度改变')
    return document


def scientific_identity(store, exchange):
    identity=store.identity
    if exchange=='XSHE':
        science=identity.get('scientific_identity')
        if (not science or not science.get('runtime_content_sha256')
                or not science.get('feature_manifest_sha256') or not science.get('replay_parameter_binding')):
            raise ValueError('深市结果缺少完整冻结科学身份')
        return dict(exchange=exchange,**science)
    if exchange=='XSHG' and identity.get('runtime_sha256') and identity.get('scope_sha256'):
        return dict(exchange=exchange,runtime_sha256=identity['runtime_sha256'],scope_sha256=identity['scope_sha256'])
    raise ValueError('结果集合缺少对应交易所的冻结科学身份')


def validate_factor_panel(frame,columns,*,exchange,day,stock_keys_sha256):
    if list(frame.columns)!=['date','code',*columns] or not columns or len(set(columns))!=len(columns):
        raise ValueError('结果面板列定义或列序不一致')
    result=frame.copy()
    result['date']=pd.to_datetime(result['date']).dt.strftime('%Y-%m-%d')
    result['code']=result['code'].astype(str).str.zfill(6)
    pattern=r'[03]\d{5}' if exchange=='XSHE' else r'6\d{5}'
    if (exchange not in ('XSHE','XSHG') or result.empty or result[['date','code']].isna().any().any()
            or result.duplicated(['date','code']).any() or not result['date'].eq(day).all()
            or not result['code'].str.fullmatch(pattern).all()
            or content_hash(sorted(result['code']))!=stock_keys_sha256):
        raise ValueError('结果面板的日期、交易所或股票集合不一致')
    values=result[list(columns)].to_numpy(dtype=float)
    if np.isinf(values).any() or (np.abs(values[np.isfinite(values)])>1+1e-12).any():
        raise ValueError('结果面板含有无效的有界因子数值')
    return result.sort_values(['date','code'],kind='stable').reset_index(drop=True)


class FactorCollection:
    """每个日期只有一个结果来源，实际读取始终经过原生签收校验。"""
    def __init__(self,banks,*,exchange,columns=None):
        if not banks:
            raise ValueError('结果集合必须至少包含一个批次')
        self.exchange=exchange
        self.banks=[];self.by_day={};self.campaign_days={}
        self.columns=list(columns) if columns is not None else None
        self.science=None
        for bank in banks:
            item=bank if isinstance(bank,dict) else {'store':bank}
            store=item['store']
            dates=checked_dates(list(item.get('dates',store.identity['canonical_dates'])))
            if not set(dates)<=set(store.identity['canonical_dates']):
                raise ValueError('结果集合日期超出批次身份')
            actual=[row['model_column'] for row in store.manifest['features']]
            if self.columns is None:self.columns=actual
            if actual!=self.columns:
                raise ValueError('结果集合各批次的列定义或列序不同')
            science=scientific_identity(store,exchange)
            if self.science is None:self.science=science
            if science!=self.science:
                raise ValueError('结果集合各批次的冻结科学身份不同')
            for day in dates:
                if day in self.by_day:
                    raise ValueError('结果集合日期存在多个来源：'+day)
                self.by_day[day]=store
            bound=dict(store=store,dates=dates)
            if item.get('acceptance'):
                document=verify_bank_reference(store,item['acceptance'],dates,exchange)
                if document.get('schema_version')==SSE_CAMPAIGN_ACCEPTANCE:
                    self.campaign_days.update({row['date']:row for row in document['days'] if row['date'] in dates})
                bound['acceptance']=item['acceptance']
            self.banks.append(bound)
        self.dates=sorted(self.by_day)

    def store_for(self,day):
        if day not in self.by_day:
            raise ValueError('结果集合缺少日期：'+day)
        return self.by_day[day]

    def read_day(self,day):
        from .formal_model328_sources import source_panel_frame
        store=self.store_for(day)
        receipt=store.load(day,'model328')
        if receipt is None:
            raise ValueError('结果日期尚未签收：'+day)
        panels=[row for row in receipt['artifacts'] if row['role']=='panel']
        if len(panels)!=1:
            raise ValueError('结果签收必须绑定唯一面板')
        historical=self.campaign_days.get(day)
        if historical and (store._hash(store.root/store._base(day,'model328')/'receipt.json')!=historical['receipt_sha256']
                or panels[0]['sha256']!=historical['panel_sha256']):
            raise ValueError('沪市历史日的原生收据或面板与联合凭证不一致')
        if store.publisher is not None:
            store.hot_root.mkdir(parents=True,exist_ok=True)
        frame=source_panel_frame(store,panels[0])
        result=validate_factor_panel(frame,self.columns,exchange=self.exchange,day=day,
            stock_keys_sha256=store.identity['stock_keys_sha256'][day])
        if historical and len(result)!=historical['stock_days']:
            raise ValueError('沪市历史日股票数量与联合凭证不一致')
        return result

    def iter_days(self,dates):
        dates=checked_dates(list(dates))
        missing=set(dates)-set(self.dates)
        if missing:raise ValueError('结果集合缺少请求日期：'+','.join(sorted(missing)))
        for day in dates:
            yield day,self.read_day(day)

    def retained_components(self):
        results,inputs={},{}
        for row in self.banks:
            if 'acceptance' not in row:
                raise ValueError('容量核对需要每个批次的正式验收凭证')
            document=verify_bank_reference(row['store'],row['acceptance'],row['dates'],self.exchange)
            retained=document.get('retained_bytes',document.get('progress',{}).get('retained_bytes'))
            if type(retained) is not int or retained<=0:
                raise ValueError('结果集合缺少完整批次留存量')
            root=str(row['store'].root)
            results[root]=max(results.get(root,0),retained)
            if document.get('inputs_complete'):
                reference=document['inputs_complete'];key=(reference['path'],reference['sha256'])
                size=document['input_retained_bytes']
                if type(size) is not int or size<=0:raise ValueError('结果集合输入留存量不完整')
                if key in inputs and inputs[key]!=size:raise ValueError('共享输入留存计量不一致')
                inputs[key]=size
        return results,inputs

    def index(self):
        if any('acceptance' not in row for row in self.banks):
            raise ValueError('持久结果集合必须绑定每个批次的正式验收凭证')
        banks=[]
        for row in self.banks:
            store=row['store']
            entry=dict(root=str(store.root),identity_sha256=store.identity_hash,dates=row['dates'],acceptance=row['acceptance'])
            if store.publisher is not None:
                entry['object_publication']=asdict(store.publisher)
            banks.append(entry)
        body=dict(schema_version='factor-result-collection-v1',exchange=self.exchange,
            columns=self.columns,scientific_identity=self.science,dates=self.dates,
            banks=banks)
        return {**body,'content_sha256':content_hash(body)}


def open_collection(document,*,store_loader):
    body={k:v for k,v in document.items() if k!='content_sha256'}
    if document.get('schema_version')!='factor-result-collection-v1' or content_hash(body)!=document.get('content_sha256'):
        raise ValueError('结果集合索引内容身份不一致')
    banks=[]
    for item in document['banks']:
        store=store_loader(item)
        if store.identity_hash!=item['identity_sha256']:
            raise ValueError('结果集合批次原生身份改变')
        banks.append(dict(store=store,dates=item['dates'],acceptance=item['acceptance']))
    result=FactorCollection(banks,exchange=document['exchange'],columns=document['columns'])
    if result.index()!=document:
        raise ValueError('结果集合索引与批次范围或科学身份不一致')
    return result
