from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluate_szse344_d24 import compare_signed_oof


@pytest.mark.parametrize('seed_count', [2, 5])
def test_signed_comparison_reuses_all_members_for_ensembles_and_pairing(monkeypatch, seed_count):
    import evaluate_szse344_d24 as run

    target = np.linspace(-.01,.01,100)
    block = SimpleNamespace(trade_date=date(2024,7,1), size=100,
        stock_codes=np.array([f'{i:06d}' for i in range(100)]), raw_return=target, short_return=-target,
        no_long=np.zeros(100, bool), no_short=np.zeros(100, bool), mid_return=target)
    members = dict(members={'morning':[dict(tree_id=str(i), iteration=20) for i in range(5)]},
                   seeds=list(range(5)))
    old = [dict(tree_id=str(i), seed=j, iteration=20, horizon='morning', score=-target)
           for i in range(5) for j in range(5)]
    new = [dict(row, score=target, comparison={'input_hash':'new'}) for row in old]
    seen = []

    def read(row, keys):
        assert keys.num_rows == 100
        seen.append((row['tree_id'], row['seed']))
        return row['score'].astype(np.float32)

    monkeypatch.setattr(run.report, 'read_oof', read)
    out = compare_signed_oof([block], old, new, members, 'morning', {'input_hash':'new'},
                            strata=pd.DataFrame({'fold':['fold']}, index=['2024-07-01']), bootstrap=False,
                            seeds=members['seeds'][:seed_count])
    assert len(seen) == 10*seed_count
    assert {seed for _, seed in seen} == set(range(seed_count))
    assert len(out['trees']) == 5 and len(out['seeds']) == seed_count
    assert len(out['members']) == out['member_count']['old'] == out['member_count']['new'] == 5*seed_count
    assert out['lanes']['L5']['delta']['mean_bp'] > 0
    assert out['lanes']['L5']['old']['break_days'] == 0
    assert len(out['lanes']['L5']['daily']['delta']) == 1
