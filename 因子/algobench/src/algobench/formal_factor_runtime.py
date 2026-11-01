"""校验业务依赖层、实际导入和参考读取，不安装或修复环境。"""
import importlib
from pathlib import Path

from .formal_model328_manifest import content_hash
from .formal_model328_runtime import model_runtime_identity
from .formal_raw_bank_startup import file_identity, python_runtime_identity


def inspect_runtime(request):
    if not request.get('layers'):
        raise ValueError('业务环境必须提供锁定依赖层')
    layers, modules = [], {}
    for layer in request['layers']:
        names=tuple(layer['modules'])
        if not names or len(names)!=len(set(names)) or set(names)&set(modules):
            raise ValueError('业务探针模块必须明确且唯一')
        identity=model_runtime_identity(layer['manifest'],request['lock'],modules=names)
        layers.append(identity)
        for name in names:
            modules[name]=file_identity(Path(importlib.import_module(name).__file__))
    references=[]
    for reference in request.get('parquet_probes',()):
        import pandas as pd
        if Path(reference['path']).stat().st_size>256*1024**2:
            raise ValueError('业务参考探针超过256MiB预算')
        identity=file_identity(Path(reference['path']))
        if identity['file_sha256']!=reference['sha256']:
            raise ValueError('业务参考探针文件改变')
        frame=pd.read_parquet(reference['path'])
        if not set(reference.get('required_columns',())) <= set(frame.columns) or frame.empty:
            raise ValueError('业务参考探针字段缺失或为空')
        references.append(dict(file=identity,rows=len(frame),dtypes={k:str(v) for k,v in frame.dtypes.items()}))
    body=dict(schema_version='factor-production-runtime-v1',status='accepted',
        python=python_runtime_identity(),lock=file_identity(Path(request['lock'])),layers=layers,
        imported_modules=modules,parquet_probes=references,request_sha256=content_hash(request),
        l2_sql_calls=0,factor_computation_calls=0,parameter_estimation_calls=0)
    return {**body,'content_sha256':content_hash(body)}


def validate_runtime_acceptance(document, request, *, required_modules=()):
    current=dict(inspect_runtime(request),child_process_verified=True)
    current['content_sha256']=content_hash({k:v for k,v in current.items() if k!='content_sha256'})
    if document!=current or not set(required_modules)<=set(current['imported_modules']):
        raise ValueError('当前解释器、业务依赖或参考读取与已验收环境不一致')
    return current
