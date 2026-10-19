"""对单日同股数值取平均秩Pearson，分离A、B、C及缺失变化。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.audits.server_inputs import ROOT, sha
from algobench.szse_replay import TEMPORAL_STATE_CONTRACT


def compare_column(original,current):
    a,b=np.asarray(original,float),np.asarray(current,float)
    fa,fb=np.isfinite(a),np.isfinite(b);both=fa&fb
    changed_missing=int(np.count_nonzero(fa!=fb))
    rho=None
    if both.sum()>=2:
        ra=pd.Series(a[both]).rank(method='average').to_numpy()
        rb=pd.Series(b[both]).rank(method='average').to_numpy()
        if np.ptp(ra)>0 and np.ptp(rb)>0:rho=float(np.corrcoef(ra,rb)[0,1])
    scale=float(np.median(np.abs(a[fa]))) if fa.any() else 1.
    if not scale:
        positive=np.abs(a[fa]);positive=positive[positive>0]
        scale=float(np.median(positive)) if len(positive) else 1.
    error=np.abs(b[both]-a[both])/np.maximum(np.abs(a[both]),scale)
    equal=bool(np.array_equal(a[fa],b[fb])) if np.array_equal(fa,fb) else False
    if changed_missing>len(a)*.01 or rho is not None and rho<.99:
        category='明显变化'
    elif not changed_missing and (rho is not None and rho>=.999 or equal):
        category='未变'
    elif rho is not None and rho>=.99:
        category='小变'
    else:
        category='样本不足或常数截面待判'
    return dict(original_finite=int(fa.sum()),current_finite=int(fb.sum()),
        finite_delta=int(fb.sum()-fa.sum()),newly_finite=int(np.count_nonzero(~fa&fb)),
        newly_missing=int(np.count_nonzero(fa&~fb)),missing_changed=changed_missing,
        paired=int(both.sum()),rho=rho,scale=scale,category=category,
        numeric_changed=int(np.count_nonzero(~np.isclose(a[both],b[both],rtol=1e-10,atol=1e-12))),
        relative_difference={str(q):float(np.quantile(error,q)) for q in (0,.5,.9,.95,.99,1)} if len(error) else {})


def load_records(receipt):
    output={}
    for item in receipt['parts']:
        if sha(item['path'])!=item['sha256']:raise ValueError('factor shard checksum differs')
        for record in read_receipt(Path(item['path']))['records']:
            if record['code'] in output:raise ValueError('duplicate factor stock identity')
            output[record['code']]=record
    return output


def comparison_rows(left,right,columns,frozen,static,gaps):
    """完整股票轴与输入完整口径分别排名，缺口股票保持显式可追踪。"""
    codes=sorted(right);rows=[]
    for coverage,selected in (('all_primary',codes),('qualified',[code for code in codes if code not in gaps])):
        values={'original':np.asarray([left[c]['values']['original'] for c in selected],float)}
        values.update({name:np.asarray([right[c]['values'][name] for c in selected],float) for name in ('A','AC','ACB','B')})
        for index,column in enumerate(columns):
            for name,old,new in (('A','original','A'),('C_after_A','A','AC'),
                                 ('B_after_AC','AC','ACB'),('B_original','original','B'),
                                 ('AC_total','original','AC'),('ACB_total','original','ACB')):
                result=compare_column(values[old][:,index],values[new][:,index])
                metadata=static.loc[column].to_dict() if column in static.index else {}
                result.update(column=column,comparison=name,coverage=coverage,coverage_stocks=len(selected),frozen=column in frozen,
                    direct_source=metadata.get('direct_source',''),upstream_source=metadata.get('upstream_source',''),
                    static_reason=metadata.get('reason',''),logical_factor=metadata.get('logical_factor',''))
                rows.append(result)
    return rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--impact',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    base,impact=read_receipt(a.baseline),read_receipt(a.impact)
    if impact.get('temporal_state_contract')!=TEMPORAL_STATE_CONTRACT:
        raise ValueError('factor comparison requires the current temporal-state contract')
    if not base['baseline_passed'] or base['scope']!='full' or impact['scope']!='full':
        raise ValueError('requires complete accepted baseline and impact')
    if base['columns']!=impact['columns'] or base['identity']['sources']!=impact['identity']['sources']:
        raise ValueError('factor scientific identity differs')
    left,right=load_records(base),load_records(impact)
    gaps={r['code'] for r in impact.get('reference_scope',{}).get('known_reference_gaps',[])}
    if set(right)!=set(left):raise ValueError('factor stock coverage differs')
    codes=sorted(right);columns=base['columns']
    static_path=ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv'
    static=pd.read_csv(static_path).set_index('column')
    rows=comparison_rows(left,right,columns,base['frozen_columns'],static,gaps)
    result=dict(schema='szse-replay-factor-comparison-v1',stocks=len(codes),columns=len(columns),
        reference_gap_stocks=sorted(gaps),qualified_stocks=len(codes)-len(gaps),
        baseline=dict(path=str(a.baseline),sha256=sha(a.baseline)),impact=dict(path=str(a.impact),sha256=sha(a.impact)),
        static_dependency_reference=dict(path=str(static_path),sha256=sha(static_path)),
        rank_contract='finite intersection; average rank then Pearson; constant rho remains null',
        magnitude_contract='abs(new-old)/max(abs(old),median(abs(full old))); positive median then 1 fallback',
        rows=rows,new_queries=0)
    save_receipt(a.output,result)
    table=pd.DataFrame([{k:v for k,v in r.items() if k!='relative_difference'}|
        {f'relative_q{q}':value for q,value in r['relative_difference'].items()} for r in rows])
    table.to_csv(a.output.with_suffix('').with_suffix('.csv'),index=False)
    groups=table.groupby(['coverage','comparison','category']).size().rename('columns').reset_index().to_dict('records')
    print(json.dumps(dict(stocks=len(codes),columns=len(columns),groups=groups)))


if __name__=='__main__':main()
