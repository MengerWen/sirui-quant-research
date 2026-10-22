from copy import deepcopy
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'因子/algobench/tests'))
from test_formal_calibration_active_groups import corrected_runtime
from algobench.formal_structural_binding import structural_content_hash
from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
import run_open5m_kernel_reduction_recovery as recovery


def completed(corrected_runtime):
    bundle = deepcopy(corrected_runtime[0]['kernel_calibration'])
    science = bundle['scientific_code']['content_sha256']
    v7 = ReplayOptions(CUTOFF_REPLAY, True)
    for day, row in bundle['daily_replay_receipts'].items():
        row['scientific_code_sha256'] = recovery.SOURCE_SCIENCE
        if day in ('2025-09-02', '2026-04-22', '2026-06-30'):
            row.update(scientific_code_sha256=science, resolved_replay_options=v7.metadata(), replay_options=v7.metadata())
    bundle.update(cutoff_truncated_blocks=1, cutoff_unpublished_quantity=3400, data_source_gap_stock_days=1)
    bundle['daily_replay_receipts']['2025-09-02'].update(cutoff_truncated_blocks=1, cutoff_unpublished_quantity=3400)
    bundle['daily_replay_receipts']['2026-06-30']['data_source_gap_stock_days'] = 1
    bundle['daily_replay_receipts']['2026-06-30']['expected_stock_days'] = 2
    bundle['bundle_sha256'] = structural_content_hash({key:value for key,value in bundle.items() if key!='bundle_sha256'})
    result=dict(status='complete', expected_date_count=601, completed_date_count=601, stock_day_count=602)
    manifest=dict(full_period_dates=bundle['dates'])
    return bundle, result, manifest, science


def test_full_reduction_completion_accepts_exact_registered_population(corrected_runtime):
    args=completed(corrected_runtime)
    assert len(recovery.validate_completion(*args)) == 601


@pytest.mark.parametrize('fault', ['date', 'stock_count', 'replay', 'science', 'extra_cutoff', 'extra_gap', 'quantity'])
def test_full_reduction_completion_rejects_mismatched_evidence(corrected_runtime, fault):
    bundle, result, manifest, science=completed(corrected_runtime)
    first=bundle['daily_replay_receipts'][bundle['dates'][0]]
    if fault=='date': result['completed_date_count']=600
    elif fault=='stock_count': result['stock_day_count']=600
    elif fault=='replay': first['resolved_replay_options']['version']=CUTOFF_REPLAY
    elif fault=='science': first['scientific_code_sha256']=science
    elif fault=='extra_cutoff': first['cutoff_truncated_blocks']=1
    elif fault=='extra_gap': first['data_source_gap_stock_days']=1
    else: bundle['cutoff_unpublished_quantity']=3401
    with pytest.raises(ValueError):
        recovery.validate_completion(bundle,result,manifest,science)
