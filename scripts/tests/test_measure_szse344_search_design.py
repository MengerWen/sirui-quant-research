"""成本试验的结构性范围不等于正式搜索授权。"""
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import measure_szse344_search_design as design
from algobench.ml.szse344_contract import load_contract
from algobench.ml.szse344_search import tree_catalog,training_units
from algobench.ml.open5m_330_candidates import build_formal_candidates


def test_attempts_share_three_hour_monotonic_budget(tmp_path):
    path=tmp_path/'budget.json'
    assert design.remaining_budget(path,now=100.,boot_id='same-boot')==10800
    assert design.remaining_budget(path,now=3700.,boot_id='same-boot')==7200
    with pytest.raises(design.ContractError,match='预算已到'):
        design.remaining_budget(path,now=10900.,boot_id='same-boot')
    with pytest.raises(design.ContractError,match='不能重置'):
        design.remaining_budget(path,now=500.,boot_id='new-boot')


def test_twelve_trees_are_deterministic_existing_pairwise_rows_with_honest_coverage():
    contract=load_contract();first=design.design_catalog(contract)
    assert first==design.design_catalog(contract)
    assert not first['approved'] and len(set(first['tree_ids']))==12
    assert set(first['tree_ids'])<={r['tree_id'] for r in tree_catalog(contract)}
    receipt=first['coverage']
    assert 0<receipt['covered_pair_count']<=receipt['legal_pair_count']
    assert len(receipt['uncovered_pairs'])==receipt['legal_pair_count']-receipt['covered_pair_count']
    assert len(tree_catalog(contract))==54


def test_probes_cover_four_levers_without_selecting_methods_by_results():
    contract=load_contract();cases=design.cases(contract)
    assert len({r['id'] for r in cases})==len(cases)
    assert {r['horizon'] for r in cases}=={'m10','morning','close'}
    assert next(r for r in cases if r['id']=='reg-full-close')['fold_indices']==list(range(15))
    assert next(r for r in cases if r['id']=='reg-five-close')['fold_indices']==[2,5,8,11,14]
    pair=next(r for r in cases if r['id']=='rank-five-pair10')
    candidates=[r for r in build_formal_candidates(contract.science,
        [t for t in tree_catalog(contract) if t['tree_id']==pair['tree_id']],
        list(contract.science.methods.method_candidates())) if r['method_id'] in pair['method_ids']]
    units=training_units(dict(horizon=pair['horizon'],stage=1,input_hash='measurement',candidates=candidates))
    assert len(units)==1 and len(units[0]['candidates'])==2
    assert len(list(contract.science.methods.method_candidates()))==133
