"""Independent scalar prefix oracles for the nine frozen batch3b columns."""
from __future__ import annotations

from bisect import bisect_right
import math
import statistics

import numpy as np
import pandas as pd

from verify_factor_candidates_batch2 import scalar_z, clean
from verify_factor_candidates_batch1c import equal


class Oracle:
    def __init__(self, raw, days, pool, flows, endpoints, weights, etf_minutes, events, metadata):
        self.raw = {c:g.set_index('date').reindex(days) for c,g in raw.groupby('code',sort=False)}
        self.days, self.pool, self.weights = days, pool, weights
        self.pool_days = {c:set(g.date) for c,g in pool.groupby('code',sort=False)}
        self.flows = flows.reindex(columns=['date','etf','net_flow']).set_index(['date','etf']).net_flow
        self.returns = endpoints.reindex(columns=['date','code','ret']).set_index(['date','code']).ret
        self.etf = etf_minutes.reindex(columns=['date','code','ret','early_amount']).set_index(['date','code'])
        self.events, self.metadata = events, metadata
        self.pressure_cache, self.delta_cache, self.congestion_cache = {}, {}, {}
        self.weight_cache = {}

    def weights_at(self, day, etfs):
        key = day, tuple(etfs)
        if key in self.weight_cache:
            return self.weight_cache[key]
        cutoff = (pd.Period(day,'M')-2).end_time.date().isoformat()
        result = {}
        for etf in etfs:
            rows = self.weights.loc[self.weights.etf.eq(etf) & self.weights.date.le(cutoff)]
            if rows.empty:
                self.weight_cache[key] = None
                return None
            rows = rows.loc[rows.date.eq(rows.date.max())]
            result[etf] = dict(zip(rows.code, map(float,rows.weight)))
        self.weight_cache[key] = result
        return result

    def pressure(self, code, day):
        from run_factor_candidates_batch3b import ETFS
        key = code,day
        if day not in self.pool_days.get(code, ()):
            return math.nan
        if key in self.pressure_cache:
            return self.pressure_cache[key]
        weights = self.weights_at(day, ETFS)
        value = math.nan
        if weights is not None:
            members = [(etf,w.get(code,0.)) for etf,w in weights.items() if w.get(code,0.)>0]
            if not members:
                value = 0.
            else:
                terms = [self.flows.get((day,e),math.nan)*w for e,w in members]
                i = self.days.index(day)
                rows = self.raw[code].iloc[max(0,i-20):i]
                amount = [float(r.total_turnover) for r in rows.itertuples()
                          if pd.notna(r.total_turnover) and math.isfinite(float(r.total_turnover))
                          and r.total_turnover>0 and pd.notna(r.volume) and r.volume>0]
                if len(amount)>=15 and all(math.isfinite(v) for v in terms):
                    value = math.fsum(terms)/(math.fsum(amount)/len(amount))
        self.pressure_cache[key] = value
        return value

    def pressure_form(self, code, day, number):
        current = self.pressure(code,day)
        if number==1:
            return current
        if number==3:
            i=self.days.index(day)
            return scalar_z(current,[self.pressure(code,d) for d in self.days[max(0,i-60):i]])
        rows=self.pool.loc[self.pool.date.eq(day)]
        industry=rows.loc[rows.code.eq(code),'industry'].iloc[0]
        if pd.isna(industry) or not math.isfinite(current):
            return math.nan
        peers=[self.pressure(c,day) for c in rows.loc[rows.industry.eq(industry)&rows.code.ne(code),'code']]
        peers=[v for v in peers if math.isfinite(v)]
        return current-statistics.median(peers) if len(peers)>=5 else math.nan

    def chosen(self, code, day):
        from check_factor_candidates_batch3b import ETF_CODES
        weights=self.weights_at(day,ETF_CODES)
        if weights is None:
            return None
        i=self.days.index(day);choices=[]
        for etf,members in weights.items():
            if members.get(code,0.)<=0:
                continue
            values=[self.etf.early_amount.get((d,etf),math.nan) for d in self.days[max(0,i-20):i]]
            values=[float(v) for v in values if pd.notna(v) and math.isfinite(float(v))]
            if len(values)>=15:
                choices.append((-math.fsum(values)/len(values),etf))
        return min(choices)[1] if choices else None

    def delta(self, etf, day):
        key=etf,day
        if key in self.delta_cache:
            return self.delta_cache[key]
        weights=self.weights_at(day,[etf]); value=math.nan
        if weights is not None:
            members=weights[etf]
            good=[(w,self.returns.get((day,c),math.nan)) for c,w in members.items()]
            good=[(w,float(r)) for w,r in good if pd.notna(r) and math.isfinite(float(r))]
            covered=math.fsum(w for w,_ in good);full=math.fsum(members.values())
            current=self.etf.ret.get((day,etf),math.nan)
            if full>0 and covered/full>=.95 and pd.notna(current) and math.isfinite(float(current)):
                value=10000*(float(current)-math.fsum(w*r for w,r in good)/covered)
        self.delta_cache[key]=value
        return value

    def lead_form(self, code, day, number):
        chosen=self.chosen(code,day)
        if chosen is None:
            return math.nan
        value=self.delta(chosen,day);i=self.days.index(day)
        if number==1:
            return value
        if number==2:
            return scalar_z(value,[self.delta(chosen,d) for d in self.days[max(0,i-60):i]])
        return value-self.delta(chosen,self.days[i-1]) if i else math.nan

    def event_state(self, day):
        cutoff=pd.Timestamp(day+' 09:35');anchors={};unknown={};partial=[]
        rows=self.events.loc[self.events.info_date.le(day)]
        for r in rows.itertuples(index=False):
            flag=getattr(r,'classification_unknown',False)
            unclassified=False if pd.isna(flag) else bool(flag)
            incomplete=pd.isna(r.period) or pd.isna(r.event_type)
            if (unclassified or incomplete) and pd.notna(r.create_tm) and r.create_tm>=cutoff:
                continue
            if incomplete:
                partial.append((r.code,None if pd.isna(r.period) else r.period,
                                None if pd.isna(r.event_type) else r.event_type,r.info_date))
                continue
            key=r.code,r.period,r.event_type
            if pd.isna(r.create_tm) or unclassified:
                unknown[key]=min(unknown.get(key,r.info_date),r.info_date)
            elif r.create_tm<cutoff:
                anchors[key]=min(anchors.get(key,r.info_date),r.info_date)
        latest={};by_code={}
        for key,date in anchors.items():
            latest[key[0]]=max(latest.get(key[0],date),date)
            by_code.setdefault(key[0],[]).append((key,date))
        possible={};uncertain=[]
        for key,date in unknown.items():
            anchor=anchors.get(key)
            if anchor is None or date<anchor:
                candidate=anchor or date
                possible[key[0]]=max(possible.get(key[0],candidate),candidate)
                uncertain.append((key[0],date,anchor))
        for code,period,kind,date in partial:
            possible[code]=max(possible.get(code,date),date)
            uncertain.append((code,date,None))
            for key,anchor in by_code.get(code,[]):
                if (period is None or period==key[1]) and (kind is None or kind==key[2]) and date<anchor:
                    possible[code]=max(possible[code],anchor)
                    uncertain.append((code,date,anchor))
        return anchors,latest,possible,uncertain

    def age(self, code, day):
        _,latest,possible,_=self.event_state(day)
        anchor=latest.get(code)
        if anchor is None or possible.get(code,'')>=anchor:
            return math.nan
        calendar=self.metadata['public_calendar']
        return bisect_right(calendar,day)-bisect_right(calendar,anchor)

    def congestion(self, day):
        if day in self.congestion_cache:
            return self.congestion_cache[day]
        anchors,_,_,unknown=self.event_state(day)
        cal=self.metadata['public_calendar'];previous=cal[bisect_right(cal,day)-2]
        codes=set(self.pool.loc[self.pool.date.eq(day),'code'])
        denominator=self.metadata['company_counts'].get(previous)
        uncertain=any(c in codes and (previous<=date<=day or anchor is not None and previous<=anchor<=day)
                      for c,date,anchor in unknown)
        names={k[0] for k,date in anchors.items() if k[0] in codes and previous<=date<=day}
        value=len(names)/denominator if denominator and not uncertain else math.nan
        if self.metadata.get('congestion_policy') == 'round16_interval':
            # Count business names independently of the vectorized interval implementation.
            cutoff=pd.Timestamp(day+' 09:35')
            unknown_names=set()
            for r in self.events.itertuples(index=False):
                if (r.code in codes and previous<=r.info_date<=day and pd.notna(r.create_tm)
                        and r.create_tm<cutoff and (pd.isna(r.period) or pd.isna(r.event_type))
                        and not bool(getattr(r,'classification_unknown',False))):
                    unknown_names.add(r.code)
            upper=len(names|unknown_names)
            coverage_unknown=False
            # Missing ingestion or unresolved classification retain their original uncertainty gate.
            classification=self.events.get('classification_unknown',pd.Series(False,index=self.events.index)).fillna(False)
            coverage_mask=self.events.create_tm.isna() | classification
            coverage=self.events.loc[coverage_mask | (self.events.period.notna() & self.events.event_type.notna())]
            if coverage_mask.any():
                original=self.events
                try:
                    self.events=coverage
                    _,_,_,coverage_uncertain=self.event_state(day)
                finally:
                    self.events=original
                coverage_unknown=any(c in codes and (previous<=date<=day or anchor is not None and previous<=anchor<=day)
                    for c,date,anchor in coverage_uncertain)
            value=len(names)/denominator if denominator and not coverage_unknown and 100*(upper-len(names))<=upper else math.nan
        self.congestion_cache[day]=value
        return value

    def value(self, column, day, code=None):
        number=int(column[-2:])
        if 'ETF-PRESSURE' in column:
            return self.pressure_form(code,day,number)
        if 'ETF-LEAD' in column:
            return self.lead_form(code,day,number)
        if 'EVENT-AGE' in column:
            return self.age(code,day)
        current=self.congestion(day)
        if number==1:
            return current
        i=self.days.index(day)
        return scalar_z(current,[self.congestion(d) for d in self.days[max(0,i-60):i]])


