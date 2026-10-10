"""Audit XSHG reference, retained quotes, RQ receipts and XSHE invariance."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.anchors.sse_reference import load_reference,sha256,ORDINARY_CODE
from algobench.sse_quote_tick import build_validation

CASES={
    '688692':('2024-06-11','2024-06-12'),
    '688721':('2024-08-05','2024-08-06'),
    '600647':('2024-06-04','2024-06-05','2024-06-26','2024-06-27','2024-07-02','2024-07-03'),
    '600190':('2024-05-31','2024-06-03','2024-06-04','2025-06-30','2025-07-24','2025-07-25'),
    '600696':('2026-06-01','2026-06-26','2026-06-29'),
    '689009':('2024-01-02','2026-06-30')}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference-root',type=Path,required=True);p.add_argument('--quote-root',type=Path,required=True)
    p.add_argument('--rq-receipt',type=Path,required=True);p.add_argument('--st-probe',type=Path)
    p.add_argument('--xshe-baseline',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--accept',action='store_true');a=p.parse_args()
    start=time.perf_counter();root=a.reference_root;path=root/'manifest.json'
    manifest=json.loads(path.read_text());dates=manifest['dates'];failures=[]
    if a.accept and manifest['status']=='accepted':raise ValueError('reference already accepted')
    if (a.output/'audit.json').exists():raise ValueError('audit output already exists')
    frames=[];source_files=[]
    for month,item in manifest['months'].items():
        for f in item['files']:
            if sha256(root/f['path'])!=f['sha256']:raise ValueError('reference source/checkpoint hash differs')
            source_files.append(dict(dataset=f['dataset'],path=f['path'],sha256=f['sha256'],rows=f['rows']))
        frames.append(load_reference(root,item['dates'],require_accepted=False))
    universe=pd.concat(frames,ignore_index=True).sort_values(['date','code'],kind='stable')
    counts=universe.groupby('date').size()
    if list(counts.index)!=dates or not counts.gt(0).all():failures.append('daily_coverage')
    if not universe.code.str.fullmatch(ORDINARY_CODE).all():failures.append('ordinary_code_scope')
    if universe.is_st.isna().any() or universe.is_suspended.isna().any():failures.append('unknown_tradability_status')
    rq=json.loads(a.rq_receipt.read_text())
    if rq['calendar_missing'] or rq['calendar_extra'] or any(x['reference_only'] or x['rq_only'] for x in rq['comparisons']):
        failures.append('rq_calendar_or_membership')
    quotes=[]
    for source in sorted((a.quote_root/'XSHG').glob('*/quote-reference.json')):
        document=json.loads(source.read_text());v=document['quote_tick_daily_validation'];q=v['source_evidence']['l2_measurement']
        missing=q['members_without_l2'];extras=q['l2_without_member']
        unresolved=[r for r in missing if r['reason']!='suspended_zero_daily_volume']
        if v['status']!='passed' or v['failures'] or unresolved or set(extras).difference({'689009'}):
            failures.append('quote_or_l2_membership:'+document['date'])
        quotes.append(dict(date=document['date'],status=v['status'],validation_hash=v['validation_hash'],
            reference_stock_count=q['reference_stock_count'],observed_stock_count=q['observed_stock_count'],
            positive_quotes=q['positive_quotes'],grid_failures=q['quote_alignment_failure_count'],
            query_count=q['query_count'],bytes_read=q['bytes_read'],read_rows=q['read_rows'],seconds=q['total_seconds'],
            members_without_l2=missing,l2_without_member=extras,
            daily_validation={k:v[k] for k in ('thin_evidence_count','exemption_counts','rqdata_match_count',
                'finer_tick_conflict_count','coarser_tick_suspicion_count','exemption_unresolved_count')}))
    if len(quotes)!=6:failures.append('representative_quote_dates')
    cases=[]
    index=universe.set_index(['date','code'])
    for code,days in CASES.items():
        for day in days:
            member=(day,code) in index.index
            row=index.loc[(day,code)] if member else None
            cases.append(dict(code=code,date=day,member=member,
                is_st=bool(row.is_st) if member else None,is_suspended=bool(row.is_suspended) if member else None,
                unrestricted_limit=bool(float(row.limit_up)==0 and float(row.limit_down)==0) if member else None))
    bycase={(x['date'],x['code']):x for x in cases}
    for code,before,first in [('688692','2024-06-11','2024-06-12'),('688721','2024-08-05','2024-08-06')]:
        if bycase[(before,code)]['member'] or not bycase[(first,code)]['member']:failures.append('ipo_boundary:'+code)
    for code,removed in [('600647','2024-07-03'),('600190','2025-07-25'),('600696','2026-06-29')]:
        if bycase[(removed,code)]['member']:failures.append('delisting_boundary:'+code)
    for code,first in [('600647','2024-06-05'),('600190','2025-06-30'),('600696','2026-06-01')]:
        if not bycase[(first,code)]['member'] or not bycase[(first,code)]['unrestricted_limit']:
            failures.append('delisting_consolidation_first_day:'+code)
    if bycase[('2024-05-31','600190')]['is_st'] or not bycase[('2024-06-04','600190')]['is_st']:
        failures.append('st_first_traded_day')
    st_probe=[]
    if a.st_probe:
        f=pd.read_parquet(a.st_probe)
        st_probe=[dict(date=str(day.date()),rq_is_st=bool(row.iloc[0]),
            doris_is_st=bool(index.loc[(str(day.date()),'600190')].is_st)) for day,row in f.iterrows()]
        if any(r['rq_is_st']!=r['doris_is_st'] for r in st_probe):failures.append('st_provider_corroboration')
    elif a.accept:failures.append('st_provider_probe_missing')
    baseline=json.loads(a.xshe_baseline.read_text());invariance=[]
    for f in baseline['files']:
        digest=sha256(f['path']);invariance.append({**f,'sha256_after':digest,'unchanged':digest==f['sha256']})
    if not all(f['unchanged'] for f in invariance):failures.append('xshe_sample_hash_changed')
    yearly=[]
    for year,g in counts.groupby(counts.index.str[:4]):
        yearly.append(dict(year=year,days=len(g),minimum=int(g.min()),maximum=int(g.max()),median=float(g.median()),
            first=int(g.iloc[0]),last=int(g.iloc[-1])))
    result=dict(schema_version='xshg-reference-acceptance-v1',status='passed' if not failures else 'failed',
        revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        failures=failures,date_count=len(dates),start=dates[0],end=dates[-1],stock_days=len(universe),
        daily_counts={d:int(c) for d,c in counts.items()},yearly_counts=yearly,
        unknown_st_count=int(universe.is_st.isna().sum()),unknown_suspension_count=int(universe.is_suspended.isna().sum()),
        rq_receipt_sha256=sha256(a.rq_receipt),rq_membership_comparisons=rq['comparisons'],
        source_files=source_files,quotes=quotes,cases=cases,st_probe=st_probe,xshe_invariance=invariance,
        contracts=dict(membership='ordinary A shares in the daily instrument source and listing interval; ST and suspension retained',
            tradability='full-day traded-volume annotation; never used to remove clock members',
            source_status='provider current status as received; not a historical eligibility predicate',
            st_status='provider daily risk-status flag; announcement-day and first trading-day boundary both reported',
            quote_grid_scope='retained pre-09:35 order/trade quotes on six dates; not all-history L2 acceptance'),
        seconds=time.perf_counter()-start)
    a.output.mkdir(parents=True,exist_ok=True);audit=a.output/'audit.json'
    audit.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    if a.accept:
        if failures:raise ValueError('XSHG reference acceptance failed: '+','.join(failures))
        if manifest['status']=='accepted':raise ValueError('reference already accepted')
        (a.output/'manifest.preaccept.json').write_text(path.read_text())
        manifest.update(status='accepted',acceptance=dict(audit_path=str(audit),audit_sha256=sha256(audit),
            revision=result['revision'],contracts=result['contracts']))
        path.write_text(json.dumps(manifest,indent=2)+'\n')
        # Quote payloads bind the final accepted membership manifest, without SQL.
        for item in quotes:
            source=a.quote_root/'XSHG'/item['date']/'quote-reference.json'
            measurement=json.loads(source.read_text())['quote_tick_daily_validation']['source_evidence']['l2_measurement']
            document=build_validation(root,item['date'],l2_measurement=measurement)
            source.write_text(json.dumps(document,indent=2,ensure_ascii=False)+'\n')
        receipt=dict(schema_version='xshg-reference-seal-v1',status='accepted',manifest_sha256=sha256(path),
            audit_sha256=sha256(audit),reference_root=str(root),quote_root=str(a.quote_root),
            quote_manifest_hashes={x['date']:sha256(a.quote_root/'XSHG'/x['date']/'quote-reference.json') for x in quotes})
        (a.output/'ACCEPTANCE.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(dict(status=result['status'],days=len(dates),stock_days=len(universe),failures=failures,seconds=result['seconds'])),flush=True)


if __name__=='__main__':main()
