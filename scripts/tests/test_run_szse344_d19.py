from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_szse344_d19 import ReplayMismatch, fixed_cohort, verify_replay
from test_measure_szse344_cohort_queue import PathProbe, jobs, trial
from algobench.ml.cohort_scheduler import run_cohort_queue


def test_fixed_rounds_preserve_seed_and_final_predictions():
    contract = trial.load_contract()
    tasks = jobs(contract, count=1)

    class SeedProbe(PathProbe):
        def __init__(self, *args, seed, **kwargs):
            assert seed == 20260922
            super().__init__(*args, **kwargs)

    tasks[0].update(fixed_rounds=20, seed=20260922)
    result, = run_cohort_queue(contract, tasks, workers=2, path_factory=SeedProbe, runner=fixed_cohort)
    assert result['stop_reason'] == 'fixed_rounds'
    assert set(result['predictions']) == {'f1', 'f2'}
    assert [p['iteration'] for p in result['checkpoint_curve']] == [20]


def test_original_seed_replay_compares_signed_floats_and_legacy_fields():
    row = dict(iteration=20, fold_id='f1', subset='all', strategy='L', q=.05,
               total=dict(n=2, sum=-0., sum_sq=1.))
    assert verify_replay([row], [dict(row, s7={'selected': 4})], 20) == 1
    with pytest.raises(ReplayMismatch):
        verify_replay([row], [dict(row, total=dict(row['total'], sum=0.))], 20)
