import copy
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import benchmark_factor_kernel_days as benchmark


def test_kernel_comparison_keeps_every_support_and_numeric_field_but_excludes_timing(monkeypatch):
    receipt=dict(status='complete',candidate_retention_policy='none',archive_retained=False,
        summary_path='summary',summary_sha256='s',date_median_path='median',date_median_sha256='m',
        completed_at='now',summary_bytes=123,input_identity='source',candidate_fingerprint_manifest_sha256='support')
    summary=pd.DataFrame({'date':['2024-10-08'],'code':['000001'],'theta':[1.25],
        'input_identity':['source'],'fragment_logical_fingerprint':['support'],'metrics_json':['timing1']})
    median=pd.DataFrame({'date':['2024-10-08'],'theta':[1.25]})
    monkeypatch.setattr(benchmark.kernel,'read_committed_json',lambda *a:copy.deepcopy(receipt))
    monkeypatch.setattr(benchmark.kernel,'read_committed_parquet',lambda path,**k:(summary if path=='summary' else median).copy())
    def read():return benchmark.day_scientific_identity(Path('root'),'2024-10-08')
    original=read()
    summary['metrics_json']='timing2';receipt['completed_at']='later'
    assert read()==original
    summary['theta']=1.250000000000001
    assert read()['summary']!=original['summary']
    receipt['candidate_fingerprint_manifest_sha256']='changed'
    assert read()['receipt_sha256']!=original['receipt_sha256']
