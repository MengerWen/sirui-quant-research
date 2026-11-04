"""Date-precision announcement clocks on visible, deduplicated financial events."""
from __future__ import annotations

from bisect import bisect_right
import re

import numpy as np
import pandas as pd

from factor_candidates_batch3b import history_z

EXCLUDED = re.compile('提示|取消|摘要|附件|更正|修订|更新稿')
NON_ISSUER = re.compile('债券|募集资金|资金使用|受托管理|存续期|资产支持|评级|鉴证|专项|内部控制')
FORMAL = [('half_year', '半年度报告', 'H1'), ('q1', '第一季度报告', 'Q1'),
          ('q3', '第三季度报告', 'Q3'), ('annual', '年度报告', 'FY')]


def title_event(title, classification, category):
    if not isinstance(title, str) or EXCLUDED.search(title):
        return None, 'excluded_title'
    if pd.isna(category) or pd.isna(classification):
        return None, 'unknown_classification'
    for kind, token, period in FORMAL:
        if token not in title:
            continue
        if NON_ISSUER.search(title):
            return None, 'non_issuer_report'
        match = re.search(r'(20\d{2})年?'+token+r'(?:全文|正文|英文版|英文)?(?:[（(][^）)]*[）)])?\s*$', title)
        if classification != '定期报告':
            return None, 'classification_mismatch'
        if match:
            return (kind, match[1]+':'+period), 'eligible'
        return None, 'unresolved_period_or_main_report'
    for kind, token in [('forecast', '业绩预告'), ('flash', '业绩快报')]:
        if token not in title:
            continue
        if classification not in ('临时公告', token):
            return None, 'classification_mismatch'
        year = re.search(r'(20\d{2})(.*)'+token, title)
        if not year:
            return None, 'unresolved_period_or_main_report'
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
            return None, 'unresolved_period_or_main_report'
        return (kind, year[1]+':'+period), 'eligible'
    return None, 'outside_whitelist'


def financial_events(frame):
    required = {'order_book_id', 'title', 'category', 'info_type', 'info_date', 'create_tm'}
    if not required <= set(frame):
        raise ValueError('announcement source lacks the frozen identity fields')
    if frame.create_tm.notna().any() and pd.api.types.is_numeric_dtype(frame.create_tm):
        raise ValueError('numeric create_tm requires a verified source time unit')
    candidate = frame.title.astype('string').str.contains(
        '年度报告|半年度报告|第一季度报告|第三季度报告|业绩预告|业绩快报', na=False)
    selected = frame.loc[candidate, list(required)].copy()
    selected['classified'] = [title_event(t, c, n) for t, c, n in
                              zip(selected.title, selected.info_type, selected.category)]
    audit = selected.classified.map(lambda x:x[1]).value_counts().to_dict()
    ambiguous=selected.loc[selected.classified.map(lambda x:x[1]).isin(
        ['unknown_classification','unresolved_period_or_main_report'])]
    preview=[]
    for row in ambiguous.head(12).itertuples(index=False):
        preview.append({name:None if pd.isna(value:=getattr(row,name)) else str(value)
            for name in ['order_book_id','title','info_type','category','info_date','create_tm']})
        preview[-1]['reason']=row.classified[1]
    unknown_main=sum(title_event(t,'定期报告',0)[0] is not None or title_event(t,'临时公告',0)[0] is not None
        for t in ambiguous.loc[ambiguous.classified.map(lambda x:x[1]).eq('unknown_classification'),'title'])
    def field_counts(series):
        return [dict(value=None if pd.isna(k) else str(k),rows=int(v))
                for k,v in series.value_counts(dropna=False).items()]
    selected = selected.loc[selected.classified.map(lambda x:x[0] is not None)].copy()
    selected['event_type'] = selected.classified.map(lambda x:x[0][0])
    selected['period'] = selected.classified.map(lambda x:x[0][1])
    selected['code'] = selected.order_book_id.astype('string').str[:6]
    selected['info_date'] = pd.to_datetime(selected.info_date, errors='raise').dt.strftime('%Y-%m-%d')
    selected['create_tm'] = pd.to_datetime(selected.create_tm, errors='coerce')
    return selected[['code', 'period', 'event_type', 'info_date', 'create_tm']].reset_index(drop=True), dict(
        raw_rows=len(frame), candidate_rows=int(candidate.sum()), eligible_version_rows=len(selected),
        title_classification_counts={str(k):int(v) for k,v in audit.items()},
        unknown_ingestion_rows=int(selected.create_tm.isna().sum()),
        unknown_classification_main_title_rows=int(unknown_main),
        source_info_type_counts=field_counts(frame.info_type),source_category_counts=field_counts(frame.category),
        unresolved_candidate_examples=preview,
        category_semantics='numeric supplier categories retained; broad info_type and visible issuer-report title must agree')


