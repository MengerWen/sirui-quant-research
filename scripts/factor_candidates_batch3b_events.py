"""Date-precision announcement clocks on visible, deduplicated financial events."""
from __future__ import annotations

from bisect import bisect_right
import re

import numpy as np
import pandas as pd

from factor_candidates_batch3b import history_z

EXCLUDED = re.compile(r'提示|取消|摘要|附件|更正|修订|更新稿|更新后|\bsummary\b|\bappendix\b|\bamended\b|\brevised\b|\bupdated\b',re.I)
NON_ISSUER = re.compile('债券|募集资金|资金使用|受托管理|受托机构|证券化信托|资产证券化|存续期|资产支持|评级|鉴证|专项|内部控制')
NON_MAIN = re.compile('工作函|监管函|问询|回复|编制|进展|解读|说明|制度')
FORMAL = [('half_year', '半年度报告', 'H1'), ('q1', '第一季度报告', 'Q1'),
          ('q3', '第三季度报告', 'Q3'), ('annual', '年度报告', 'FY')]
KNOWN_INFO_TYPES = frozenset(('定期报告', '临时公告', '发行上市书', '章程制度', '业绩预告', '业绩快报'))


def title_event(title, classification, category, *, classification_policy='strict'):
    if classification_policy not in ('strict', 'round15_title'):
        raise ValueError('unapproved announcement classification policy')
    title_rule = classification_policy == 'round15_title'
    if not isinstance(title,str):
        return (None,None),'unknown_identity'
    if EXCLUDED.search(title):
        return None, 'excluded_title'
    if NON_MAIN.search(title):
        return None,'non_main_document'
    if title_rule and NON_ISSUER.search(title):
        return None, 'non_issuer_report'
    digits={'零':'0','〇':'0','○':'0','Ｏ':'0','一':'1','二':'2','三':'3','四':'4','五':'5','六':'6','七':'7','八':'8','九':'9'}
    title=re.sub(r'二[零〇○Ｏ][零〇○Ｏ一二三四五六七八九]{2}',
        lambda m:''.join(digits[c] for c in m[0]),title)
    title=re.sub(r'_\d{8}_\d{6}$','',title)
    title=re.sub('半年报','半年度报告',title)
    title=re.sub('一季报','第一季度报告',title)
    title=re.sub('三季报','第三季度报告',title)
    title=re.sub('年报','年度报告',title)
    recognized = isinstance(classification, str) and classification in KNOWN_INFO_TYPES
    unknown_class=(pd.isna(category) or pd.isna(classification)) if not title_rule else not recognized
    fallback = title_rule and (not recognized or pd.isna(category))
    def mismatch(allowed):
        return (recognized if title_rule else not unknown_class) and classification not in allowed
    def identified(kind,period):
        if title_rule:
            return (kind, period), ('unknown_period' if period is None else
                                    'eligible_title_rule' if fallback else 'eligible')
        reason='unknown_classification' if unknown_class else 'eligible'
        if period is None:reason='unknown_classification_and_period' if unknown_class else 'unknown_period'
        return (kind,period),reason
    english=[('half_year',r'\b(?:half[ -]year(?:ly)?|semi[ -]?annual)\s*report(?=\b|20\d{2})','H1'),
             ('annual',r'\bannual\s*report(?=\b|20\d{2})','FY'),
             ('q1',r'\bfirst\s+quarter(?:ly)?\s*report(?=\b|20\d{2})','Q1'),
             ('q3',r'\bthird\s+quarter(?:ly)?\s*report(?=\b|20\d{2})','Q3')]
    for kind,pattern,period in english:
        if not re.search(pattern,title,re.I):continue
        if re.search(r'\bnotice\b|\bannouncement\b|\bexplanation\b',title,re.I):return None,'non_main_document'
        if mismatch(('定期报告',)):return None,'classification_mismatch'
        years=set(re.findall(r'20\d{2}',title))
        return identified(kind,next(iter(years))+':'+period if len(years)==1 else None)
    for kind, token, period in FORMAL:
        if token not in title:
            continue
        if NON_ISSUER.search(title):
            return None, 'non_issuer_report'
        tail=token+r'(?:全文|正文|英文版|英文)?(?:[（(][^）)]*[）)])?\s*$'
        if not re.search(tail,title):return None,'non_main_document'
        match = re.search(r'(20\d{2})\s*(?:年度|年)?\s*'+tail, title)
        if mismatch(('定期报告',)):
            return None, 'classification_mismatch'
        if match:
            return identified(kind,match[1]+':'+period)
        return identified(kind,None)
    for kind, token in [('forecast', '业绩预告'), ('flash', '业绩快报')]:
        if token not in title:
            continue
        if mismatch(('临时公告', token)):
            return None, 'classification_mismatch'
        year = re.search(r'(20\d{2})(.*)'+token, title)
        if not year:
            return identified(kind,None)
        label = year[2].strip(' ：:（）()')
        if label.startswith('年') and not label.startswith('年度'):
            label = label[1:]
        periods = [('Q1', r'第一季度|一季度|1\s*[-—–至]\s*3月'),
                   ('H1', r'半年度|上半年|1\s*[-—–至]\s*6月'),
                   ('Q3', r'第三季度|三季度|1\s*[-—–至]\s*9月'),
                   ('Q2', r'第二季度|二季度'), ('Q4', r'第四季度|四季度'),
                   ('FY', r'年度|全年|1\s*[-—–至]\s*12月')]
        period = next((p for p, pattern in periods if re.search(pattern, label)), None)
        if period is None and label in ('', '年'):
            period = 'FY'
        if period is None:
            return identified(kind,None)
        return identified(kind,year[1]+':'+period)
    return None, 'outside_whitelist'


