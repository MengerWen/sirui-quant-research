import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_factor_candidates_batch3b_prefix_sample import DAY, CODE, make_sample, validate_sample
from check_factor_candidates_batch3b_prefix import signed_minutes
from result_transfer_contract import verify
from algobench.read_cache import sha256_file


def minutes():
    keys = list(pd.date_range(DAY+' 09:31', DAY+' 11:30', freq='min'))
    keys += list(pd.date_range(DAY+' 13:01', DAY+' 15:00', freq='min'))
    return pd.DataFrame(dict(rq_code=CODE, date=DAY, timestamp=keys, volume=100., close=2.555))


@pytest.mark.parametrize('full_stage_complete', [False, True])
@pytest.mark.parametrize('account,host', [('wenjie', 'dataserver-1'), ('wangly', 'dataserver-2')])
def test_sample_export_and_target_acceptance_preserve_parent_identity(tmp_path, full_stage_complete, account, host):
    source, output = tmp_path/'inputs', tmp_path/'prefix-sample'
    source.mkdir()
    frame = minutes()
    pd.concat([frame, frame.assign(rq_code='510050.XSHG')], ignore_index=True).to_parquet(source/'month.parquet', index=False)
    part = dict(path='month.parquet', sha256=sha256_file(source/'month.parquet'),
        stage='etf_minutes', parameters=dict(start='2026-07-01', end='2026-07-31'))
    ledger = dict(contract='round14-batch3b-etf-inputs-v1',
                  stages=dict(etf_minutes=dict(complete=full_stage_complete)), parts=[part])
    (source/'downloads.json').write_text(json.dumps(ledger), encoding='utf-8')
    published = make_sample(source, output, 'synthetic', account)
    verify(output, expected_producer=account, expected_host=host, write_marker=True)
    read, identity = signed_minutes(output, published['manifest_sha256'])
    pd.testing.assert_frame_equal(read, frame)
    assert identity['sample']['source_part'] == part
    assert identity['full_period_import'] is False
    assert identity['sample']['source_minute_stage']['complete'] == full_stage_complete
    again = make_sample(source, output, 'another-execution', account)
    assert again['manifest_sha256'] == published['manifest_sha256']
    (source/'month.parquet').write_bytes(b'changed')
    with pytest.raises(ValueError, match='parent'):
        make_sample(source, output, 'synthetic', account)


def test_bad_minute_grid_or_fractional_volume_is_rejected_before_query():
    frame = minutes()
    with pytest.raises(ValueError, match='240'):
        validate_sample(frame.iloc[:-1])
    frame.loc[0, 'volume'] = .5
    with pytest.raises(ValueError, match='volume'):
        validate_sample(frame)
