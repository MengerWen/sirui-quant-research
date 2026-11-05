from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose_factor_candidates_batch3a_round18 as d
from test_factor_candidates_batch3a_round17 import quotes


def test_grid_overlap_includes_crossing_and_excludes_touching_only():
    f = quotes([-30,0,20,300])
    result = d.describe(f,'2025-01-02')
    assert [r['overlaps_grid'] for r in result['gaps']] == [False,True,True]
    assert result['gaps'][1]['overlap_seconds']==20
    assert len(result['gaps'])==3


def test_all_gap_differences_survive_without_example_truncation():
    f = quotes([-60,-40,-20,0,20,40])
    for i in range(len(f)):
        f.loc[i,'bid_qty_2']=i+1
    result = d.describe(f,'2025-01-02')
    assert len(result['gaps'])==5
    assert all(r['differences'] for r in result['gaps'])


def test_cadence_modes_ties_and_boundary_conservation():
    f = quotes([-9,-6,-3,0,9,18,300])
    result = d.cadence(f,'2025-01-02')
    assert result['before_0920']==[dict(seconds=3.,count=2)]
    assert result['grid_0920_0925']==[dict(seconds=9.,count=2)]
    assert result['modes']==[3.]
    assert result['maximum_seconds']==282
    assert result['intervals']==sum(r['count'] for r in result['before_0920']+result['grid_0920_0925'])+len(result['boundary_intervals'])


def test_nonmissing_controls_use_signed_values_and_year_quota():
    records=[dict(variant_id='VAR-AUCTION-INSTABILITY-001-01',market_columns={'sse':'value','szse':'value'})]
    rows=[dict(date=day,code=str(code).zfill(6),value=value)
          for day in d.DIAGNOSTIC_DAYS for code,value in [(1,float('nan')),(2,0.),(3,1.)]]
    controls=d.select_controls({'sse':pd.DataFrame(rows),'szse':pd.DataFrame(rows)},records)
    assert len(controls)==10
    assert [r['date'][:4] for r in controls[:5]]==['2024','2024','2025','2025','2026']
    assert controls[0]['code']=='000002' and controls[0]['signed_value']==0.
