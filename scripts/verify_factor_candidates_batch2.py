"""Independent scalar prefixes, causal checks and complete batch 2 correlations."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
import json
import math
import multiprocessing as mp
from pathlib import Path
import statistics

import numpy as np
import pandas as pd
import factor_candidates_batch2 as functions
import run_factor_candidates_batch1a as base
from algobench.anchors.rqdata_fetch import _sha256_file

_CORR_STOCK = None
_CORR_MARKET = None
_MARKET_COLUMNS = None


def finite(x):
    return x is not None and pd.notna(x) and math.isfinite(float(x))


def clean(value):
    if isinstance(value, dict):
        return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (np.integer, np.bool_)):
        return value.item()
    if isinstance(value, (float, np.floating)):
        return float(value) if finite(value) else None
    return value


def equal(a, b):
    return bool(np.isclose(a, b, rtol=1e-6, atol=1e-8, equal_nan=True))


def scalar_z(current, history, minimum=40):
    values = [float(v) for v in history if finite(v)]
    if not finite(current) or len(values) < minimum or len(values) < 2:
        return math.nan
    average = math.fsum(values)/len(values)
    deviation = math.sqrt(math.fsum((v-average)**2 for v in values)/(len(values)-1))
    return (current-average)/deviation if deviation > 0 else math.nan


def stock_oracle(frame, day, column, days, peer_frame=None):
    g = frame.set_index('date').reindex(days)
    i = days.index(day)
    number = int(column[-2:])
    family = 'PREV-CLOSE' if 'PREV-CLOSE' in column else 'CLOSE-CONCENTRATION'
    def observed(j, name):
        if j < 0 or pd.isna(g.is_suspended.iloc[j]) or bool(g.is_suspended.iloc[j]):
            return math.nan
        v = g[name].iloc[j]
        return float(v) if finite(v) else math.nan
    name = 'prev_offset' if family == 'PREV-CLOSE' else 'close_ratio'
    current = observed(i-1, name)
    if number == 1:
        return current
    if number == 2:
        if not finite(current) or pd.isna(g.industry.iloc[i]):
            return math.nan
        industry = g.industry.iloc[i]
        peers = peer_frame.loc[peer_frame.date.eq(day) & peer_frame.industry.eq(industry)]
        old = peer_frame.loc[peer_frame.date.eq(days[i-1]) & peer_frame.code.isin(peers.code)] if i else peer_frame.iloc[:0]
        values = [float(r[name]) for r in old.to_dict('records') if r['code'] != g.code.iloc[i]
                  and pd.notna(r['is_suspended']) and not r['is_suspended'] and finite(r[name])]
        return current-statistics.median(values) if len(values) >= 5 else math.nan
    if number == 3:
        return scalar_z(current, [observed(j, name) for j in range(max(0, i-61), i-1)])
    if number == 4:
        history = [observed(j, 'amount') for j in range(max(0, i-21), i-1)]
        history = [v for v in history if finite(v)]
        numerator = observed(i-1, 'auction_amount')
        return numerator/(math.fsum(history)/len(history)) if len(history) >= 15 and finite(numerator) and math.fsum(history) > 0 else math.nan
    if number == 5:
        history = [observed(j, 'close_ratio') for j in range(max(0, i-21), i-1)]
        history = [v for v in history if finite(v)]
        return current-statistics.median(history) if len(history) >= 15 and finite(current) else math.nan
    if number == 6:
        offset = observed(i-1, 'prev_offset')
        return current*(1 if offset > 0 else -1 if offset < 0 else 0) if finite(current) and finite(offset) else math.nan
    raise ValueError('unsupported stock oracle column: '+column)


def market_oracle(frame):
    rows = frame.to_dict('records')
    output = {functions.vid(f,n):math.nan for f,ns in [('BREADTH-ONESIDED',[1,3]),('BREADTH-SECTOR',[1]),('STYLE-ROTATION',[1,3,4,5])] for n in ns}
    returns, prior, cap_weight, by_industry = [], [], [], {}
    def mean(v):
        return math.fsum(v)/len(v)
    for r in rows:
        valid = r['early_volume'] > 0 and r['early_open'] > 0 and r['early_close'] > 0
        ret = r['early_close']/r['early_open']-1 if valid else math.nan
        old = r['early_close']/r['prev_close']-1 if valid and r['prev_close'] > 0 else math.nan
        if finite(ret):
            returns.append(ret)
            if finite(r['cap']) and r['cap'] > 0:
                cap_weight.append((ret, r['cap']))
        if finite(old):
            prior.append(old)
        if pd.notna(r['industry']):
            by_industry.setdefault(r['industry'], []).append((r['code'], r['cap'], r['momentum'], ret))
    if len(returns)*10 >= len(rows)*9:
        output[functions.vid('BREADTH-ONESIDED',1)] = abs(mean([1 if r > 0 else -1 if r < 0 else 0 for r in returns]))
    if len(prior)*10 >= len(rows)*9:
        output[functions.vid('BREADTH-ONESIDED',3)] = abs(mean([1 if r > 0 else -1 if r < 0 else 0 for r in prior]))
    if len(cap_weight)*10 >= len(rows)*9:
        weighted = math.fsum(r*c for r,c in cap_weight)/math.fsum(c for _,c in cap_weight)
        spread = (mean([r for r,_ in cap_weight])-weighted)*10000
        output[functions.vid('STYLE-ROTATION',4)] = spread
        output[functions.vid('STYLE-ROTATION',5)] = abs(spread)
    sector, size, winners = [], [], []
    expected_sector, expected_size, expected_winners = 0, 0, 0
    for members in by_industry.values():
        if len(members) >= 5:
            expected_sector += 1
            good = [r[3] for r in members if finite(r[3])]
            if len(good)*10 >= len(members)*9:
                sector.append(statistics.median(good))
        for position, values in ((1,size),(2,winners)):
            fixed = [r for r in members if finite(r[position]) and (position != 1 or r[position] > 0)]
            if len(fixed) < 10:
                continue
            if position == 1:
                expected_size += 1
            else:
                expected_winners += 1
            fixed.sort(key=lambda r:(r[position],r[0]))
            n = len(fixed)*3//10
            low = [r[3] for r in fixed[:n] if finite(r[3])]
            high = [r[3] for r in fixed[-n:] if finite(r[3])]
            if n >= 3 and len(low)*10 >= n*9 and len(high)*10 >= n*9:
                values.append((mean(low)-mean(high))*10000 if position == 1 else (mean(high)-mean(low))*10000)
    if expected_sector and len(sector)*10 >= expected_sector*9:
        center = statistics.median(sector)
        output[functions.vid('BREADTH-SECTOR',1)] = statistics.median([abs(v-center) for v in sector])*10000
    for n, values, expected in ((1,size,expected_size),(3,winners,expected_winners)):
        if expected and len(values)*10 >= expected*9:
            output[functions.vid('STYLE-ROTATION',n)] = mean(values)
    output['date'] = rows[0]['date']
    return output


def independent_lead(pairs):
    future, future_next, cash, cash_next = pairs.T
    def centered(x):
        return x-math.fsum(map(float,x))/len(x)
    def cross(x,y):
        return math.fsum(float(a)*float(b) for a,b in zip(x,y))
    f,fn,s,sn = map(centered, (future,future_next,cash,cash_next))
    def corr(x,y):
        denominator = cross(x,x)*cross(y,y)
        return cross(x,y)/math.sqrt(denominator) if denominator > 0 else math.nan
    def increment(y,a,b):
        yy,aa,ab,bb,ay,by = cross(y,y),cross(a,a),cross(a,b),cross(b,b),cross(a,y),cross(b,y)
        if yy <= 0:
            return math.nan
        gram = np.array([[aa,ab],[ab,bb]])
        rhs = np.array([ay,by])
        coefficients = np.linalg.pinv(gram)@rhs
        full = float(coefficients@rhs)/yy
        restricted = ay*ay/(aa*yy) if aa > 0 else 0.
        return full-restricted
    return corr(f,sn)-corr(s,fn), increment(sn,s,f)-increment(fn,f,s)


def futures_oracle(pairs, days):
    out = pd.DataFrame({'date':days})
    for symbol, first in [('IC',1),('IM',4)]:
        primary, regressions = [], []
        for i in range(len(days)):
            valid = [pairs[d][symbol] for d in days[max(0,i-20):i] if pairs[d][symbol] is not None]
            a,b = independent_lead(np.concatenate(valid)) if len(valid) >= 15 else (math.nan,math.nan)
            primary.append(a)
            regressions.append(b)
        out[functions.vid('FUTLEAD-DOMINANCE',first)] = primary
        out[functions.vid('FUTLEAD-DOMINANCE',first+1)] = [scalar_z(v,primary[max(0,i-60):i]) for i,v in enumerate(primary)]
        out[functions.vid('FUTLEAD-DOMINANCE',first+2)] = regressions
    return out


def correlation_pair(pair):
    a,b = pair
    source = _CORR_MARKET if a in _MARKET_COLUMNS and b in _MARKET_COLUMNS else _CORR_STOCK
    values = source[[a,b]].dropna()
    r = values[a].corr(values[b])
    return dict(left=a, right=b, n=len(values), r=float(r) if finite(r) else None,
                above_095=bool(abs(r) > .95) if finite(r) else False,
                denominator='dates' if source is _CORR_MARKET else 'stock_days')


def stock_samples(pool):
    choices = []
    candidates = [pool.loc[pool.is_suspended & pool.date.ge('2024-04-01')],
                  pool.loc[pool.date.eq(pool.listed_date)],
                  pool.loc[pool.close.eq(pool.limit_up) | pool.close.eq(pool.limit_down)]]
    labels = ['suspension','new_listing','price_limit']
    for label,frame in zip(labels,candidates):
        if frame.empty:
            raise ValueError('required stock oracle sample missing: '+label)
        r = frame.sort_values(['date','code']).iloc[0]
        choices.append(dict(date=r.date, code=r.code, kind=label))
    for r in pool.loc[pool.date.eq(pool.date.max())].sort_values('code').itertuples():
        if (r.date,r.code) not in {(x['date'],x['code']) for x in choices}:
            choices.append(dict(date=r.date,code=r.code,kind='ordinary'))
        if len(choices) == 10:
            break
    return choices


def choose_dates(series, days):
    first = next((d for d,v in zip(days,series) if finite(v)), days[0])
    holiday = next(d for a,d in zip(days,days[1:]) if (pd.Timestamp(d)-pd.Timestamp(a)).days > 3)
    chosen = list(dict.fromkeys([first,holiday,*[days[i] for i in np.linspace(0,len(days)-1,12,dtype=int)]]))
    return chosen[:10]


def signed_market_gap(market):
    acceptance = json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1a-gap-acceptance.json').read_text(encoding='utf-8'))
    parts = []
    for root,expected,keep in [(acceptance['server_root'],acceptance['identities']['r02_manifest_sha256'],[1,2]),
         (str(Path(acceptance['server_root']).with_name('fc-batch1a-20261102-r01')),acceptance['identities']['r01_manifest_sha256'],[4])]:
        path = Path(root)/'values/manifest.json'
        if _sha256_file(path) != expected:
            raise ValueError('signed MARKET-GAP source manifest differs')
        m = json.loads(path.read_text())
        r = next(x for x in m['files'] if Path(x['path']).name == 'market.parquet')
        table = base.read_checked(r)
        mapping = {row['shared_market_column']:row['variant_id'] for row in m['records']
                   if row.get('shared_market_column') and row['variant_id'] in {f'VAR-MARKET-GAP-001-{n:02d}' for n in keep}}
        parts.append(table[['date',*mapping]].rename(columns=mapping))
    other = parts[0].merge(parts[1],on='date',validate='one_to_one')
    merged = market.merge(other,on='date',validate='one_to_one')
    column = functions.vid('BREADTH-ONESIDED',3)
    if column not in merged:
        return dict(applicable=False, reason='BREADTH-ONESIDED-03 excluded by C')
    result = []
    for n in [1,2,4]:
        name = f'VAR-MARKET-GAP-001-{n:02d}'
        f = merged[[column,name]].dropna()
        value = f[column].corr(f[name])
        result.append(dict(left=column,right=name,n=len(f),r=float(value) if finite(value) else None,
                           above_095=bool(abs(value) > .95) if finite(value) else False))
    return dict(applicable=True,pairs=result)


def raw_minute_checks(args, samples, market_dates, days, primitives):
    from check_factor_candidates_round12 import SignedMinutes
    full = SignedMinutes('full',args.hot/'verify-raw')
    prior = SignedMinutes('prior',args.hot/'verify-raw')
    coverage = {Path(r['path']).stem:r for r in full.json('coverage_index.json')['files']}
    selected = {}
    for sample in samples:
        i = days.index(sample['date'])
        if i:
            selected.setdefault(days[i-1],set()).add(sample['code'])
    originals, suffix, schemas = [], [], set()
    expected = primitives.set_index(['date','code'])
    for day in sorted(set(selected)|set(market_dates)):
        index = full.frame(coverage[day]['path'])
        for (run_id,relative),rows in index.loc[index.status.isin(['prior','returned'])].groupby(['run_id','path']):
            source = prior if run_id == prior.root.name else full
            wanted = rows.rq_code if day in market_dates else [c for c in rows.rq_code if c[:6] in selected.get(day,set())]
            if not len(wanted):
                continue
            bars = source.frame(relative,columns=['rq_code','timestamp','open','close','volume','total_turnover'],codes=wanted)
            schemas.add(tuple(bars.attrs['source_columns']))
            if day in market_dates:
                before = functions.minute_summary(bars,day)
                altered = bars.copy()
                altered.loc[pd.to_datetime(altered.timestamp).ge(pd.Timestamp(day+' 09:36')),['open','close','volume','total_turnover']] *= 997
                after = functions.minute_summary(altered,day)
                names = ['code','early_open','early_close','early_volume']
                pd.testing.assert_frame_equal(before[names],after[names],check_exact=True)
                suffix.append(dict(date=day,source=str(source.root/relative),stocks=len(before),passed=True))
            for rq_code,group in bars.loc[bars.rq_code.str[:6].isin(selected.get(day,set()))].groupby('rq_code'):
                if len(group) != 240:
                    continue
                group = group.copy()
                group['clock'] = pd.to_datetime(group.timestamp).dt.strftime('%H:%M')
                group = group.set_index('clock')
                amount = math.fsum(map(float,group.total_turnover))
                volume = math.fsum(map(float,group.volume))
                price = float(group.loc['14:58' if group.loc['14:58','volume'] > 0 else '14:57','close'])
                values = dict(amount=amount if volume > 0 and amount > 0 else math.nan,
                    auction_amount=float(group.loc['15:00','total_turnover']) if volume > 0 and amount > 0 else math.nan,
                    close_ratio=float(group.loc['15:00','total_turnover'])/amount if volume > 0 and amount > 0 else math.nan,
                    prev_offset=(float(group.loc['15:00','close'])/price-1)*10000 if volume > 0 and amount > 0 and price > 0 else math.nan)
                actual = expected.loc[(day,rq_code[:6])]
                passed = all(equal(actual[c],v) for c,v in values.items())
                originals.append(dict(date=day,code=rq_code[:6],passed=passed,expected=values))
                if not passed:
                    raise ValueError('raw minute independent summary differs')
    return clean(dict(raw_previous_day=originals,actual_after_0935_suffix=suffix,source_schemas=[list(s) for s in schemas],
        last_trade_event_time_available=any(any('trade_time' in c or 'event_time' in c for c in s) for s in schemas)))


def verify(args, manifest, stock, market, primitives, pairs, raw, all_days, pool, market_input):
    global _CORR_STOCK, _CORR_MARKET, _MARKET_COLUMNS
    days = manifest['calendar']
    columns = [r['variant_id'] for r in manifest['records']]
    market_columns = [r['variant_id'] for r in manifest['records'] if r['scope'] == 'market']
    stock_columns = [c for c in columns if c not in market_columns]
    checks, future, failed = [], [], set()
    joined = pool.merge(primitives,on=['date','code'],how='left',validate='one_to_one')
    samples = stock_samples(pool)
    groups = {c:g for c,g in joined.loc[joined.code.isin([r['code'] for r in samples])].groupby('code')}
    indexed = stock.set_index(['date','code'])
    # Peer lookup is restricted before the scalar path, keeping the all-market pool fixed.
    peer_lookup = {}
    for sample in samples:
        industry = pool.loc[pool.date.eq(sample['date']) & pool.code.eq(sample['code']),'industry'].iloc[0]
        peer_codes = set(pool.loc[pool.date.eq(sample['date']) & pool.industry.eq(industry),'code'])
        peer_codes.add(sample['code'])
        peer_lookup[(sample['date'],sample['code'])] = joined.loc[joined.code.isin(peer_codes)]
    for column in stock_columns:
        for sample in samples:
            day,code = sample['date'],sample['code']
            expected = stock_oracle(groups[code],day,column,days,peer_lookup[(day,code)])
            actual = indexed.loc[(day,code),column]
            passed = equal(actual,expected)
            checks.append(dict(variant=column,**sample,actual=actual,expected=expected,passed=passed))
            if not passed:
                failed.add(column)
            altered = groups[code].copy()
            names = ['close_ratio','amount','auction_amount','prev_offset','early_open','early_close','early_volume']
            altered.loc[altered.date.ge(day),names] *= 997
            if column.endswith('-02'):
                peers = peer_lookup[(day,code)].copy()
                peers.loc[peers.date.ge(day),names] *= 997
                parent = column[:-2]+'01'
                values = []
                for peer_code,g in peers.groupby('code'):
                    v = functions.stock_temporal(g,days,{parent}).loc[day,parent]
                    industry = g.loc[g.date.eq(day),'industry']
                    if not industry.empty:
                        values.append(dict(date=day,code=peer_code,industry=industry.iloc[0],**{parent:v}))
                cross = functions.stock_cross(pd.DataFrame(values),{column}).set_index('code')
                unchanged = equal(cross.loc[code,column],actual)
            else:
                changed = functions.stock_temporal(altered,days,{column})
                unchanged = equal(changed.loc[day,column],actual)
            future.append(dict(variant=column,date=day,code=code,today_all_minutes_and_future_unchanged=unchanged))
            if not unchanged:
                failed.add(column)
    independent = pd.DataFrame({'date':days})
    if market_input is not None:
        with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
            values = list(executor.map(market_oracle,(g for _,g in market_input.groupby('date',sort=True)),chunksize=1,buffersize=30))
        independent = pd.DataFrame(values)
        for family in ['BREADTH-ONESIDED','BREADTH-SECTOR','STYLE-ROTATION']:
            source = independent[functions.vid(family,1)].tolist()
            independent[functions.vid(family,2)] = [scalar_z(v,source[max(0,i-60):i]) for i,v in enumerate(source)]
    independent = independent.merge(futures_oracle(pairs,days),on='date',validate='one_to_one').set_index('date')
    current = market.set_index('date')
    market_dates = set()
    future_leads = {}
    for column in market_columns:
        for day in choose_dates(current[column].tolist(),days):
            if 'FUTLEAD' not in column:
                market_dates.add(day)
            actual,expected = current.loc[day,column],independent.loc[day,column]
            passed = equal(actual,expected)
            checks.append(dict(variant=column,date=day,actual=actual,expected=expected,passed=passed))
            if not passed:
                failed.add(column)
            i = days.index(day)
            if 'FUTLEAD' in column:
                if day not in future_leads:
                    changed_pairs = {d:{s:None if a is None else a.copy() for s,a in v.items()} for d,v in pairs.items()}
                    for later in days[i:]:
                        for symbol in ['IC','IM']:
                            if changed_pairs[later][symbol] is not None:
                                changed_pairs[later][symbol] *= 997
                    prefix = days[max(0,i-80):i+1]
                    future_leads[day] = functions.futures_history(changed_pairs,prefix).set_index('date').loc[day]
                recomputed = future_leads[day][column]
            else:
                altered = market.copy()
                later = altered.date.gt(day)
                numeric = altered.select_dtypes('number').columns
                altered.loc[later,numeric] *= 997
                recomputed = functions.market_history(altered).set_index('date').loc[day,column]
            unchanged = equal(recomputed,actual)
            future.append(dict(variant=column,date=day,future_unchanged=unchanged,
                               after_0935='early primitive is tested against actual minute suffix perturbation'))
            if not unchanged:
                failed.add(column)
    missing = []
    for r in manifest['records']:
        c = r['variant_id']
        if r['scope'] == 'market':
            groups_for_missing = [(name,year,g) for name in ['sse','szse'] for year,g in market.groupby(market.date.str[:4])]
        else:
            groups_for_missing = [(name,year,g) for (name,year),g in stock.groupby(['market',stock.date.str[:4]])]
        for name,year,g in groups_for_missing:
            missing.append(dict(variant=c,market=name,year=year,rows=len(g),missing=int(g[c].isna().sum()),
                                rate=float(g[c].isna().mean()),denominator='dates' if r['scope']=='market' else 'stock_days'))
    _CORR_STOCK = stock[['date','code',*stock_columns]].merge(market[['date',*market_columns]],on='date',validate='many_to_one')
    _CORR_MARKET = market[['date',*market_columns]]
    _MARKET_COLUMNS = set(market_columns)
    with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
        correlations = list(executor.map(correlation_pair,combinations(columns,2),chunksize=1,buffersize=30))
    broadcast = _CORR_STOCK.groupby('date')[market_columns].nunique(dropna=False).eq(1).all().all()
    if not broadcast:
        failed.update(market_columns)
    gap = signed_market_gap(market) if functions.vid('BREADTH-ONESIDED',3) in market_columns else dict(applicable=False,reason='excluded by C')
    minute_checks = raw_minute_checks(args,samples,market_dates,days,primitives)
    _CORR_STOCK = _CORR_MARKET = None
    return clean(dict(status='verified' if not failed else 'column_failures',records=manifest['records'],
        accepted=[c for c in columns if c not in failed],failed=sorted(failed),blocked=manifest['blocked'],
        manual=checks,future=future,missing=missing,correlations=correlations,
        high_correlation=[r for r in correlations if r['above_095']],market_gap=gap,
        market_broadcast=bool(broadcast),rows=len(stock),days=len(days),stock_samples=samples,minute_checks=minute_checks,
        oracle_contract='scalar prefixes of daily primitives, independent sums/median/sample stdev and centered normal equations; raw previous-day minute summaries independently recomputed for the selected stock samples'))
