#!/usr/bin/env python3
"""Recompute and accept the five event-gated gap variants; r01 stays immutable."""
from __future__ import annotations

import argparse
from datetime import datetime,timezone
from itertools import combinations
import json
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd
import yaml
import run_factor_candidates_gap as acquire
import run_factor_candidates_batch1a as base
from algobench.durable_control import durable_json
from algobench.factor_candidates_gap import calculate_gaps,last_snapshots,GAP_COLUMNS,MARKET_COLUMNS
from verify_factor_candidates_batch1a import finite_stat


def records(frame):return json.loads(frame.to_json(orient='records',date_format='iso'))
def number(value):return float(value) if np.isfinite(value) else None


def opening_audit(frame):
    valid=frame.open_valid
    different=valid & ~np.isclose(frame.snapshot_open,frame.l1_open,rtol=0,atol=1e-9)
    mismatch=frame.loc[different,['date','code','market','snapshot_open','l1_open']].copy()
    mismatch['reason']=np.where(~np.isfinite(mismatch.l1_open)|mismatch.l1_open.le(0),'signed L1 open unavailable; gap remains missing','unexplained')
    groups=[]
    for (market,year),f in frame.groupby(['market',frame.date.str[:4]],sort=True):
        groups.append(dict(market=market,year=year,stock_days=len(f),valid=int(f.open_valid.sum()),
            zero_invalid=int((f.l1_volume.eq(0)&~f.open_valid).sum()),positive_invalid=int((f.l1_volume.gt(0)&~f.open_valid).sum()),
            zero_valid=int((f.l1_volume.eq(0)&f.open_valid).sum()),unknown_daily_volume=int(f.l1_volume.isna().sum()),no_frame=int(f.last_event_time.isna().sum())))
    return dict(cross_counts=groups,opening_mismatches=records(mismatch),unexplained_mismatches=int(mismatch.reason.eq('unexplained').sum()),
        positive_invalid=records(frame.loc[frame.l1_volume.gt(0)&~valid]),zero_valid=records(frame.loc[frame.l1_volume.eq(0)&valid]))


def raw_oracle(frame):
    value=(frame.l1_open/frame.prev_close-1)*10000
    return value.where(frame.open_valid & frame.l1_open.gt(0)&frame.prev_close.gt(0))


def scalar_z(current,history):
    mean=finite_stat(history,40);sd=finite_stat(history,40,standard=True)
    return (current-mean)/sd if sd>0 else np.nan


def causal_inputs(frame,r01):
    raw,_=base.load_inputs(argparse.Namespace(root=r01))
    columns=['date','code','close','high','low','volume','total_turnover','num_trades']
    return frame.merge(raw[columns].rename(columns={'volume':'l1_volume'}),on=['date','code'],how='left',validate='one_to_one')


def scalar_checks(frame,market,calendar,auction_key=None):
    raw=raw_oracle(frame);keys=[];selection={}
    choices={'suspended':frame.l1_volume.eq(0)&~frame.open_valid,'late_open':frame.l1_volume.gt(0)&~frame.open_valid}
    for kind,mask in choices.items():
        candidates=frame.loc[mask,['date','code']]
        if len(candidates):
            key=tuple(candidates.iloc[-1]);keys.append(key);selection[kind]=dict(date=key[0],code=key[1])
        else:selection[kind]=None
    if auction_key is not None:keys.append(auction_key);selection['auction_only']=dict(date=auction_key[0],code=auction_key[1])
    for i in np.linspace(0,len(frame)-1,20,dtype=int):
        key=(frame.date.iloc[i],frame.code.iloc[i])
        if key not in keys:keys.append(key)
        if len(keys)==10:break
    rows=[]
    for day,code in keys:
        mask=frame.date.eq(day)&frame.code.eq(code);i=int(np.flatnonzero(mask)[0]);row=frame.iloc[i];current=raw.iloc[i]
        peers=raw.loc[frame.date.eq(day)&frame.industry.eq(row.industry)&frame.code.ne(code)].dropna()
        relative=current-float(np.median(peers)) if np.isfinite(current) and pd.notna(row.industry) and len(peers) else np.nan
        position=calendar.index(day);previous=set(calendar[max(0,position-60):position])
        history=raw.loc[frame.code.eq(code)&frame.date.isin(previous)]
        expected=[current,relative,scalar_z(current,history)]
        for column,value in zip(GAP_COLUMNS,expected):
            actual=row[column];assert np.isclose(actual,value,rtol=1e-6,atol=1e-8,equal_nan=True),(day,code,column,actual,value)
            rows.append(dict(date=day,code=code,variant=column,actual=number(actual),expected=number(value)))
    daily=raw.groupby(frame.date).median().reindex(calendar);market=market.set_index('date');market_rows=[]
    for i in np.linspace(0,len(calendar)-1,10,dtype=int):
        day=calendar[i];values=[daily.iloc[i],scalar_z(daily.iloc[i],daily.iloc[max(0,i-60):i])]
        for column,value in zip(MARKET_COLUMNS,values):
            actual=market.loc[day,column];assert np.isclose(actual,value,rtol=1e-6,atol=1e-8,equal_nan=True),(day,column,actual,value)
            market_rows.append(dict(date=day,variant=column,actual=number(actual),expected=number(value)))
    return dict(stock_days=len(keys),stock_values=rows,market_days=10,market_values=market_rows,selection=selection,rtol=1e-6,atol=1e-8)


