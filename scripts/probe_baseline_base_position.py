"""P0 有界只读米筐核查；stdout 仅输出核查证据，凭据从 stdin 读取。"""
from __future__ import annotations

from datetime import datetime
import base64
import hashlib
import json
import lzma
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo


def outside_window(allowed=False):
    # 探针不建立后台任务，提前两分钟拒绝新调用以留出响应时间。
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    if not allowed and now.weekday() < 5 and '08:48' <= now.strftime('%H:%M') < '09:35':
        raise RuntimeError('trading_window')


ZERO_RECOVERY_WINDOWS = {
    'zero-2024-08': ('2024-08-06', '2024-09-03'),
    'zero-2024-12': ('2024-12-13', '2025-01-03'),
    'zero-2025-04-05': ('2025-04-11', '2025-06-03'),
    'zero-2025-06': ('2025-06-13', '2025-07-03'),
    'zero-2025-08': ('2025-08-08', '2025-09-03'),
    'zero-2025-11-12': ('2025-11-14', '2026-01-05'),
    'zero-2026-02': ('2026-02-04', '2026-03-03'),
}


ZERO_PCF_DATES = {'2025-04-14', '2025-04-15', '2025-04-16'}


def pit_monthly(rqdatac, allowed):
    """保留月度接口沿用前的快照日期与元数据，避免重复展开历史权重。"""
    from rqdatac.client import get_client

    for check in ('monthly-snapshots', 'trading-calendar'):
        outside_window(allowed)
        start = time.monotonic()
        print(json.dumps(dict(status='request_started', check=check)), flush=True)
        if check == 'monthly-snapshots':
            data = get_client().execute('index_weights_v2', '932000.INDX',
                                        20240614, 20261030, market='cn')
            rows = sum(len(row['data']) for row in data)
        else:
            data = [str(d) for d in rqdatac.get_trading_dates('2024-05-31', '2026-11-02')]
            rows = len(data)
        if not data or rows > 80000:
            raise ValueError('pit_response_rows')
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), default=str).encode()
        if len(payload) > 32 << 20:
            raise ValueError('pit_payload_budget')
        compressed = lzma.compress(payload)
        if len(compressed) > 2 << 20:
            raise ValueError('pit_evidence_budget')
        print(json.dumps(dict(status='completed', check=check, rows=rows,
            payload_bytes=len(payload), compressed_bytes=len(compressed),
            payload_sha256=hashlib.sha256(payload).hexdigest(),
            compressed_sha256=hashlib.sha256(compressed).hexdigest(),
            xz_base64=base64.b64encode(compressed).decode(),
            seconds=time.monotonic()-start, python=sys.executable,
            rqdatac_version=rqdatac.__version__), ensure_ascii=False), flush=True)


