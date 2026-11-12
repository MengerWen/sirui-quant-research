"""读取已签收对象，输出 P0 价格与分数覆盖；不发 SQL 或写服务器文件。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import base64
import hashlib
import io
import json
import lzma
from pathlib import Path
import resource
import sys
import time
from zoneinfo import ZoneInfo

import _bootstrap
import numpy as np
import pyarrow.parquet as pq
from algobench.artifact_io import ObjectPublication
from cleanup_s3_retired_trials import client
from prepare_szse344_model_inputs import L1_ROOT, L1_MANIFEST_SHA, unwrap


def main(config):
    account = config['account']
    assert account in ('wangly', 'wenjie')
    raw = base64.b64decode(config['membership_xz_b64'], validate=True)
    if hashlib.sha256(raw).hexdigest() != '8e7ac20e74ae7da1dc687f1b19baba682cdb80f9b9c7f0162ae7b0f72a6439c9':
        raise ValueError('membership_identity')
    member_rows = json.loads(lzma.decompress(raw))['rows']
    suffix = '.XSHE' if account == 'wangly' else '.XSHG'
    config['members'] = {r['date']: {c[:6] for c in r['members'] if c.endswith(suffix)}
                         for r in member_rows}
    config['all_members'] = {r['date']: {c[:6] for c in r['members'] if c.endswith(('.XSHE', '.XSHG'))}
                             for r in member_rows}
    mount = Path('/home') / account / 'hdd-store'
    started, cpu = time.monotonic(), time.process_time()

    def read(record, columns):
        now = datetime.now(ZoneInfo('Asia/Shanghai'))
        if (not config.get('allow_trading_window', False) and now.weekday() < 5
                and '08:49' <= now.strftime('%H:%M') < '09:35'):
            raise RuntimeError('trading_window')
        if account == 'wenjie':
            from sse340_sources import read_frame
            return read_frame(record, columns=columns)
        # 深市既有读取器必须写热文件；P0 只需有界内存读取，沿用同一原生客户端和 SHA。
        key = Path(record['path']).relative_to(mount).as_posix()
        with client(account).request('GET', '/' + account + '/' + key) as response:
            raw = response.read((64 << 20) + 1)
        if len(raw) > 64 << 20 or hashlib.sha256(raw).hexdigest() != record['sha256']:
            raise ValueError('source_identity')
        return pq.ParquetFile(io.BytesIO(raw)).read(columns=columns).to_pandas(ignore_metadata=True)

    def emit(value):
        print(json.dumps(value), flush=True)

    for record in config['records']:
        emit(dict(kind='reading_prediction', sha256=record['sha256']))
        column = 'score' if record['kind'] == 'oof_prediction' else 'ensemble'
        frame = read(record, ['date', 'code', column])
        frame['date'] = frame.date.astype(str).str[:10]
        frame['code'] = frame.code.astype(str).str.zfill(6)
        assert not frame.duplicated(['date', 'code']).any()
        rows = []
        for day, group in frame.groupby('date', sort=True):
            if day not in config['members'] or day < '2024-07-01':
                continue
            wanted = set(config['members'][day])
            actual = set(group.loc[np.isfinite(group[column]), 'code'])
            rows.append(dict(date=day, members=len(wanted), scored=len(wanted & actual),
                             missing=len(wanted - actual)))
        emit(dict(kind='prediction_coverage', source=record, rows=rows,
                  finite=bool(np.isfinite(frame[column]).all())))

    if account == 'wangly':
        value, digest = ObjectPublication.for_path(L1_ROOT).read_json(
            L1_ROOT / 'manifest.json', with_sha256=True)
        assert digest == L1_MANIFEST_SHA
        refs = [r for r in unwrap(value)['files'] if '2024-06' <= r['month'] <= '2026-10']

        def audit(record):
            frame = read(record, ['code', 'date', 'close', 'prev_close', 'ex_cum_factor', 'market'])
            frame['date'] = frame.date.astype(str).str[:10]
            frame['code'] = frame.code.astype(str).str.zfill(6)
            assert not frame.duplicated(['date', 'code']).any()
            rows = []
            for day, group in frame.groupby('date', sort=True):
                if day not in config['all_members'] or day < '2024-06-14':
                    continue
                wanted = set(config['all_members'][day])
                group = group.set_index('code').reindex(sorted(wanted))
                row = dict(date=day, members=len(wanted), missing_rows=int(group.date.isna().sum()))
                for field in ('close', 'prev_close', 'ex_cum_factor'):
                    values = group[field]
                    row['invalid_' + field] = int((~np.isfinite(values) | (values <= 0)).sum())
                rows.append(row)
            return dict(kind='adjusted_price_coverage', source=record, rows=rows)

        with ThreadPoolExecutor(max_workers=4) as pool:
            for result in pool.map(audit, refs):
                emit(result)
    emit(dict(kind='resources', wall_seconds=time.monotonic() - started,
              cpu_seconds=time.process_time() - cpu,
              max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              sql_queries=0, workers=4 if account == 'wangly' else 1,
              allow_trading_window=config.get('allow_trading_window', False)))


if __name__ == '__main__':
    main(json.load(sys.stdin))