def stock_samples(pool, stock, endpoints):
    choices=[]
    for kind,rows in [('new_listing',pool.loc[pool.date.eq(pool.listed_date)]),
                      ('suspension',pool.loc[pool.is_suspended]),
                      ('missing_endpoint',pool.merge(endpoints[['date','code','ret']],on=['date','code'],how='left').loc[lambda f:f.ret.isna()])]:
        if not rows.empty:
            r=rows.sort_values(['date','code']).iloc[0]
            if (r.date,r.code) not in {(x['date'],x['code']) for x in choices}:
                choices.append(dict(date=r.date,code=r.code,kind=kind))
    amount=pool.groupby('date').total_turnover.sum()
    high=pool.loc[pool.date.eq(amount.idxmax())].sort_values('code')
    for kind,rows in [('high_turnover',high),('ordinary',pool.loc[pool.date.eq(pool.date.max())].sort_values('code'))]:
        for r in rows.itertuples():
            if (r.date,r.code) not in {(x['date'],x['code']) for x in choices}:
                choices.append(dict(date=r.date,code=r.code,kind=kind))
                if kind=='high_turnover' or len(choices)==10:
                    break
    if len(choices)!=10:
        raise ValueError('ten distinct stock prefixes are required')
    return choices


def missing_basket_sample(oracle, formal, selection):
    """Select a real deficient basket without inferring its cause from factor NaNs."""
    if selection is None:
        return None
    formal_keys = pd.MultiIndex.from_frame(formal[['date','code']])
    selected = selection.loc[pd.MultiIndex.from_frame(selection[['date','code']]).isin(formal_keys)]
    for day, rows in selected.groupby('date', sort=True):
        for etf in sorted(rows.selected_etf.dropna().unique()):
            weights = oracle.weights_at(day, [etf])
            if weights is None:
                continue
            members = weights[etf]
            full = math.fsum(members.values())
            covered = math.fsum(w for c,w in members.items()
                if pd.notna(oracle.returns.get((day,c),math.nan))
                and math.isfinite(float(oracle.returns.get((day,c),math.nan))))
            if full > 0 and covered/full < .95:
                code = rows.loc[rows.selected_etf.eq(etf),'code'].min()
                return dict(date=day,code=code,kind='missing_basket_coverage',
                            selected_etf=etf,coverage=covered/full)
    return None


