from datetime import date
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import finish_szse344_d19 as finish
from algobench.ml.cohort_scheduler import run_cohort_queue
from run_szse344_d19 import SEEDS, fixed_cohort
from test_measure_szse344_cohort_queue import PathProbe, jobs, trial


def test_final_cohort_fits_all_seeds_without_validation():
    contract = trial.load_contract()
    tasks = jobs(contract, count=1)
    candidate, = tasks[0]['unit']['candidates']
    member = dict(tree_id='tree', candidate=candidate, iteration=20)
    dates = [date(2024, 1, 2)]
    data = {h: {str(d): tasks[0]['block_for'](d) for d in dates} for h in finish.w5.HORIZONS}
    members = dict(members={h: [member] for h in finish.w5.HORIZONS})
    job, *_ = finish.final_jobs(members, data, dates)
    seen = []

    class SeedProbe(PathProbe):
        def __init__(self, contract, candidate, train, valid, *, seed, **kwargs):
            assert [b.trade_date for b in train] == dates
            assert not valid
            seen.append(seed)
            super().__init__(contract, candidate, train, valid, **kwargs)

    result, = run_cohort_queue(contract, [job], workers=4, path_factory=SeedProbe, runner=fixed_cohort)
    assert seen == list(SEEDS)
    assert result['records'] == []
    assert result['stopped_iteration'] == 20


def test_test_inventory_rejects_an_intermediate_session_gap(monkeypatch):
    days = ['2025-10-09', '2026-06-30', '2026-07-01', '2026-07-02']
    rows = [dict(date=d, artifacts={'morning': {}, 'close': {}}) for d in days]
    docs = iter([
        dict(complete=True, days=rows[:2]+rows[3:], feature_source={'path': 'features', 'sha256': 'hash'}),
        dict(days=rows, columns=['x']),
        dict(calendar=days, constituents={}),
    ])
    monkeypatch.setattr(finish.w5.v4, 'read_json', lambda *args: next(docs))
    with pytest.raises(finish.TestCoverageError, match='2026-07-01'):
        finish.test_inventory()
