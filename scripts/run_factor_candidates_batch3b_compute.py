"""Run the frozen batch3b panels after signed input and end-to-end admission."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import json
import multiprocessing as mp
import os
from pathlib import Path
import time

import run_factor_candidates_batch3b as source
import factor_candidates_batch3b as math3
import factor_candidates_batch3b_events as events
import download_factor_candidates_batch3b as downloads
from algobench.durable_control import durable_json
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache
from result_transfer_contract import publish, verify
import pandas as pd
import pyarrow as pa

PRE = source.PRE


def read_json(path):
    value = json.loads(path.read_text(encoding='utf-8'))
    release_read_cache(path)
    return value


def part(root, record, columns=None):
    path = root/record['path']
    if sha256_file(path) != record['sha256']:
        raise ValueError('signed batch3b input part changed')
    result = pd.read_parquet(path, columns=columns)
    release_read_cache(path)
    if len(result) != record['rows']:
        raise ValueError('signed batch3b input row count changed')
    return result


def validate_etf_day(frame,day):
    expected=pd.date_range(day+' 09:31',day+' 11:30',freq='min').append(
        pd.date_range(day+' 13:01',day+' 15:00',freq='min'))
    allowed=set(downloads.frozen_mapping())
    for rq,g in frame.groupby('rq_code'):
        if rq not in allowed or not pd.DatetimeIndex(pd.to_datetime(g.timestamp)).sort_values().equals(expected):
            raise ValueError('returned ETF minute day does not match the 240-label source contract')
    return frame.rq_code.nunique()


@contextmanager
def phase(times, name):
    start, cpu = time.perf_counter(), os.times()
    try:
        yield
    finally:
        after = os.times()
        times[name] = dict(wall_seconds=time.perf_counter()-start,
            cpu_seconds=after.user+after.system+after.children_user+after.children_system
                        -cpu.user-cpu.system-cpu.children_user-cpu.children_system)


def source_inputs(args):
    proof = read_json(args.root/'input-publication.json')
    manifest_path = args.input_root/'TRANSFER_MANIFEST.json'
    if sha256_file(manifest_path) != proof['manifest_sha256']:
        raise ValueError('sealed batch3b source identity differs')
    marker = read_json(args.input_root/'_IMPORT_VERIFIED')
    if marker['manifest_sha256'] != proof['manifest_sha256'] or marker['producer'] != 'wangly':
        raise ValueError('wangly source readback acceptance differs')
    ledger = read_json(args.input_root/'downloads.json')
    needed=set()
    if set(args.families)&{'pressure','lead'}:needed.add('weights')
    if 'lead' in args.families:needed.add('etf_minutes')
    if 'events' in args.families:needed.add('announcements')
    if any(not ledger['stages'].get(s, {}).get('complete') for s in needed):
        raise ValueError('full input stages are incomplete')
    probe = read_json(args.input_root/'probe.json')
    from types import SimpleNamespace
    if set(args.families)&{'pressure','lead'}:
        downloads.checked_mapping(SimpleNamespace(value=probe))
    metadata = downloads.read_metadata(args.input_root/'pool-calendar-metadata.json')
    registry=getattr(args,'preregister',PRE)
    if registry!=PRE:
        registered=source.registered(registry)
        if registered.get('congestion_policy')=='round16_interval':
            metadata.update(congestion_policy='round16_interval',include_event_age=False)
    weights, minutes, announcements = [], [], []
    minute_groups=0
    required = ['order_book_id','title','category','info_type','info_date','create_tm']
    for row in ledger['parts']:
        if row['stage'] == 'weights' and 'weights' in needed:
            weights.append(part(args.input_root, row))
        elif row['stage'] == 'etf_minutes' and 'etf_minutes' in needed:
            frame = part(args.input_root, row)
            for day, bars in frame.groupby('date', sort=False):
                minute_groups+=validate_etf_day(bars,day)
                value = math3.minute_primitives(bars, day)
                future = bars.copy()
                mask = pd.to_datetime(future.timestamp).ge(pd.Timestamp(day+' 09:36'))
                future.loc[mask,['close','volume','total_turnover']] *= 997
                pd.testing.assert_frame_equal(value, math3.minute_primitives(future, day), check_exact=True)
                value['date'], value['code'] = day, value.index
                minutes.append(value.reset_index(drop=True))
        elif row['stage'] == 'announcements' and 'announcements' in needed:
            announcements.append(part(args.input_root, row, required))
    weights = pd.concat(weights, ignore_index=True) if weights else pd.DataFrame(columns=['etf','date','code','weight'])
    expected = {(e[:6], d) for e in downloads.frozen_mapping() for d in metadata['month_ends']}
    if 'weights' in needed and set(map(tuple, weights[['etf','date']].drop_duplicates().to_numpy())) != expected:
        raise ValueError('full ETF weight coverage differs')
    normalized,audit=(events.financial_events(pd.concat(announcements, ignore_index=True),
        classification_policy=getattr(args,'event_classification_policy','strict')) if announcements
        else (pd.DataFrame(columns=['code','period','event_type','info_date','create_tm']),dict(status='family_not_requested')))
    if announcements and getattr(args,'event_classification_policy','strict') == 'round15_title':
        prior = audit['prior_title_classification_counts']
        if prior.get('unknown_classification') != 14950 or prior.get('classification_mismatch') != 268:
            raise ValueError('signed round14 classification census differs; stop EVENT')
    if 'etf_minutes' in needed:
        expected_groups=10*sum('2023-12-01'<=d<='2026-10-30' for d in metadata['public_calendar'])
        audit['ETF_minute_source']=dict(expected_groups=expected_groups,returned_validated_groups=minute_groups,
            missing_groups=expected_groups-minute_groups,grid='09:31–11:30 and 13:01–15:00; no zero-volume assumption')
    minute_table=pd.concat(minutes,ignore_index=True) if minutes else pd.DataFrame(columns=['date','code','ret','early_amount'])
    return weights,minute_table,normalized,metadata,proof,audit


def seal(args):
    started=time.perf_counter()
    source.identity(args.revision)
    ledger = read_json(args.input_root/'downloads.json')
    needed=({'weights'} if set(args.families)&{'pressure','lead'} else set())
    needed|={'etf_minutes'} if 'lead' in args.families else set()
    needed|={'announcements'} if 'events' in args.families else set()
    if any(not ledger['stages'].get(s, {}).get('complete') for s in needed):
        raise ValueError('cannot publish incomplete batch3b inputs')
    result = publish(args.input_root, producer='wangly', producer_host='dataserver-2',
                     git_revision=args.revision, run_id=args.input_root.name)
    checked = verify(args.input_root, expected_producer='wangly', expected_host='dataserver-2',
                     expected_revision=args.revision, write_marker=True)
    result.update(readback=checked, download_revision=ledger['parts'][-1]['revision'],
                  transport='produced and accepted on wangly; no cross-account transfer',
                  publication_wall_seconds=time.perf_counter()-started)
    durable_json(args.root/'input-publication.json', result)
    source.batch2.native_readback(args.root, [dict(path=str(args.root/'input-publication.json'),
        sha256=sha256_file(args.root/'input-publication.json'))])
    print(json.dumps(result), flush=True)


def feature_inputs():
    from prepare_factor_candidates_batch3b import RAW_MANIFEST_SHA
    if sha256_file(source.guard.RAW/'inputs/manifest.json') != RAW_MANIFEST_SHA:
        raise ValueError('signed daily source manifest differs')
    raw, days, formal, suspension = source.batch2.read_inputs()
    manifest = read_json(source.guard.RAW/'inputs/manifest.json')
    for row in manifest['files']:
        release_read_cache(row['path'])
    grid = source.batch2.base.lifecycle_grid(raw, days)
    pool = source.batch2.attach_market(grid.loc[grid.pool].copy())
    pool = source.batch2.base.attach_industry(pool, source.batch2.REFERENCE)
    return raw, days, pool, formal, suspension


def primitives(args, days, kind):
    base = args.root/'runs'/('etf-source-r01' if kind=='etf' else 'lead-source-r01')
    prefix = 'etf-' if kind=='etf' else 'stock-endpoints-'
    expected = 'batch3b-etf-flow-v1' if kind=='etf' else 'batch3b-stock-endpoints-v1'
    current = args.root/'work'
    rows, pending = [], []
    for day in days:
        candidates = [current/'primitives'/(prefix+day+'.json'), base/'primitives'/(prefix+day+'.json')]
        candidates += [Path(root)/(prefix+day+'.json') for root in getattr(args,'primitive_roots',[])]
        found = next((p for p in candidates
                      if p.exists()), None)
        if found is None:
            pending.append(day)
            continue
        row = read_json(found)
        if row['contract'] != expected or row['preregister_sha256'] != sha256_file(PRE):
            raise ValueError('primitive recovery contract differs')
        if Path(row['file']['path'])!=found.with_suffix('.parquet'):
            from factor_candidates_batch3b_round16 import imported_primitive
            row=imported_primitive(found,row)
        source.batch2.base.read_checked(row['file'])
        rows.append(row)
    initializer = source.worker_init if kind=='etf' else source.lead_init
    if pending and getattr(args,'require_complete_primitives',False):
        raise ValueError('required signed primitive coverage is incomplete: '+','.join(pending))
    arguments = (str(current), args.revision, 4) if kind=='etf' else (str(current), args.revision, str(args.hot))
    function = source.acquire if kind=='etf' else source.lead_minute_day
    if pending:
        with ProcessPoolExecutor(max_workers=2 if kind=='etf' else 15, mp_context=mp.get_context('fork'),
                initializer=initializer, initargs=arguments) as executor:
            for row in executor.map(function, pending):
                rows.append(row)
                print(json.dumps(dict(stage=kind+'_primitive', date=row['date'])), flush=True)
    frames = [source.batch2.base.read_checked(r['file']) for r in rows]
    for r in rows:
        release_read_cache(r['file']['path'])
    frame = pd.concat(frames, ignore_index=True)
    return frame, rows


def panels(raw, days, pool, flows, endpoints, weights, etf_minutes, announcement_events, metadata,
           families=('pressure','lead','events')):
    stock=pool[['date','code','market','industry']].copy()
    extra={};market=pd.DataFrame(dict(date=days))
    if 'pressure' in families:
        pressure = math3.pressure_panel(flows, weights, raw, days, pool, source.ETFS)
        stock=stock.merge(pressure.drop(columns=['market','industry']),on=['date','code'],validate='one_to_one')
    if 'lead' in families:
        lead, selection, delta = math3.lead_panel(endpoints, etf_minutes, weights, days, pool,
                                                 list(source.common.ETF_CODES))
        stock=stock.merge(lead.drop(columns='market'),on=['date','code'],validate='one_to_one')
        extra.update(selection=selection,delta=delta)
    if 'events' in families:
        age, market, reasons = events.event_panel(announcement_events, days, pool,
            metadata['public_calendar'],metadata['company_counts'],
            congestion_policy=metadata.get('congestion_policy','strict'),
            include_age=metadata.get('include_event_age',True))
        stock=stock.merge(age.drop(columns='market'),on=['date','code'],validate='one_to_one')
        extra['event_reasons']=reasons
    return stock, market, extra


def prior_event_manifest():
    report=read_json(source.common.REPO/'research/factor-candidates/reviews/2026-11-04-batch3b-acceptance.json')
    identity=report['value_manifest']
    path=Path(identity['path'])
    if sha256_file(path)!=identity['sha256']:
        raise ValueError('prior accepted batch3b manifest differs')
    manifest=read_json(path)
    required={'VAR-EVENT-AGE-001-01','VAR-EVENT-CONGESTION-001-01'}
    if not manifest.get('complete') or not required<={r['variant_id'] for r in manifest['records']}:
        raise ValueError('prior EVENT acceptance identity differs')
    return dict(path=str(path),sha256=identity['sha256']),manifest


def prior_event_comparison(stock,market):
    identity,manifest=prior_event_manifest()
    ids=['VAR-EVENT-AGE-001-01','VAR-EVENT-CONGESTION-001-01']
    stock_parts,market_parts=[],[]
    for file in manifest['files']:
        frame=source.batch2.base.read_checked(file);release_read_cache(file['path'])
        exchange=Path(file['path']).name.split('-')[0]
        if exchange=='market':
            record=next(r for r in manifest['records'] if r['variant_id']==ids[1])
            market_parts.append(frame[['date',record['shared_market_column']]].rename(columns={record['shared_market_column']:ids[1]}))
        else:
            record=next(r for r in manifest['records'] if r['variant_id']==ids[0])
            stock_parts.append(frame[['date','code',record['market_columns'][exchange]]].rename(columns={record['market_columns'][exchange]:ids[0]}))
    comparisons=[]
    for new,old,column,keys in [(stock,pd.concat(stock_parts,ignore_index=True),ids[0],['date','code']),
                                (market,pd.concat(market_parts,ignore_index=True),ids[1],['date'])]:
        joined=new[keys+[column]].merge(old,on=keys,how='left',validate='one_to_one',suffixes=('_new','_old'))
        pair=joined[[column+'_new',column+'_old']].dropna()
        value=pair.iloc[:,0].corr(pair.iloc[:,1]) if len(pair)>1 else float('nan')
        comparisons.append(dict(column=column,r=None if pd.isna(value) else float(value),n=len(pair),
            denominator='stock_days' if 'code' in keys else 'dates',rows=len(joined),
            old_valid=int(joined[column+'_old'].notna().sum()),new_valid=int(joined[column+'_new'].notna().sum())))
    return dict(prior_manifest=identity,comparisons=comparisons,prior_payloads_preserved=True)


def values(args, label, stock, market):
    registry = getattr(args,'preregister',PRE)
    pre = source.registered() if registry == PRE else source.registered(registry)
    active=[r for r in pre['records'] if r['variant_id'] in stock or r['variant_id'] in market]
    root = args.root/label
    files = []
    for (exchange, year), rows in stock.groupby(['market',stock.date.str[:4]], sort=True):
        records = [r for r in active if r['scope']=='stock']
        if not records:continue
        names = {r['variant_id']:r['market_columns'][exchange] for r in records}
        frame = rows[['date','code',*names]].sort_values(['date','code']).reset_index(drop=True).rename(columns=names)
        files.append(persist(frame,root/(exchange+'-'+year+'.parquet')))
    for year, rows in market.groupby(market.date.str[:4], sort=True):
        names = {r['variant_id']:r['shared_market_column'] for r in active if r['scope']=='market'}
        if not names:continue
        files.append(persist(rows[['date',*names]].reset_index(drop=True).rename(columns=names),
                                          root/('market-'+year+'.parquet')))
    manifest = dict(complete=True, code_sha=args.revision, preregister_sha256=sha256_file(registry),
        records=active, blocked=[r['variant_id'] for r in pre['records'] if r not in active],
        files=files, rows=len(stock), days=stock.date.nunique(),
        calendar=sorted(stock.date.unique()), source_manifest_sha256=read_json(args.root/'input-publication.json')['manifest_sha256'])
    manifest['pool_keys_sha256']={d:source.batch2.base.content_hash(sorted(g.code)) for d,g in stock.groupby('date')}
    if registry != PRE and label.startswith('values-'):
        if pre.get('congestion_policy')=='round16_interval':
            from factor_candidates_batch3b_round16 import prior_manifest
            previous,_=prior_manifest()
            replaced=sorted(r['variant_id'] for r in active)
        else:
            previous,_=prior_event_manifest()
            replaced=sorted({'VAR-EVENT-AGE-001-01','VAR-EVENT-CONGESTION-001-01'}&{r['variant_id'] for r in active})
        manifest['supersedes']=dict(previous,variants=replaced,prior_payloads_preserved=True,
                                   replacement_registry_sha256=sha256_file(registry))
    path = root/'manifest.json'
    if path.exists() and read_json(path) != manifest:
        raise ValueError('published panel manifest differs')
    if not path.exists():
        durable_json(path,manifest)
    source.batch2.native_readback(root,files+[dict(path=str(path),sha256=sha256_file(path))])
    return manifest


def persist(frame,path):
    if path.exists():
        pd.testing.assert_frame_equal(frame,pd.read_parquet(path),check_exact=True)
        result=dict(path=str(path),sha256=sha256_file(path),bytes=path.stat().st_size,rows=len(frame))
    else:
        path.parent.mkdir(parents=True,exist_ok=True)
        result=source.batch2.base.write_frame(frame,path)
    release_read_cache(path)
    return result


def missing(stock,market):
    result=[]
    for column in [c for c in stock if c.startswith('VAR-')]:
        for (exchange,year),g in stock.groupby(['market',stock.date.str[:4]],sort=True):
            result.append(dict(column=column,market=exchange,year=year,rows=len(g),missing=int(g[column].isna().sum()),
                rate=float(g[column].isna().mean()),denominator='stock_days'))
    for column in [c for c in market if c.startswith('VAR-')]:
        for year,g in market.groupby(market.date.str[:4]):
            for exchange in ('sse','szse'):
                result.append(dict(column=column,market=exchange,year=year,rows=len(g),missing=int(g[column].isna().sum()),
                    rate=float(g[column].isna().mean()),denominator='dates'))
    return result


def column_admission(stock,market,validation_failed,*,pilot):
    empty={c for table in (stock,market) for c in table
           if c.startswith('VAR-') and not table[c].notna().any()}
    failed=set(validation_failed)
    if not pilot:
        failed.update(empty)
    pending=empty-failed if pilot else set()
    return failed,pending


def admission(args):
    from datetime import datetime
    notice=release_notice(args.model_release_notice_at)
    registry=getattr(args,'preregister',PRE)
    if registry == PRE and getattr(args,'event_classification_policy','strict') != 'strict':
        raise ValueError('classification change requires the EVENT supplement')
    if registry != PRE:
        pre=source.registered(registry)
        if args.families != ['events'] or getattr(args,'event_classification_policy','strict') != pre['classification_policy']:
            raise ValueError('EVENT supplement requires its explicit classification policy and family scope')
        if notice <= datetime.fromisoformat('2026-11-05T00:32:00+08:00'):
            raise ValueError('round15 requires a release notice after the current V4 hold')
    peers=source.identity(args.revision)
    group=Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if args.stage!='seal' and (len(peers)!=1 or peers[0]['group']!=group or peers[0]['cpu']!=16):
        raise ValueError('exclusive sixteen-core computation admission required after model release')
    capacity=read_json(args.capacity)
    if capacity['status']!='capacity_facet_passed':raise ValueError('full capacity facet has not passed')
    if (source.common.moment()-datetime.fromisoformat(capacity['completed_at'])).total_seconds()>7200:
        raise ValueError('refresh the capacity facet after model resource release')
    import subprocess
    quota=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    row=next(x.split() for x in quota.splitlines() if '/dev/' in x)
    remaining=(int(row[3])-int(row[1]))*1024
    if remaining<(2<<30)+(16<<20):raise ValueError('one-GiB hot space and system reserve do not fit')
    environment=Path(os.sys.prefix).parent/'COMPLETE.json'
    receipt=read_json(environment)
    if not receipt['complete'] or receipt['lock_sha256']!=sha256_file(source.common.REPO/'requirements/server-py314.lock'):
        raise ValueError('server environment lock differs')
    prefix=read_json(args.prefix_result)
    if 'lead' in args.families and not prefix.get('result',{}).get('passed'):
        raise ValueError('ETF-LEAD prefix gate has not passed')
    return dict(at=source.common.moment().isoformat(),revision=args.revision,model_release_notice_at=args.model_release_notice_at,
        capacity_sha256=sha256_file(args.capacity),prefix_result_sha256=sha256_file(args.prefix_result),
        peers=peers,environment=str(environment),environment_sha256=sha256_file(environment),
        system_remaining_bytes=remaining,hot_limit_bytes=1<<30,guard_memory_bytes=100<<30,
        scientific_input='frozen nine-column preregistration; signed source stages verified independently',
        expected_formal_days=683,expected_formal_rows=3517578,protected_window='08:50–09:35')


def release_notice(value,now=None):
    from datetime import datetime
    held=datetime.fromisoformat('2026-11-04T16:59:44.807+08:00')
    notice=datetime.fromisoformat(value)
    now=source.common.moment() if now is None else now
    if notice.tzinfo is None or notice<=held or notice>now:
        raise ValueError('an explicit model release notice after the resource hold is required')
    return notice


def future_configuration(trials, times):
    measured = min(trials, key=lambda c: times['future_checks_'+str(c)]['wall_seconds'])
    actual = trials[measured]['workers']
    # Equal observed worker counts represent the same measured concurrency.
    reserved = max(c for c in trials if trials[c]['workers'] == actual)
    return measured, reserved


def execute(args):
    from verify_factor_candidates_batch3b import Oracle,verify_prefixes,clean
    preflight=admission(args)
    times={};started=source.common.moment().isoformat();wall=time.perf_counter()
    is_pilot=args.stage=='gate'
    if not is_pilot:
        if getattr(args,'reuse_short_event_run',False):
            from factor_candidates_batch3b_round16 import short_duration_evidence
            gate=short_duration_evidence(args)
            durable_json(args.root/('duration-'+args.attempt+'.json'),gate)
        else:
            gate=read_json(args.root/('duration-'+args.attempt+'.json'))
        if not gate.get('full_run_admitted') or gate['code_sha']!=args.revision:
            raise ValueError('matching complete end-to-end gate required before the full run')
    with phase(times,'input_read'):
        raw,days,pool,formal,suspension=feature_inputs()
        weights,etf_minutes,announcement_events,metadata,publication,audit=source_inputs(args)
        if days != metadata['days']:
            raise ValueError('daily source calendar differs from signed batch3b metadata')
        audit_path=args.root/('input-audit-'+args.stage+'-'+args.attempt+'.json')
        durable_json(audit_path,
            dict(code_sha=args.revision,source_manifest_sha256=publication['manifest_sha256'],
                 source_audit=audit,at=source.common.moment().isoformat()))
        source.batch2.native_readback(args.root,[dict(path=str(audit_path),sha256=sha256_file(audit_path))])
    chosen=[d for d in days if d<='2024-03-29'] if is_pilot else days
    selected_pool=pool.loc[pool.date.isin(chosen)].copy()
    selected_formal=formal.loc[formal.date.isin(chosen)].copy()
    for day,g in selected_formal.groupby('date'):
        if source.batch2.base.content_hash(sorted(g.code))!=metadata['pool_keys_sha256'][day]:
            raise ValueError('formal PIT stock keys differ from signed metadata')
    with phase(times,'ETF_acquisition'):
        flows,flow_sources=primitives(args,chosen,'etf') if 'pressure' in args.families else (pd.DataFrame(columns=['date','etf','net_flow']),[])
    with phase(times,'stock_minute_acquisition'):
        endpoints,minute_sources=primitives(args,[d for d in chosen if d>='2024-01-02'],'lead') if 'lead' in args.families else (pd.DataFrame(columns=['date','code','ret']),[])
    with phase(times,'column_computation'):
        stock,market,extra=panels(raw,chosen,selected_pool,flows,endpoints,weights,etf_minutes,
                                 announcement_events,metadata,args.families)
        stock=stock.loc[stock.date.ge('2024-01-02')].reset_index(drop=True)
        market=market.loc[market.date.ge('2024-01-02')].reset_index(drop=True)
    with phase(times,'independent_prefixes'):
        oracle=Oracle(raw,chosen,selected_pool,flows,endpoints,weights,etf_minutes,announcement_events,metadata)
        checks=verify_prefixes(stock,market,selected_formal,oracle,endpoints,extra.get('selection'))
    with phase(times,'future_and_raw_checks'):
        from verify_factor_candidates_batch3b_checks import raw_checks,future_checks
        with phase(times,'raw_source_checks'):
            raw_proof=raw_checks(args,checks['stock_samples'],flows,endpoints,etf_minutes)
        future_args=(raw,chosen,selected_pool,stock,market,flows,endpoints,weights,etf_minutes,
                     announcement_events,metadata,checks['stock_samples'],args.families)
        future_trials={}
        if is_pilot:
            for cores in (4,8,16):
                with phase(times,'future_checks_'+str(cores)):
                    future_trials[cores]=future_checks(*future_args,workers=cores-1)
            if future_trials[4]['checks']!=future_trials[8]['checks'] or future_trials[4]['checks']!=future_trials[16]['checks']:
                raise ValueError('future-check worker configurations differ')
            future_measured_cores,future_cores=future_configuration(future_trials,times)
            future=future_trials[future_measured_cores]
            times['future_checks']=dict(times['future_checks_'+str(future_measured_cores)],
                derived_from=['future_checks_'+str(future_measured_cores)])
        else:
            future_cores=gate['future_cores']
            with phase(times,'future_checks'):
                future=future_checks(*future_args,workers=future_cores-1)
    from verify_factor_candidates_batch3b_checks import correlations,correlation_input
    comparison=None
    if getattr(args,'preregister',PRE) != PRE:
        with phase(times,'prior_version_comparison'):
            if metadata.get('congestion_policy')=='round16_interval':
                from factor_candidates_batch3b_round16 import compare
                comparison=compare(market,extra['event_reasons'])
            else:
                comparison=prior_event_comparison(stock,market)
    with phase(times,'correlation_source_read'):
        additional=getattr(args,'additional_correlation_sources',[])
        prepared=(correlation_input(stock,market,extra_manifests=additional) if additional
                  else correlation_input(stock,market))
    if is_pilot:
        trials={}
        for cores in (4,8,16):
            with phase(times,'correlations_'+str(cores)):
                trials[cores]=correlations(stock,market,workers=cores-1,prepared=prepared)
        if trials[4]['pairs']!=trials[8]['pairs'] or trials[4]['pairs']!=trials[16]['pairs']:
            raise ValueError('correlation worker configurations differ')
        correlation_cores=min(trials,key=lambda c:times['correlations_'+str(c)]['wall_seconds'])
        corr=trials[correlation_cores]
        times['correlations']=dict(wall_seconds=times['correlation_source_read']['wall_seconds']+times['correlations_'+str(correlation_cores)]['wall_seconds'],
            cpu_seconds=times['correlation_source_read']['cpu_seconds']+times['correlations_'+str(correlation_cores)]['cpu_seconds'],
            derived_from=['correlation_source_read','correlations_'+str(correlation_cores)])
    else:
        correlation_cores=gate['correlation_cores']
        with phase(times,'correlations'):
            corr=correlations(stock,market,workers=correlation_cores-1,prepared=prepared)
        times['correlations']['wall_seconds']+=times['correlation_source_read']['wall_seconds']
        times['correlations']['cpu_seconds']+=times['correlation_source_read']['cpu_seconds']
    del prepared
    failed=set(checks['failed'])|set(future['failed'])
    if not is_pilot:
        failed.update(gate.get('excluded_columns',[]))
    failed,pending=column_admission(stock,market,failed,pilot=is_pilot)
    missing_report=missing(stock,market)
    unpublished=failed|pending
    accepted_stock=stock.drop(columns=[c for c in unpublished if c in stock])
    accepted_market=market.drop(columns=[c for c in unpublished if c in market])
    for table in (accepted_stock,accepted_market):
        for c in [c for c in table if c.startswith('VAR-')]:table[c]=table[c].astype('float64')
    with phase(times,'publication_readback'):
        manifest=values(args,('pilot-' if is_pilot else 'values-')+args.attempt,accepted_stock,accepted_market)
    output=dict(status='column_failures' if failed else 'verified',account='wangly',code_sha=args.revision,
        started_at=started,completed_at=source.common.moment().isoformat(),wall_seconds=time.perf_counter()-wall,
        phases=times,preflight=preflight,source_manifest_sha256=publication['manifest_sha256'],
        records=manifest['records'],accepted=[r['variant_id'] for r in manifest['records'] if r['variant_id'] not in failed],
        failed=sorted(failed),pending_finite_full_period=sorted(pending),
        blocked=[c for c in manifest['blocked'] if c not in failed],prefixes=checks,raw_checks=raw_proof,future=future,
        missing=missing_report,correlations=corr['pairs'],high_correlation=corr['high'],market_shared=corr['market_shared'],
        measured_max_abs_corr=corr['max_abs_by_new_column'],correlation_sources=corr['sources'],
        event_audit=audit,event_reasons=extra.get('event_reasons'),suspension_proof=suspension,
        prior_version_comparison=comparison,
        primitive_files=[r['file'] for r in flow_sources+minute_sources],
        rows=len(stock),days=stock.date.nunique(),generated_value_bytes=sum(x['bytes'] for x in manifest['files']))
    if 'pressure' in args.families and getattr(args,'require_complete_primitives',False):
        from factor_candidates_batch3b_round16 import pressure_quality
        output['pressure_source_quality']=pressure_quality(flows)
    if is_pilot:
        ratio=764/len(chosen);formal_ratio=3517578/len(stock)
        etf_floor=(read_json(args.root/'runs/etf-source-r01/source-gate.json')['acquisition_estimates']['longest_day_seconds']
            if 'pressure' in args.families and not getattr(args,'require_complete_primitives',False) else 0.)
        lead_floor=read_json(args.root/'runs/lead-source-r01/lead-source-gate.json')['full_stock_minute_acquisition_seconds'] if 'lead' in args.families else 0.
        components=dict(input_publication=publication['publication_wall_seconds'],
            input_read=times['input_read']['wall_seconds'],
            ETF_acquisition=max(etf_floor,times['ETF_acquisition']['wall_seconds']*ratio),
            stock_minute_acquisition=max(lead_floor,times['stock_minute_acquisition']['wall_seconds']*formal_ratio),
            column_computation=times['column_computation']['wall_seconds']*ratio,
            independent_prefixes=times['independent_prefixes']['wall_seconds']*formal_ratio,
            future_and_raw_checks=(times['raw_source_checks']['wall_seconds']+times['future_checks']['wall_seconds'])*formal_ratio
                *11/len({r['date'] for r in checks['stock_samples']}),
            future_tuning_once=sum(times['future_checks_'+str(c)]['wall_seconds'] for c in (4,8,16))-times['future_checks']['wall_seconds'],
            correlations=times['correlations']['wall_seconds']*formal_ratio,
            publication_readback=times['publication_readback']['wall_seconds']*formal_ratio,
            cleanup_and_recovery_reserve=600.)
        if comparison is not None:
            components['prior_version_comparison']=times['prior_version_comparison']['wall_seconds']*formal_ratio
        projected=sum(components.values())
        admitted=bool(output['accepted']) and projected<=21600
        duration=dict(code_sha=args.revision,projected_full_seconds=projected,components=components,
            future_cores=future_cores,future_measured_cores=future_measured_cores,future_sample_date_bound=11,
            observed_future_sample_dates=len({r['date'] for r in checks['stock_samples']}),
            future_worker_trials={str(c):dict(times['future_checks_'+str(c)],workers=future_trials[c]['workers'],
                jobs=len(future_trials[c]['jobs'])) for c in (4,8,16)},
            correlation_cores=correlation_cores,worker_trials={str(c):times['correlations_'+str(c)] for c in (4,8,16)},
            limit_seconds=21600,full_run_admitted=admitted,excluded_columns=sorted(failed),
            pending_finite_full_period=sorted(pending),
            status=('passed_with_column_failures' if failed else 'passed') if admitted else 'stopped_before_full_run',
            basis='complete warmup plus Q1 pilot; cold-source long-tail floors retained; validation scales by formal rows')
        durable_json(args.root/('duration-'+args.attempt+'.json'),duration)
        output['duration']=duration
    path=args.root/(('pilot-acceptance-' if is_pilot else 'acceptance-')+args.attempt+'.json')
    durable_json(path,clean(output))
    source.batch2.native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    if not is_pilot and not failed:
        durable_json(args.root/'COMPLETE.json',dict(status='verified',code_sha=args.revision,
            accepted=output['accepted'],acceptance=dict(path=str(path),sha256=sha256_file(path)),
            manifest=dict(path=str(args.root/('values-'+args.attempt)/'manifest.json'),
                          sha256=sha256_file(args.root/('values-'+args.attempt)/'manifest.json'))))
        source.batch2.native_readback(args.root,[dict(path=str(args.root/'COMPLETE.json'),
                                                      sha256=sha256_file(args.root/'COMPLETE.json'))])
    print(json.dumps(dict(status=output['status'],rows=len(stock),path=str(path))),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=['seal','gate','run'])
    parser.add_argument('--revision',required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--input-root',type=Path,required=True)
    parser.add_argument('--capacity',type=Path,required=True)
    parser.add_argument('--prefix-result',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--model-release-notice-at',required=True)
    parser.add_argument('--families',nargs='+',choices=['pressure','lead','events'],default=['pressure','lead','events'])
    parser.add_argument('--attempt',default='r01')
    parser.add_argument('--preregister',type=Path,default=PRE)
    parser.add_argument('--event-classification-policy',choices=['strict','round15_title'],default='strict')
    parser.add_argument('--primitive-roots',type=Path,nargs='*',default=[])
    parser.add_argument('--require-complete-primitives',action='store_true')
    parser.add_argument('--reuse-short-event-run',action='store_true',
                        help='Use the signed under-30-minute prior EVENT full run instead of a new timing pilot')
    parser.add_argument('--additional-correlation-sources',nargs='*',default=[],
                        help='Accepted value manifest path#SHA256 bindings; duplicate variant IDs use the earlier source')
    a=parser.parse_args();set_read_cache_policy(drop_cache=True);pa.set_cpu_count(1);pa.set_io_thread_count(1)
    if a.stage=='seal':admission(a);seal(a)
    else:execute(a)
