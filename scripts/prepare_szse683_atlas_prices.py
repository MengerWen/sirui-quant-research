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
    def api():
        nonlocal client, requester
        if client is None:
            client = load_paced_client(budget)
            requester = RQDataRequests(a.output, client=client, revision=revision,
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
        bars = fetch_marks(*api(), day, codes)
        path = a.output / 'fetched-marks' / f'{day}.parquet'
        path.parent.mkdir(exist_ok=True)
        _atomic_write_parquet(bars, path, compression='zstd')
        raw = path.read_bytes()
        evidence = [dict(path=str(path), sha256=sha(raw), bytes=len(raw), rows=len(bars),
            source='RQData', requested_clocks=['09:36', '09:46', '11:30', '15:00'])]
        labels = price_labels(bars, day, codes=[c.split('.')[0] for c in codes])
        if any(labels[f'ret_{h}'].notna().sum() < 1000 for h in HORIZONS):
            raise ValueError('有效收益标签不足1000只：' + day)
        progress(save_day(a.output, day, labels, evidence))
    rows.sort(key=lambda r: r['date'])
    write_json(a.output / 'labels.json', dict(schema='szse683-atlas-labels-v1',
        complete=days == all_days, contract=CONTRACT, dates=days, days=rows,
        code_revision=revision, network=budget.snapshot()))


if __name__ == '__main__':
    main()
