"""复用认证股票日值，计算可见口径的配对截面秩相关与缺失变化。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT, sha
from algobench.audits.visible_factors import read_receipt, save_receipt, reference_values
from algobench.audits.comparison import error_summary
from summarize_visible_g1_acceptance import write_csv

DAY = '2026-06-30'
EVIDENCE = ROOT/'reports/2026-10/2026-10-17-sse-g1-overnight-evidence'
G0 = ROOT/'reports/2026-10/2026-10-16-sse-visible-factor-evidence/G0-difference.json.gz'


def paired_rank_summary(original, visible):
    """在有限交集上重新取平均秩；常数向量的相关系数没有定义。"""
    a, b = np.asarray(original, float), np.asarray(visible, float)
    if a.ndim != 1 or a.shape != b.shape:
        raise ValueError('配对输入必须是等长一维数组')
    paired = np.isfinite(a) & np.isfinite(b)
    x, y = a[paired], b[paired]
    n = len(x)
    constant = bool(n and (np.all(x == x[0]) or np.all(y == y[0])))
    rho = None
    if n >= 2 and not constant:
        ranks = pd.DataFrame({'original':x, 'visible':y}).rank(method='average')
        rho = float(np.clip(ranks.original.corr(ranks.visible), -1., 1.))
    return dict(rho=rho, paired_stocks=n, constant_cross_section=constant,
        both_zero_fraction=float(np.mean((x == 0) & (y == 0))) if n else None,
        equal_value_fraction=float(np.mean(x == y)) if n else None,
        original_finite=int(np.isfinite(a).sum()), visible_finite=int(np.isfinite(b).sum()))


def rank_band(rho, paired_stocks, constant=False):
    if paired_stocks < 100:
        return '样本不足'
    if rho is None or not np.isfinite(rho) or constant:
        return '常数截面'
    for threshold, label in ((.99,'ρ≥0.99'),(.95,'0.95≤ρ<0.99'),(.90,'0.90≤ρ<0.95'),(.70,'0.70≤ρ<0.90')):
        if rho >= threshold:
            return label
    return 'ρ<0.70'


def checked_frame(records, columns, codes):
    frame = pd.DataFrame(records, columns=['code',*columns]).set_index('code')
    if frame.index.has_duplicates or not frame.index.is_unique or set(frame.index) != set(codes):
        raise ValueError('保存值的股票集合或唯一性与认证范围不同')
    return frame.loc[list(codes), list(columns)].astype(float)


def load_values():
    delivery = read_receipt(EVIDENCE/'delivery-summary.json.gz')
    g0 = read_receipt(G0)
    identity = delivery['v2_identity']
    if delivery['status'] != 'passed' or delivery['date'] != DAY or g0['status'] != 'passed' or g0['date'] != DAY:
        raise ValueError('已保存值尚未通过验收或日期不同')
    if g0['sources'] != identity['sources'] or g0['parameters']['sha256'] != identity['parameters_sha256']:
        raise ValueError('G0与G1输入或冻结参数不同')
    codes, columns = identity['codes'], identity['columns']
    records, parts = [], []
    for item in delivery['panels']:
        if item['kind'] != 'factor-panel':
            continue
        path = EVIDENCE/item['path']
        if sha(path) != item['sha256']:
            raise ValueError('G1分片SHA不同：'+str(path))
        part = read_receipt(path)
        if part['columns'] != columns or len(part['records']) != item['stock_days']:
            raise ValueError('G1分片列或行数不同')
        records.extend(part['records'])
        parts.append(dict(path=str(path),sha256=item['sha256']))
    first = checked_frame(records, columns, codes)
    second = checked_frame([[r['code'],*r['values']] for r in g0['records']],g0['columns'],codes)
    if len(columns) != 270 or len(second.columns) != 80 or set(first) & set(second):
        raise ValueError('G0/G1列清单不同')
    reference, sources = reference_values(tuple(first.columns)+tuple(second.columns))
    if not set(codes).issubset(reference.index) or reference.index.has_duplicates:
        raise ValueError('冻结面板股票不匹配')
    if sources != delivery['reference_sources'] or sources != g0['reference_sources']:
        raise ValueError('冻结面板引用不同')
    for item in sources:
        path = Path(item['path'])
        # 有日期字段时核对内容；其余方向分片的日期由认证路径与SHA约束。
        import pyarrow.parquet as pq
        if 'date' in pq.read_schema(path).names:
            dates = pd.to_datetime(pd.read_parquet(path,columns=['date']).date).dt.strftime('%Y-%m-%d')
            if set(dates.dropna()) != {DAY}:
                raise ValueError('冻结面板日期不匹配')
    return pd.concat([first,second],axis=1), reference, dict(date=DAY,codes=codes,
        g1_shards=parts,g0=dict(path=str(G0),sha256=sha(G0)),reference_sources=sources,
        delivery_sha256=sha(EVIDENCE/'delivery-summary.json.gz'),source_identity=identity)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--corrections',type=Path)
    p.add_argument('--suffix',default='')
    args=p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('只允许wenjie运行')
    started,cpu=time.perf_counter(),time.process_time()
    values,reference,identity=load_values()
    codes=list(values.index)
    if args.corrections:
        correction=read_receipt(args.corrections)
        if correction['status']!='passed' or correction['date']!=DAY or correction['codes']!=codes:
            raise ValueError('窗口修复结果的身份或股票范围不同')
        repaired=checked_frame(correction['records'],correction['columns'],codes)
        values.loc[:,repaired.columns]=repaired
        identity['window_corrections']=dict(path=str(args.corrections),sha256=sha(args.corrections),
            code_revision=correction['code_revision'])
    v4=pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv',keep_default_na=False)
    metadata=v4.set_index('column')
    sample=read_receipt(ROOT/'reports/2026-10/2026-10-16-sse-visible-factor-evidence/G0-sample.json.gz')
    sample_codes={r['code'] for r in sample['records']}
    activity=pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str}).set_index('code').N
    rows,selection=[],[]
    for column in values:
        a=reference.loc[codes,column].to_numpy(float)
        b=values[column].to_numpy(float)
        rank=paired_rank_summary(a,b)
        error=error_summary(a,b,scale_reference=reference[column])
        position=error.pop('maximum_position')
        meta=metadata.loc[column]
        row=dict(date=DAY,column=column,P_group=meta.P_group,family=meta.family,
            logical_factor=meta.logical_factor,direction=meta.direction,**rank,
            rank_band=rank_band(rank['rho'],rank['paired_stocks'],rank['constant_cross_section']),
            affected_fraction=1-error['equal_fraction'],maximum_code=codes[position] if position is not None else None,**error)
        rows.append(row)
        for change,mask in (('missing_to_finite',~np.isfinite(a)&np.isfinite(b)),('finite_to_missing',np.isfinite(a)&~np.isfinite(b))):
            changed=[c for c,yes in zip(codes,mask) if yes]
            if not changed:
                continue
            available=sorted(set(changed)&sample_codes,key=lambda c:(int(activity[c]),c))
            selected=available[:3]
            selection.append(dict(column=column,logical_factor=meta.logical_factor,direction=meta.direction,
                change=change,total=len(changed),sample_changed=len(available),codes=selected,
                outside_sample_examples=[] if selected else sorted(changed,key=lambda c:(int(activity[c]),c))[:2]))
    args.output.mkdir(parents=True,exist_ok=True)
    write_csv(args.output/f'rank-correlations{args.suffix}.csv',rows)
    grouped=[]
    for dimensions in (('P_group','family'),('P_group','logical_factor')):
        frame=pd.DataFrame(rows)
        for key,group in frame.groupby(list(dimensions),sort=True):
            grouped.append(dict(grouping='+'.join(dimensions),**dict(zip(dimensions,key)),columns=len(group),
                finite_rho_columns=int(group.rho.notna().sum()),minimum_rho=group.rho.min() if group.rho.notna().any() else None,
                median_rho=group.rho.median() if group.rho.notna().any() else None,
                **dict(Counter(group.rank_band))))
    write_csv(args.output/f'rank-groups{args.suffix}.csv',grouped)
    save_receipt(args.output/f'missingness-selection{args.suffix}.json.gz',dict(date=DAY,selection=selection,
        codes=sorted({c for row in selection for c in row['codes']}),sample_codes=sorted(sample_codes)))
    result=dict(status='passed',date=DAY,column_count=len(rows),stock_days=len(codes),identity=identity,
        by_group={g:dict(Counter(r['rank_band'] for r in rows if r['P_group']==g)) for g in ('G0','G1')},
        missing_to_finite=sum(r['original_missing_to_finite'] for r in rows),finite_to_missing=sum(r['finite_to_missing'] for r in rows),
        wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),new_queries=0,persisted_detail_rows=0)
    save_receipt(args.output/f'ranks-summary{args.suffix}.json.gz',result)
    print(json.dumps({k:result[k] for k in ('status','column_count','stock_days','by_group','missing_to_finite','finite_to_missing','wall_seconds')},ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
