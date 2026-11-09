"""Complete D23 from the signed D20 daily legs on wangly."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import prepare_szse344_model_inputs as inputs
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import QUANTILES
from algobench.ml.szse344_evaluation import accumulator, metrics
from measure_szse344_cohort_queue import scope_path
from measure_szse344_learning_rates import other_computations
from run_szse344_stage1 import CAPACITY_FLOOR, Store, client


TASK = 'szse344-d23-r3'
ROOT = Path('/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108')
REPO = Path(__file__).resolve().parents[1]
REPORTS = REPO/'reports/2026-11'
STEM = '2026-11-08-model-szse344-'
KEYS = ['model', 'neutralized', 'subset', 'q']
COLUMNS = ['date', *KEYS, 'strategy', 'value', 'L', 'S', 'L_trades', 'S_trades', 'missing_exit']
SUBSETS = ('all', 'zz500', 'zz1000')
STAGES = {'development': 'oof', 'seen': 'test_seen', 'unseen': 'test_unseen'}
OUTPUT_LIMIT = 16 << 20


def daily_a(frame):
    legs = frame[['L', 'S']].to_numpy(dtype=np.float64)
    counts = frame[['L_trades', 'S_trades']].to_numpy(dtype=np.float64)
    if (np.isinf(legs).any() or not np.isfinite(counts).all()
            or (counts < 0).any() or (counts != np.floor(counts)).any()
            or ((counts == 0) & np.isfinite(legs) & (legs != 0)).any()):
        raise ContractError('Invalid signed D20 legs or trade counts')
    values = (legs[:, 0] + legs[:, 1])/2
    old = frame['value'].to_numpy(dtype=np.float64)
    equal = counts[:, 0] == counts[:, 1]
    finite = np.isfinite(values)
    comparable = equal & finite
    mismatch = equal & (np.isnan(values) != np.isnan(old))
    mismatch |= comparable & (values.view(np.uint64) != old.view(np.uint64))
    mismatch |= np.isinf(old) | (~equal & ~np.isnan(old))
    if mismatch.any():
        sample = frame.loc[mismatch, ['date', *KEYS, 'L', 'S', 'L_trades', 'S_trades', 'value']].head(3)
        raise ContractError(f'D20 daily A mismatch in {int(mismatch.sum())} rows: {sample.to_json(orient="records", double_precision=15)}')
    return values, dict(rows=len(frame), equal_rows=int(equal.sum()), bitwise_rows=int(comparable.sum()),
        equal_missing_rows=int((equal & ~finite).sum()), unequal_rows=int((~equal).sum()),
        missing_rows=int((~finite).sum()), zero_trade_leg_rows=int((counts == 0).any(axis=1).sum()),
        mismatch_rows=0)


def reduce_group(group, coverage):
    bound = group['daily']
    frame = inputs.read_frame(bound, columns=COLUMNS)
    if len(frame) != group['daily_rows']:
        raise ContractError('D20 daily file row count differs from its receipt')
    frame = frame.loc[frame.strategy.eq('A')].copy()
    frame['A'], verification = daily_a(frame)
    series = {(r['id'], False) for r in group['models']} | {('ensemble', False), ('ensemble', True)}
    expected = {(model, neutral, subset, q) for model, neutral in series for subset in SUBSETS for q in QUANTILES}
    if len(series) != 27 or frame[['date', *KEYS]].isna().any().any():
        raise ContractError('D20 A series identity is incomplete')
    dates = sorted(frame['date'].unique())
    if len(dates) != coverage['days'] or dates[0] != coverage['start'] or dates[-1] != coverage['end']:
        raise ContractError('D20 A calendar differs from the baseline')
    grouped = frame.groupby(KEYS, sort=True)
    if set(grouped.indices) != expected:
        raise ContractError('D20 A model, subset or q coverage differs')
    summary = []
    for (model, neutral, subset, q), rows in grouped:
        if sorted(rows['date']) != dates:
            raise ContractError(f'D20 A series has duplicate or missing dates: {model}, {subset}, {q}')
        total = accumulator(rows['A'])
        summary.append(dict(model=model, neutralized=bool(neutral), subset=subset, q=float(q),
            strategy='A', **metrics(total), expected_days=len(dates), missing_days=len(dates)-total['n'],
            missing_exit=int(rows['missing_exit'].sum()), unequal_days=int(rows['L_trades'].ne(rows['S_trades']).sum())))
    daily = frame[['date', *KEYS, 'A']].assign(stage=group['stage'], horizon=group['horizon'])
    return dict(stage=group['stage'], horizon=group['horizon'], source=bound, verification=verification,
        metrics=summary), daily


def admission():
    if other_computations(task=TASK):
        raise ContractError('Another research computation occupies wangly')
    account = client('wangly').account()
    used, quota = account['size'], account['details']['quota']['quota']
    free_hot = shutil.disk_usage('/tmp').free
    quota_text = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.DEVNULL)
    fields = next(line.split() for line in quota_text.splitlines() if '/dev/' in line)
    free_ext4 = (int(fields[3])-int(fields[1]))*1024
    projected = max(used, CAPACITY_FLOOR)+OUTPUT_LIMIT+(1 << 30)
    if projected > quota or free_hot < 128 << 20 or free_ext4 < SYSTEM_FREE_RESERVE_BYTES+(16 << 20):
        raise ContractError('R3 storage admission failed')
    return dict(account_bytes=used, quota_bytes=quota, projected_bytes=projected,
        ext4_free_bytes=free_ext4, tmp_free_bytes=free_hot, output_limit_bytes=OUTPUT_LIMIT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    def git(*parts):
        return subprocess.check_output(['git', *parts], text=True).strip()
    if (os.getuid() != 1007 or Path.cwd() != REPO or git('rev-parse', 'HEAD') != args.revision
            or git('branch', '--show-current') != 'main' or git('status', '--porcelain=v1', '--untracked-files=all')):
        raise ContractError('R3 requires a clean published wangly main revision')
    scope = scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if quota > 4*period or int((scope/'memory.max').read_text()) > 16 << 30 or int((scope/'memory.swap.max').read_text()):
        raise ContractError('R3 guard exceeds 4 cores / 16 GiB / swap 0')
    capacity = admission()
    evidence = json.loads((REPORTS/(STEM+'absolute-returns-evidence.json')).read_text(encoding='utf-8'))
    baseline = json.loads((REPORTS/(STEM+'baseline-registration.json')).read_text(encoding='utf-8'))
    groups = evidence['evaluation']
    registered = {r['path']: {k: r[k] for k in ('path', 'sha256', 'bytes')}
                  for r in baseline['objects'] if r['kind'] == 'd20_daily'}
    if (len(groups) != 6 or {(g['stage'], g['horizon']) for g in groups} !=
            {(s, h) for s in STAGES for h in ('morning', 'close')}
            or {g['daily']['path']: g['daily'] for g in groups} != registered
            or any(Path(path).parent != ROOT for path in registered)):
        raise ContractError('Signed D20 source inventory differs from baseline registration')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    with TemporaryDirectory(prefix='wangly-'+TASK+'-') as temp:
        hot = Path(temp)
        inputs.HOT = hot
        store = Store(root=ROOT, control=hot/'control', hot=hot)
        report_name = 'd23-r3-result.json'
        daily_path = ROOT/'d23-r3-daily.parquet'
        identity = dict(decision='D23', sources=registered, d20_result=evidence['result_archive'])
        if not store.absent(ROOT/report_name):
            existing = store.read(report_name)
            if (existing['identity'] != identity or existing['daily']['path'] != str(daily_path)
                    or ObjectPublication.for_path(daily_path).readback_sha256(daily_path) != existing['daily']['sha256']):
                raise ContractError('D23 signed result differs')
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda g: reduce_group(g, baseline['coverage'][STAGES[g['stage']]]), groups))
            summaries, frames = zip(*results, strict=True)
            local = hot/daily_path.name
            pq.write_table(pa.Table.from_pandas(pd.concat(frames, ignore_index=True), preserve_index=False),
                           local, compression='zstd')
            result = dict(schema='szse344-d23-r3-v1', identity=identity, revision=args.revision,
                capacity=capacity, groups=summaries, training_calls=0, model_prediction_calls=0, model_reads=0,
                SQL_queries=0, tmp_root=temp)
            if local.stat().st_size + len(json.dumps(result).encode()) + (1 << 20) > OUTPUT_LIMIT:
                raise ContractError('D23 output exceeds its publication envelope')
            result['daily'] = store.publish(local, daily_path)
            store.put(report_name, result)
        receipt = ROOT/report_name
        print(json.dumps(dict(path=str(receipt), sha256=ObjectPublication.for_path(receipt).readback_sha256(receipt))), flush=True)


if __name__ == '__main__':
    main()
