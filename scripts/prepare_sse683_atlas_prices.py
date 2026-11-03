"""只读已封存分钟来源，生成沪市观察收益标签。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import time

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from atlas_market import SSE_CONTRACT
from szse683_atlas_prices import (CLOCKS, HORIZONS, sha, write_json,
                                 price_labels, _atomic_write_parquet)

INDEX_SHA = '3e5049016e780900f7b8650439a0835e2470126cc5fff96771640848639cf073'
MANIFEST_SHA = '213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed'


def sealed_reader(objects, mount=Path('/home/wenjie/hdd-store')):
    def read(path, expected=None):
        key = Path(path).relative_to(mount).as_posix()
        with objects.request('GET', '/wenjie/' + key) as response:
            raw = response.read(64 * 1024**2 + 1)
        if len(raw) > 64 * 1024**2 or expected and sha(raw) != expected:
            raise ValueError('封存文件的SHA或大小不符：' + key)
        return raw
    return read


def safe_member(root, name):
    part = PurePosixPath(name)
    if part.is_absolute() or '..' in part.parts or '\\' in name:
        raise ValueError('分钟来源路径越界')
    return root.joinpath(*part.parts)


def coverage_sources(frame, day, run_roots, manifests):
    selected = frame.loc[frame.rq_code.str.endswith('.XSHG')].copy()
    if (selected.empty or not selected.date.eq(day).all()
            or selected.rq_code.duplicated().any()
            or not selected.status.isin(['prior', 'returned', 'missing']).all()):
        raise ValueError('沪市逐日覆盖键或状态异常')
    records = {}
    for row in selected.itertuples():
        if row.status == 'missing':
            continue
        if row.run_id not in run_roots or not isinstance(row.path, str):
            raise ValueError('分钟覆盖来源未封存')
        path = safe_member(run_roots[row.run_id], row.path)
        item = manifests[row.run_id].get(row.path)
        if item is None or len(item.get('sha256', '')) != 64:
            raise ValueError('覆盖路径未进入封存清单')
        records[str(path)] = dict(path=str(path), sha256=item['sha256'])
    return selected, list(records.values())


def labels_for_coverage(coverage, bars, day):
    expected = coverage.rq_code.tolist()
    codes = [c.split('.')[0] for c in expected]
    present = set(bars.rq_code.unique()) if len(bars) else set()
    signed_present = set(coverage.loc[coverage.status.ne('missing'), 'rq_code'])
    if present != signed_present:
        raise ValueError('覆盖索引与分钟载荷实际股票集合不一致')
    stamps = pd.to_datetime(bars.timestamp) if len(bars) else pd.Series([], dtype='datetime64[ns]')
    marks = bars.loc[stamps.dt.strftime('%H:%M').isin(CLOCKS)] if len(bars) else bars
    result = price_labels(marks, day, codes=codes)
    result['has_minutes'] = result.code.isin({c.split('.')[0] for c in present})
    return result


def label_counts(labels):
    present = labels.has_minutes
    return dict(missing_minute_codes=labels.loc[~present, 'code'].tolist(),
                invalid_marks_with_minutes={h: int((present & labels[f'ret_{h}'].isna()).sum())
                                            for h in HORIZONS})


def factor_price_coverage(keys, labels, suspended_codes):
    """两类缺失按因子键分别计数，未进入来源股票池的键归入其他缺失。"""
    joined = keys[['date', 'code']].merge(labels, on=['date', 'code'], how='left', validate='one_to_one')
    present = joined.has_minutes.eq(True)
    missing = set(joined.loc[~present, 'code'])
    suspended = missing.intersection(suspended_codes)
    other = missing.difference(suspended)
    return dict(stock_days=len(joined), missing_minutes_suspended=sorted(suspended),
                missing_minutes_other=sorted(other),
                invalid_marks_with_minutes={h: int((present & joined[f'ret_{h}'].isna()).sum())
                                            for h in HORIZONS})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--full-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(1, 2), default=2)
    parser.add_argument('--day', action='append')
    args = parser.parse_args()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    from cleanup_s3_retired_trials import client
    objects = client('wenjie')
    mount = Path('/home/wenjie/hdd-store')

    read = sealed_reader(objects, mount)

    index_raw = read(args.full_root / 'coverage_index.json', INDEX_SHA)
    index = json.loads(index_raw)
    full_raw = read(args.full_root / 'manifest.json', MANIFEST_SHA)
    full = json.loads(full_raw)
    if not full['complete'] or len(index['files']) != 683:
        raise ValueError('分钟来源未完成683日封存')
    prior = index['prior_identity']
    prior_root = Path(prior['path'])
    if not prior_root.is_relative_to(mount / 'outputs/sirui/published/rqdata-1m'):
        raise ValueError('旧分钟来源越出封存根')
    prior_raw = read(prior_root / 'manifest.json', prior['manifest_sha256'])
    prior_doc = json.loads(prior_raw)
    run_roots = {full['run_id']: args.full_root, prior['run_id']: prior_root}
    manifests = {run: {r['path']: r for r in doc['files']}
                 for run, doc in [(full['run_id'], full), (prior['run_id'], prior_doc)]}
    dates = sorted(Path(r['path']).stem for r in index['files'])
    if len(set(dates)) != 683:
        raise ValueError('分钟日历重复')
    days = args.day or dates
    if days != sorted(set(days)) or not set(days) <= set(dates):
        raise ValueError('价格日期越界或重复')
    identity = dict(schema='sse683-atlas-price-source-v1', contract=SSE_CONTRACT,
                    coverage_index_sha256=sha(index_raw), manifest_sha256=sha(full_raw),
                    prior_manifest_sha256=sha(prior_raw), dates=dates)
    binding = args.output / 'identity.json'
    if binding.exists() and json.loads(binding.read_bytes()) != identity:
        raise ValueError('沪市价格来源或合同改变')
    write_json(binding, identity)
    coverage_index = {Path(r['path']).stem: r for r in index['files']}
    contract_sha = sha(json.dumps(SSE_CONTRACT, sort_keys=True).encode())
    started = time.monotonic()

    def build(day):
        receipt = args.output / 'receipts' / f'{day}.json'
        path = args.output / 'labels' / f'{day}.parquet'
        if receipt.exists():
            row = json.loads(receipt.read_bytes())
            if (row['date'] != day or row['contract_sha256'] != contract_sha
                    or row['source_identity_sha256'] != sha(json.dumps(identity, sort_keys=True).encode())
                    or sha(path.read_bytes()) != row['sha256']):
                raise ValueError('已签收沪市标签身份改变')
            return row
        ref = coverage_index[day]
        coverage = pq.read_table(io.BytesIO(read(safe_member(args.full_root, ref['path']), ref['sha256']))).to_pandas()
        if len(coverage) != ref['rows']:
            raise ValueError('覆盖文件行数不一致')
        selected, sources = coverage_sources(coverage, day, run_roots, manifests)
        pieces = []
        pool = set(selected.rq_code)
        for source in sources:
            frame = pq.read_table(io.BytesIO(read(Path(source['path']), source['sha256']))).to_pandas()
            frame = frame.loc[frame.rq_code.isin(pool)]
            if not frame.date.eq(day).all() or frame.duplicated(['rq_code', 'timestamp']).any():
                raise ValueError('分钟来源日期或键异常')
            pieces.append(frame)
        bars = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame(columns=['rq_code', 'timestamp'])
        if bars.duplicated(['rq_code', 'timestamp']).any():
            raise ValueError('分钟来源重叠')
        labels = labels_for_coverage(selected, bars, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_parquet(labels, path, compression='zstd')
        raw = path.read_bytes()
        row = dict(date=day, path=str(path), rows=len(labels), sha256=sha(raw), bytes=len(raw),
                   sources=sources, contract_sha256=contract_sha,
                   source_identity_sha256=sha(json.dumps(identity, sort_keys=True).encode()),
                   valid_labels={h: int(labels[f'ret_{h}'].notna().sum()) for h in HORIZONS},
                   coverage=label_counts(labels))
        write_json(receipt, row)
        return row

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(build, day) for day in days]):
            row = future.result()
            rows.append(row)
            print(json.dumps(dict(event='sse_label_day', date=row['date'], completed=len(rows),
                                  total=len(days), elapsed_seconds=time.monotonic()-started)), flush=True)
    rows.sort(key=lambda r: r['date'])
    if sum(r['bytes'] for r in rows) > 150*1024**2:
        raise ValueError('沪市标签超过150MiB包络')
    manifest = dict(schema='sse683-atlas-labels-v1',
        complete=days == dates, contract=SSE_CONTRACT, dates=days, days=rows,
        code_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        network=dict(vendor_requests=0, database_queries=0), elapsed_seconds=time.monotonic()-started)
    encoded = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    retained_bytes = sum(r['bytes'] + len(encoded(r)) for r in rows) + len(encoded(identity)) + len(encoded(manifest))
    if retained_bytes > 150*1024**2:
        raise ValueError('沪市标签与控制文件合计超过150MiB包络')
    write_json(args.output / 'labels.json', manifest)


if __name__ == '__main__':
    main()
