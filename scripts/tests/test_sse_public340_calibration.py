from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import run_sse_public340_calibration as job
from algobench.formal_calibration_quantiles import reduce_stock_day


def test_scientific_receipt_rejects_nested_mutation():
    record = job.signed(dict(supports={'600000':{'observations':1,'sha256':'a'*64}}))
    assert job.check_signed(record) is record
    record['supports']['600000']['observations']=2
    with pytest.raises(ValueError,match='changed'):
        job.check_signed(record)


def test_gap_monitor_uses_the_accepted_special_lane_and_counts_only_positive():
    sink=job.SpecialGapSink()
    view=SimpleNamespace(array=lambda name: {
        'price_gate_lane':np.array(['ordinary_limit','special_or_marketable','special_or_marketable','special_or_marketable']),
        'special_marketability_tick_gap':np.array([2.,0.,1.,-1.])}[name])
    sink.consume_view(view)
    assert sink.count==1 and sink.retained_bytes()==0


def test_d7_stops_on_error_and_rejects_duplicate_coverage():
    with pytest.raises(ValueError,match='D7'):
        job.validate_stock_rows([dict(code='600000',status='error',error='unknown reference')],['600000'])
    with pytest.raises(ValueError,match='coverage'):
        job.validate_stock_rows([dict(code='600000',status='passed')]*2,['600000','600001'])


def test_daily_pack_keeps_every_stock_and_dual_variant_support(tmp_path):
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(expected_revision='a'*40)
    runs=[reduce_stock_day(np.array(values)) for values in ([1.,1.,2.],[4.,8.])]
    rows=[dict(code=code,supports={'f85.two_sided_best_depth':run},variants={'px':run,'act':run})
        for code,run in zip(('600000','688000'),runs)]
    pack=campaign.make_pack(rows,['600000','688000','600001'],'2026-06-30')
    assert set(pack['stock_supports']['f85.two_sided_best_depth'])=={'600000','688000'}
    assert pack['coverage']['f85.two_sided_best_depth']['missing_stock_days']==1
    assert set(pack['stock_metadata'])=={'600000','600001','688000'}
    path=tmp_path/'day.arrow'
    job.day_runner._write_day_pack_arrow(pack,path)
    restored, selected=job.reducer._selected_runs(path,'lambda42_act',kinds=('support','stock'))
    assert len(selected)==3
    assert restored['stock_metadata']==pack['stock_metadata']
    assert all(run.values.dtype==np.float64 for _,_,run in selected)


def test_original_h2_structural_config_has_only_market_specific_changes():
    import yaml
    base=ROOT/'因子/algobench/configs'
    source=yaml.safe_load((base/'formal_real_data_calibration_open5m_corrected_344_v7.yaml').read_text(encoding='utf8'))
    target=yaml.safe_load((base/'formal_real_data_calibration_sse_public_340_v1.yaml').read_text(encoding='utf8'))
    source['universe']['exchange']='XSHG'
    source['structural_calibration'].pop('source_gap_registry')
    from algobench.replay_options import NATIVE_SSE_CUTOFF_REPLAY
    source['structural_calibration'].update(replay_version=NATIVE_SSE_CUTOFF_REPLAY,
        schema_version='sse-public340-structural-calibration-v1',feature_scope_identity={'content_sha256':job.SCOPE})
    assert source==target
