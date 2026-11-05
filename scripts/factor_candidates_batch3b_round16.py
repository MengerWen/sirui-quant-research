"""Version comparison and bounded diagnostics for the registered congestion interval."""
from __future__ import annotations

from pathlib import Path, PurePosixPath

import pandas as pd

IDS=('VAR-EVENT-CONGESTION-001-01','VAR-EVENT-CONGESTION-001-02')


def pressure_quality(flows):
    from run_factor_candidates_batch3b_pressure_round15 import empty_stop, KNOWN_DIRECTION_DAYS
    daily=[]
    census=[]
    for day,rows in flows.groupby('date',sort=True):
        empty=rows.rows.eq(0)
        low=rows.classified_fraction.lt(.95)
        daily.append(dict(date=day,etf_days=len(rows),empty_window=int(empty.sum()),
            empty_etfs=sorted(rows.loc[empty,'etf']),direction_below_95=int(low.sum()),
            direction_below_95_etfs=sorted(rows.loc[low,'etf']),known_direction_day=day in KNOWN_DIRECTION_DAYS))
        census.extend(dict(date=day,empty_window=bool(v)) for v in empty)
    return dict(daily_counts=daily,empty_window_gate=empty_stop(census),
        total_etf_days=len(flows),total_empty_window=sum(r['empty_window'] for r in daily),
        total_direction_below_95=sum(r['direction_below_95'] for r in daily),
        known_direction_days=[r for r in daily if r['known_direction_day']])


def imported_primitive(receipt,row):
    """Resolve an immutable wenjie receipt against its verified wangly import."""
    import run_factor_candidates_batch3b_compute as compute
    root=receipt.parents[2]
    relative=receipt.relative_to(root).as_posix()
    if relative!='work/primitives/'+receipt.name:
        raise ValueError('imported ETF receipt must keep its producer relative path')
    manifest_path=root/'TRANSFER_MANIFEST.json'
    marker=compute.read_json(root/'_IMPORT_VERIFIED')
    manifest=compute.read_json(manifest_path)
    producer=PurePosixPath(row['file']['path'])
    if (marker['manifest_sha256']!=compute.sha256_file(manifest_path)
            or marker['producer']!='wenjie' or marker['producer_host']!='dataserver-1'
            or manifest['producer']!='wenjie' or manifest['producer_host']!='dataserver-1'
            or manifest['git_revision']!=row['revision'] or marker['run_id']!=manifest['run_id']
            or producer.parts[:3]!=('/','home','wenjie') or producer.parents[2].name!=manifest['run_id']):
        raise ValueError('imported ETF producer identity differs')
    files={r['path']:r for r in manifest['files']}
    payload=receipt.with_suffix('.parquet')
    for path in (receipt,payload):
        key=path.relative_to(root).as_posix()
        record=files[key]
        if compute.sha256_file(path)!=record['sha256'] or path.stat().st_size!=record['bytes']:
            raise ValueError('imported ETF object differs from its sealed source')
    if row['file']['sha256']!=files[payload.relative_to(root).as_posix()]['sha256']:
        raise ValueError('imported ETF payload receipt differs')
    return dict(row,file=dict(row['file'],path=str(payload)),import_source=dict(
        receipt_path=str(receipt),receipt_sha256=files[relative]['sha256'],
        manifest_sha256=marker['manifest_sha256'],producer_file_path=row['file']['path']))


def prior_manifest():
    import run_factor_candidates_batch3b_compute as compute
    report=compute.read_json(compute.source.common.REPO/'research/factor-candidates/reviews/2026-11-05-batch3b-acceptance-r2.json')
    identity=report['G']['value_manifest']
    path=Path(identity['path'])
    if compute.sha256_file(path)!=identity['sha256']:
        raise ValueError('round15 accepted EVENT manifest differs')
    manifest=compute.read_json(path)
    if not manifest.get('complete') or not set(IDS)<={r['variant_id'] for r in manifest['records']}:
        raise ValueError('round15 congestion columns are not accepted')
    return dict(path=str(path),sha256=identity['sha256']),manifest


def quantiles(values):
    values=pd.Series(values,dtype='float64').dropna()
    return dict(n=len(values),**{name:None if values.empty else float(values.quantile(q))
        for name,q in [('min',0),('q25',.25),('median',.5),('q75',.75),('max',1)]})


