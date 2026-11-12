"""P0 有界只读米筐核查；stdout 仅输出核查证据，凭据从 stdin 读取。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import lzma
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo


def outside_window():
    # 探针不建立后台任务，提前两分钟拒绝新调用以留出响应时间。
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    if now.weekday() < 5 and '08:48' <= now.strftime('%H:%M') < '09:35':
        raise RuntimeError('trading_window')


def main():
    import numpy as np
    import rqdatac

    outside_window()
    secret = json.load(sys.stdin)
    os.environ['RQDATAC_CONF'] = secret.pop('rqdatac_conf')
    if secret:
        raise ValueError('unexpected_input')
    rqdatac.init()
    root = Path(__file__).resolve().parents[1]
    source = root / 'reports/2026-11/2026-11-11-baseline-base-position-p0/components-probe.json.xz'
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != '8e7ac20e74ae7da1dc687f1b19baba682cdb80f9b9c7f0162ae7b0f72a6439c9':
        raise ValueError('membership_identity')
    members = {r['date']: set(r['members']) for r in json.loads(lzma.decompress(raw))['rows']}
    for day in ('2024-06-17', '2026-06-15'):
        outside_window()
        start = time.monotonic()
        frame = rqdatac.index_weights_ex('932000.INDX', start_date=day, end_date=day)
        data = frame.reset_index()
        codes = data.order_book_id.astype(str)
        values = np.asarray(data.weight, dtype=float)
        expected = members[day]
        actual = set(codes)
        print(json.dumps(dict(api='index_weights_ex', date=day, rows=len(data),
            columns=list(data), duplicates=int(codes.duplicated().sum()),
            finite=bool(np.isfinite(values).all()), positive=bool((values > 0).all()),
            weight_sum=float(values.sum()), missing=sorted(expected-actual),
            extra=sorted(actual-expected), seconds=time.monotonic()-start,
            python=sys.executable, rqdatac_version=rqdatac.__version__), ensure_ascii=False), flush=True)
    outside_window()
    start = time.monotonic()
    frame = rqdatac.get_price('932000.INDX', start_date='2024-06-14', end_date='2026-10-30',
        frequency='1d', fields=['close'], adjust_type='none', expect_df=True)
    data = frame.reset_index()
    data['date'] = data.date.astype(str).str[:10]
    actual = set(data.date)
    expected = {d for d in members if '2024-06-14' <= d <= '2026-10-30'}
    print(json.dumps(dict(api='get_price', index='932000.INDX', adjust_type='none',
        missing_dates=sorted(expected-actual), extra_dates=sorted(actual-expected),
        duplicates=int(data.date.duplicated().sum()), rows=data.to_dict('records'),
        seconds=time.monotonic()-start), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # 第三方异常可能带连接信息，不把异常正文写入证据。
        print(json.dumps(dict(status='failed', error_type=type(error).__name__)), flush=True)
        raise SystemExit(1) from None