def recovery_checks(rqdatac, members, checks, allowed, zero_windows=False, zero_pcf=False):
    """读取固定小窗口，保留完整参考响应供名单、股本与持仓语义核查。"""
    supported = (ZERO_PCF_DATES if zero_pcf else set(ZERO_RECOVERY_WINDOWS) if zero_windows
                 else {'monthly', 'daily', 'pcf', 'shares', 'prices'})
    if (not isinstance(checks, list) or not checks or len(checks) > len(supported)
            or any(not isinstance(x, str) or x not in supported for x in checks)
            or len(set(checks)) != len(checks)):
        raise ValueError('invalid_recovery_checks')
    codes = sorted(members['2026-06-15'])
    for check in checks:
        outside_window(allowed)
        start = time.monotonic()
        print(json.dumps(dict(status='request_started', check=check)), flush=True)
        if zero_pcf:
            api = 'etf.get_components'
            frame = rqdatac.etf.get_components('159531.XSHE', date=check)
        elif zero_windows:
            api = 'index_weights_ex'
            begin, end = ZERO_RECOVERY_WINDOWS[check]
            frame = rqdatac.index_weights_ex('932000.INDX', start_date=begin, end_date=end)
        elif check in ('monthly', 'daily'):
            api = 'index_weights' if check == 'monthly' else 'index_weights_ex'
            frame = getattr(rqdatac, api)('932000.INDX',
                start_date='2026-06-12', end_date='2026-07-02')
        elif check == 'pcf':
            api = 'etf.get_components'
            frame = rqdatac.etf.get_components('159531.XSHE', date='2026-06-15')
        elif check == 'shares':
            api = 'get_shares'
            frame = rqdatac.get_shares(codes, start_date='2026-06-12',
                end_date='2026-07-02', fields=['total', 'total_a', 'free_circulation'])
        else:
            api = 'get_price'
            frame = rqdatac.get_price(codes, start_date='2026-06-12',
                end_date='2026-07-02', frequency='1d', fields=['close'],
                adjust_type='none', expect_df=True)
        if frame is None:
            print(json.dumps(dict(status='empty', check=check, api=api)), flush=True)
            continue
        if len(frame) > 80000:
            raise ValueError('recovery_row_budget')
        table = frame.reset_index()
        payload = table.to_json(orient='table', date_format='iso',
            double_precision=15, index=False).encode()
        if len(payload) > 32 << 20:
            raise ValueError('recovery_payload_budget')
        compressed = lzma.compress(payload)
        if len(compressed) > 2 << 20:
            raise ValueError('recovery_evidence_budget')
        print(json.dumps(dict(status='completed', check=check, api=api,
            rows=len(table), columns=list(table), payload_bytes=len(payload),
            compressed_bytes=len(compressed),
            payload_sha256=hashlib.sha256(payload).hexdigest(),
            compressed_sha256=hashlib.sha256(compressed).hexdigest(),
            xz_base64=base64.b64encode(compressed).decode(),
            seconds=time.monotonic()-start, python=sys.executable,
            rqdatac_version=rqdatac.__version__), ensure_ascii=False), flush=True)


