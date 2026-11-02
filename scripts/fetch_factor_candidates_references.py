#!/usr/bin/env python3
"""签收1a所需的历史月末申万一级分类及沪深300日线。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / '因子/algobench/src'), str(REPO / 'lv2_snapshot_workspace/src')]

import pandas as pd
import psutil
import pyarrow as pa

from algobench.anchors.rqdata_industry_dataset import normalize_industry
from algobench.anchors.rqdata_minute_dataset import RQDataRequests, daily_a_share_codes
from algobench.anchors.rqdata_fetch import _atomic_write_parquet, _sha256_file
from algobench.anchors.rqdata_network import SocketBudget, assert_download_window, load_paced_client, session_rate_applies
from algobench.durable_control import durable_json
from sirui_trading_window import is_trading_day
from cleanup_s3_retired_trials import client as storage_client
from run_rqdata_minute_full_history import signed_json


def moment():
    return datetime.now(ZoneInfo('Asia/Shanghai'))


def active_rqdata_peers():
    peers = []
    for proc in psutil.process_iter(['pid', 'cmdline', 'uids']):
        if proc.pid == os.getpid() or proc.info['uids'].real != os.getuid():
            continue
        try:
            argv = proc.info['cmdline'] or []
            script = any(arg.endswith('run_rqdata_minute_full_history.py') for arg in argv)
            mapped = 'rqdatac' in (Path('/proc') / str(proc.pid) / 'maps').read_text(errors='replace')
            if script or mapped:
                connected=sum(c.status == 'ESTABLISHED' and bool(c.raddr)
                              for c in proc.net_connections(kind='tcp'))
                if connected:
                    peers.append(dict(pid=proc.pid, full_history_script=script, established_tcp=connected))
        except (OSError, psutil.NoSuchProcess):
            continue
    return peers


def verified_industry_source(root):
    manifest = root / 'manifest.json'
    if not manifest.exists():
        return {}, None
    expected = '38c673f1dbe74e95fa696149aab3ee1371838a665fd8ef716874e42a10cdf7ef'
    if _sha256_file(manifest) != expected:
        raise ValueError('existing industry manifest identity differs')
    value = json.loads(manifest.read_text())
    if not value['complete']:
        raise ValueError('existing industry source is incomplete')
    return {row['date']: row for row in value['files']}, expected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args(argv)
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip() != args.revision:
        raise ValueError('execution checkout differs from published revision')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    root = args.root
    previous = json.loads((root/'manifest.json').read_text()) if (root/'manifest.json').exists() else None
    if root.exists() and previous is None:
        raise ValueError('existing reference root has no recovery identity')
    if previous:
        for row in previous['files']:
            if _sha256_file(root/row['path'])!=row['sha256']:
                raise ValueError('completed reference shard changed before resume')
        if previous['complete']:
            print(json.dumps(dict(status='already_complete',root=str(root),manifest_sha256=_sha256_file(root/'manifest.json'))))
            return 0
    peers = active_rqdata_peers()
    if peers:
        print(json.dumps(dict(status='deferred', at=moment().isoformat(), peers=peers,
                              opened_connection=False, reason='full-history RQData peer present')), flush=True)
        return 75
    # 本批已在全期任务的1a参考输入预算中，以下只核对其现行准入，避免重复追加占用。
    control = Path('/home/wenjie/.local/state/sirui/rq1m-full-01a1901c')
    admission_path = control / 'capacity-latest.json'
    admission = json.loads(admission_path.read_text())
    account = storage_client('wenjie').account()
    estimated_peak = max(account['size'], admission['baseline_bytes'] + admission['task_bytes']) + (
        admission['output_budget_bytes'] - admission['task_bytes']) + admission['other_pending_bytes'] + admission['failure_reserve_bytes']
    if estimated_peak > int(account['details']['quota']['quota']):
        raise ValueError('current account peak no longer fits existing concurrent admission')
    budget_bytes = 32 * 1024**2
    old_root = Path('/home/wenjie/hdd-store/outputs/sirui/published/rqdata-industry/signal-industry-20261029-r01')
    source_rows, source_sha = verified_industry_source(old_root)
    full_root = Path('/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/rq1m-full-20261031-r01')
    cutoff_path = full_root / 'cutoff.json'
    cutoff = signed_json(cutoff_path)['date']
    last_peer_check=[0.]
    def window():
        assert_download_window(moment(), is_trading_day=is_trading_day)
        if time.monotonic()-last_peer_check[0]>=1.:
            peers=active_rqdata_peers();last_peer_check[0]=time.monotonic()
            if peers:
                print(json.dumps(dict(event='peer_connected',at=moment().isoformat(),peers=peers)),flush=True)
                raise RuntimeError('full-history RQData connection appeared; stop reference requests')
    window()
    if active_rqdata_peers():
        print(json.dumps(dict(status='deferred', at=moment().isoformat(), opened_connection=False,
                              reason='full-history peer appeared during preparation')), flush=True)
        return 75
    network = SocketBudget(window=window,
        throttle=lambda: session_rate_applies(moment(), is_trading_day=is_trading_day))
    started = moment().isoformat()
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        rq = load_paced_client(network)
    quota_before = dict(rq.user.get_quota())
    if int(quota_before['bytes_limit']) - int(quota_before['bytes_used']) < budget_bytes:
        print(json.dumps(dict(status='deferred', at=moment().isoformat(), quota=quota_before,
                              reason='remaining quota below bounded reference budget')), flush=True)
        return 75
    requests = RQDataRequests(root, client=rq, revision=args.revision, window_check=window)
    dates = requests.request('get_trading_dates', lambda: rq.get_trading_dates('2023-01-01', cutoff),
        parameters=dict(start='2023-01-01', end=cutoff), estimated_rows=1000)
    calendar = [str(date) for date in dates]
    prior = [date for date in calendar if date < '2024-01-02']
    if len(prior) < 81 or calendar[-1] != cutoff:
        raise ValueError('calendar does not cover required warmup or cutoff')
    warmup = prior[-81]
    start_snapshot = pd.Timestamp(warmup) - pd.Timedelta(days=1) - pd.offsets.MonthEnd(1)
    snapshots = [date.date().isoformat() for date in pd.date_range(start_snapshot, cutoff, freq='ME')]
    durable_json(root / 'calendar.json', dict(dates=calendar, warmup_start=warmup, cutoff=cutoff,
                                             snapshots=snapshots, industry_asof='snapshot_date < D-1'))
    manifest = dict(schema='factor-candidates-rq-reference-v1', complete=False, account='wenjie',
        revision=args.revision, rqdatac_version=importlib.metadata.version('rqdatac'),
        started_at=started, warmup_start=warmup, cutoff=cutoff, cutoff_scope='RQData reference coverage only; Doris not queried',
        cutoff_source=dict(path=str(cutoff_path), sha256=_sha256_file(cutoff_path)),
        industry_rule='D日使用D-1之前最近一个历史月末快照；无latest回填',
        old_industry_source=dict(path=str(old_root), manifest_sha256=source_sha), files=[],
        storage=dict(budget_bytes=budget_bytes, concurrent_admission_sha256=_sha256_file(admission_path),
                     projected_peak_bytes=estimated_peak, quota_bytes=int(account['details']['quota']['quota']),
                     reference_budget_already_in_other_pending=True), quota_before=quota_before)
    if previous:
        if previous['warmup_start']!=warmup or previous['cutoff']!=cutoff:
            raise ValueError('reference resume date contract differs')
        manifest=previous
    revisions=manifest.setdefault('execution_revisions',[manifest['revision']])
    if args.revision not in revisions:revisions.append(args.revision)
    durable_json(root / 'manifest.json', manifest)
    for day in snapshots:
        if any(row.get('snapshot_date')==day for row in manifest['files']):
            continue
        raw = requests.request('all_instruments', lambda: rq.all_instruments(type='CS', date=day),
            parameters=dict(type='CS', date=day), estimated_rows=6000)
        codes = daily_a_share_codes(raw, day)
        if not any(code.endswith('.XSHE') for code in codes) or not any(code.endswith('.XSHG') for code in codes):
            raise ValueError('historical month-end pool lacks one exchange')
        old = None
        if day in source_rows:
            source = source_rows[day]
            source_path = old_root / source['path']
            if _sha256_file(source_path) != source['sha256']:
                raise ValueError('existing industry shard checksum differs')
            old = pd.read_parquet(source_path)
            old = old.loc[old['classification_date'].eq(day) & old['mode'].eq('historical') & old['industry'].notna()]
            old = old.loc[old['code'].isin([c.split('.')[0] for c in codes])]
        reused_codes = set() if old is None else set(old['code'])
        needed = [code for code in codes if code.split('.')[0] not in reused_codes]
        pieces = [] if old is None else [old]
        for offset in range(0, len(needed), 256):
            batch = needed[offset:offset+256]
            data = requests.request('get_instrument_industry',
                lambda batch=batch: rq.get_instrument_industry(batch, date=day, source='sws', level=1, market='cn'),
                parameters=dict(date=day, source='sws', level=1, market='cn', count=len(batch),
                                codes_sha256=hashlib.sha256(json.dumps(batch).encode()).hexdigest()), estimated_rows=len(batch))
            pieces.append(normalize_industry(data, codes=batch, day=day, classification_date=day, mode='historical'))
        frame = pd.concat(pieces, ignore_index=True).sort_values('code').reset_index(drop=True)
        if frame['code'].duplicated().any() or len(frame) != len(codes) or frame['mode'].eq('latest').any():
            raise ValueError('industry keys, coverage or historical mode differ')
        if not frame['classification_date'].eq(day).all():
            raise ValueError('industry classification is not the registered snapshot date')
        path = root / 'industry' / (day + '.parquet')
        _atomic_write_parquet(frame, path, compression='zstd')
        pd.testing.assert_frame_equal(frame, pd.read_parquet(path))
        manifest['files'].append(dict(kind='industry', path=path.relative_to(root).as_posix(), snapshot_date=day,
            sha256=_sha256_file(path), bytes=path.stat().st_size, rows=len(frame),
            missing=int(frame['industry'].isna().sum()), historical_rows=int(frame['mode'].eq('historical').sum()),
            reused_rows=len(reused_codes), reused_source=None if old is None else dict(path=str(old_root / source_rows[day]['path']), sha256=source_rows[day]['sha256'])))
        durable_json(root / 'manifest.json', manifest)
        if sum(row['bytes'] for row in manifest['files']) > budget_bytes:
            raise ValueError('reference data exceeded admitted output budget')
        print(json.dumps(dict(event='month_complete', day=day, rows=len(frame), reused=len(reused_codes))), flush=True)
    raw = requests.request('get_price', lambda: rq.get_price(['000300.XSHG'], warmup, cutoff,
        frequency='1d', fields=['open', 'close'], adjust_type='none'),
        parameters=dict(code='000300.XSHG', start=warmup, end=cutoff, frequency='1d', fields=['open','close']), estimated_rows=1000)
    index = raw.reset_index()
    index['date'] = pd.to_datetime(index['date']).dt.strftime('%Y-%m-%d')
    expected = [date for date in calendar if warmup <= date <= cutoff]
    if index['date'].tolist() != expected or index['date'].duplicated().any() or not index[['open','close']].gt(0).all().all():
        raise ValueError('index daily keys, calendar coverage or prices differ')
    path = root / 'index-000300.parquet'
    _atomic_write_parquet(index, path, compression='zstd')
    pd.testing.assert_frame_equal(index, pd.read_parquet(path))
    manifest['files'].append(dict(kind='index_daily', path=path.name, sha256=_sha256_file(path), bytes=path.stat().st_size, rows=len(index)))
    for row in manifest['files']:
        if _sha256_file(root / row['path']) != row['sha256']:
            raise ValueError('final persistent readback differs')
    manifest.update(complete=True, completed_at=moment().isoformat(), quota_after=dict(rq.user.get_quota()),
        network=network.snapshot(), total_value_bytes=sum(row['bytes'] for row in manifest['files']),
        calendar_sha256=_sha256_file(root / 'calendar.json'), request_log_sha256=_sha256_file(root / 'requests.jsonl'))
    durable_json(root / 'manifest.json', manifest)
    print(json.dumps(dict(status='complete', root=str(root), manifest_sha256=_sha256_file(root/'manifest.json'),
        warmup=warmup, cutoff=cutoff, snapshot_count=len(snapshots), files=len(manifest['files']),
        value_bytes=manifest['total_value_bytes'], quota_before=quota_before, quota_after=manifest['quota_after'])), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
