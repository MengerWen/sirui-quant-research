import copy
from pathlib import Path
import sys

import pandas as pd
import os
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import benchmark_factor_kernel_days as benchmark


def test_bounded_kernel_config_keeps_six_scale_formulas_and_binds_current_metadata():
    import yaml
    root=benchmark.kernel.REPO_ROOT/'因子/algobench/configs'
    old=yaml.safe_load((root/'formal_kernel_calibration_open5m_corrected_344_v1.yaml').read_text(encoding='utf-8'))
    path=root/'formal_kernel_calibration_open5m_day_pipeline_v1.yaml'
    current=yaml.safe_load(path.read_text(encoding='utf-8'))
    old['provenance']['replay_options']['market_contracts']['XSHG']='sse-native-resting-v2'
    assert old==current
    assert benchmark.kernel.load_full_period_calibration_config(path).market=='szse'


@pytest.mark.skipif(os.name!='posix',reason='canonical Linux object mounts')
def test_kernel_publication_selects_the_connected_account_without_mount_writes():
    first=benchmark.kernel._object_publication_for('/home/wenjie/hdd-store/outputs/sirui/result.json')
    second=benchmark.kernel._object_publication_for('/home/wangly/hdd-store/outputs/sirui/result.json')
    assert first.prefix=='quota/wenjie' and second.prefix=='sirui-wangly/wangly'
    assert benchmark.kernel._object_publication_for('/tmp/local-result.json') is None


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
