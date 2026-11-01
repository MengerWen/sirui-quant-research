import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest

from algobench.formal_factor_runtime import inspect_runtime, validate_runtime_acceptance
from algobench.formal_model328_manifest import content_hash

ROOT=Path(__file__).resolve().parents[3]


def request(tmp_path):
    destination=tmp_path/'site-packages'
    package=destination/'factor_runtime_probe';package.mkdir(parents=True)
    content=b'VALUE=7\n';(package/'__init__.py').write_bytes(content)
    digest=base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip('=')
    metadata=destination/'factor_runtime_probe-1.0.dist-info';metadata.mkdir()
    record=f'factor_runtime_probe/__init__.py,sha256={digest},{len(content)}\nfactor_runtime_probe-1.0.dist-info/RECORD,,\n'.encode()
    (metadata/'RECORD').write_bytes(record)
    lock=tmp_path/'lock';lock.write_text('factor_runtime_probe==1.0\n')
    manifest=tmp_path/'runtime.json';manifest.write_text(json.dumps(dict(destination=str(destination),
        content_verified=True,lock_sha256=hashlib.sha256(lock.read_bytes()).hexdigest(),bytes=len(content),budget_bytes=10000,
        packages={'factor_runtime_probe':dict(version='1.0',record_sha256=hashlib.sha256(record).hexdigest())})))
    parquet=tmp_path/'reference.parquet'
    pd.DataFrame({'date':pd.Series(['2026-11-02'],dtype='string'),'volume':pd.Series([1],dtype='Int64')}).to_parquet(parquet)
    return dict(lock=str(lock),layers=[dict(manifest=str(manifest),modules=['factor_runtime_probe'])],
        parquet_probes=[dict(path=str(parquet),sha256=hashlib.sha256(parquet.read_bytes()).hexdigest(),required_columns=['date','volume'])])


def test_runtime_cli_verifies_inherited_child_and_real_nullable_parquet(tmp_path,monkeypatch):
    value=request(tmp_path)
    destination=tmp_path/'site-packages'
    monkeypatch.syspath_prepend(str(destination))
    monkeypatch.setenv('PYTHONPATH',str(destination)+os.pathsep+os.environ.get('PYTHONPATH',''))
    path=tmp_path/'request.json';path.write_text(json.dumps(value));output=tmp_path/'accepted.json'
    completed=subprocess.run([sys.executable,str(ROOT/'scripts/verify_factor_production_runtime.py'),
        '--request',str(path),'--output',str(output)],capture_output=True,text=True,timeout=30)
    assert completed.returncode==0,completed.stdout+completed.stderr
    acceptance=json.loads(output.read_text())
    assert acceptance['child_process_verified'] is True
    assert acceptance['parquet_probes'][0]['dtypes']['volume']=='Int64'
    assert acceptance['factor_computation_calls']==acceptance['l2_sql_calls']==0
    assert validate_runtime_acceptance(acceptance,value)==acceptance
    (destination/'factor_runtime_probe/__init__.py').write_text('VALUE=8\n')
    with pytest.raises(ValueError,match='changed'):inspect_runtime(value)
    sys.modules.pop('factor_runtime_probe',None)


def test_runtime_acceptance_requires_child_and_current_identity(tmp_path,monkeypatch):
    value=request(tmp_path);monkeypatch.syspath_prepend(str(tmp_path/'site-packages'))
    document=inspect_runtime(value)
    with pytest.raises(ValueError):validate_runtime_acceptance(document,value)
    sys.modules.pop('factor_runtime_probe',None)