def financial_events(frame, *, classification_policy='strict'):
    required = {'order_book_id', 'title', 'category', 'info_type', 'info_date', 'create_tm'}
    if not required <= set(frame):
        raise ValueError('announcement source lacks the frozen identity fields')
    if frame.create_tm.notna().any() and pd.api.types.is_numeric_dtype(frame.create_tm):
        raise ValueError('numeric create_tm requires a verified source time unit')
    candidate = frame.title.astype('string').str.contains(
        r'年度报告|半年度报告|第一季度报告|第三季度报告|业绩预告|业绩快报|年报|一季报|三季报|(?i:annual\s*report|half[ -]year(?:ly)?\s*report|(?:first|third)\s+quarter(?:ly)?\s*report)', na=False)
    candidate |= frame.title.isna() & (frame.info_type.isna()|frame.info_type.isin(['定期报告','临时公告','业绩预告','业绩快报']))
    selected = frame.loc[candidate, list(required)].copy()
    selected['classified'] = [title_event(t, c, n, classification_policy=classification_policy) for t, c, n in
                              zip(selected.title, selected.info_type, selected.category)]
    prior_distribution = []
    prior_counts = {}
    if classification_policy == 'round15_title':
        prior = selected.copy()
        prior['reason'] = [title_event(t, c, n)[1] for t, c, n in
                           zip(prior.title, prior.info_type, prior.category)]
        prior_counts = {str(k): int(v) for k, v in prior.reason.value_counts().items()}
        prior = prior.loc[prior.reason.isin(['unknown_classification', 'classification_mismatch'])].copy()
        prior['market'] = prior.order_book_id.astype('string').str[-4:].map({'XSHG':'sse','XSHE':'szse'})
        if prior.market.isna().any():
            raise ValueError('announcement distribution market is unknown')
        prior['year'] = pd.to_datetime(prior.info_date, errors='raise').dt.year
        keys = ['reason', 'market', 'year', 'info_type', 'category']
        for values, rows in prior.groupby(keys, dropna=False, observed=True).size().items():
            record = {k: (None if pd.isna(v) else int(v) if k == 'year' else str(v))
                      for k, v in zip(keys, values)}
            prior_distribution.append(dict(record, rows=int(rows)))
    audit = selected.classified.map(lambda x:x[1]).value_counts().to_dict()
    ambiguous=selected.loc[selected.classified.map(lambda x:x[1]).astype('string').str.startswith('unknown').fillna(False)]
    preview=[]
    for row in ambiguous.head(12).itertuples(index=False):
        preview.append({name:None if pd.isna(value:=getattr(row,name)) else str(value)
            for name in ['order_book_id','title','info_type','category','info_date','create_tm']})
        preview[-1]['reason']=row.classified[1]
    unknown_main=int(ambiguous.classified.map(lambda x:x[1]).eq('unknown_classification').sum())
    def field_counts(series):
        return [dict(value=None if pd.isna(k) else str(k),rows=int(v))
                for k,v in series.value_counts(dropna=False).items()]
    selected = selected.loc[selected.classified.map(lambda x:x[0] is not None)].copy()
    selected['event_type'] = selected.classified.map(lambda x:x[0][0])
    selected['period'] = selected.classified.map(lambda x:x[0][1])
    selected['classification_unknown']=(selected.category.isna()|selected.info_type.isna()
        if classification_policy == 'strict' else
        selected.classified.map(lambda x:x[1]).astype('string').str.startswith('unknown_classification'))
    selected['identity_unknown']=selected.period.isna()|selected.event_type.isna()
    selected['code'] = selected.order_book_id.astype('string').str[:6]
    selected['info_date'] = pd.to_datetime(selected.info_date, errors='raise').dt.strftime('%Y-%m-%d')
    if selected.info_date.isna().any() or not selected.code.str.fullmatch(r'\d{6}',na=False).all():
        raise ValueError('announcement company or publication-date identity is incomplete')
    selected['create_tm'] = pd.to_datetime(selected.create_tm, errors='coerce')
    return selected[['code', 'period', 'event_type', 'info_date', 'create_tm','classification_unknown','identity_unknown']].reset_index(drop=True), dict(
        raw_rows=len(frame), candidate_rows=int(candidate.sum()), eligible_version_rows=int(selected.classified.map(lambda x:x[1]).isin(['eligible','eligible_title_rule']).sum()),
        uncertain_version_rows=int((selected.classification_unknown|selected.identity_unknown).sum()),
        title_classification_counts={str(k):int(v) for k,v in audit.items()},
        unknown_ingestion_rows=int(selected.create_tm.isna().sum()),
        unknown_classification_main_title_rows=int(unknown_main),
        source_info_type_counts=field_counts(frame.info_type),source_category_counts=field_counts(frame.category),
        classification_policy=classification_policy,
        title_rule_rows=int(selected.classified.map(lambda x:x[1]).eq('eligible_title_rule').sum()),
        prior_title_classification_counts=prior_counts,prior_classification_distribution=prior_distribution,
        unresolved_candidate_examples=preview,
        category_semantics=('numeric supplier categories retained; recognized info_type must agree; '
            'unknown info_type uses visible issuer title and period' if classification_policy == 'round15_title' else
            'numeric supplier categories retained; broad info_type and visible issuer-report title must agree'))


