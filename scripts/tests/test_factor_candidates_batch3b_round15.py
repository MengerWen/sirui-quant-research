import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from factor_candidates_batch3b_events import financial_events, title_event


@pytest.mark.parametrize('classification,category', [(None, 5), ('', 5), ('未识别', 5), ('定期报告', None)])
def test_title_rule_uses_visible_issuer_report_and_period(classification, category):
    assert title_event('某公司2025年度报告', classification, category,
                       classification_policy='round15_title') == (('annual', '2025:FY'), 'eligible_title_rule')


@pytest.mark.parametrize('classification', ['发行上市书', '章程制度', '临时公告'])
def test_recognized_contradiction_is_excluded_even_with_missing_category(classification):
    assert title_event('某公司2025年度报告', classification, None,
                       classification_policy='round15_title') == (None, 'classification_mismatch')


@pytest.mark.parametrize('title', ['某公司2025年度报告摘要', '某公司2025年度报告（修订）',
                                  '某公司债券2025年度业绩预告', '关于2025年度报告编制的说明'])
def test_title_fallback_keeps_exclusions(title):
    assert title_event(title, None, None, classification_policy='round15_title')[0] is None


def test_round15_audit_preserves_prior_distribution_and_does_not_backfill_period():
    frame = pd.DataFrame(dict(order_book_id=['600000.XSHG', '000001.XSHE', '600001.XSHG'],
        title=['某公司2025年度报告', '某公司2025年度报告', '某公司年度报告'],
        category=[5, 5, None], info_type=[None, '发行上市书', None], info_date=['2026-04-01']*3,
        create_tm=pd.to_datetime(['2026-04-01 08:00']*3)))
    normalized, audit = financial_events(frame, classification_policy='round15_title')
    assert normalized.code.tolist() == ['600000', '600001']
    assert normalized.classification_unknown.tolist() == [False, False]
    assert normalized.identity_unknown.tolist() == [False, True]
    assert audit['title_rule_rows'] == 1
    assert audit['prior_title_classification_counts']['unknown_classification'] == 1
    assert audit['prior_title_classification_counts']['classification_mismatch'] == 1
    assert sum(r['rows'] for r in audit['prior_classification_distribution']) == 2
    assert {r['market'] for r in audit['prior_classification_distribution']} == {'sse', 'szse'}
    assert all(r['year'] == 2026 for r in audit['prior_classification_distribution'])


def test_committed_supplement_binds_only_three_approved_event_definitions():
    import run_factor_candidates_batch3b as source
    pre = source.registered(source.common.REPO/'PLAN/factor_preregister_candidates_batch3b_round15_v1.yaml')
    assert len(pre['records']) == 3
    assert pre['classification_policy'] == 'round15_title'


def test_title_rule_empty_source_keeps_complete_no_event_semantics():
    frame = pd.DataFrame(columns=['order_book_id','title','category','info_type','info_date','create_tm'])
    normalized, audit = financial_events(frame, classification_policy='round15_title')
    assert normalized.empty and audit['title_rule_rows'] == 0
    assert audit['prior_classification_distribution'] == []


def test_announcement_policy_cannot_run_under_the_original_registry():
    from types import SimpleNamespace
    import run_factor_candidates_batch3b_compute as compute
    args = SimpleNamespace(model_release_notice_at='2026-11-05T00:45:00+08:00',
        event_classification_policy='round15_title', preregister=compute.PRE)
    with pytest.raises(ValueError, match='requires the EVENT supplement'):
        compute.admission(args)


def test_event_supplement_rejects_the_previous_model_release():
    from types import SimpleNamespace
    import run_factor_candidates_batch3b_compute as compute
    args = SimpleNamespace(model_release_notice_at='2026-11-04T19:15:50+08:00',
        event_classification_policy='round15_title', families=['events'],
        preregister=compute.source.common.REPO/'PLAN/factor_preregister_candidates_batch3b_round15_v1.yaml')
    with pytest.raises(ValueError, match='current V4 hold'):
        compute.admission(args)
