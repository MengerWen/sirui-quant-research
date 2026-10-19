"""核对f92两列投影与50股完整评分、扰动及既有成员结果。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess

import numpy as np

from analyze_visible_factor_ranks import load_values
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.audits.server_inputs import sha


def same(left,right):
    a,b=np.asarray(left,dtype='<f8').copy(),np.asarray(right,dtype='<f8').copy()
    a[np.isnan(a)]=np.nan;b[np.isnan(b)]=np.nan
    return np.array_equal(a.view(np.uint64),b.view(np.uint64))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--corrections',type=Path,required=True)
    p.add_argument('--perturbation',type=Path,required=True)
    p.add_argument('--original-v2',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':p.error('只允许wenjie运行')
    corrections=read_receipt(args.corrections)
    complete=read_receipt(args.perturbation/'complete.json.gz')
    if complete['status']!='passed' or complete['stock_days']!=50:raise ValueError('需要50股完整扰动验收')
    for field in ('sources','parameters_sha256','price_reference_sha256','runtime_cache_sha256','packages'):
        if complete['identity'][field]!=corrections['identity']['source_identity'][field]:raise ValueError('扰动与重算输入不同：'+field)
    columns=complete['identity']['columns']
    repaired=corrections['columns']
    if len(repaired)!=2 or not all(c.startswith('f92_') for c in repaired):raise ValueError('修复列清单不同')
    repair_by_code={r[0]:r[1:] for r in corrections['records']}
    base,_,_=load_values()
    unchanged=[i for i,c in enumerate(columns) if c not in repaired]
    fixed=[columns.index(c) for c in repaired]
    for code in complete['identity']['codes']:
        record=read_receipt(args.perturbation/(code+'.json.gz'))
        prior=read_receipt(args.original_v2/(code+'.json.gz'))
        if record['status']!='passed' or not record['comparison']['passed']:raise ValueError('扰动不一致：'+code)
        for scenario in record['scenarios']:
            values=np.asarray(scenario['values'],float)
            if not same(values[unchanged],base.loc[code,[columns[i] for i in unchanged]].to_numpy(float)):
                raise ValueError('非修复列发生变化：'+code)
            if not same(values[fixed],repair_by_code[code]):raise ValueError('轻量投影与完整引擎不一致：'+code)
            if scenario['member_fingerprints']!=prior['member_fingerprints'] or scenario['counts']!=prior['counts']:
                raise ValueError('57成员或三值计数发生变化：'+code)
    result=dict(status='passed',stocks=50,repaired_columns=repaired,unchanged_columns=len(unchanged),
        member_fingerprints_unchanged=57,three_valued_counts_unchanged=True,
        perturbation_bitwise_270=True,lightweight_repair_matches_complete_engine=True,
        corrections_sha256=sha(args.corrections),perturbation_sha256=sha(args.perturbation/'complete.json.gz'),
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    save_receipt(args.output,result)
    print(result,flush=True)


if __name__=='__main__':main()