def main():
    import numpy as np
    import rqdatac

    secret = json.load(sys.stdin)
    allowed = secret.pop('allow_trading_window', False)
    mode = secret.pop('mode', 'index')
    days = secret.pop('days', [])
    checks = secret.pop('checks', [])
    outside_window(allowed)
    os.environ['RQDATAC_CONF'] = secret.pop('rqdatac_conf')
    if secret:
        raise ValueError('unexpected_input')
    rqdatac.init()
    if mode == 'pit-monthly':
        pit_monthly(rqdatac, allowed)
        return
    root = Path(__file__).resolve().parents[1]
    source = root / 'reports/2026-11/2026-11-11-baseline-base-position-p0/components-probe.json.xz'
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != '8e7ac20e74ae7da1dc687f1b19baba682cdb80f9b9c7f0162ae7b0f72a6439c9':
        raise ValueError('membership_identity')
    members = {r['date']: set(r['members']) for r in json.loads(lzma.decompress(raw))['rows']}
    if mode in ('recovery', 'zero-recovery', 'zero-pcf'):
        recovery_checks(rqdatac, members, checks, allowed, zero_windows=mode == 'zero-recovery',
                        zero_pcf=mode == 'zero-pcf')
        return
    if mode in ('initialization', 'event-weights'):
        if mode == 'initialization':
            days, api = ('2024-06-27', '2024-06-28'), 'index_weights'
        else:
            if (not isinstance(days, list) or not 1 <= len(days) <= 8
                    or len(set(days)) != len(days) or any(day not in members for day in days)):
                raise ValueError('invalid_event_probe_dates')
            api = 'index_weights_ex'
        for day in days:
            outside_window(allowed)
            start = time.monotonic()
            print(json.dumps(dict(status='request_started', api=api, date=day)), flush=True)
            data = getattr(rqdatac, api)('932000.INDX', date=day)
            if data is None:
                print(json.dumps(dict(status='empty', api=api, date=day)), flush=True)
                continue
            codes = data.index.astype(str)
            values = np.asarray(data, dtype=float)
            actual = {c for c in codes if c.endswith(('.XSHG', '.XSHE'))}
            expected = {c for c in members[day] if c.endswith(('.XSHG', '.XSHE'))}
            hs = codes.isin(actual)
            mainland = values[hs]
            payload = json.dumps(dict(zip(codes, values)), sort_keys=True, separators=(',', ':')).encode()
            compressed = lzma.compress(payload)
            if len(compressed) > 1 << 20:
                raise ValueError('weight_evidence_budget')
            print(json.dumps(dict(status='completed', api=api, date=day,
                rows=len(data), duplicates=int(codes.duplicated().sum()),
                finite=bool(np.isfinite(values).all()), positive=bool((values > 0).all()),
                weight_sum=float(values.sum()), missing=sorted(expected-actual),
                extra=sorted(actual-expected), attributes=dict(data.attrs),
                mainland_rows=len(mainland), expected_mainland_rows=len(expected),
                mainland_finite=bool(np.isfinite(mainland).all()),
                mainland_positive=bool((mainland > 0).all()),
                mainland_nonpositive=sorted(c for c, v in zip(codes[hs], mainland) if v <= 0),
                excluded_nonmainland=sorted(set(codes)-actual),
                publication_status='not_provided_by_interface',
                payload_sha256=hashlib.sha256(payload).hexdigest(),
                compressed_sha256=hashlib.sha256(compressed).hexdigest(),
                xz_base64=base64.b64encode(compressed).decode(),
                seconds=time.monotonic()-start, python=sys.executable,
                rqdatac_version=rqdatac.__version__), ensure_ascii=False), flush=True)
        return
    if mode == 'factors':
        codes = sorted(set().union(*(v for d, v in members.items() if d >= '2024-06-14')))
        start = time.monotonic()
        data = rqdatac.get_ex_factor(codes, end_date='2026-10-30').reset_index()
        data['ex_date'] = data.ex_date.astype(str).str[:10]
        fields = ['order_book_id', 'ex_date', 'ex_factor', 'ex_cum_factor']
        data = data[fields].sort_values(['order_book_id', 'ex_date'], kind='stable')
        if data.duplicated(['order_book_id', 'ex_date']).any():
            raise ValueError('duplicate_factor_event')
        values = data[['ex_factor', 'ex_cum_factor']].to_numpy(float)
        if not np.isfinite(values).all() or (values <= 0).any() or (data.ex_date > '2026-10-30').any():
            raise ValueError('invalid_factor_event')
        # 全历史响应只保留建仓前最后一个种子及之后事件，其他行计哈希后释放。
        seeds = data.loc[data.ex_date <= '2024-06-14'].groupby('order_book_id', sort=False).tail(1)
        selected = data.loc[(data.ex_date > '2024-06-14') | data.index.isin(seeds.index)]
        records = selected.to_dict('records')
        payload = json.dumps(dict(index='932000.INDX', codes=codes, events=records,
            seed_date='2024-06-14', cutoff='2026-10-30'), separators=(',', ':')).encode()
        compressed = lzma.compress(payload)
        if len(compressed) > 1 << 20:
            raise ValueError('factor_evidence_budget')
        print(json.dumps(dict(api='get_ex_factor', requested_codes=len(codes),
            response_rows=len(data), retained_rows=len(selected), seed_codes=len(seeds),
            without_pre_start_event=len(set(codes)-set(seeds.order_book_id)),
            without_any_event=len(set(codes)-set(data.order_book_id)),
            columns=fields, payload_sha256=hashlib.sha256(payload).hexdigest(),
            response_values_sha256=hashlib.sha256(data.to_json(orient='split').encode()).hexdigest(),
            compressed_sha256=hashlib.sha256(compressed).hexdigest(),
            xz_base64=base64.b64encode(compressed).decode(), seconds=time.monotonic()-start,
            allow_trading_window=allowed)), flush=True)
        return
    if mode != 'index':
        raise ValueError('unknown_probe_mode')
    for day in ('2024-06-17', '2026-06-15'):
        outside_window(allowed)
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
    outside_window(allowed)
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
