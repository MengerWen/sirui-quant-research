from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import measure_factor_candidates_batch3a_round15 as cost
from test_factor_candidates_batch3a_round15 import InlinePool,history


def test_dense_cost_samples_preserve_inputs_and_restore_worker_state(monkeypatch):
    monkeypatch.setattr(cost,'ProcessPoolExecutor',InlinePool)
    monkeypatch.setattr(cost.mp,'get_context',lambda _:None)
    monkeypatch.setattr(cost.runner.base,'lifecycle_grid',lambda raw,days:raw.copy())
    raw,days=history()
    original=raw.copy(deep=True)
    pool=raw[['date','code']]
    dense,proof=cost.dense_history(raw,days,pool,raw,raw)
    pd.testing.assert_frame_equal(raw,original)
    assert len(dense)==len(raw) and cost.runner._GROUPS is None
    assert proof['sample_codes']==1 and proof['full_stock_wall_scenario_seconds']>0
    assert proof['synthetic_fallback_columns']
    old_stock,old_scope=cost.oracle._STOCK,cost.oracle._SCOPES
    result=cost.dense_correlations(100,741)
    assert result['rows_per_pair']==100 and result['formal_pairs']==741
    assert result['serial_full_pair_scenario_seconds']>=max(r['wall_seconds'] for r in result['trials'])*741
    assert cost.oracle._STOCK is old_stock and cost.oracle._SCOPES is old_scope


def test_dense_numeric_fallback_does_not_fill_research_inputs():
    sample=pd.Series([np.nan,np.nan])
    values,fallback=cost.finite_cycle(sample,9)
    assert fallback and np.isfinite(values).all() and sample.isna().all()
    values,fallback=cost.finite_cycle(pd.Series([1.,np.nan,2.]),5)
    assert not fallback and values.tolist()==[1.,2.,1.,2.,1.]


def test_budget_includes_checkpoint_cleanup_and_one_failure_at_measured_rates(tmp_path):
    payload=tmp_path/'source.parquet';payload.write_bytes(b'a'*1024)
    probe=dict(history=dict(full_stock_wall_scenario_seconds=40.,cpu_seconds=30.,sample_codes=1),
        cross=dict(full_cross_wall_scenario_seconds=50.),
        correlations=dict(serial_full_pair_scenario_seconds=60.),
        publication=dict(publication_and_native_readback_seconds=2.,logical_numeric_bytes=1000,
            metadata_seconds=.01,native_hash_seconds=.5,record=dict(bytes=1000)))
    timing=dict(wall_seconds=100.,stock_wall_seconds=20.,cross_wall_seconds=30.,
        stock_worker_cpu_seconds=20.,primitive_read_seconds=1.)
    validation=dict(shared_prefix_wave_seconds=10.,correlation_wall_seconds=2.)
    receipts=[dict(files=[dict(path=str(payload))],wall_seconds=15.,days=['d1','d2','d3','d4','d5'])]
    pool=pd.DataFrame(dict(date=['2024-01-02']*2,code=['a','b']))
    result=cost.budget(probe,timing,validation,receipts,pool,pool,['2024-01-02']*8,
        dict(batch_publication=True),3.,80.,2.,.1,7.)
    assert result['checkpoint_revalidation_scenario_seconds']==pytest.approx(.1*(1<<30)/1024)
    assert result['primitive_objects_scenario']==6
    assert result['one_failure_scenario_seconds']==pytest.approx(60+7+3+15+result['checkpoint_revalidation_scenario_seconds'])
    assert result['acceptance_and_closeout_scenario_seconds']>=result['one_failure_scenario_seconds']


def test_source_summary_retains_page_identity_without_repeating_query_schema():
    receipt=dict(source_events=[dict(day='2026-10-22',market='szse',events=[dict(
        read_rows=3,clock_offsets={'basis|run':8},identity={'sha256':'payload'},schema={'large':'schema'})])],
        close_events=[],bounds={'large':'counts'},days=['2026-10-22'])
    out=cost.runner.compact_receipt(receipt)
    assert out['page_summary']['source_events']['rows']==3
    assert out['page_summary']['source_events']['identities']==['basis|run']
    assert out['page_summary']['source_events']['source_pages'][0]['identity']=={'sha256':'payload'}
    assert 'bounds' not in out and 'source_events' not in out
