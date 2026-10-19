"""汇总单日快照诊断证据，原始快照及订单身份只保留在公司服务器。"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from cleanup_calibration_storage import checked_stat, digest, no_references, verify_row

RUN = Path('/home/wenjie/hdd-store/outputs/sirui/szse-chinext-snapshot-diagnosis-20261017')
HOT = Path('/tmp/wenjie-szse-chinext-diagnosis-20261017')


def read(path):
    path = Path(path)
    return json.loads(gzip.decompress(path.read_bytes()) if path.suffix=='.gz' else path.read_text())


def csv(root,name,rows, *, float_format=None):
    pd.DataFrame(rows).to_csv(root/(name+'.csv.gz'),index=False,
        compression=dict(method='gzip',mtime=0),float_format=float_format)


def quantiles(histogram):
    if not histogram:
        return dict(count=0)
    values = np.repeat([float(k) for k in histogram],list(histogram.values()))
    return dict(count=len(values),**{f'q{int(q*100)}':float(np.quantile(values,q)) for q in (0,.1,.5,.9,.99,1)})


def export():
    public = RUN/'public-evidence'
    public.mkdir(exist_ok=True)
    full, interval, offset = [read(RUN/name/'summary.json') for name in ('full','interval','offset')]
    if any(r['gate']!='passed' for r in (full,interval,offset)):
        raise ValueError('诊断阶段未通过来源复现门')
    base_records = read(RUN/'full/stock-records.json.gz')
    probe_records = {r['code']:r for r in read(RUN/'interval/stock-records.json.gz')}
    offset_records = read(RUN/'offset/stock-records.json.gz')
    rates, lags, differences, first, attribution, publication, feasible, fitted = [], [], [], [], [], [], [], []
    for board, result in full['summary'].items():
        counts = result['counts']
        for variant in ('original','AC'):
            for subset in ('all','quiet'):
                for method in ('timestamp','volume'):
                    prefix = '_'.join((variant,subset,method))
                    n, equal = counts.get(prefix+'_compared',0),counts.get(prefix+'_equal',0)
                    rates.append(dict(board=board,variant=variant,subset=subset,method=method,compared=n,equal=equal,rate=equal/n if n else None))
            subset_records = [r for r in base_records if r['board']==board]
            eligible = sum(r['counts'].get(variant+'_quiet_volume_compared',0) for r in subset_records)
            equal = sum(probe_records[r['code']]['counts'].get(variant+'_quiet_feasible_equal',0)
                if r['code'] in probe_records else r['counts'].get(variant+'_quiet_volume_equal',0) for r in subset_records)
            feasible.append(dict(board=board,variant=variant,eligible=eligible,equal=equal,rate=equal/eligible if eligible else None))
        for key,histogram in result['distributions'].items():
            if key.endswith(('_lag_ms','_interval_events','_delta_qty')):
                lags.append(dict(board=board,metric=key,**quantiles(histogram)))
            if '_U_published_minus_own_ticks' in key or '_M_published_price_tick' in key:
                for value,count in histogram.items():
                    publication.append(dict(board=board,metric=key,value=value,count=count))
        for key,count in result['distributions'].get('level_differences',{}).items():
            variant,side,kind,sign,distance = key.split('|')
            differences.append(dict(board=board,variant=variant,side=side,kind=kind,delta_sign=int(sign),distance_ticks=float(distance),count=count))
        for key,count in result['first_differences'].items():
            variant,side,rank,kind = key.split('|')
            first.append(dict(board=board,variant=variant,side=side,first_rank=int(rank),kind=kind,count=count))
        for key,count in result['attribution'].items():
            variant,kind,order_type,session,traded_now,traded_by_cutoff,nonzero = key.split('|')
            attribution.append(dict(board=board,variant=variant,kind=kind,order_type=order_type,
                entry_session=session,traded_at_snapshot=int(traded_now),traded_by_cutoff=int(traded_by_cutoff),
                published_price_nonzero=int(nonzero),order_snapshot_exposures=count))
    for board,result in interval['summary'].items():
        for variant in ('original','AC'):
            histogram = result['distributions'].get(variant+'_feasible_nearest_hold_lag_ms',{})
            for subset,values in [('all',histogram),('nonzero',{k:v for k,v in histogram.items() if float(k)!=0})]:
                lags.append(dict(board=board,metric=variant+'_feasible_nearest_hold_lag_ms_'+subset,**quantiles(values)))
    for row in offset_records:
        fitted.append(dict(code=row['code'],board=row['board'],**row['offset_fit'],
            **{k:v for k,v in row['counts'].items() if 'offset' in k}))
    csv(public,'alignment-rates',rates)
    csv(public,'alignment-lag-distributions',lags)
    csv(public,'level-differences',differences)
    csv(public,'first-differences',first)
    csv(public,'order-attribution',attribution)
    csv(public,'published-price-distributions',publication)
    csv(public,'feasible-interval-rates',feasible)
    csv(public,'offset-fits',fitted)
    frame = pd.read_parquet(HOT/'snapshots.parquet')
    times = pd.to_datetime(frame.source_event_time)
    nulls = {column:int(frame[column].isna().sum()+frame[column].astype(str).isin(('NULL','\\N','None','nan')).sum()) for column in frame}
    write(public/'snapshot-field-audit.json',dict(rows=len(frame),stocks=frame.code.nunique(),
        unique_timestamps=times.nunique(),all_milliseconds_zero=bool(times.dt.microsecond.eq(0).all()),
        all_on_three_second_grid=bool(times.dt.second.mod(3).eq(0).all()),semantic_null_counts=nulls,
        actual_daily_limit_fields='schema_has_no_upper_or_lower_limit_columns_and_raw_json_is_null',
        published_market_price_vs_actual_daily_limits='unavailable_no_authorized_snapshot_limit_field'))
    cases = read(RUN/'cases-r02/stock-records.json.gz')
    case_summary = []
    for row in cases:
        terminal = [r for r in row['unpublished_orders'] if r['variant']=='AC' and r['terminal_incomplete']]
        case_summary.append(dict(code=row['code'],unknown_trade_references=row['unknown_trade_references'],
            quiet_snapshots=row['counts'].get('quiet_snapshots',0),
            volume_alignment_matches=row['counts'].get('quiet_alignment_matched',0),
            feasible_ac_exceptions=[{k:v for k,v in r.items() if k not in ('interval_low','interval_high','timestamp_position','volume_position')}
                for r in row['feasible_exceptions'] if r['variant']=='AC'],
            terminal_unpublished=[{k:r[k] for k in ('ord_type','side','remaining','initial_qty','initial_fill','terminal_incomplete')} for r in terminal]))
    write(public/'boundary-cases.json',case_summary)
    resources = {}
    for name in ('fetch','pilot','full','interval','cases','offset','cases-r02','native-tests'):
        pointer = RUN/(name+'.guard.json')
        if not pointer.exists():
            continue
        manifest = read(Path(pointer.read_text().strip()))
        resources[name] = {k:manifest.get(k) for k in ('git_revision','exit_code','guard_error','killed_by_guard',
            'memory_max','cpu_quota','resource_usage','business_command_timing','trading_window')}
    write(public/'resources.json',resources)
    for name in ('full','interval','offset','pilot'):
        shutil.copyfile(RUN/name/'summary.json',public/(name+'-summary.json'))
    shutil.copyfile(HOT/'snapshot-receipt.json',public/'snapshot-receipt.json')
    for file in ('full/stock-records.json.gz','interval/stock-records.json.gz','offset/stock-records.json.gz'):
        shutil.copyfile(RUN/file,public/(file.split('/')[0]+'-stock-records.json.gz'))
    total = sum(p.stat().st_size for p in public.iterdir() if p.is_file())
    if total>32*(1<<20):
        raise ValueError('公开聚合证据超过 32MiB 预算')
    for path in public.iterdir():
        if path.suffix=='.gz':
            gzip.decompress(path.read_bytes())
        elif path.suffix=='.json':
            read(path)
    inventory = [dict(path=str(p),bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(public.iterdir()) if p.is_file() and p.name!='inventory.json']
    write(public/'inventory.json',dict(files=inventory,bytes=sum(r['bytes'] for r in inventory),
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()))
    print(json.dumps(dict(public_files=len(inventory),bytes=total)),flush=True)


def retire():
    public = RUN/'public-evidence'
    inventory = read(public/'inventory.json')
    for row in inventory['files']:
        if sha(row['path'])!=row['sha256']:
            raise ValueError('保留证据回读哈希不符')
    if HOT.is_symlink() or HOT.resolve()!=HOT or HOT.stat().st_uid!=os.getuid():
        raise ValueError('暂存目录身份不符')
    names = {'snapshots.parquet','snapshot-receipt.json','query-started.json'}
    if {p.name for p in HOT.iterdir()}!=names:
        raise ValueError('暂存目录含未登记材料')
    no_references([HOT],login_user='wenjie')
    rows = [dict(path=str(HOT/name),root=str(HOT),**checked_stat(HOT/name,HOT),sha256=digest(HOT/name)) for name in sorted(names)]
    snapshot = next(r for r in rows if Path(r['path']).name=='snapshots.parquet')
    if snapshot['sha256']!=read(public/'snapshot-receipt.json')['sha256']:
        raise ValueError('快照身份与来源凭证不同')
    proof = dict(schema='szse-snapshot-diagnosis-retirement-v1',status='validated_pending_deletion',
        filesystem='tmpfs',targets=rows,retained_inventory_sha256=sha(public/'inventory.json'),
        removed_logical_bytes=sum(r['bytes'] for r in rows),removed_allocated_bytes=sum(r['allocated_bytes'] for r in rows),
        expired_capability='原始快照字节及本次直接重试；聚合、差异明细、三表唯一缓存和来源身份保留',
        bucket_physical_release='未测量；tmpfs 删除不释放 ext4 或 S3 配额')
    write(RUN/'snapshot-retirement.json',proof)
    if read(RUN/'snapshot-retirement.json')!=proof:
        raise ValueError('到期凭证回读不符')
    for row in rows:
        verify_row(row)
        Path(row['path']).unlink()
        if Path(row['path']).exists():
            raise ValueError('暂存文件删除后仍存在')
    HOT.rmdir()
    if HOT.exists() or any(sha(r['path'])!=r['sha256'] for r in inventory['files']):
        raise ValueError('删除后保留证据验收失败')
    proof['status']='retired'
    proof['directory_absent']=True
    write(RUN/'snapshot-retirement.json',proof)
    print(json.dumps(dict(status='retired',bytes=proof['removed_logical_bytes'])),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--retire-snapshots',action='store_true')
    args=parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('只允许 wenjie 本任务')
    retire() if args.retire_snapshots else export()


if __name__=='__main__':
    main()
