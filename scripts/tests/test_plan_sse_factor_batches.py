import importlib.util
from pathlib import Path

import pytest

spec=importlib.util.spec_from_file_location('sse_plan',Path(__file__).parents[1]/'plan_sse_factor_batches.py')
entry=importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_log_interpolation_and_boundary_days_use_the_higher_tier():
    assert entry.interpolate([(10,100),(100,1000)],20)==pytest.approx(200)
    assert entry.tier(899)=='regular'
    assert entry.tier(900)=='tail'
    assert entry.tier(3600)=='ultra'
    assert entry.tier(1,side_partitions=True)=='ultra'


def test_partition_dates_cover_the_calendar_and_keep_600930_in_a():
    inventory=dict(dates=['2024-10-23','2025-07-16','2026-02-04'],threshold=14043290,
        tails=[dict(date=day,code=code,candidate_edges=edges,f40_maximum_side_edges=f40)
            for day,code,edges,f40 in [('2024-10-23','600839',42389876,507805683),
                ('2025-07-16','600930',246161884,2523898249),('2026-02-04','601212',84319716,62092530)]])
    measurements=[dict(date='2024-10-23',code='600839',candidate_edges=42389876,wall_seconds=700,guard_wall_seconds=770),
        dict(date='2026-02-04',code='601212',candidate_edges=84319716,wall_seconds=1500,guard_wall_seconds=1570)]
    value=entry.schedule(inventory,measurements,unpartitioned_peak_bytes=68036100096)
    assert '2025-07-16' in value['a_dates']
    assert sorted(value['a_dates']+value['b_dates'])==inventory['dates']
    assert value['stocks'][0]['requires_bbo_side_partitions']