def selector_checks(frame,samples):
    for day,code in samples:
        row=frame.loc[frame.date.eq(day)&frame.code.eq(code)].iloc[0]
        raw=pd.DataFrame(columns=['code','source_event_time','total_volume','num_trades','open_price'])
        if pd.notna(row.last_event_time):raw.loc[0]=[code,row.last_event_time,row.snapshot_volume,row.snapshot_num_trades,row.snapshot_open]
        expected=last_snapshots(raw,day)
        future=pd.DataFrame([[code,day+' 09:35:00',1e12,1e9,999.],[code,day+' 15:00:00',1e15,1e11,1234.]],columns=raw.columns)
        pd.testing.assert_frame_equal(expected,last_snapshots(pd.concat([raw,future],ignore_index=True).sample(frac=1,random_state=71),day),check_exact=True)
    return dict(stock_days=len(samples),post_decision_delete_and_shuffle_exact=True,boundary='09:35:00 excluded',source='signed last states plus synthetic post-decision events')


def auction_sample(frame,args):
    acquire.initialize_clocks(args.root);acquire._ROOT=args.root;acquire._PROGRESS_ROOT=args.control
    candidates=frame.loc[frame.open_valid&frame.snapshot_volume.gt(0)].copy()
    candidates['whole_day']=candidates.l1_volume.eq(candidates.snapshot_volume)
    candidates=candidates.sort_values(['whole_day','snapshot_num_trades','date','code'],ascending=[False,True,True,True],na_position='last').head(64)
    evidence=dict(queries=[],window=['09:25:00','09:30:00'],purpose='acceptance sample selection only; daily volume does not gate features')
    for row in candidates.itertuples(index=False):
        last,stats=acquire.fetch_window(row.date,[row.code],'09:25:00','09:30:00',initial_width=1)
        evidence['queries'].append(dict(date=row.date,code=row.code,stats=stats,auction_state=records(last)))
        if len(last) and last.snapshot_volume.iloc[0]>0 and last.snapshot_volume.iloc[0]==row.snapshot_volume and np.isclose(last.snapshot_open.iloc[0],row.snapshot_open,rtol=0,atol=1e-9):
            evidence.update(selected=records(frame.loc[frame.date.eq(row.date)&frame.code.eq(row.code)])[0],
                whole_day_auction=bool(row.whole_day),proof='positive pre-09:30 cumulative volume equals the final pre-09:35 volume; opening prices agree')
            durable_json(args.root/'auction-sample.json',evidence)
            return (row.date,row.code),evidence
        if len(evidence['queries'])%16==0:durable_json(args.root/'auction-sample.json',evidence)
    durable_json(args.root/'auction-sample.json',evidence)
    raise ValueError('auction-only acceptance sample not established')


def diagnostic_panel(manifest):
    parts=[];market=None
    by_id={r['variant_id']:r for r in manifest['records']}
    for row in manifest['files']:
        if Path(row['path']).name=='market.parquet':
            mapping={by_id[c]['shared_market_column']:c for c in [*MARKET_COLUMNS,'VAR-MARKET-GAP-001-04']}
            market=pd.read_parquet(row['path'],columns=['date',*mapping]).rename(columns=mapping)
        else:
            name=Path(row['path']).name.split('-')[0];mapping={by_id[c]['market_columns'][name]:c for c in GAP_COLUMNS}
            parts.append(pd.read_parquet(row['path'],columns=['date','code',*mapping]).rename(columns=mapping))
    return pd.concat(parts,ignore_index=True),market