def uncertainty(rows,anchors,known,codes,previous_day,day):
    possible=[];window=False
    full=rows.loc[rows.period.notna()&rows.event_type.notna()]
    if not full.empty:
        keys=['code','period','event_type']
        unknown=full.groupby(keys,observed=True).info_date.min().rename('unknown_date').reset_index()
        merged=unknown.merge(anchors,on=keys,how='left',validate='one_to_one')
        merged['anchor']=merged.anchor.astype('string')
        merged=merged.loc[merged.anchor.isna()|merged.unknown_date.lt(merged.anchor)]
        possible.append(merged.anchor.fillna(merged.unknown_date).groupby(merged.code).max())
        listed=merged.loc[merged.code.isin(codes)]
        window=bool((listed.unknown_date.between(previous_day,day)|listed.anchor.between(previous_day,day)).any())
    partial=rows.loc[rows.period.isna()|rows.event_type.isna(),['code','period','event_type','info_date']].drop_duplicates()
    if not partial.empty:
        possible.append(partial.groupby('code').info_date.max())
        window=window or bool((partial.code.isin(codes)&partial.info_date.between(previous_day,day)).any())
        merged=partial.rename(columns={'info_date':'unknown_date'}).merge(anchors,on='code',suffixes=('_candidate','_known'))
        compatible=(merged.period_candidate.isna()|merged.period_candidate.eq(merged.period_known))&(
            merged.event_type_candidate.isna()|merged.event_type_candidate.eq(merged.event_type_known))
        merged=merged.loc[compatible&merged.unknown_date.lt(merged.anchor)]
        possible.append(merged.groupby('code').anchor.max())
        window=window or bool((merged.code.isin(codes)&merged.anchor.between(previous_day,day)).any())
    if not possible:return pd.Series(False,index=pd.Index(codes,name='code')),False
    bound=pd.concat(possible).groupby(level=0).max().reindex(codes).astype('string')
    return (bound.notna()&(known.isna()|bound.ge(known))).fillna(False).astype(bool),window