def verify_prefixes(stock, market, formal, oracle, endpoints, selection=None):
    samples=stock_samples(formal,stock,endpoints)
    basket_sample = missing_basket_sample(oracle,formal,selection)
    lead_samples = list(samples)
    if basket_sample is not None:
        key = basket_sample['date'],basket_sample['code']
        position = next((i for i,r in enumerate(lead_samples) if (r['date'],r['code']) == key), len(lead_samples)-1)
        lead_samples[position] = basket_sample
    lookup=stock.set_index(['date','code']);mk=market.set_index('date')
    checks=[];failed=set()
    columns=[c for c in stock if c.startswith('VAR-')]
    for column in columns:
        for sample in lead_samples if 'ETF-LEAD' in column else samples:
            actual=lookup.loc[(sample['date'],sample['code']),column]
            expected=oracle.value(column,sample['date'],sample['code'])
            passed=equal(actual,expected)
            checks.append(dict(column=column,**sample,actual=actual,expected=expected,passed=passed))
            if not passed:failed.add(column)
    from verify_factor_candidates_batch2 import choose_dates
    for column in [c for c in market if c.startswith('VAR-')]:
        try:
            dates=choose_dates(market[column].tolist(),market.date.tolist())
        except StopIteration:
            days=market.date.tolist()
            first=next((d for d,v in zip(days,market[column]) if pd.notna(v) and math.isfinite(float(v))),days[0])
            dates=list(dict.fromkeys([first,*[days[i] for i in np.linspace(0,len(days)-1,12,dtype=int)]]))[:10]
        for day in dates:
            actual=mk.loc[day,column];expected=oracle.value(column,day)
            passed=equal(actual,expected)
            checks.append(dict(column=column,date=day,actual=actual,expected=expected,passed=passed))
            if not passed:failed.add(column)
    raw_samples = list({(r['date'],r['code']):r for r in samples+lead_samples}.values())
    return clean(dict(checks=checks,failed=sorted(failed),stock_samples=raw_samples,
        lead_samples=lead_samples,basket_coverage_case=basket_sample or {'status':'no deficient selected basket observed'},
        contract='scalar prefix sums, medians, sample stdev and business-key clocks; independent of panel functions'))
