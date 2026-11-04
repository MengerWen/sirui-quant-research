"""Publish the bounded ETF minute sample needed by the approved Doris prefix check."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import check_factor_candidates_batch3b as prior
from algobench.anchors.rqdata_fetch import _atomic_write_parquet
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache
from result_transfer_contract import publish, verify, _validate_relative_path

SCHEMA = 'round14-batch3b-etf-prefix-sample-v1'
DAY, CODE = '2026-07-03', '510300.XSHG'
FIELDS = ['rq_code', 'date', 'timestamp', 'volume', 'close']


def validate_sample(frame):
    import numpy as np
    import pandas as pd
    expected = list(pd.date_range(DAY+' 09:31', DAY+' 11:30', freq='min'))
    expected += list(pd.date_range(DAY+' 13:01', DAY+' 15:00', freq='min'))
    f = frame.sort_values('timestamp').reset_index(drop=True)
    if (not f.rq_code.eq(CODE).all() or not f.date.eq(DAY).all()
            or pd.to_datetime(f.timestamp).tolist() != expected):
        raise ValueError('ETF prefix sample must contain exactly the approved 240 minute keys')
    volume = pd.to_numeric(f.volume, errors='raise')
    close = pd.to_numeric(f.close, errors='raise')
    if (volume.isna().any() or not np.isfinite(volume).all() or volume.lt(0).any()
            or not volume.eq(np.floor(volume)).all() or close.isna().any()
            or not np.isfinite(close).all() or close.le(0).any()):
        raise ValueError('ETF prefix sample volume or close is invalid')
    return f


def make_sample(source, output, revision, account='wenjie'):
    import pandas as pd
    host = {'wenjie': 'dataserver-1', 'wangly': 'dataserver-2'}[account]
    ledger = json.loads((source/'downloads.json').read_text(encoding='utf-8'))
    release_read_cache(source/'downloads.json')
    if ledger['contract'] != 'round14-batch3b-etf-inputs-v1':
        raise ValueError('ETF minute download contract differs')
    parts = [r for r in ledger['parts'] if r['stage'] == 'etf_minutes'
             and r['parameters']['start'] <= DAY <= r['parameters']['end']]
    if len(parts) != 1:
        raise ValueError('sample day requires one unique parent monthly payload')
    part = parts[0]
    parent = source/_validate_relative_path(part['path'])
    if sha256_file(parent) != part['sha256']:
        raise ValueError('signed parent minute payload differs')
    if output.exists():
        proof = verify(output, expected_producer=account, expected_host=host, expected_run_id=output.name)
        header = json.loads((output/'sample.json').read_text(encoding='utf-8'))
        release_read_cache(output/'sample.json')
        if (header['schema'] != SCHEMA or header['date'] != DAY or header['code'] != CODE
                or header['source_part'] != part):
            raise ValueError('existing sample belongs to another input contract')
        return proof
    frame = pd.read_parquet(parent, columns=FIELDS,
        filters=[('rq_code', '=', CODE), ('date', '=', DAY)])
    release_read_cache(parent)
    frame = validate_sample(frame)
    output.mkdir(parents=True)
    target = output/'minutes.parquet'
    _atomic_write_parquet(frame, target, compression='zstd')
    pd.testing.assert_frame_equal(frame, pd.read_parquet(target))
    release_read_cache(target)
    if target.stat().st_size > 128 << 10:
        raise ValueError('single-day sample exceeds its 128KiB payload envelope')
    prior.write(output/'sample.json', dict(schema=SCHEMA, date=DAY, code=CODE, fields=FIELDS,
        source_root=str(source), source_part=part,
        source_minute_stage=ledger['stages'].get('etf_minutes', dict(complete=False)),
        payload=dict(path='minutes.parquet', sha256=sha256_file(target), bytes=target.stat().st_size, rows=len(frame)),
        revision=revision, purpose='F3 minute boundary evidence only; not a full-period ETF import'))
    release_read_cache(output/'sample.json')
    result = publish(output, producer=account, producer_host=host, git_revision=revision, run_id=output.name)
    verify(output, expected_producer=account, expected_host=host, expected_revision=revision,
           expected_run_id=output.name)
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-root', type=Path, required=True)
    p.add_argument('--sample-root', type=Path, required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--account', choices=['wenjie', 'wangly'], required=True)
    a = p.parse_args()
    prior.admit(a.account, a.revision)
    allowed = Path('/home')/a.account/'hdd-store/scratch/sirui/factor-candidates/round14-batch3b'
    if (a.source_root.parent != allowed or a.sample_root.parent != allowed or a.source_root == a.sample_root):
        raise ValueError('prefix sample must use separate task scratch roots')
    set_read_cache_policy(drop_cache=True)
    print(json.dumps(make_sample(a.source_root, a.sample_root, a.revision, a.account)))