def event_day(events, day, codes, previous_day, previous_company_count, calendar):
    cutoff = pd.Timestamp(day+' 09:35:00')
    keys = ['code', 'period', 'event_type']
    current = events.loc[events.info_date.le(day)]
    visible = current.loc[current.create_tm.notna() & current.create_tm.lt(cutoff)]
    anchors = visible.groupby(keys, observed=True, sort=False).info_date.min().rename('anchor').reset_index()
    latest = anchors.groupby('code', observed=True).anchor.max()
    age = pd.Series(np.nan, index=pd.Index(codes, name='code'), dtype=float)
    known = latest.reindex(codes).astype('string')
    for code, date in known.dropna().items():
        age.loc[code] = bisect_right(calendar, day)-bisect_right(calendar, date)
    unknown = current.loc[current.create_tm.isna()].groupby(keys, observed=True).info_date.min().rename('unknown_date').reset_index()
    uncertain = unknown.merge(anchors, on=keys, how='left', validate='one_to_one')
    uncertain = uncertain.loc[uncertain.anchor.isna() | uncertain.unknown_date.lt(uncertain.anchor)]
    uncertain['latest_possible'] = uncertain.anchor.fillna(uncertain.unknown_date)
    ambiguous = uncertain.groupby('code', observed=True).latest_possible.max().reindex(codes).astype('string')
    unknown_age = ambiguous.notna() & (known.isna() | ambiguous.ge(known))
    age.loc[unknown_age] = np.nan
    eligible = anchors.loc[anchors.code.isin(codes) & anchors.anchor.between(previous_day, day)]
    uncertain = uncertain.loc[uncertain.code.isin(codes)]
    window_unknown = (uncertain.unknown_date.between(previous_day, day)
                      | uncertain.anchor.between(previous_day, day)).any()
    congestion = (eligible.code.nunique()/previous_company_count
                  if previous_company_count and not window_unknown else np.nan)
    return age, congestion, dict(unknown_ingestion_age=int(unknown_age.sum()),
        no_qualified_event=int((known.isna() & ~unknown_age).sum()),
        congestion_unknown_ingestion=bool(window_unknown), companies_with_event=int(eligible.code.nunique()))


def event_panel(events, days, pool, calendar, company_counts):
    parts, market, reasons = [], [], []
    for day, group in pool.groupby('date', sort=False):
        i = bisect_right(calendar, day)-1
        previous = calendar[i-1]
        age, congestion, audit = event_day(events, day, group.code.tolist(), previous,
                                            company_counts.get(previous), calendar)
        parts.append(pd.DataFrame(dict(date=day, code=age.index, **{'VAR-EVENT-AGE-001-01':age.to_numpy()})))
        market.append(dict(date=day, **{'VAR-EVENT-CONGESTION-001-01':congestion}))
        reasons.append(dict(date=day, previous_day=previous, **audit))
    stock = pool[['date','code','market']].merge(pd.concat(parts, ignore_index=True),
        on=['date','code'], how='left', validate='one_to_one')
    market = pd.DataFrame(market).set_index('date').reindex(days)
    market['VAR-EVENT-CONGESTION-001-02'] = history_z(market['VAR-EVENT-CONGESTION-001-01'])
    return stock, market.reset_index(names='date'), reasons