def compare(market,reasons,*,prior=None):
    import run_factor_candidates_batch3b_compute as compute
    identity,manifest=prior or prior_manifest()
    records={r['variant_id']:r for r in manifest['records']}
    frames=[]
    for row in manifest['files']:
        if not Path(row['path']).name.startswith('market-'):
            continue
        frame=compute.source.batch2.base.read_checked(row)
        compute.release_read_cache(row['path'])
        names={records[c]['shared_market_column']:c for c in IDS}
        frames.append(frame[['date',*names]].rename(columns=names))
    old=pd.concat(frames,ignore_index=True)
    joined=market[['date',*IDS]].merge(old,on='date',validate='one_to_one',suffixes=('_new','_old'))
    comparisons=[]
    for c in IDS:
        pair=joined[[c+'_new',c+'_old']].dropna()
        corr=pair.iloc[:,0].corr(pair.iloc[:,1]) if len(pair)>1 else float('nan')
        comparisons.append(dict(column=c,n=len(pair),r=None if pd.isna(corr) else float(corr),
            denominator='dates',rows=len(joined),old_valid=int(joined[c+'_old'].notna().sum()),
            new_valid=int(joined[c+'_new'].notna().sum())))
    day_reasons=pd.DataFrame(reasons)
    joined=joined.merge(day_reasons,on='date',validate='one_to_one')
    missing=joined[IDS[0]+'_old'].isna()
    if len(joined)==683 and int(missing.sum())!=152:
        raise ValueError('round15 152-day missing census differs')
    groups={}
    for label,mask in [('prior_152_missing_days',missing),('other_days',~missing)]:
        rows=joined.loc[mask]
        groups[label]=dict(days=len(rows),lower_companies=quantiles(rows.congestion_lower_companies),
            upper_companies=quantiles(rows.congestion_upper_companies),
            difference=quantiles(rows.congestion_interval_difference),
            difference_over_upper=quantiles(rows.congestion_interval_fraction))
    selected=joined.loc[missing]
    return dict(prior_manifest=identity,comparisons=comparisons,prior_payloads_preserved=True,
        interval_diagnostics=dict(groups=groups,
            recovered_days=int(selected[IDS[0]+'_new'].notna().sum()),
            still_missing_days=int(selected[IDS[0]+'_new'].isna().sum()),
            below_or_equal_one_percent_days=int((~selected.congestion_interval_rejected).sum()),
            prior_missing_day_bounds=selected[['date','congestion_lower_companies','congestion_upper_companies',
                'congestion_interval_difference','congestion_interval_fraction','congestion_interval_rejected']].to_dict('records')))


def short_duration_evidence(args):
    """Reuse a completed same-source full run when its measured cost is under 30 minutes."""
    import run_factor_candidates_batch3b_compute as compute
    pre=compute.source.registered(args.preregister)
    if args.families!=['events'] or pre.get('congestion_policy')!='round16_interval':
        raise ValueError('short congestion run requires the two-column interval registry')
    report=compute.read_json(compute.source.common.REPO/'research/factor-candidates/reviews/2026-11-05-batch3b-acceptance-r2.json')
    row=report['G']['acceptance'];path=Path(row['path'])
    if compute.sha256_file(path)!=row['sha256']:
        raise ValueError('prior full-run timing evidence differs')
    proof=compute.read_json(path)
    publication=compute.read_json(args.root/'input-publication.json')
    if (proof['status']!='verified' or proof['rows']!=3517578 or proof['days']!=683
            or not 0<proof['wall_seconds']<=1800 or proof['failed']
            or proof['source_manifest_sha256']!=publication['manifest_sha256']):
        raise ValueError('prior full run does not meet the under-30-minute evidence contract')
    return dict(code_sha=args.revision,full_run_admitted=True,excluded_columns=[],future_cores=16,
        correlation_cores=16,prior_acceptance=row,measured_prior_full_seconds=proof['wall_seconds'],
        basis='compute-efficiency proportion rule: same signed announcement source; prior full EVENT run below 30 min; '
              'two congestion columns only, no AGE publication; all full-run result checks retained')
