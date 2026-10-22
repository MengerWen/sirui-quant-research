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


def test_result_publication_relocates_only_output_locators(tmp_path):
    view=tmp_path/'view'
    canonical=tmp_path/'canonical'
    source=dict(date_medians_path=str(view/'date_medians.parquet'),
        bundle_path=str(view/'FROZEN_KERNEL_SCALE_BUNDLE.json'),
        input_manifest_hash='a'*64, bundle_sha256='b'*64, stock_day_count=1719612)
    result=recovery.relocate_result_paths(source,view,canonical)
    assert result['date_medians_path']==str(canonical/'date_medians.parquet')
    assert result['bundle_path']==str(canonical/'FROZEN_KERNEL_SCALE_BUNDLE.json')
    assert {k:v for k,v in result.items() if not k.endswith('_path')} == {k:v for k,v in source.items() if not k.endswith('_path')}
    assert source['bundle_path']==str(view/'FROZEN_KERNEL_SCALE_BUNDLE.json')
    with pytest.raises(ValueError,match='locator'):
        recovery.relocate_result_paths({**source,'bundle_path':'unexpected'},view,canonical)


def test_metadata_view_preserves_all_receipt_bytes_without_component_copies(tmp_path, corrected_runtime):
    import io,json,hashlib
    dates=corrected_runtime[0]['kernel_calibration']['dates']
    canonical=Path('/home/wangly/hdd-store/outputs/sirui/test-kernel')
    prefix=canonical.relative_to('/home/wangly/hdd-store').as_posix()+'/'
    bodies={prefix+'RESEARCH_MANIFEST.json':json.dumps(dict(full_period_dates=dates)).encode(),
            prefix+'SOURCE_UNIVERSE.parquet':b'bounded universe metadata'}
    for day in dates:
        bodies[prefix+'completed_dates/date='+day+'.json']=json.dumps(dict(date=day,
            summary_path='/home/wangly/hdd-store/canonical/date='+day+'.parquet')).encode()
    class Objects:
        def page(self, wanted, **kwargs):
            return dict(rows=[dict(key=key) for key in bodies if key.startswith(wanted)],complete=True)
        def head(self,key):
            return dict(bytes=len(bodies[key]),etag=hashlib.sha256(bodies[key]).hexdigest())
        def request(self,method,key,headers):
            return io.BytesIO(bodies[key.removeprefix('/wangly/')])
    proof=recovery.stage_metadata_view(canonical,tmp_path/'view',dict(full_period_dates=dates),objects=Objects())
    assert len(proof['files'])==603
    for row in proof['files']:
        assert (tmp_path/'view'/row['file']).read_bytes()==bodies[row['source_key']]
    assert not (tmp_path/'view/stock_day_medians').exists()
    bodies[prefix+'completed_dates/date=2026-07-01.json']=b'{}'
    with pytest.raises(ValueError,match='inventory'):
        recovery.stage_metadata_view(canonical,tmp_path/'other',dict(full_period_dates=dates),objects=Objects())
