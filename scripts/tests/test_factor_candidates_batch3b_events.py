import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from factor_candidates_batch3b_events import title_event, financial_events, event_day

CALENDAR = pd.bdate_range('2024-01-01','2024-01-12').strftime('%Y-%m-%d').tolist()


def test_visible_report_period_and_supplier_broad_classification_must_agree():
    assert title_event('某公司2023年度报告','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('某公司2023年年度报告全文','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('某公司2023年度报告（英文版）','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('某公司2023年度报告（经审计）','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('某公司2023年年度业绩预告','临时公告',99)[0] == ('forecast','2023:FY')
    assert title_event('某公司2024年第一季度业绩预告','临时公告',99)[0] == ('forecast','2024:Q1')
    assert title_event('中集集团二〇二六年一季度业绩预告','临时公告',99)[0] == ('forecast','2026:Q1')
    assert title_event('某公司2025年年度报告_20260428_195531','定期报告',5)[0] == ('annual','2025:FY')
    assert title_event('Company Annual Report 2023','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('Company:AnnualReport2023','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('Company Semi-annual Report 2023','定期报告',6)[0] == ('half_year','2023:H1')
    assert title_event('Company 2024 Third Quarter Report','定期报告',23)[0] == ('q3','2024:Q3')
    assert title_event('某公司2023年报','定期报告',5)[0] == ('annual','2023:FY')
    assert title_event('江盐集团2026年度第一季度报告','定期报告',17)[0] == ('q1','2026:Q1')
    for title in ['某公司2023年度报告摘要','某公司绿色金融债券年度报告（2023年度）',
                  '某公司2023年度募集资金使用情况年度报告','某公司2023年度报告（更新稿）',
                  '常星2023年第一期个人消费贷款证券化信托审计报告及受托机构年度报告(2025年度)']:
        assert title_event(title,'定期报告',5)[0] is None
    assert title_event('某公司2023年度报告','发行上市书',5)[0] is None
    for title in ['2025年年度报告解读','关于2025年年度报告编制及审计进展情况','关于2024年业绩预告的监管工作函回复']:
        assert title_event(title,'定期报告',5)[0] is None
    assert title_event('Company Summary Annual Report 2023','定期报告',5)[0] is None


def events(rows):
    f=pd.DataFrame(rows,columns=['period','event_type','info_date','create_tm'])
    f['code']='600000'
    f['create_tm']=pd.to_datetime(f.create_tm)
    return f


def test_visible_repeated_versions_keep_original_date_clock():
    e=events([('2023:FY','annual','2024-01-04','2024-01-04 08:00'),
              ('2023:FY','annual','2024-01-06','2024-01-06 08:00')])
    age,congestion,audit=event_day(e,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    assert age['600000']==2
    assert congestion==0
    assert audit['companies_with_event']==0


def test_known_event_and_company_without_event_keep_separate_ages():
    frame=pd.DataFrame(dict(order_book_id=['600000.XSHG'],title=['某公司2023年度报告'],category=[5],
        info_type=['定期报告'],info_date=pd.Series(['2024-01-04'],dtype='string'),
        create_tm=[pd.Timestamp('2024-01-04 08:00')]))
    normalized,_=financial_events(frame)
    age,congestion,audit=event_day(normalized,'2024-01-04',['600000','600001'],'2024-01-03',2,CALENDAR)
    assert age['600000']==0 and np.isnan(age['600001'])
    assert congestion==.5 and audit['no_qualified_event']==1 and audit['unknown_ingestion_age']==0


def test_strict_cutoff_and_unknown_ingestion_remain_distinct_from_no_event():
    e=events([('2023:FY','annual','2024-01-04','2024-01-04 09:35'),
              ('2024:Q1','q1','2024-01-05',None)])
    age,_,audit=event_day(e,'2024-01-04',['600000'],'2024-01-03',1,CALENDAR)
    assert np.isnan(age['600000']) and audit['no_qualified_event']==1
    age,congestion,audit=event_day(e,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    assert np.isnan(age['600000']) and np.isnan(congestion)
    assert audit['unknown_ingestion_age']==1 and audit['congestion_unknown_ingestion']


def test_future_ingestion_and_publication_dates_do_not_change_current_clock():
    base=events([('2023:FY','annual','2024-01-04','2024-01-04 08:00')])
    future=events([('2024:Q1','q1','2024-01-08','2024-01-08 09:35'),
                   ('2024:H1','half_year','2024-01-09','2024-01-08 08:00')])
    a=event_day(base,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    b=event_day(pd.concat([base,future]),'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    pd.testing.assert_series_equal(a[0],b[0]); assert a[1]==b[1]


def test_numeric_ingestion_time_requires_an_explicit_source_unit():
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG'],title=['某公司2023年度报告'],category=[5],
                        info_type=['定期报告'],info_date=['2024-01-04'],create_tm=[1704326400]))
    with pytest.raises(ValueError,match='verified source time unit'):financial_events(f)


def test_source_audit_keeps_unknown_classification_and_its_visible_title():
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG'],title=['某公司2023年度报告'],category=[None],
        info_type=[None],info_date=['2024-01-04'],create_tm=[pd.Timestamp('2024-01-04 08:00')]))
    normalized,audit=financial_events(f)
    assert normalized.classification_unknown.tolist()==[True]
    assert audit['eligible_version_rows']==0 and audit['uncertain_version_rows']==1
    assert audit['unknown_classification_main_title_rows']==1
    assert audit['source_info_type_counts']==[dict(value=None,rows=1)]
    assert audit['unresolved_candidate_examples'][0]['reason']=='unknown_classification'
    age,congestion,reasons=event_day(normalized,'2024-01-04',['600000'],'2024-01-03',1,CALENDAR)
    assert np.isnan(age['600000']) and np.isnan(congestion)
    assert reasons['unknown_classification_age']==1 and reasons['no_qualified_event']==0


def test_unknown_classification_versions_preserve_known_earlier_business_key():
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG']*2,title=['某公司2023年度报告']*2,category=[5,5],
        info_type=['定期报告',None],info_date=['2024-01-04','2024-01-08'],
        create_tm=pd.to_datetime(['2024-01-04 08:00','2024-01-08 08:00'])))
    normalized,_=financial_events(f)
    age,congestion,reasons=event_day(normalized,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    assert age['600000']==2 and congestion==0 and reasons['unknown_classification_age']==0
    f.loc[0,'info_type']=None;f.loc[1,'info_type']='定期报告'
    normalized,_=financial_events(f)
    age,congestion,reasons=event_day(normalized,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    assert np.isnan(age['600000']) and np.isnan(congestion)


def test_unknown_period_keeps_its_uncertainty_without_future_identity_backfill():
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG'],title=['某公司年度报告'],category=[5],
        info_type=['定期报告'],info_date=['2024-01-04'],create_tm=[pd.Timestamp('2024-01-04 08:00')]))
    normalized,_=financial_events(f)
    assert normalized.identity_unknown.tolist()==[True] and normalized.period.isna().all()
    age,congestion,reasons=event_day(normalized,'2024-01-04',['600000'],'2024-01-03',1,CALENDAR)
    assert np.isnan(age['600000']) and np.isnan(congestion) and reasons['unknown_identity_age']==1


def test_classification_uncertainty_enters_only_after_the_ingestion_cutoff():
    f=pd.DataFrame(dict(order_book_id=['600000.XSHG']*2,title=['2023年度报告','2023年第三季度报告'],category=[5,23],
        info_type=['定期报告',None],info_date=['2024-01-04','2024-01-08'],
        create_tm=pd.to_datetime(['2024-01-04 08:00','2024-01-08 09:35'])))
    normalized,_=financial_events(f)
    age,congestion,_=event_day(normalized,'2024-01-08',['600000'],'2024-01-05',1,CALENDAR)
    assert age['600000']==2 and congestion==0
    age,congestion,_=event_day(normalized,'2024-01-09',['600000'],'2024-01-08',1,CALENDAR)
    assert np.isnan(age['600000']) and np.isnan(congestion)


def test_complete_empty_event_source_means_no_event_and_zero_congestion():
    frame=pd.DataFrame(columns=['order_book_id','title','category','info_type','info_date','create_tm'])
    normalized,audit=financial_events(frame)
    age,congestion,reasons=event_day(normalized,'2024-01-04',['600000'],'2024-01-03',1,CALENDAR)
    assert np.isnan(age['600000']) and congestion==0 and reasons['no_qualified_event']==1
    assert audit['eligible_version_rows']==0 and audit['uncertain_version_rows']==0
