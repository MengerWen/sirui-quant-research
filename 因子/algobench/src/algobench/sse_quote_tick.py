"""Offline XSHG quote evidence from immutable PIT reference and retained L2."""
from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import yaml
from .anchors.sse_reference import sha256
from .formal_price_units import resolve_quote_tick_metadata, SSE_RULE_CATALOG
from .formal_quote_tick_daily_validation import validate_daily_quote_ticks, DAILY_PRICE_COLUMNS, DAILY_ACTIVITY_COLUMNS
from .formal_quote_tick_evidence import load_rqdata_tick_size_evidence

SCHEMA='sse-quote-tick-reference-v1'
EXEMPTION_CATALOG=SSE_RULE_CATALOG.with_name('sse_quote_tick_exemptions_v1.yaml')


def build_validation(root,day,*,l2_measurement,exemptions=None):
    """Reuse at most 20 trading days; unknown zero limits fail closed."""
    root=Path(root)
    manifest=json.loads((root/'manifest.json').read_text())
    days=[d for d in manifest['dates'] if d<=day][-20:]
    bars=[]; members=[]; inputs=[]
    for month in sorted(set(d[:7] for d in days)):
        for item in manifest['months'][month]['files']:
            if item['dataset'] not in ('daily_bar','universe'):continue
            path=root/item['path']
            if sha256(path)!=item['sha256']:raise ValueError('XSHG quote source hash differs')
            f=pd.read_parquet(path);f=f.loc[f.date.isin(days)].copy()
            (bars if item['dataset']=='daily_bar' else members).append(f)
            inputs.append(dict(path=str(path),sha256=item['sha256']))
    universe=pd.concat(members,ignore_index=True)
    target=universe.loc[universe.date.eq(day)]
    codes=target.code.astype(str).tolist()
    bars=pd.concat(bars,ignore_index=True)
    bars['code']=bars.order_book_id.astype(str).str[:6]
    bars=bars.loc[bars.code.isin(codes)].copy()
    for column in (*DAILY_PRICE_COLUMNS,*DAILY_ACTIVITY_COLUMNS):bars[column]=pd.to_numeric(bars[column],errors='raise')
    metadata={(str(r.date),str(r.code)):resolve_quote_tick_metadata(date=r.date,code=r.code,exchange='XSHG')
        for r in universe.loc[universe.code.isin(codes)].itertuples(index=False)}
    catalog=yaml.safe_load(EXEMPTION_CATALOG.read_text(encoding='utf-8'))
    if catalog['schema_version']!='sse-quote-tick-exemptions-v1':raise ValueError('XSHG exemption catalog schema differs')
    reasons={(r['date'],r['code']):r['reason'] for r in catalog['entries']}
    reasons.update(exemptions or {})
    calendar=manifest['dates']
    if manifest.get('source_calendar'):
        source=manifest['source_calendar']
        if sha256(source['path'])!=source['sha256']:raise ValueError('quote trading calendar hash differs')
        calendar=sorted(pd.read_parquet(source['path']).date.astype(str).unique())
        inputs.append(dict(path=source['path'],sha256=source['sha256']))
    # The five-day IPO exception follows the official rule and trading calendar,
    # never the presence or absence of a daily bar or a zero limit price.
    for row in target.itertuples(index=False):
        for first in [d for d in calendar if d>=row.listed_date][:5]:
            if row.listed_date>=calendar[0]: reasons[(first,row.code)]='ipo_first_five_days'
    rq=load_rqdata_tick_size_evidence(codes)
    validation=validate_daily_quote_ticks(bars,metadata,target_date=day,rqdata_tick_sizes=rq.tick_sizes,
        expected_codes=codes,exemption_reasons=reasons)
    failures=list(validation.failures)
    if l2_measurement['date']!=day or l2_measurement['pilot']:raise ValueError('quote source date/scope differs')
    if l2_measurement['quote_alignment_failure_count']: failures.append('l2_quote_grid_failure')
    validation=replace(validation,failures=tuple(failures),rqdatac_version=rq.version,rqdatac_basic_sha256=rq.basic_sha256,
        rqdata_license_source=rq.license_source,credential_present=rq.credential_present,
        source_evidence=dict(exchange='XSHG',reference_manifest_sha256=sha256(root/'manifest.json'),
            rule_catalog_sha256=sha256(SSE_RULE_CATALOG),input_files=inputs,l2_measurement=l2_measurement,
            exemption_catalog_sha256=sha256(EXEMPTION_CATALOG),
            exemption_catalog_path=str(EXEMPTION_CATALOG),history_dates=days,rule_clause_exemptions=['3.3.13','6.1.6']))
    return dict(schema_version=SCHEMA,exchange='XSHG',date=day,expected_codes=sorted(codes),
        quote_tick_daily_validation=validation.as_payload())
