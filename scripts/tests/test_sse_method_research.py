import sys
from pathlib import Path
import json

import pytest

pytest.importorskip('resource')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import research_sse_marketability_f26 as research


def test_sse_cohort_is_stratified_bounded_and_preserves_heavy_members_under_reordering():
    pd=research.pd
    counts=pd.Series({**{f'600{i:03}':i+1 for i in range(100)},
                      **{f'688{i:03}':i+1 for i in range(100)}})
    selected=research.stratified_codes(counts,market='XSHG')
    assert len(selected)==len(set(selected))==24
    assert {'600099','600098','688099','688098'}<=set(selected)
    assert sum(c.startswith('688') for c in selected)==12
    assert selected==research.stratified_codes(counts.iloc[::-1],market='XSHG')


def test_szse_cohort_contains_both_boards_heavy_and_known_tail_without_exceeding_eight():
    counts=research.pd.Series({**{f'000{i:03}':i+1 for i in range(100)},
                              **{f'300{i:03}':i+1 for i in range(100)},'300187':20})
    selected=research.stratified_codes(counts,market='XSHE')
    assert len(selected)==len(set(selected))==8
    assert {'000099','300099','300187'}<=set(selected)


@pytest.mark.parametrize('key,value',[('sse_max_stock_days',73),('szse_max_stock_days',17),
    ('doris_queries',1),('formal_601_days_started',True),('sse_dates',['2026-06-30'])])
def test_config_rejects_expansion_of_the_authorized_scope(tmp_path,key,value):
    path=research.REPO/'因子/algobench/configs/sse_marketability_f26_research_v1.json'
    config,_=research.load_config(path)
    config[key]=value
    changed=tmp_path/'config.json';changed.write_text(json.dumps(config))
    with pytest.raises(ValueError,match='authorized scope'):
        research.load_config(changed)
