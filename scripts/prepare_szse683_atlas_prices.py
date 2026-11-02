"""复用已验收分钟来源，补齐报告需要的四个价格时点并签收标签。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
from pathlib import Path
import subprocess
import time
from zoneinfo import ZoneInfo

from szse683_atlas_prices import (CONTRACT, HORIZONS, sha, write_json, minute_sources,
    read_marks, fetch_marks, price_labels, save_day, accepted_day, complete_minute_sources, _atomic_write_parquet)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--full-root', type=Path, required=True)
    p.add_argument('--prior-root', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--day', action='append', help='明确单日资格范围；省略时处理完整683日')
    p.add_argument('--pilot-fetch', action='store_true', help='从已有日期实取两只股票并对照四个时点')
    p.add_argument('--pilot-names', type=int, default=2)
    p.add_argument('--reuse-latest-source', action='store_true', help='读取后续签收的分钟分片，不增加API请求')
    p.add_argument('--existing-only', action='store_true', help='仅签收目前已有来源的日期，输出未完成标签清单')
    p.add_argument('--minute-source-output',type=Path,help='保留所请求日的完整分钟源，供统一全历史任务只读复用')
    a = p.parse_args()
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    all_days = json.loads((a.full_root / 'dates.json').read_text())
    if len(all_days) != 683 or all_days != sorted(set(all_days)):
        raise ValueError('分钟数据日历不是完整683日')
    universes = json.loads((a.full_root / 'daily_universes.json').read_text())
    binding = a.output / 'identity.json'
    frozen = json.loads(binding.read_text())['inventories'] if binding.exists() else None
    sources, inventories = minute_sources([a.prior_root, a.full_root], frozen_inventories=frozen)
    sources = complete_minute_sources(sources, a.full_root, universes)
    if a.reuse_latest_source:
        latest, latest_inventories = minute_sources([a.prior_root, a.full_root])
        latest = complete_minute_sources(latest, a.full_root, universes)
        additions = {d: r for d,r in latest.items() if d not in sources}
        update = dict(inventories=latest_inventories, additions=additions)
        update_key = __import__('hashlib').sha256(json.dumps(update, sort_keys=True).encode()).hexdigest()
        write_json(a.output / 'source-updates' / (update_key+'.json'), update)
        sources.update(additions)
    days = a.day or all_days
    if a.existing_only:
        days = [d for d in days if d in sources or (a.output/'receipts'/f'{d}.json').exists()]
    if len(set(days)) != len(days) or not set(days) <= set(all_days):
        raise ValueError('请求日期不在已登记日历或重复')
    if a.reuse_latest_source and any(d not in sources and not (a.output/'receipts'/f'{d}.json').exists() for d in days):
        raise ValueError('后续分钟来源尚未签收完整，不增加API请求')
    a.output.mkdir(parents=True, exist_ok=True)
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    request = dict(contract=CONTRACT, dates=all_days, inventories=inventories,
        calendar_sha256=sha((a.full_root / 'dates.json').read_bytes()),
        universes_sha256=sha((a.full_root / 'daily_universes.json').read_bytes()))
    if binding.exists() and json.loads(binding.read_text()) != request:
        raise ValueError('已有任务输入或合同改变')
    write_json(binding, request)
    from algobench.anchors.rqdata_network import SocketBudget, assert_download_window, session_rate_applies, load_paced_client
    from algobench.anchors.rqdata_minute_dataset import RQDataRequests
    from sirui_trading_window import is_trading_day
    now = lambda: datetime.now(ZoneInfo('Asia/Shanghai'))
    budget = SocketBudget(window=lambda: assert_download_window(now(), is_trading_day=is_trading_day),
        throttle=lambda: session_rate_applies(now(), is_trading_day=is_trading_day))
    client = None
    requester = None
    source_manifest = None
    if a.minute_source_output:
        from algobench.anchors.rqdata_fetch import BatchManifest
        source_manifest=BatchManifest(a.minute_source_output/'batch_manifest.jsonl')
        import importlib.metadata
        source_identity=dict(schema='szse683-atlas-minute-source-v1',frequency='1m',adjust_type='none',skip_suspended=True,
            fields=['open','high','low','close','volume','total_turnover'],rqdatac_version=importlib.metadata.version('rqdatac'),
            producer_code_revision=revision,dates=[d for d in all_days if d not in sources and not (a.output/'receipts'/f'{d}.json').exists()],
            request_universes_sha256=request['universes_sha256'])
        identity_path=a.minute_source_output/'identity.json'
        if identity_path.exists():
            original=json.loads(identity_path.read_text())
            if any(original[k]!=source_identity[k] for k in source_identity if k not in ('dates','producer_code_revision')):
                raise ValueError('完整分钟暂存源身份改变')
            source_identity=original
        else:write_json(identity_path,source_identity)
        for row in source_manifest.records:
            if row.status in ('fetched','cached','reused') and row.date_min==row.date_max:
                sources.setdefault(row.date_min,[dict(path=row.path,sha256=row.content_sha256,rows=row.rows)])
    def api():
        nonlocal client, requester
        if client is None:
            client = load_paced_client(budget)
            requester = RQDataRequests(a.minute_source_output or a.output, client=client, revision=revision,
                window_check=budget.window, adaptive_quota_estimates=False)
        return client, requester
    if a.pilot_fetch:
        import numpy as np
        import pandas as pd
        day = days[0]
        original, evidence = read_marks(sources[day], day)
        if not 1 <= a.pilot_names <= 4096:
            raise ValueError('pilot names must be within 1..4096')
        codes = sorted(original.rq_code.unique())[:a.pilot_names]
        fresh = fetch_marks(*api(), day, codes)
        expected = price_labels(original.loc[original.rq_code.isin(codes)], day)
        actual = price_labels(fresh, day)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        pilot_name = f'pilot-{len(codes)}-{revision[:8]}'
        _atomic_write_parquet(fresh, a.output / f'{pilot_name}-marks.parquet', compression='zstd')
        write_json(a.output / f'{pilot_name}.json', dict(passed=True, date=day, codes=codes,
            price_rows=len(fresh), sources=evidence, network=budget.snapshot(), code_revision=revision))
        return
    started = time.monotonic()
    def existing_day(day):
        previous = accepted_day(a.output, day)
        if previous:
            return previous
        bars, evidence = read_marks(sources[day], day)
        codes = [c.split('.')[0] for c in universes[day] if c.endswith('.XSHE')]
        labels = price_labels(bars, day, codes=codes)
        if any(labels[f'ret_{h}'].notna().sum() < 1000 for h in HORIZONS):
            raise ValueError('有效收益标签不足1000只：' + day)
        return save_day(a.output, day, labels, evidence)
    rows = []
    def progress(row):
        rows.append(row)
        print(json.dumps(dict(event='label_day', date=row['date'], completed=len(rows), total=len(days),
            valid=rows[-1]['valid_labels'], elapsed_seconds=time.monotonic() - started)), flush=True)
    # Source reads are independent and bounded; vendor requests below stay serial.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(existing_day, d) for d in days if d in sources]):
            progress(future.result())
    for day in days:
        if day in sources:
            continue
        previous = accepted_day(a.output, day)
        if previous:
            progress(previous)
            continue
        codes = [c for c in universes[day] if c.endswith('.XSHE')]
        full_source=[]
        def retain_source(batch, frame):
            from algobench.anchors.rqdata_fetch import _code_date_batch_key
            from algobench.signal_horizon import audit_minute_bars
            if batch!=codes:raise ValueError('完整分钟源要求单日股票池在一个有界批次中')
            audit,_=audit_minute_bars(frame,expected_codes=[c.split('.')[0] for c in codes],alignment='end')
            if not audit['passed_units'] or audit['off_grid_bars'] or audit['overfull_codes']:
                raise ValueError('完整分钟源价格单位或分钟键网格验收失败')
            item=source_manifest.run(dataset='minute_price',batch_key=_code_date_batch_key('minute_price',codes,day,day),
                path=a.minute_source_output/'stocks'/f'{day}.parquet',fetcher=lambda:frame,force=False,compression='zstd',strict_cache=True)
            if item.status=='failed' or item.duplicate_primary_keys or item.abnormal_values or item.date_min!=day or item.date_max!=day:
                raise ValueError('完整分钟源未通过日期、唯一键或数值检查')
            from cleanup_s3_retired_trials import client as native_client
            native=native_client('wenjie')
            object_key=Path(item.path).relative_to('/home/wenjie/hdd-store').as_posix()
            with native.request('GET','/wenjie/'+object_key) as response:native_raw=response.read(64*1024**2+1)
            if len(native_raw)>64*1024**2 or sha(native_raw)!=item.content_sha256:
                raise ValueError('完整分钟源原生回读SHA不符')
            write_json(a.minute_source_output/'checks'/f'{day}.json',dict(passed=True,native_verified=True,
                content_sha256=item.content_sha256,requested_codes=codes,audit=audit,code_revision=revision))
            full_source.append(dict(path=item.path,sha256=item.content_sha256,rows=item.rows,source='RQData',requested_codes=codes))
            if sum(Path(r.path).stat().st_size for r in source_manifest.records)>1.5*1024**3:
                raise ValueError('完整分钟暂存源超过1.5GiB')
        bars = fetch_marks(*api(), day, codes,source_sink=retain_source if source_manifest else None)
        path = a.output / 'fetched-marks' / f'{day}.parquet'
        path.parent.mkdir(exist_ok=True)
        _atomic_write_parquet(bars, path, compression='zstd')
        raw = path.read_bytes()
        evidence = full_source or [dict(path=str(path), sha256=sha(raw), bytes=len(raw), rows=len(bars),
            source='RQData', requested_clocks=['09:36', '09:46', '11:30', '15:00'])]
        labels = price_labels(bars, day, codes=[c.split('.')[0] for c in codes])
        if any(labels[f'ret_{h}'].notna().sum() < 1000 for h in HORIZONS):
            raise ValueError('有效收益标签不足1000只：' + day)
        progress(save_day(a.output, day, labels, evidence))
    rows.sort(key=lambda r: r['date'])
    write_json(a.output / 'labels.json', dict(schema='szse683-atlas-labels-v1',
        complete=days == all_days, contract=CONTRACT, dates=days, days=rows,
        code_revision=revision, network=budget.snapshot()))
    if source_manifest is not None:
        source_days=[]
        for item in source_manifest.records:
            check=json.loads((a.minute_source_output/'checks'/f'{item.date_min}.json').read_text())
            if not check['passed'] or not check['native_verified'] or check['content_sha256']!=item.content_sha256:
                raise ValueError('共用分钟源缺少逐日原生验收')
            source_days.append(dict(date=item.date_min,path=Path(item.path).relative_to(a.minute_source_output).as_posix(),
                sha256=item.content_sha256,requested_codes=check['requested_codes']))
        write_json(a.minute_source_output/'source-contract.json',dict(schema='rqdata-minute-source-v1',provider='RQData',
            frequency='1m',adjust_type='none',skip_suspended=True,fields=source_identity['fields'],
            rqdatac_version=source_identity['rqdatac_version'],revision=revision,days=source_days))
        write_json(a.minute_source_output/'manifest.json',dict(schema='szse683-atlas-minute-source-v1',
            complete=set(source_identity['dates'])<={r.date_min for r in source_manifest.records if r.status!='failed'},
            identity=source_identity,records=[__import__('dataclasses').asdict(r) for r in source_manifest.records],
            requests_sha256=sha((a.minute_source_output/'requests.jsonl').read_bytes()) if (a.minute_source_output/'requests.jsonl').exists() else None,
            batch_manifest_sha256=sha(source_manifest.path.read_bytes()) if source_manifest.path.exists() else None,
            network=budget.snapshot(),executed_code_revision=revision))


if __name__ == '__main__':
    main()
