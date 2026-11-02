"""683日因子观察评价的价格时点、来源绑定与收益标签。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / '因子/algobench/src'), str(ROOT / 'lv2_snapshot_workspace/src')]

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.anchors.rqdata_fetch import MINUTE_FIELDS, normalize_price_bars, _atomic_write_parquet
from algobench.signal_horizon import minute_frame

CLOCKS = ('09:36', '09:46', '11:30', '15:00')
PRICE_BATCH_NAMES = 4096
HORIZONS = {'10m': '09:46', 'lunch': '11:30', 'close': '15:00'}
CONTRACT = dict(schema='szse683-observational-returns-v1', timezone='Asia/Shanghai',
    minute_timestamp='interval_end', entry='09:36 VWAP',
    exits={'10m': '09:46 VWAP', 'lunch': '11:30 VWAP', 'close': '15:00 close'},
    adjust_type='none', missing_trade='missing_without_fallback',
    universe='factor_stock_days_left_join_valid_prices', execution_filters=False)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False), encoding='utf-8')


def price_labels(bars, day, *, codes=None):
    """保留明确股票池和缺失价格，不把成交缺失或非有限收益填零。"""
    if bars.empty:
        work = pd.DataFrame(columns=['code', 'timestamp', 'traded', 'vwap', 'close'])
    else:
        work = minute_frame(bars, alignment='end')
        if not work['timestamp'].dt.strftime('%Y-%m-%d').eq(day).all():
            raise ValueError('价格来源越过请求日期')
    universe = sorted(set(codes if codes is not None else work['code']))
    if not universe:
        raise ValueError('标签股票池为空')
    result = pd.DataFrame(index=pd.Index(universe, name='code'))
    result['date'] = day
    for clock, name in zip(CLOCKS, ('entry', *HORIZONS), strict=True):
        stamp = pd.Timestamp(f'{day} {clock}')
        if work.empty:
            result[f'price_{name}'] = np.nan
            continue
        selected = work.loc[work['timestamp'].eq(stamp)].set_index('code')
        price = selected['close'] if name == 'close' else selected['vwap']
        valid = selected['traded'].eq(True) & np.isfinite(price) & price.gt(0)
        result[f'price_{name}'] = price.where(valid).reindex(result.index)
    for horizon in HORIZONS:
        result[f'ret_{horizon}'] = result[f'price_{horizon}'] / result['price_entry'] - 1
        if np.isinf(result[f'ret_{horizon}']).any():
            raise ValueError('收益含有无穷值')
    return result.reset_index()[['date', 'code', 'price_entry',
        *[f'price_{h}' for h in HORIZONS], *[f'ret_{h}' for h in HORIZONS]]]


def minute_sources(roots, *, frozen_inventories=None):
    """以原有批次清单的内容SHA绑定来源，不从文件名猜测完成状态。"""
    by_path = {}
    inventories = []
    for root in map(Path, roots):
        path = root / 'batch_manifest.jsonl'
        raw = path.read_bytes()
        if frozen_inventories is not None:
            frozen, = [r for r in frozen_inventories if r['path'] == str(path)]
            raw = raw[:frozen['bytes']]
            if sha(raw) != frozen['sha256']:
                raise ValueError('冻结分钟清单的原始字节改变')
        inventories.append(dict(path=str(path), sha256=sha(raw), bytes=len(raw)))
        for line in raw.splitlines():
            row = json.loads(line)
            if row.get('dataset') == 'minute_price' and '/stocks/' in row.get('path', ''):
                by_path[row['path']] = row
    days = {}
    for path, row in by_path.items():
        if row['status'] not in ('fetched', 'cached', 'reused'):
            continue
        if '/XSHG/' in path or row['date_min'] != row['date_max']:
            continue
        if row.get('duplicate_primary_keys', 0) or row.get('abnormal_values', 0):
            raise ValueError('分钟来源没有通过原始键和值验收')
        days.setdefault(row['date_min'], []).append(dict(path=path,
            sha256=row['content_sha256'], rows=row['rows']))
    return days, inventories


def read_marks(records, day):
    pieces, evidence = [], []
    for record in records:
        raw = Path(record['path']).read_bytes()
        if sha(raw) != record['sha256']:
            raise ValueError('分钟来源内容SHA改变：' + record['path'])
        frame = pq.read_table(io.BytesIO(raw), columns=['rq_code', 'date', 'timestamp', *MINUTE_FIELDS]).to_pandas()
        if len(frame) != record['rows'] or not frame['date'].eq(day).all():
            raise ValueError('分钟来源日期或行数改变')
        stamps = pd.to_datetime(frame['timestamp'])
        pieces.append(frame.loc[stamps.dt.strftime('%H:%M').isin(CLOCKS)])
        evidence.append({**record, 'bytes': len(raw)})
    bars = pd.concat(pieces, ignore_index=True)
    if bars.duplicated(['rq_code', 'timestamp']).any():
        raise ValueError('重复分钟来源覆盖同一股票时点')
    return bars, evidence


def complete_minute_sources(sources, full_root, universes):
    """The full-history producer signs 256-name XSHE parts; partial days wait."""
    result = {}
    prefix = Path(full_root)/'stocks'/'XSHE'
    for day, records in sources.items():
        full = [r for r in records if prefix in Path(r['path']).parents]
        if full:
            expected = (sum(c.endswith('.XSHE') for c in universes[day])+255)//256
            parts = [Path(r['path']).parts[-2] for r in full]
            if len(full)!=len(records) or sorted(parts)!=[f'{i:03}' for i in range(expected)]:
                continue
        result[day]=records
    return result


def fetch_marks(client, requester, day, codes, *, source_sink=None):
    """单日串行读取，至多4096只；只保留四个已登记价格时点。"""
    pieces = []
    for start in range(0, len(codes), PRICE_BATCH_NAMES):
        batch = codes[start:start + PRICE_BATCH_NAMES]
        # The installed SDK applies time_slice after downloading the daily minbars.
        # Read each single-day batch once, then retain the four contractual marks.
        parameters = dict(order_book_ids=batch, start_date=day, end_date=day,
            frequency='1m', fields=list(MINUTE_FIELDS), adjust_type='none', skip_suspended=True)
        raw = requester.request('get_price', lambda: client.get_price(**parameters),
            parameters={**parameters,'codes':batch}, estimated_rows=len(batch)*240)
        frame = normalize_price_bars(raw, frequency='1m')
        if not frame.empty:
            if not frame['date'].eq(day).all() or not frame['rq_code'].isin(batch).all():
                raise ValueError('价格响应超出单日或股票范围')
            if source_sink is not None:
                source_sink(batch, frame)
            stamp = pd.to_datetime(frame['timestamp'])
            minutes = stamp.dt.hour*60 + stamp.dt.minute
            marks = [int(c[:2])*60 + int(c[3:]) for c in CLOCKS]
            pieces.append(frame.loc[minutes.isin(marks)])
    if not pieces:
        raise ValueError('四个时点均没有价格数据')
    return pd.concat(pieces, ignore_index=True)


def save_day(root, day, labels, sources):
    root = Path(root)
    path = root / 'labels' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_parquet(labels, path, compression='zstd')
    raw = path.read_bytes()
    receipt = dict(date=day, path=str(path), rows=len(labels), sha256=sha(raw), bytes=len(raw),
        valid_labels={h: int(np.isfinite(labels[f'ret_{h}']).sum()) for h in HORIZONS},
        sources=sources, contract_sha256=sha(json.dumps(CONTRACT, sort_keys=True).encode()))
    write_json(root / 'receipts' / f'{day}.json', receipt)
    return receipt


def accepted_day(root, day):
    path = Path(root) / 'receipts' / f'{day}.json'
    if not path.exists():
        return None
    row = json.loads(path.read_text(encoding='utf-8'))
    if row['date'] != day or sha(Path(row['path']).read_bytes()) != row['sha256']:
        raise ValueError('已签收标签内容改变')
    if row['contract_sha256'] != sha(json.dumps(CONTRACT, sort_keys=True).encode()):
        raise ValueError('已签收标签合同改变')
    return row