def event_day(events, day, codes, previous_day, previous_company_count, calendar,
              *, congestion_policy='strict', include_age=True):
    if congestion_policy not in ('strict','round16_interval'):
        raise ValueError('unknown congestion policy')
    cutoff = pd.Timestamp(day+' 09:35:00')
    keys = ['code', 'period', 'event_type']
    current = events.loc[events.info_date.le(day)].copy()
    for column in keys+['info_date']:current[column]=current[column].astype('string')
    class_unknown=current.get('classification_unknown',pd.Series(False,index=current.index)).fillna(False)
    identity_unknown=current.period.isna()|current.event_type.isna()
    available=current.create_tm.isna()|current.create_tm.lt(cutoff)
    visible = current.loc[~class_unknown&~identity_unknown&current.create_tm.notna()&current.create_tm.lt(cutoff)]
    anchors = visible.groupby(keys, observed=True, sort=False).info_date.min().rename('anchor').reset_index()
    latest = anchors.groupby('code', observed=True).anchor.max()
    age = pd.Series(np.nan, index=pd.Index(codes, name='code'), dtype=float)
    known = latest.reindex(codes).astype('string')
    if include_age:
        for code, date in known.dropna().items():
            age.loc[code] = bisect_right(calendar, day)-bisect_right(calendar, date)
    time_age,time_window=uncertainty(current.loc[current.create_tm.isna()],anchors,known,codes,previous_day,day)
    class_age,class_window=uncertainty(current.loc[class_unknown&available],anchors,known,codes,previous_day,day)
    identity_age,identity_window=uncertainty(current.loc[identity_unknown&available],anchors,known,codes,previous_day,day)
    unknown_age=time_age|class_age|identity_age
    age.loc[unknown_age] = np.nan
    eligible = anchors.loc[anchors.code.isin(codes) & anchors.anchor.between(previous_day, day)]
    window_unknown=time_window or class_window or identity_window
    congestion = (eligible.code.nunique()/previous_company_count
                  if previous_company_count and not window_unknown else np.nan)
    lower = int(eligible.code.nunique())
    upper = lower
    interval_rejected = False
    if congestion_policy == 'round16_interval':
        uncertain = current.loc[identity_unknown & ~class_unknown & current.create_tm.notna()
            & current.create_tm.lt(cutoff) & current.code.isin(codes)
            & current.info_date.between(previous_day,day),'code']
        upper = len(set(eligible.code) | set(uncertain))
        interval_rejected = 100*(upper-lower)>upper
        congestion = (lower/previous_company_count if previous_company_count
            and not time_window and not class_window and not interval_rejected else np.nan)
    no_event = known.isna() & ~unknown_age
    no_event_by_market = {market: int(no_event.loc[no_event.index.str.startswith(prefix)].sum())
                          for market, prefix in [('sse','6'),('szse',('0','3'))]}
    return age, congestion, dict(unknown_ingestion_age=int(time_age.sum()),unknown_classification_age=int(class_age.sum()),
        unknown_identity_age=int(identity_age.sum()),
        no_qualified_event=int((known.isna() & ~unknown_age).sum()),
        no_qualified_event_by_market=no_event_by_market,
        congestion_unknown_ingestion=bool(time_window),congestion_unknown_classification=bool(class_window),
        congestion_unknown_identity=bool(identity_window),companies_with_event=lower,
        congestion_lower_companies=lower,congestion_upper_companies=upper,
        congestion_interval_difference=upper-lower,
        congestion_interval_fraction=(upper-lower)/upper if upper else 0.,
        congestion_interval_rejected=interval_rejected,congestion_policy=congestion_policy)


def event_panel(events, days, pool, calendar, company_counts, *, congestion_policy='strict', include_age=True):
    parts, market, reasons = [], [], []
    for day, group in pool.groupby('date', sort=False):
        i = bisect_right(calendar, day)-1
        previous = calendar[i-1]
        age, congestion, audit = event_day(events, day, group.code.tolist(), previous,
                                            company_counts.get(previous), calendar,
                                            congestion_policy=congestion_policy,include_age=include_age)
        if include_age:
            parts.append(pd.DataFrame(dict(date=day, code=age.index, **{'VAR-EVENT-AGE-001-01':age.to_numpy()})))
        market.append(dict(date=day, **{'VAR-EVENT-CONGESTION-001-01':congestion}))
        reasons.append(dict(date=day, previous_day=previous, **audit))
    stock = pool[['date','code','market']].copy()
    if include_age:
        stock = stock.merge(pd.concat(parts, ignore_index=True),
            on=['date','code'], how='left', validate='one_to_one')
    market = pd.DataFrame(market).set_index('date').reindex(days)
    market['VAR-EVENT-CONGESTION-001-02'] = history_z(market['VAR-EVENT-CONGESTION-001-01'])
    return stock, market.reset_index(names='date'), reasons