def missing_and_correlations(frame,market,old,old_market):
    old=old.set_index(['date','code']).reindex(pd.MultiIndex.from_frame(frame[['date','code']])).reset_index()
    stats=[]
    for (name,year),positions in frame.groupby(['market',frame.date.str[:4]]).indices.items():
        for column in GAP_COLUMNS:
            current=frame.iloc[positions][column];prior=old.iloc[positions][column]
            added=current.isna().to_numpy()&prior.notna().to_numpy()
            invalid=~frame.iloc[positions].open_valid.to_numpy()
            stats.append(dict(market=name,year=year,variant=column,rows=len(positions),missing=int(current.isna().sum()),missing_rate=float(current.isna().mean()),r01_missing=int(prior.isna().sum()),
                added_missing_invalid_open=int((added&invalid).sum()),added_missing_other=int((added&~invalid).sum()),
                changed_finite_values=int((current.notna().to_numpy()&prior.notna().to_numpy()&~np.isclose(current,prior,rtol=1e-6,atol=1e-8)).sum())))
    old_market=old_market.set_index('date').reindex(market.date).reset_index()
    for year,positions in market.groupby(market.date.str[:4]).indices.items():
        for column in MARKET_COLUMNS:
            current=market.iloc[positions][column];prior=old_market.iloc[positions][column]
            stats.append(dict(market='shared',year=year,variant=column,rows=len(positions),missing=int(current.isna().sum()),missing_rate=float(current.isna().mean()),r01_missing=int(prior.isna().sum())))
    correlations=[]
    shared=market.copy();shared['VAR-MARKET-GAP-001-04']=old_market['VAR-MARKET-GAP-001-04'].to_numpy()
    for name,panel,columns in [('GAP-STATE',frame,GAP_COLUMNS),('MARKET-GAP',shared,[*MARKET_COLUMNS,'VAR-MARKET-GAP-001-04'])]:
        for left,right in combinations(columns,2):
            pair=panel[[left,right]].dropna();correlation=number(pair[left].corr(pair[right])) if len(pair)>1 else None
            correlations.append(dict(family=name,left=left,right=right,pairs=len(pair),correlation=correlation,above_095=correlation is not None and abs(correlation)>.95))
    return stats,correlations


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['root','r01','reference','control']:p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--revision',required=True);a=p.parse_args();started=time.perf_counter()
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()!=a.revision:raise ValueError('execution SHA differs')
    if acquire.os.environ.get('USER')!='wangly':raise ValueError('gap acceptance runs on wangly')
    base.pa.set_cpu_count(1);base.pa.set_io_thread_count(1)
    source_path=a.root/'snapshot-inputs.json';source=json.loads(source_path.read_text());assert source['complete']
    pool,calendar,r01=acquire.sources(a)
    assert len(source['files'])==39 and len(calendar)==764 and max(calendar)=='2026-10-30'
    frame=pd.concat([base.read_checked(r) for r in source['files']],ignore_index=True).sort_values(['date','code']).reset_index(drop=True)
    pd.testing.assert_frame_equal(pool[['date','code']].reset_index(drop=True),frame[['date','code']],check_exact=True)
    assert not frame.duplicated(['date','code']).any() and frame.gate_source.eq('snapshot').all()
    del pool
    audit=opening_audit(frame);durable_json(a.root/'opening-audit.json',audit)
    passed=not audit['unexplained_mismatches'] and not audit['zero_valid']
    if base._sha256_file(a.reference/'manifest.json')!=r01['reference_manifest_sha256']:raise ValueError('frozen reference identity differs')
    frame=base.attach_industry(frame,a.reference)
    auction_key,auction=auction_sample(frame,a)
    calc=causal_inputs(frame[['date','code','industry','l1_open','prev_close','open_valid']],a.r01)
    codes=sorted(calc.code.unique());sample_codes=[codes[i] for i in np.linspace(0,len(codes)-1,32,dtype=int)]
    sample=calc.loc[calc.code.isin(sample_codes)].reset_index(drop=True)
    one,om,_=calculate_gaps(sample,calendar,workers=1);many,mm,_=calculate_gaps(sample,calendar,workers=16)
    pd.testing.assert_frame_equal(one,many,check_exact=True);pd.testing.assert_frame_equal(om,mm,check_exact=True)
    result,market,coverage=calculate_gaps(calc,calendar,workers=16);profile=dict(result.attrs)
    acquire.emit('gap_computed',stock_days=len(result),market_days=len(market),profile=profile)
    changed=calc.copy();rng=np.random.default_rng(701)
    for column in ['close','high','low','l1_volume','total_turnover','num_trades']:changed[column]=rng.uniform(1,1e10,len(changed))
    after,am,_=calculate_gaps(changed,calendar,workers=16)
    pd.testing.assert_frame_equal(result[['date','code',*GAP_COLUMNS]],after[['date','code',*GAP_COLUMNS]],check_exact=True)
    pd.testing.assert_frame_equal(market,am,check_exact=True)
    del changed,after,calc,one,many,sample
    full=frame.join(result[GAP_COLUMNS]);manual=scalar_checks(full,market,calendar,auction_key)
    sample_keys=[(r['date'],r['code']) for r in manual['stock_values'][::3]];selector=selector_checks(frame,sample_keys)
    old,old_market=diagnostic_panel(r01);missing,correlations=missing_and_correlations(full,market,old,old_market)
    for column in MARKET_COLUMNS:
        broadcast=frame.date.map(market.set_index('date')[column]);assert broadcast.groupby(frame.date).nunique(dropna=False).eq(1).all()
    pre=yaml.safe_load((base.REPO/'PLAN/factor_preregister_candidates_batch1_v1.yaml').read_text())
    selected=[r for r in pre['records'] if r['variant_id'] in [*GAP_COLUMNS,*MARKET_COLUMNS]];assert len(selected)==5
    files=[];openings=[];numeric_root=a.root/'values';numeric_root.mkdir(exist_ok=True)
    for name in ['szse','sse']:
        mask=frame.market.eq(name);openings.append(base.write_frame(frame.loc[mask].drop(columns='industry').reset_index(drop=True),a.root/('open-validity-'+name+'.parquet')))
        part=result.loc[mask,['date','code',*GAP_COLUMNS]].copy()
        part=part.rename(columns={r['variant_id']:r['market_columns'][name] for r in selected if r['scope']!='market'})
        for year,g in part.groupby(part.date.str[:4]):files.append(base.write_frame(g.reset_index(drop=True),numeric_root/(name+'-'+year+'.parquet')))
    files.append(base.write_frame(market.rename(columns={r['variant_id']:r['shared_market_column'] for r in selected if r['scope']=='market'}),numeric_root/'market.parquet'))
    coverage_file=base.write_frame(coverage,a.root/'market-coverage.parquet')
    status='accepted' if passed else 'blocked_opening_audit'
    receipt=dict(schema='factor-candidates-gap-acceptance-v2',status=status,passed=passed,account='wangly',cutoff=max(calendar),code_sha=a.revision,
        dates=len(calendar),stock_days=len(frame),accepted_r02_variants=5 if passed else 0,opening_audit=audit,manual=manual,auction_sample=auction,
        missing_rates=missing,correlations=correlations,lowest_coverage=records(coverage.nsmallest(5,'valid_fraction')),
        future_information=dict(daily_post_decision_all_rows_exact=True,stock_days=len(frame),changed_columns=['close','high','low','l1_volume','total_turnover','num_trades'],snapshot_selector=selector),
        process_invariance=dict(workers=[1,16],codes=len(sample_codes),exact=True),market_broadcast=dict(stock_days=len(frame),daily_constant=True),compute_profile=profile,
        source_manifest_sha256=base._sha256_file(source_path),r01_manifest_sha256=acquire.R01_SHA,wall_seconds=time.perf_counter()-started,at=datetime.now(timezone.utc).isoformat())
    durable_json(a.root/'acceptance.json',receipt)
    manifest=dict(schema='factor-candidates-gap-v2',status=status,complete=True,cutoff=max(calendar),calendar=calendar,stock_days=len(frame),code_sha=a.revision,
        files=files,openings=openings,coverage=coverage_file,records=selected,source_contract=source['contract'],source_manifest_sha256=base._sha256_file(source_path),
        r01_manifest_sha256=acquire.R01_SHA,preregister_sha256=base._sha256_file(base.REPO/'PLAN/factor_preregister_candidates_batch1_v1.yaml'),reference_manifest_sha256=r01['reference_manifest_sha256'],
        composition=dict(r01_accepted_variants=r01['acceptance']['accepted_variants'],r02_accepted_variants=[*GAP_COLUMNS,*MARKET_COLUMNS] if passed else [],total_variants=33 if passed else 28),
        gate_source_by_date={d:{'szse':'snapshot','sse':'snapshot'} for d in calendar},acceptance_sha256=base._sha256_file(a.root/'acceptance.json'))
    assert len(manifest['composition']['r01_accepted_variants'])==28
    durable_json(a.root/'manifest.json',manifest);durable_json(numeric_root/'manifest.json',manifest)
    acquire.emit('gap_verified',passed=passed,stock_days=len(frame),dates=len(calendar),files=len(files),opening_mismatches=len(audit['opening_mismatches']),wall_seconds=receipt['wall_seconds'])


if __name__=='__main__':main()
